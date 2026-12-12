"""Integration tests for FastAPI routes (dashboard, embeds, JSON API, SVG badge, health)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.eta_engine import TAIL_EMISSION_ATOMIC, compute_snapshot
from app.main import VALID_EMBED_CHARTS, create_app
from app.models import BlockHeader, FeeEstimate, NetworkInfo, PoolTransaction
from app.storage import TimeSeriesStorage


def _build_test_client(tmp_path: Path) -> TestClient:
    db = TimeSeriesStorage(str(tmp_path / "api_test.db"))
    cfg = Settings(db_path=str(tmp_path / "api_test.db"), public_base_url="https://eta.xmr-tw.org")
    app = create_app(settings=cfg, storage=db, start_collector=False)

    # Seed one snapshot directly into collector & storage
    ts = 1_750_000_000
    info = NetworkInfo(
        height=3_500_000,
        top_block_hash="c" * 64,
        difficulty=350_000_000_000,
        target_block_time_s=120,
        tx_pool_size=12,
        block_weight_limit=600_000,
        block_weight_median=300_000,
        synchronized=True,
        nettype="mainnet",
        version="0.18.5.5",
    )
    fee_est = FeeEstimate(base_fee_per_byte=20, fees_per_byte=(20, 100, 500, 20_000), quantization_mask=10_000)
    headers = [
        BlockHeader(
            height=3_499_970 + i,
            hash=f"{i:064x}",
            timestamp=ts - (30 - i) * 120,
            block_weight=150_000,
            block_size=150_000,
            num_txes=40,
            reward=TAIL_EMISSION_ATOMIC,
            long_term_weight=150_000,
        )
        for i in range(30)
    ]
    pool = [PoolTransaction(tx_hash=f"tx{i}", weight=1500, fee=150_000, receive_time=ts - 20) for i in range(12)]
    snap = compute_snapshot(info, fee_est, headers, pool, now_ts=ts)
    db.insert_snapshot(snap)
    app.state.collector.latest_snapshot = snap
    app.state.collector.last_success_ts = ts

    return TestClient(app)


def test_dashboard_and_embed_routes(tmp_path: Path) -> None:
    with _build_test_client(tmp_path) as client:
        r = client.get("/")
        assert r.status_code == 200
        assert "XMR-ETA" in r.text
        assert "/static/img/logo.svg" in r.text
        assert "/static/js/boot.js" in r.text
        assert "footer-links" in r.text
        assert 'rel="canonical" href="https://eta.xmr-tw.org/"' in r.text
        assert 'application/ld+json' in r.text
        assert "x-robots-tag" not in r.headers

        boot = client.get("/static/js/boot.js")
        assert boot.status_code == 200
        assert "embedded-dashboard" in boot.text
        assert "max-age=" in boot.headers.get("cache-control", "")

        emb_full = client.get("/?embedded=1&theme=light&lang=zh-TW")
        assert emb_full.status_code == 200
        assert emb_full.headers.get("cache-control") == "no-cache"
        assert emb_full.headers.get("x-robots-tag") == "noindex, nofollow"

        og = client.get("/static/img/og-image.png")
        assert og.status_code == 200
        assert og.headers["content-type"] == "image/png"

        robots = client.get("/robots.txt")
        assert robots.status_code == 200
        assert "Sitemap: https://eta.xmr-tw.org/sitemap.xml" in robots.text
        assert "Disallow: /embed/" in robots.text

        sitemap = client.get("/sitemap.xml")
        assert sitemap.status_code == 200
        assert "<loc>https://eta.xmr-tw.org/</loc>" in sitemap.text
        assert 'hreflang="zh-Hant"' in sitemap.text

        logo = client.get("/static/img/logo.svg")
        assert logo.status_code == 200
        assert logo.headers["content-type"].startswith("image/svg+xml")
        assert "<svg" in logo.text

        for chart_id in VALID_EMBED_CHARTS:
            er = client.get(f"/embed/{chart_id}?range=24h&theme=dark&lang=zh-TW")
            assert er.status_code == 200
            assert "embed-wrap" in er.text
            assert er.headers.get("x-robots-tag") == "noindex, nofollow"

        bad = client.get("/embed/nonexistent")
        assert bad.status_code == 404


def test_api_endpoints_and_badge(tmp_path: Path) -> None:
    with _build_test_client(tmp_path) as client:
        status = client.get("/api/v1/status")
        assert status.status_code == 200
        body = status.json()
        assert body["data"]["height"] == 3_500_000
        assert "normal" in body["data"]["fees"]["tiers"]
        assert body["ui"]["public_base_url"] == "https://eta.xmr-tw.org"

        hist = client.get("/api/v1/history?range=all")
        assert hist.status_code == 200
        assert hist.json()["count"] == 1

        bad_range = client.get("/api/v1/history?range=99y")
        assert bad_range.status_code == 400

        blocks = client.get("/api/v1/blocks?limit=10")
        assert blocks.status_code == 200
        assert blocks.json()["count"] == 10

        nodes = client.get("/api/v1/nodes")
        assert nodes.status_code == 200
        nodes_body = nodes.json()
        assert nodes_body["summary"]["total"] == 5
        assert [n["id"] for n in nodes_body["nodes"]] == ["node1", "node2", "opennode", "testnet", "stagenet"]
        assert all("rpc_url" not in n for n in nodes_body["nodes"])

        badge = client.get("/api/v1/badge/eta.svg")
        assert badge.status_code == 200
        assert badge.headers["content-type"].startswith("image/svg+xml")
        assert "<svg" in badge.text

        health = client.get("/health")
        assert health.status_code in (200, 503)
        assert health.json()["height"] == 3_500_000
        assert health.json()["synchronized"] is True


def test_security_headers_cors_docs_head_and_history_cache(tmp_path: Path, monkeypatch) -> None:
    with _build_test_client(tmp_path) as client:
        # 1. Docs disabled by default
        assert client.get("/docs").status_code == 404
        assert client.get("/redoc").status_code == 404
        assert client.get("/openapi.json").status_code == 404

        # 2. Security headers & CSP frame-ancestors policy
        home = client.get("/")
        assert home.headers.get("x-content-type-options") == "nosniff"
        assert home.headers.get("referrer-policy") == "strict-origin-when-cross-origin"
        assert "permissions-policy" in home.headers
        home_csp = home.headers.get("content-security-policy", "")
        assert "script-src 'self'" in home_csp
        assert "frame-ancestors 'self' https://xmr-tw.org" in home_csp

        emb = client.get("/embed/wait-time")
        emb_csp = emb.headers.get("content-security-policy", "")
        assert "script-src 'self'" in emb_csp
        assert "frame-ancestors https: http:" in emb_csp

        svg = client.get("/api/v1/badge/eta.svg")
        assert svg.headers.get("content-security-policy") == "default-src 'none'; sandbox"
        assert svg.headers.get("x-content-type-options") == "nosniff"

        logo = client.get("/static/img/logo.svg")
        assert logo.headers.get("content-security-policy") == "default-src 'none'; sandbox"
        assert "max-age=86400" in logo.headers.get("cache-control", "")

        # 3. Default CORS blocks arbitrary external origins while allowing xmr-tw.org
        evil = client.get("/api/v1/status", headers={"Origin": "https://evil.example"})
        assert evil.status_code == 200
        assert "access-control-allow-origin" not in evil.headers

        allowed = client.get("/api/v1/status", headers={"Origin": "https://xmr-tw.org"})
        assert allowed.status_code == 200
        assert allowed.headers.get("access-control-allow-origin") == "https://xmr-tw.org"
        assert "meta" in allowed.json()
        assert allowed.json()["meta"]["source"] == "live"

        # 4. HEAD supported on public pages, health, and API endpoints
        for path in ("/", "/health", "/api/v1/status", "/api/v1/history", "/api/v1/blocks", "/api/v1/nodes", "/api/v1/badge/eta.svg", "/robots.txt", "/sitemap.xml"):
            hr = client.head(path)
            assert hr.status_code in (200, 503), f"HEAD {path} returned {hr.status_code}"
            assert hr.content == b""

        # 5. Error responses do not reflect untrusted payloads
        bad_chart = client.get("/embed/<script>")
        assert bad_chart.status_code == 404
        assert "<script>" not in bad_chart.text

        bad_range = client.get("/api/v1/history?range=<bad>")
        assert bad_range.status_code == 400
        assert "<bad>" not in bad_range.text

        # 6. History in-memory cache collapses quantized max_points & avoids repeated DB scans
        calls = 0
        orig_query = client.app.state.storage.query_history  # type: ignore[attr-defined]

        def counted_query(*args, **kwargs):
            nonlocal calls
            calls += 1
            return orig_query(*args, **kwargs)

        monkeypatch.setattr(client.app.state.storage, "query_history", counted_query)  # type: ignore[attr-defined]
        r1 = client.get("/api/v1/history?range=all&max_points=1000")
        r2 = client.get("/api/v1/history?range=all&max_points=1025")  # quantizes to 1000 -> cache hit
        assert r1.status_code == 200 and r2.status_code == 200
        assert calls == 1

        # 7. Missing static assets must NOT receive long-lived immutable Cache-Control
        missing = client.get("/static/vendor/does-not-exist.js")
        assert missing.status_code == 404
        assert "immutable" not in missing.headers.get("cache-control", "")
        assert "max-age=" not in missing.headers.get("cache-control", "")

        # 8. Accept-Encoding: gzip;q=0 must not return gzipped payload
        q0 = client.get("/api/v1/history?range=all&max_points=1000", headers={"Accept-Encoding": "gzip;q=0"})
        assert q0.status_code == 200
        assert q0.headers.get("content-encoding") != "gzip"

        # 9. Allowed frame-ancestors metadata injected into dashboard HTML for postMessage origin check
        assert '<meta name="xmr-eta-frame-ancestors" content="https://xmr-tw.org" />' in home.text


def test_public_base_url_sanitization_and_optional_docs(tmp_path: Path) -> None:
    db = TimeSeriesStorage(str(tmp_path / "san.db"))
    cfg = Settings(
        db_path=str(tmp_path / "san.db"),
        public_base_url='https://evil.test/"><script>alert(1)</script>',
        dashboard_frame_ancestors="'self' https://xmr-tw.org https://custom.example",
        enable_api_docs=True,
    )
    app = create_app(settings=cfg, storage=db, start_collector=False)
    with TestClient(app) as client:
        sm = client.get("/sitemap.xml")
        assert sm.status_code == 200
        assert "<script>" not in sm.text
        assert "https://eta.xmr-tw.org/" in sm.text

        st = client.get("/api/v1/status")
        assert st.status_code == 200
        assert st.json()["ui"]["public_base_url"] == "https://eta.xmr-tw.org"

        home = client.get("/")
        assert "https://custom.example" in home.text
        assert client.get("/openapi.json").status_code == 200
    db.close()


def test_history_cache_single_flight_and_lock_reclamation() -> None:
    import asyncio
    import gc
    from app.main import _HistoryCache

    cache = _HistoryCache(ttl_s=30, max_entries=8)
    calls = 0

    async def run() -> None:
        async def slow_loader():
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.02)
            return {"ok": True, "pad": "x" * 2048}

        res1, res2 = await asyncio.gather(
            cache.get_or_compute(("24h", 1000, 1), slow_loader),
            cache.get_or_compute(("24h", 1000, 1), slow_loader),
        )
        assert res1 == res2
        assert calls == 1
        assert len(res1[1]) > 0  # gzip bytes populated

    asyncio.run(run())
    gc.collect()
    assert len(cache._locks) == 0
