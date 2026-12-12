"""Background async health monitor for public Monero remote nodes (node1/node2/opennode/testnet/stagenet)."""

from __future__ import annotations

import asyncio
import json
import logging
import statistics
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)

# Height lag beyond this threshold (in blocks) marks a node as syncing/lagging
SYNC_LAG_THRESHOLD = 3
MAX_NODE_TARGETS = 20
MAX_NODE_RESPONSE_BYTES = 64 * 1024  # 64 KB ceiling for remote get_info JSON responses


def _is_valid_rpc_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        _ = parsed.port  # validate port syntax/range if present
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.hostname)


@dataclass(frozen=True)
class NodeTarget:
    """Configuration for a monitored public Monero remote node."""

    id: str
    name: str
    network: str  # mainnet | testnet | stagenet
    address: str  # Public host:port displayed to users (e.g. node1.xmr-tw.org:18081)
    rpc_url: str  # Internal or external HTTP(S) RPC URL used for get_info probe


@dataclass(frozen=True)
class NodeStatus:
    """Latest health probe result for a single Monero remote node."""

    id: str
    name: str
    network: str
    address: str
    status: str  # online | syncing | offline | checking
    height: int | None = None
    target_height: int | None = None
    height_lag: int | None = None
    synchronized: bool | None = None
    latency_ms: int | None = None
    checked_at: int | None = None

    def to_api_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "network": self.network,
            "address": self.address,
            "status": self.status,
            "height": self.height,
            "target_height": self.target_height,
            "height_lag": self.height_lag,
            "synchronized": self.synchronized,
            "latency_ms": self.latency_ms,
            "checked_at": self.checked_at,
        }


DEFAULT_NODE_TARGETS: tuple[NodeTarget, ...] = (
    NodeTarget(
        id="node1",
        name="Node 1",
        network="mainnet",
        address="node1.xmr-tw.org:18081",
        rpc_url="http://node1.xmr-tw.org:18081",
    ),
    NodeTarget(
        id="node2",
        name="Node 2",
        network="mainnet",
        address="node2.xmr-tw.org:18081",
        rpc_url="http://node2.xmr-tw.org:18081",
    ),
    NodeTarget(
        id="opennode",
        name="OpenNode",
        network="mainnet",
        address="opennode.xmr-tw.org:18089",
        rpc_url="http://opennode.xmr-tw.org:18089",
    ),
    NodeTarget(
        id="testnet",
        name="Testnet",
        network="testnet",
        address="testnet.xmr-tw.org:28081",
        rpc_url="http://testnet.xmr-tw.org:28081",
    ),
    NodeTarget(
        id="stagenet",
        name="Stagenet",
        network="stagenet",
        address="stagenet.xmr-tw.org:38081",
        rpc_url="http://stagenet.xmr-tw.org:38081",
    ),
)


def parse_node_targets(raw_json: str | None) -> list[NodeTarget]:
    """Parse NODE_MONITORS_JSON env var; falls back to DEFAULT_NODE_TARGETS when unset."""
    if raw_json is None or not raw_json.strip():
        return list(DEFAULT_NODE_TARGETS)

    try:
        items = json.loads(raw_json)
    except ValueError as exc:
        logger.warning("Invalid NODE_MONITORS_JSON (%s); using default node targets", exc)
        return list(DEFAULT_NODE_TARGETS)

    if not isinstance(items, list):
        logger.warning("NODE_MONITORS_JSON must be a JSON array; using default node targets")
        return list(DEFAULT_NODE_TARGETS)

    targets: list[NodeTarget] = []
    for idx, item in enumerate(items):
        if len(targets) >= MAX_NODE_TARGETS:
            logger.warning("NODE_MONITORS_JSON exceeds max %d targets; truncating", MAX_NODE_TARGETS)
            break
        if not isinstance(item, dict):
            continue
        address = str(item.get("address", "")).strip()
        if not address:
            continue
        node_id = str(item.get("id") or f"node{idx + 1}").strip()
        name = str(item.get("name") or node_id).strip()
        network = str(item.get("network") or "mainnet").strip().lower()
        rpc_url = str(item.get("rpc_url") or f"http://{address}").strip().rstrip("/")
        if not _is_valid_rpc_url(rpc_url):
            logger.warning("Skipping node target %r with invalid rpc_url %r", node_id, rpc_url)
            continue
        targets.append(
            NodeTarget(
                id=node_id,
                name=name,
                network=network,
                address=address,
                rpc_url=rpc_url,
            )
        )
    return targets


class NodeHealthMonitor:
    """Periodically probes configured Monero remote nodes via get_info JSON-RPC."""

    def __init__(
        self,
        targets: list[NodeTarget],
        poll_interval_s: int = 60,
        timeout_s: float = 5.0,
        reference_mainnet_height_fn: Callable[[], int | None] | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.targets = list(targets)
        self.poll_interval_s = max(15, int(poll_interval_s))
        self.timeout_s = max(1.0, float(timeout_s))
        self._reference_mainnet_height_fn = reference_mainnet_height_fn

        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout_s),
            headers={"Content-Type": "application/json", "Connection": "close"},
            follow_redirects=False,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=0),
        )

        self.statuses: list[NodeStatus] = [
            NodeStatus(
                id=t.id,
                name=t.name,
                network=t.network,
                address=t.address,
                status="checking",
            )
            for t in self.targets
        ]
        self.updated_at: int | None = None

        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    def start(self) -> None:
        if not self.targets:
            return
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._run_loop(), name="xmr-eta-node-monitor")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _probe_one(self, target: NodeTarget) -> dict[str, Any]:
        """Run a single get_info JSON-RPC probe against one node."""
        now_ts = int(time.time())
        t0 = time.perf_counter()
        payload = {"jsonrpc": "2.0", "id": "0", "method": "get_info"}

        try:
            chunks: list[bytes] = []
            total = 0
            async with self._client.stream("POST", f"{target.rpc_url}/json_rpc", json=payload) as resp:
                resp.raise_for_status()
                cl = resp.headers.get("content-length")
                if cl and cl.isdigit() and int(cl) > MAX_NODE_RESPONSE_BYTES:
                    raise ValueError(f"Node response too large ({cl} bytes)")
                async for chunk in resp.aiter_bytes():
                    total += len(chunk)
                    if total > MAX_NODE_RESPONSE_BYTES:
                        raise ValueError(f"Node response exceeded {MAX_NODE_RESPONSE_BYTES} bytes")
                    chunks.append(chunk)
            data = json.loads(b"".join(chunks).decode("utf-8"))
            latency_ms = max(1, int(round((time.perf_counter() - t0) * 1000)))

            if not isinstance(data, dict) or data.get("error"):
                return {"target": target, "reachable": False, "checked_at": now_ts}

            result = data.get("result")
            if not isinstance(result, dict) or result.get("status") not in (None, "OK"):
                return {"target": target, "reachable": False, "checked_at": now_ts}

            if bool(result.get("offline", False)):
                return {"target": target, "reachable": False, "checked_at": now_ts}

            reported_net = str(result.get("nettype") or "").strip().lower()
            if reported_net and reported_net != target.network:
                logger.warning(
                    "Node %s reported unexpected nettype=%r (expected %r); marking offline",
                    target.id,
                    reported_net,
                    target.network,
                )
                return {"target": target, "reachable": False, "checked_at": now_ts}

            height = int(result.get("height") or 0)
            target_height = int(result.get("target_height") or 0)
            if height < 0 or target_height < 0:
                return {"target": target, "reachable": False, "checked_at": now_ts}
            synchronized = bool(result.get("synchronized", False))
            busy_syncing = bool(result.get("busy_syncing", False))
        except (httpx.HTTPError, UnicodeDecodeError, ValueError, TypeError, OverflowError) as exc:
            logger.debug("Node probe failed for %s (%s): %s", target.id, target.rpc_url, exc)
            return {
                "target": target,
                "reachable": False,
                "checked_at": now_ts,
            }

        return {
            "target": target,
            "reachable": True,
            "height": height,
            "target_height": target_height,
            "synchronized": synchronized,
            "busy_syncing": busy_syncing,
            "latency_ms": latency_ms,
            "checked_at": now_ts,
        }

    async def poll_once(self) -> list[NodeStatus]:
        """Probe all configured nodes concurrently and update cached statuses."""
        if not self.targets:
            self.statuses = []
            self.updated_at = int(time.time())
            return self.statuses

        now_ts = int(time.time())
        gathered = await asyncio.gather(
            *(self._probe_one(t) for t in self.targets),
            return_exceptions=True,
        )
        raw_results: list[dict[str, Any]] = []
        for target, item in zip(self.targets, gathered):
            if isinstance(item, BaseException):
                if isinstance(item, asyncio.CancelledError):
                    raise item
                logger.warning("Unexpected error probing node %s: %s", target.id, item)
                raw_results.append({"target": target, "reachable": False, "checked_at": now_ts})
            else:
                raw_results.append(item)

        # Determine reference tip height per network:
        # 1. Prefer trusted local synchronized mainnet node (never overridden by untrusted plaintext peers).
        # 2. For networks without a trusted local reference, use median_high of reachable peer heights
        #    so a single forked/spoofed peer cannot mark healthy peers as lagging.
        ref_heights: dict[str, int] = {}
        trusted_networks: set[str] = set()
        if self._reference_mainnet_height_fn is not None:
            ref_main = self._reference_mainnet_height_fn()
            if ref_main and ref_main > 0:
                ref_heights["mainnet"] = ref_main
                trusted_networks.add("mainnet")

        peer_heights: dict[str, list[int]] = {}
        for item in raw_results:
            if not item["reachable"]:
                continue
            net = item["target"].network
            if net in trusted_networks:
                continue
            if item["height"] > 0:
                peer_heights.setdefault(net, []).append(item["height"])

        for net, heights in peer_heights.items():
            ref_heights[net] = int(statistics.median_high(heights))

        statuses: list[NodeStatus] = []
        for item in raw_results:
            target = item["target"]
            if not item["reachable"]:
                statuses.append(
                    NodeStatus(
                        id=target.id,
                        name=target.name,
                        network=target.network,
                        address=target.address,
                        status="offline",
                        checked_at=item["checked_at"],
                    )
                )
                continue

            height = item["height"]
            target_height = item["target_height"]
            ref_h = max(target_height, ref_heights.get(target.network, 0))
            lag = max(0, ref_h - height) if ref_h > 0 and height > 0 else 0

            is_synced = item["synchronized"] and not item["busy_syncing"] and lag <= SYNC_LAG_THRESHOLD
            state = "online" if is_synced else "syncing"

            statuses.append(
                NodeStatus(
                    id=target.id,
                    name=target.name,
                    network=target.network,
                    address=target.address,
                    status=state,
                    height=height,
                    target_height=target_height if target_height > 0 else None,
                    height_lag=lag,
                    synchronized=is_synced,
                    latency_ms=item["latency_ms"],
                    checked_at=item["checked_at"],
                )
            )

        self.statuses = statuses
        self.updated_at = int(time.time())

        summary_str = ", ".join(f"{s.id}={s.status}" for s in statuses)
        logger.info("Node health poll complete: %s", summary_str)
        return statuses

    async def _run_loop(self) -> None:
        logger.info(
            "Starting node health monitor: %d targets, poll=%ds, timeout=%.1fs",
            len(self.targets),
            self.poll_interval_s,
            self.timeout_s,
        )
        while not self._stop_event.is_set():
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Node health poll error: %s", exc)

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval_s)
            except asyncio.TimeoutError:
                continue

    def to_api_dict(self) -> dict[str, Any]:
        online = sum(1 for s in self.statuses if s.status == "online")
        syncing = sum(1 for s in self.statuses if s.status == "syncing")
        offline = sum(1 for s in self.statuses if s.status == "offline")
        mainnet_nodes = [s for s in self.statuses if s.network == "mainnet"]
        mainnet_online = sum(1 for s in mainnet_nodes if s.status == "online")
        return {
            "updated_at": self.updated_at,
            "poll_interval_s": self.poll_interval_s,
            "summary": {
                "total": len(self.statuses),
                "online": online,
                "syncing": syncing,
                "offline": offline,
                "mainnet_total": len(mainnet_nodes),
                "mainnet_online": mainnet_online,
            },
            "nodes": [s.to_api_dict() for s in self.statuses],
        }
