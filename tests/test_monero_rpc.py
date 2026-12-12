"""Unit tests for MoneroRpcClient using httpx.MockTransport (no live daemon required)."""

from __future__ import annotations

import asyncio
import json
import struct

import httpx

from app.monero_rpc import MAX_FULL_POOL_BYTES, MAX_SYNTHETIC_TXS, MoneroRpcClient


def _make_mock_client(restrict_pool: bool = False) -> MoneroRpcClient:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/json_rpc":
            body = json.loads(request.content.decode())
            method = body["method"]
            if method == "get_info":
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": "0",
                        "result": {
                            "status": "OK",
                            "height": 3500001,
                            "top_block_hash": "d" * 64,
                            "difficulty": 350000000000,
                            "target": 120,
                            "tx_pool_size": 2,
                            "block_weight_limit": 600000,
                            "block_weight_median": 300000,
                            "synchronized": True,
                            "nettype": "mainnet",
                            "version": "0.18.5.5",
                        },
                    },
                )
            if method == "get_fee_estimate":
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": "0",
                        "result": {
                            "status": "OK",
                            "fee": 20,
                            "fees": [20, 100, 500, 20000],
                            "quantization_mask": 10000,
                        },
                    },
                )
            if method == "get_block_headers_range":
                start = body["params"]["start_height"]
                end = body["params"]["end_height"]
                headers = [
                    {
                        "height": h,
                        "hash": f"{h:064x}",
                        "timestamp": 1750000000 + (h - start) * 120,
                        "block_weight": 150000,
                        "block_size": 150000,
                        "num_txes": 35,
                        "reward": 600000000000,
                        "long_term_weight": 150000,
                    }
                    for h in range(start, end + 1)
                ]
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": "0", "result": {"status": "OK", "headers": headers}})

        if path == "/get_transaction_pool":
            if restrict_pool:
                return httpx.Response(404, text="Not Found")
            return httpx.Response(
                200,
                json={
                    "status": "OK",
                    "transactions": [
                        {"id_hash": "tx1", "weight": 1500, "fee": 150000, "receive_time": 1750001000},
                        {"id_hash": "tx2", "weight": 2000, "fee": 40000, "receive_time": 1750000900},
                    ],
                },
            )

        if path == "/get_transaction_pool_stats":
            return httpx.Response(
                200,
                json={
                    "status": "OK",
                    "pool_stats": {
                        "txs_total": 4,
                        "bytes_total": 6000,
                        "fee_total": 600000,
                        "oldest": 1750000500,
                    },
                },
            )

        return httpx.Response(404)

    client = MoneroRpcClient("http://127.0.0.1:18081")
    client._client = httpx.AsyncClient(
        base_url="http://127.0.0.1:18081",
        transport=httpx.MockTransport(handler),
    )
    return client


def test_fetch_bundle_full_mempool() -> None:
    async def run() -> None:
        client = _make_mock_client(restrict_pool=False)
        try:
            info, fee_est, headers, pool_txs, mode = await client.fetch_bundle(block_count=10)
            assert info.height == 3500001
            assert fee_est.fees_per_byte == (20, 100, 500, 20000)
            assert len(headers) == 10
            assert mode == "full"
            assert len(pool_txs) == 2
        finally:
            await client.aclose()

    asyncio.run(run())


def test_fetch_bundle_restricted_rpc_fallback() -> None:
    async def run() -> None:
        client = _make_mock_client(restrict_pool=True)
        try:
            _, _, _, pool_txs, mode = await client.fetch_bundle(block_count=5)
            assert mode == "stats_fallback"
            assert len(pool_txs) == 4
            assert sum(t.weight for t in pool_txs) == 6000
        finally:
            await client.aclose()

    asyncio.run(run())


def test_get_txpool_backlog_binary_and_restricted_enrichment() -> None:
    # Pack two 24-byte entries including high bytes (>= 0x80) that would fail UTF-8 decoding
    entry1 = struct.pack("<QQQ", 1500, 150_000_000, 45)
    entry2 = struct.pack("<QQQ", 2000, 40_000_000, 120)
    raw_blob = entry1 + entry2
    # Construct raw HTTP body matching monerod's latin1-packed JSON string
    body_str = json.dumps({"jsonrpc": "2.0", "id": "0", "result": {"status": "OK", "backlog": raw_blob.decode("latin1")}}, ensure_ascii=False)
    body_bytes = body_str.encode("latin1")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/json_rpc":
            req = json.loads(request.content.decode())
            if req["method"] == "get_txpool_backlog":
                return httpx.Response(200, content=body_bytes, headers={"Content-Type": "application/json"})
        return httpx.Response(404)

    async def run() -> None:
        client = MoneroRpcClient("http://127.0.0.1:18081")
        client._client = httpx.AsyncClient(base_url="http://127.0.0.1:18081", transport=httpx.MockTransport(handler))
        try:
            txs, mode = await client.get_transaction_pool()
            assert mode == "backlog"
            assert len(txs) == 2
            assert txs[0].weight == 1500 and txs[0].fee == 150_000_000
            assert txs[1].weight == 2000 and txs[1].fee == 40_000_000
            assert txs[1].receive_time > 0 and txs[1].receive_time < txs[0].receive_time
        finally:
            await client.aclose()

    asyncio.run(run())


def test_get_txpool_backlog_restricted_zero_age_uses_stats_oldest() -> None:
    entry = struct.pack("<QQQ", 1500, 30_000, 0)
    body_bytes = json.dumps(
        {"jsonrpc": "2.0", "id": "0", "result": {"status": "OK", "backlog": entry.hex()}}
    ).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/json_rpc":
            return httpx.Response(200, content=body_bytes)
        if request.url.path == "/get_transaction_pool_stats":
            return httpx.Response(200, json={"status": "OK", "pool_stats": {"oldest": 1_750_000_123}})
        return httpx.Response(404)

    async def run() -> None:
        client = MoneroRpcClient("http://127.0.0.1:18081")
        client._client = httpx.AsyncClient(base_url="http://127.0.0.1:18081", transport=httpx.MockTransport(handler))
        try:
            txs, mode = await client.get_transaction_pool()
            assert mode == "backlog"
            assert len(txs) == 1
            assert txs[0].receive_time == 1_750_000_123
        finally:
            await client.aclose()

    asyncio.run(run())


def test_oversized_full_pool_falls_back_and_caps_synthetic_count() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/json_rpc":
            return httpx.Response(404)
        if request.url.path == "/get_transaction_pool":
            # Advertise an oversized mempool payload exceeding MAX_FULL_POOL_BYTES
            return httpx.Response(
                200,
                content=b"{}",
                headers={"Content-Length": str(MAX_FULL_POOL_BYTES + 1024)},
            )
        if request.url.path == "/get_transaction_pool_stats":
            return httpx.Response(
                200,
                json={
                    "status": "OK",
                    "pool_stats": {
                        "txs_total": 50_000,
                        "bytes_total": 75_000_000,
                        "fee_total": 1_500_000_000,
                        "oldest": 1_750_000_000,
                    },
                },
            )
        return httpx.Response(404)

    async def run() -> None:
        client = MoneroRpcClient("http://127.0.0.1:18081")
        client._client = httpx.AsyncClient(base_url="http://127.0.0.1:18081", transport=httpx.MockTransport(handler))
        try:
            txs, mode = await client.get_transaction_pool()
            assert mode == "stats_fallback"
            assert len(txs) == MAX_SYNTHETIC_TXS
            # Representative buckets preserve total weight cleanly
            assert sum(t.weight for t in txs) == 75_000_000
        finally:
            await client.aclose()

    asyncio.run(run())
