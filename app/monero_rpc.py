"""Async Monero Daemon (monerod) JSON-RPC & HTTP RPC client.

Talks directly to a local/LAN monerod node (e.g. 127.0.0.1:18081).
Zero dependency on external third-party APIs.
"""

from __future__ import annotations

import json
import logging
import struct
import time
from typing import Any

import httpx

from app.models import BlockHeader, FeeEstimate, NetworkInfo, PoolTransaction

logger = logging.getLogger(__name__)

# Modern Monero (v0.18+) fallback priority multipliers when `fees` array is absent
DEFAULT_MULTIPLIERS = (1, 4, 16, 200)

# Response size ceilings to prevent OOM in memory-constrained containers (e.g. 512 MB)
MAX_JSON_RPC_BYTES = 8 * 1024 * 1024  # 8 MB (headers, get_info, get_txpool_backlog)
MAX_FULL_POOL_BYTES = 16 * 1024 * 1024  # 16 MB cap for legacy /get_transaction_pool
MAX_POOL_STATS_BYTES = 1 * 1024 * 1024  # 1 MB cap for /get_transaction_pool_stats
MAX_SYNTHETIC_TXS = 2_000  # upper bound on synthesized fallback transactions
BACKLOG_ENTRY_SIZE = 24  # struct tx_backlog_entry { uint64_t weight, fee, time_in_pool; }
MAX_SANE_TX_WEIGHT = 100_000_000  # 100 MB sanity ceiling per tx
MAX_SANE_TIME_IN_POOL = 10_000_000_000  # > 300 years sanity ceiling
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")


class MoneroRpcError(RuntimeError):
    """Raised when monerod RPC returns a transport or protocol error."""


def _unpack_backlog_bytes(raw: bytes, now_ts: int) -> list[PoolTransaction]:
    if len(raw) % BACKLOG_ENTRY_SIZE != 0:
        raise MoneroRpcError(f"Invalid txpool backlog binary length: {len(raw)}")
    txs: list[PoolTransaction] = []
    count = len(raw) // BACKLOG_ENTRY_SIZE
    for idx in range(count):
        weight, fee, time_in_pool = struct.unpack_from("<QQQ", raw, idx * BACKLOG_ENTRY_SIZE)
        if weight == 0 or weight > MAX_SANE_TX_WEIGHT or time_in_pool > MAX_SANE_TIME_IN_POOL:
            raise MoneroRpcError(
                f"Sanity check failed for backlog entry {idx}: weight={weight}, time_in_pool={time_in_pool}"
            )
        rx_time = max(0, now_ts - time_in_pool) if time_in_pool > 0 else 0
        txs.append(
            PoolTransaction(
                tx_hash=f"backlog-{idx}",
                weight=int(weight),
                fee=int(fee),
                receive_time=int(rx_time),
            )
        )
    return txs


def _parse_backlog_field(backlog: Any, now_ts: int) -> list[PoolTransaction]:
    if backlog is None or backlog == "" or backlog == []:
        return []

    if isinstance(backlog, list):
        txs: list[PoolTransaction] = []
        for idx, item in enumerate(backlog):
            if not isinstance(item, dict):
                raise MoneroRpcError("Unexpected non-object item in backlog list")
            try:
                weight = int(item.get("weight") or item.get("blob_size") or 0)
                fee = int(item.get("fee") or 0)
                time_in_pool = int(item.get("time_in_pool") or 0)
            except (TypeError, ValueError) as exc:
                raise MoneroRpcError(f"Malformed backlog item: {exc}") from exc
            if weight <= 0:
                continue
            rx_time = max(0, now_ts - time_in_pool) if time_in_pool > 0 else 0
            txs.append(
                PoolTransaction(
                    tx_hash=f"backlog-{idx}",
                    weight=weight,
                    fee=fee,
                    receive_time=rx_time,
                )
            )
        return txs

    if isinstance(backlog, str):
        # Support hex-encoded binary blobs (48 hex chars per 24-byte entry) if returned by wrappers
        if len(backlog) >= BACKLOG_ENTRY_SIZE * 2 and len(backlog) % (BACKLOG_ENTRY_SIZE * 2) == 0 and all(
            ch in _HEX_CHARS for ch in backlog
        ):
            try:
                return _unpack_backlog_bytes(bytes.fromhex(backlog), now_ts)
            except MoneroRpcError:
                pass

        # Standard monerod KV_SERIALIZE_CONTAINER_POD_AS_BLOB raw binary string (latin1 1:1 bytes)
        try:
            raw = backlog.encode("latin1")
        except UnicodeEncodeError as exc:
            raise MoneroRpcError(f"Failed to encode backlog binary string: {exc}") from exc
        return _unpack_backlog_bytes(raw, now_ts)

    raise MoneroRpcError(f"Unsupported backlog field type: {type(backlog).__name__}")


class MoneroRpcClient:
    """Async client for monerod JSON-RPC and HTTP RPC endpoints."""

    def __init__(
        self,
        rpc_url: str,
        username: str = "",
        password: str = "",
        timeout_s: float = 15.0,
    ) -> None:
        self.rpc_url = rpc_url.rstrip("/")
        auth = httpx.DigestAuth(username, password) if username else None
        self._client = httpx.AsyncClient(
            base_url=self.rpc_url,
            auth=auth,
            timeout=httpx.Timeout(max(1.0, float(timeout_s))),
            headers={"Content-Type": "application/json"},
            follow_redirects=False,
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=4),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _post_capped_bytes(
        self,
        endpoint: str,
        payload: dict[str, Any],
        max_bytes: int,
    ) -> bytes:
        chunks: list[bytes] = []
        total = 0
        try:
            async with self._client.stream("POST", endpoint, json=payload) as resp:
                resp.raise_for_status()
                cl = resp.headers.get("content-length")
                if cl and cl.isdigit() and int(cl) > max_bytes:
                    raise MoneroRpcError(
                        f"RPC '{endpoint}' response too large ({cl} > {max_bytes} bytes)"
                    )
                async for chunk in resp.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise MoneroRpcError(
                            f"RPC '{endpoint}' response exceeded {max_bytes} byte limit"
                        )
                    chunks.append(chunk)
        except MoneroRpcError:
            raise
        except httpx.HTTPError as exc:
            raise MoneroRpcError(f"RPC '{endpoint}' failed: {exc}") from exc
        return b"".join(chunks)

    async def _json_rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        max_bytes: int = MAX_JSON_RPC_BYTES,
        decode_latin1: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": "0",
            "method": method,
        }
        if params:
            payload["params"] = params

        raw_bytes = await self._post_capped_bytes("/json_rpc", payload, max_bytes=max_bytes)
        try:
            text = raw_bytes.decode("latin1") if decode_latin1 else raw_bytes.decode("utf-8")
            data = json.loads(text)
        except (UnicodeDecodeError, ValueError) as exc:
            raise MoneroRpcError(f"JSON-RPC '{method}' invalid JSON: {exc}") from exc

        if not isinstance(data, dict):
            raise MoneroRpcError(f"JSON-RPC '{method}' returned non-object JSON")
        if "error" in data and data["error"]:
            err = data["error"]
            if isinstance(err, dict):
                raise MoneroRpcError(f"JSON-RPC '{method}' error {err.get('code')}: {err.get('message')}")
            raise MoneroRpcError(f"JSON-RPC '{method}' error: {err}")

        result = data.get("result")
        if not isinstance(result, dict):
            raise MoneroRpcError(f"JSON-RPC '{method}' returned unexpected payload")
        if result.get("status") not in (None, "OK"):
            raise MoneroRpcError(f"JSON-RPC '{method}' status={result.get('status')}")
        return result

    async def _other_rpc(
        self,
        endpoint: str,
        payload: dict[str, Any] | None = None,
        max_bytes: int = MAX_JSON_RPC_BYTES,
    ) -> dict[str, Any]:
        raw_bytes = await self._post_capped_bytes(endpoint, payload or {}, max_bytes=max_bytes)
        try:
            data = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise MoneroRpcError(f"RPC '{endpoint}' invalid JSON: {exc}") from exc

        if not isinstance(data, dict):
            raise MoneroRpcError(f"RPC '{endpoint}' returned unexpected payload")
        status = data.get("status")
        if status not in (None, "OK"):
            raise MoneroRpcError(f"RPC '{endpoint}' status={status}")
        return data

    async def get_info(self) -> NetworkInfo:
        res = await self._json_rpc("get_info")
        try:
            # Support both block_weight_* (modern monerod) and legacy block_size_* keys
            limit = int(res.get("block_weight_limit") or res.get("block_size_limit") or 600_000)
            median = int(res.get("block_weight_median") or res.get("block_size_median") or 300_000)
            target_s = max(10, int(res.get("target") or 120))
            return NetworkInfo(
                height=int(res["height"]),
                top_block_hash=str(res.get("top_block_hash", "")),
                difficulty=int(res.get("difficulty", 0)),
                target_block_time_s=target_s,
                tx_pool_size=int(res.get("tx_pool_size", 0)),
                block_weight_limit=limit,
                block_weight_median=median,
                synchronized=bool(res.get("synchronized", True)),
                nettype=str(res.get("nettype", "mainnet")),
                version=str(res.get("version", "")),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise MoneroRpcError(f"Malformed get_info response: {exc}") from exc

    async def get_fee_estimate(self, grace_blocks: int = 10) -> FeeEstimate:
        res = await self._json_rpc("get_fee_estimate", {"grace_blocks": grace_blocks})
        try:
            base_fee = max(1, int(res.get("fee", 20)))
            raw_fees = res.get("fees")
            if isinstance(raw_fees, list) and len(raw_fees) >= 4:
                fees = (
                    max(1, int(raw_fees[0])),
                    max(1, int(raw_fees[1])),
                    max(1, int(raw_fees[2])),
                    max(1, int(raw_fees[3])),
                )
            else:
                fees = tuple(max(1, base_fee * m) for m in DEFAULT_MULTIPLIERS)
            return FeeEstimate(
                base_fee_per_byte=base_fee,
                fees_per_byte=fees,  # type: ignore[arg-type]
                quantization_mask=max(1, int(res.get("quantization_mask", 10_000))),
            )
        except (TypeError, ValueError) as exc:
            raise MoneroRpcError(f"Malformed get_fee_estimate response: {exc}") from exc

    async def get_block_headers_range(self, start_height: int, end_height: int) -> list[BlockHeader]:
        start_h = max(0, start_height)
        end_h = max(start_h, end_height)
        res = await self._json_rpc(
            "get_block_headers_range",
            {"start_height": start_h, "end_height": end_h},
        )
        headers: list[BlockHeader] = []
        raw_headers = res.get("headers") or []
        if not isinstance(raw_headers, list):
            raise MoneroRpcError("Malformed get_block_headers_range: headers is not a list")
        try:
            for raw in raw_headers:
                weight = int(raw.get("block_weight") or raw.get("block_size") or 0)
                size = int(raw.get("block_size") or weight)
                headers.append(
                    BlockHeader(
                        height=int(raw["height"]),
                        hash=str(raw.get("hash", "")),
                        timestamp=int(raw.get("timestamp", 0)),
                        block_weight=weight,
                        block_size=size,
                        num_txes=int(raw.get("num_txes", 0)),
                        reward=int(raw.get("reward", 0)),
                        long_term_weight=int(raw.get("long_term_weight") or weight),
                    )
                )
        except (KeyError, TypeError, ValueError) as exc:
            raise MoneroRpcError(f"Malformed block header entry: {exc}") from exc
        headers.sort(key=lambda h: h.height)
        return headers

    async def get_txpool_backlog(self) -> list[PoolTransaction]:
        """Fetch lightweight mempool entries (weight, fee, time_in_pool) without tx_blob/tx_json."""
        res = await self._json_rpc(
            "get_txpool_backlog",
            max_bytes=MAX_JSON_RPC_BYTES,
            decode_latin1=True,
        )
        if "backlog" not in res:
            raise MoneroRpcError("get_txpool_backlog response missing 'backlog' field")
        now = int(time.time())
        txs = _parse_backlog_field(res.get("backlog"), now)

        # Restricted RPC zeroes time_in_pool; enrich oldest wait via tiny /get_transaction_pool_stats if needed
        if txs and all(tx.receive_time == 0 for tx in txs):
            try:
                stats_res = await self._other_rpc("/get_transaction_pool_stats", max_bytes=MAX_POOL_STATS_BYTES)
                oldest_ts = int((stats_res.get("pool_stats") or {}).get("oldest") or 0)
                if oldest_ts > 0:
                    first = txs[0]
                    txs[0] = PoolTransaction(
                        tx_hash=first.tx_hash,
                        weight=first.weight,
                        fee=first.fee,
                        receive_time=oldest_ts,
                    )
            except (MoneroRpcError, TypeError, ValueError):
                pass
        return txs

    async def get_transaction_pool(
        self,
        fallback_fee_per_byte: int = 20,
    ) -> tuple[list[PoolTransaction], str]:
        """Fetch mempool transactions with OOM-safe fallback chain:
        1. Compact `get_txpool_backlog` (no tx_blob/tx_json, works on both unrestricted & restricted RPC)
        2. Byte-capped `/get_transaction_pool` (16 MB ceiling)
        3. Bounded `/get_transaction_pool_stats` synthesis (max 2,000 representative entries)
        """
        try:
            txs = await self.get_txpool_backlog()
            return txs, "backlog"
        except MoneroRpcError as exc:
            logger.debug("Compact get_txpool_backlog unavailable (%s); trying /get_transaction_pool", exc)

        try:
            res = await self._other_rpc("/get_transaction_pool", max_bytes=MAX_FULL_POOL_BYTES)
            txs = []
            for raw in res.get("transactions", []) or []:
                try:
                    weight = int(raw.get("weight") or raw.get("blob_size") or 0)
                    if weight <= 0:
                        continue
                    txs.append(
                        PoolTransaction(
                            tx_hash=str(raw.get("id_hash", "")),
                            weight=weight,
                            fee=int(raw.get("fee", 0)),
                            receive_time=int(raw.get("receive_time", 0)),
                            double_spend_seen=bool(raw.get("double_spend_seen", False)),
                            do_not_relay=bool(raw.get("do_not_relay", False)),
                            kept_by_block=bool(raw.get("kept_by_block", False)),
                        )
                    )
                except (TypeError, ValueError):
                    continue
            return txs, "full"
        except MoneroRpcError as exc:
            logger.warning(
                "Full /get_transaction_pool unavailable (%s); falling back to /get_transaction_pool_stats",
                exc,
            )

        # Fallback for restricted RPC ports or oversized spam pools
        stats_res = await self._other_rpc("/get_transaction_pool_stats", max_bytes=MAX_POOL_STATS_BYTES)
        stats = stats_res.get("pool_stats") or {}
        try:
            txs_total = max(0, int(stats.get("txs_total", 0)))
            bytes_total = max(0, int(stats.get("bytes_total", 0)))
            oldest_ts = max(0, int(stats.get("oldest", 0)))
            fee_total = max(0, int(stats.get("fee_total", 0)))
        except (TypeError, ValueError) as exc:
            raise MoneroRpcError(f"Malformed /get_transaction_pool_stats response: {exc}") from exc

        synthesized: list[PoolTransaction] = []
        if txs_total > 0 and bytes_total > 0:
            synth_count = min(txs_total, MAX_SYNTHETIC_TXS)
            avg_weight = max(1, bytes_total // synth_count)
            avg_fee = fee_total // synth_count if fee_total > 0 else avg_weight * fallback_fee_per_byte
            now = int(time.time())
            for idx in range(synth_count):
                if oldest_ts > 0 and synth_count > 1:
                    rx_ts = oldest_ts + int((now - oldest_ts) * idx / (synth_count - 1))
                else:
                    rx_ts = oldest_ts or now
                synthesized.append(
                    PoolTransaction(
                        tx_hash=f"synthetic-{idx}",
                        weight=avg_weight,
                        fee=avg_fee,
                        receive_time=rx_ts,
                    )
                )
        return synthesized, "stats_fallback"

    async def fetch_bundle(
        self,
        block_count: int = 100,
    ) -> tuple[NetworkInfo, FeeEstimate, list[BlockHeader], list[PoolTransaction], str]:
        """Fetch all required state from monerod in one coherent round."""
        info = await self.get_info()
        fee_est = await self.get_fee_estimate()

        # height in get_info is the count of blocks; top block height is height - 1
        top_height = max(0, info.height - 1)
        start_height = max(0, top_height - block_count + 1)
        headers = await self.get_block_headers_range(start_height, top_height)
        pool_txs, mempool_mode = await self.get_transaction_pool(
            fallback_fee_per_byte=fee_est.base_fee_per_byte
        )
        return info, fee_est, headers, pool_txs, mempool_mode
