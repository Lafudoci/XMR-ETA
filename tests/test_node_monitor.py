"""Unit tests for NodeHealthMonitor (public Monero remote node probing)."""

from __future__ import annotations

import asyncio
import json

import httpx

from app.node_monitor import (
    DEFAULT_NODE_TARGETS,
    NodeHealthMonitor,
    NodeTarget,
    parse_node_targets,
)


def test_parse_node_targets_default_and_custom() -> None:
    defaults = parse_node_targets("")
    assert [t.id for t in defaults] == ["node1", "node2", "opennode", "testnet", "stagenet"]
    assert defaults[0].address == "node1.xmr-tw.org:18081"
    assert defaults[2].address == "opennode.xmr-tw.org:18089"
    assert len(defaults) == len(DEFAULT_NODE_TARGETS)

    custom_json = json.dumps(
        [
            {
                "id": "node1",
                "name": "Node 1",
                "network": "mainnet",
                "address": "node1.xmr-tw.org:18081",
                "rpc_url": "http://127.0.0.1:18081",
            },
            {
                "id": "stagenet",
                "name": "Stagenet",
                "network": "stagenet",
                "address": "stagenet.xmr-tw.org:38081",
            },
        ]
    )
    custom = parse_node_targets(custom_json)
    assert len(custom) == 2
    assert custom[0].rpc_url == "http://127.0.0.1:18081"
    assert custom[1].rpc_url == "http://stagenet.xmr-tw.org:38081"

    # Malformed JSON falls back safely to defaults
    assert len(parse_node_targets("{not-json")) == len(DEFAULT_NODE_TARGETS)


def test_node_monitor_classifies_online_syncing_and_offline() -> None:
    targets = [
        NodeTarget("node1", "Node 1", "mainnet", "node1.xmr-tw.org:18081", "http://node1.test:18081"),
        NodeTarget("node2", "Node 2", "mainnet", "node2.xmr-tw.org:18081", "http://node2.test:18081"),
        NodeTarget("testnet", "Testnet", "testnet", "testnet.xmr-tw.org:28081", "http://testnet.test:28081"),
        NodeTarget("stagenet", "Stagenet", "stagenet", "stagenet.xmr-tw.org:38081", "http://stagenet.test:38081"),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "node1.test":
            return httpx.Response(
                200,
                json={
                    "result": {
                        "status": "OK",
                        "height": 3_500_000,
                        "target_height": 3_500_000,
                        "synchronized": True,
                        "busy_syncing": False,
                        "offline": False,
                    }
                },
            )
        if host == "node2.test":
            # Claims synchronized=True but is lagging 20 blocks behind mainnet ref height
            return httpx.Response(
                200,
                json={
                    "result": {
                        "status": "OK",
                        "height": 3_499_980,
                        "target_height": 3_499_980,
                        "synchronized": True,
                        "busy_syncing": False,
                    }
                },
            )
        if host == "testnet.test":
            raise httpx.ConnectTimeout("timed out")
        if host == "stagenet.test":
            return httpx.Response(
                200,
                json={
                    "result": {
                        "status": "OK",
                        "height": 1_800_000,
                        "target_height": 1_800_000,
                        "synchronized": True,
                        "busy_syncing": False,
                    }
                },
            )
        return httpx.Response(404)

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            monitor = NodeHealthMonitor(
                targets=targets,
                reference_mainnet_height_fn=lambda: 3_500_000,
                client=client,
            )
            statuses = await monitor.poll_once()

        by_id = {s.id: s for s in statuses}
        assert by_id["node1"].status == "online"
        assert by_id["node1"].height == 3_500_000
        assert by_id["node1"].height_lag == 0
        assert by_id["node1"].latency_ms is not None

        assert by_id["node2"].status == "syncing"
        assert by_id["node2"].height_lag == 20
        assert by_id["node2"].synchronized is False

        assert by_id["testnet"].status == "offline"
        assert by_id["testnet"].height is None

        assert by_id["stagenet"].status == "online"
        assert by_id["stagenet"].height == 1_800_000

        api_payload = monitor.to_api_dict()
        assert api_payload["summary"] == {
            "total": 4,
            "online": 2,
            "syncing": 1,
            "offline": 1,
            "mainnet_total": 2,
            "mainnet_online": 1,
        }
        # Ensure internal rpc_url is never exposed publicly
        for node in api_payload["nodes"]:
            assert "rpc_url" not in node

    asyncio.run(_run())


def test_node_monitor_isolates_malformed_oversized_nettype_and_spoofed_height() -> None:
    targets = [
        NodeTarget("healthy", "Healthy", "mainnet", "healthy.test:18081", "http://healthy.test:18081"),
        NodeTarget("malformed", "Malformed", "mainnet", "malformed.test:18081", "http://malformed.test:18081"),
        NodeTarget("oversized", "Oversized", "mainnet", "oversized.test:18081", "http://oversized.test:18081"),
        NodeTarget("wrongnet", "WrongNet", "mainnet", "wrongnet.test:18081", "http://wrongnet.test:18081"),
        NodeTarget("spoofed", "Spoofed", "mainnet", "spoofed.test:18081", "http://spoofed.test:18081"),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "healthy.test":
            return httpx.Response(200, json={"result": {"status": "OK", "nettype": "mainnet", "height": 3_500_000, "target_height": 3_500_000, "synchronized": True}})
        if host == "malformed.test":
            return httpx.Response(200, json={"result": {"status": "OK", "height": "not-an-int", "synchronized": True}})
        if host == "oversized.test":
            return httpx.Response(200, content=b"{" + b" " * 100_000 + b"}")
        if host == "wrongnet.test":
            return httpx.Response(200, json={"result": {"status": "OK", "nettype": "stagenet", "height": 1_800_000, "synchronized": True}})
        if host == "spoofed.test":
            # Hostile/forked node advertising bogus inflated height should NOT poison trusted mainnet ref
            return httpx.Response(200, json={"result": {"status": "OK", "nettype": "mainnet", "height": 9_999_999, "target_height": 9_999_999, "synchronized": True}})
        return httpx.Response(404)

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            monitor = NodeHealthMonitor(
                targets=targets,
                reference_mainnet_height_fn=lambda: 3_500_000,
                client=client,
            )
            statuses = await monitor.poll_once()

        by_id = {s.id: s for s in statuses}
        assert by_id["healthy"].status == "online"
        assert by_id["healthy"].height_lag == 0
        assert by_id["malformed"].status == "offline"
        assert by_id["oversized"].status == "offline"
        assert by_id["wrongnet"].status == "offline"

    asyncio.run(_run())


def test_parse_node_targets_rejects_bad_scheme_and_caps_count() -> None:
    raw = json.dumps(
        [
            {"id": "bad_scheme", "address": "bad", "rpc_url": "file:///etc/passwd"},
            {"id": "bad_ipv6", "address": "bad6", "rpc_url": "http://[::1"},
            {"id": "bad_port", "address": "badp", "rpc_url": "http://example.com:99999"},
        ]
        + [{"id": f"n{i}", "address": f"n{i}.example:18081"} for i in range(30)]
    )
    parsed = parse_node_targets(raw)
    assert all(not t.id.startswith("bad") for t in parsed)
    assert len(parsed) == 20
