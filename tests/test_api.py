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

        # 6. History in-memory cache snaps max_points to fixed tiers & avoids repeated DB scans
        calls = 0
        orig_query = client.app.state.storage.query_history  # type: ignore[attr-defined]

        def counted_query(*args, **kwargs):
            nonlocal calls
            calls += 1
            return orig_query(*args, **kwargs)

        monkeypatch.setattr(client.app.state.storage, "query_history", counted_query)  # type: ignore[attr-defined]
        r1 = client.get("/api/v1/history?range=all&max_points=1000")
        r2 = client.get("/api/v1/history?range=all&max_points=1025")  # snaps to 1000 -> cache hit
        r3 = client.get("/api/v1/history?range=all&max_points=1999")  # snaps to 1000 -> cache hit
        assert r1.status_code == 200 and r2.status_code == 200 and r3.status_code == 200
        assert calls == 1
        assert client.get("/api/v1/history?range=all&max_points=100").status_code == 422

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


def test_history_cache_single_flight_concurrency_and_version_in_place() -> None:
    import asyncio
    import gc
    from app.main import HISTORY_MAX_POINTS_TIERS, _HistoryCache, _normalize_max_points

    # Verify max_points snaps strictly downward to the fixed tier set for all valid inputs (500..3000)
    snapped = {_normalize_max_points(v) for v in range(500, 3001, 25)}
    assert snapped == set(HISTORY_MAX_POINTS_TIERS)
    assert all(_normalize_max_points(v) <= v for v in range(500, 3001, 25))
    assert _normalize_max_points(500) == 500
    assert _normalize_max_points(999) == 500
    assert _normalize_max_points(1000) == 1000
    assert _normalize_max_points(1999) == 1000
    assert _normalize_max_points(2000) == 2000
    assert _normalize_max_points(3000) == 3000

    cache = _HistoryCache(ttl_s=90, max_entries=32, max_concurrent_loads=2)
    calls = 0
    in_flight = 0
    peak_in_flight = 0

    async def run() -> None:
        async def slow_loader():
            nonlocal calls, in_flight, peak_in_flight
            calls += 1
            in_flight += 1
            peak_in_flight = max(peak_in_flight, in_flight)
            await asyncio.sleep(0.02)
            in_flight -= 1
            return {"ok": True, "pad": "x" * 2048}

        # Single-flight coalescing for identical key + version
        res1, res2 = await asyncio.gather(
            cache.get_or_compute(("24h", 1000), slow_loader, version=1),
            cache.get_or_compute(("24h", 1000), slow_loader, version=1),
        )
        assert res1 == res2
        assert calls == 1
        assert len(res1[1]) > 0  # gzip bytes populated

        # New DB version overwrites in-place instead of growing cache entries
        await cache.get_or_compute(("24h", 1000), slow_loader, version=2)
        assert calls == 2
        assert len(cache._entries) == 1

        # Older served version still hits newer pre-warmed entry (zero-jitter transition)
        await cache.get_or_compute(("24h", 1000), slow_loader, version=1)
        assert calls == 2

        # Global concurrency semaphore caps parallel DB queries across distinct keys to 2
        await asyncio.gather(
            *(
                cache.get_or_compute((rk, tier), slow_loader, version=2)
                for rk in ("6h", "7d", "30d", "90d")
                for tier in (500, 1000)
            )
        )
        assert peak_in_flight <= 2

    asyncio.run(run())
    gc.collect()
    assert len(cache._locks) == 0


def test_api_rate_limiter_throttles_api_and_bounds_memory(tmp_path: Path) -> None:
    from app.main import _ApiRateLimiter, _normalize_client_key

    # IPv6 /64 normalization & IPv4-mapped IPv6 unwrapping
    assert _normalize_client_key("2001:db8:abcd:1::1") == "2001:db8:abcd:1::/64"
    assert _normalize_client_key("2001:db8:abcd:1::beef") == "2001:db8:abcd:1::/64"
    assert _normalize_client_key("::ffff:203.0.113.10") == "203.0.113.10"
    assert _normalize_client_key("::ffff:203.0.113.11") == "203.0.113.11"

    # Unit check: IPv6 addresses within same /64 share one bucket and refill over time
    v6_limiter = _ApiRateLimiter(rpm=60, burst=2, max_clients=64)
    assert v6_limiter.allow("2001:db8:abcd:1::1", now=100.0) == (True, 0)
    assert v6_limiter.allow("2001:db8:abcd:1::2", now=100.0) == (True, 0)
    allowed_3rd, retry_s = v6_limiter.allow("2001:db8:abcd:1::3", now=100.0)
    assert allowed_3rd is False and retry_s >= 1
    assert len(v6_limiter._buckets) == 1
    # Token refills after 1 second at 60 rpm (1 token/sec)
    assert v6_limiter.allow("2001:db8:abcd:1::4", now=101.0) == (True, 0)

    # Unit check: bounded LRU prevents memory growth from rotating IPs
    limiter = _ApiRateLimiter(rpm=60, burst=2, max_clients=64)
    for i in range(200):
        ok, _ = limiter.allow(f"198.51.100.{i}", now=100.0)
        assert ok is True
    assert len(limiter._buckets) == 64

    # Integration check: /api/* returns 429 after burst while OPTIONS, /health, and / remain unaffected
    db = TimeSeriesStorage(str(tmp_path / "rl.db"))
    cfg = Settings(
        db_path=str(tmp_path / "rl.db"),
        api_rate_limit_rpm=60,
        api_rate_limit_burst=3,
    )
    app = create_app(settings=cfg, storage=db, start_collector=False)
    with TestClient(app) as client:
        for _ in range(3):
            assert client.get("/api/v1/status").status_code == 200
        blocked = client.get("/api/v1/status")
        assert blocked.status_code == 429
        assert int(blocked.headers.get("retry-after", "0")) >= 1
        assert blocked.headers.get("cache-control") == "no-store"
        # CORS preflight OPTIONS and non-API endpoints must not be rate-limited
        opt = client.options(
            "/api/v1/status",
            headers={"Origin": "https://xmr-tw.org", "Access-Control-Request-Method": "GET"},
        )
        assert opt.status_code == 200
        assert client.get("/").status_code == 200
        assert client.get("/health").status_code in (200, 503)

    # Integration check: API_RATE_LIMIT_RPM=0 disables rate limiting
    cfg_off = Settings(db_path=str(tmp_path / "rl.db"), api_rate_limit_rpm=0, api_rate_limit_burst=1)
    app_off = create_app(settings=cfg_off, storage=db, start_collector=False)
    with TestClient(app_off) as client:
        for _ in range(5):
            assert client.get("/api/v1/status").status_code == 200
    db.close()


def test_collector_prewarms_default_history_cache_after_db_write(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    from app.storage import RANGE_PRESETS

    db = TimeSeriesStorage(str(tmp_path / "warm.db"))
    ts = 1_750_000_000

    class _FakeRpc:
        async def fetch_bundle(self, block_count: int = 100):
            info = NetworkInfo(
                height=3_500_000,
                top_block_hash="d" * 64,
                difficulty=350_000_000_000,
                target_block_time_s=120,
                tx_pool_size=2,
                block_weight_limit=600_000,
                block_weight_median=300_000,
                synchronized=True,
                nettype="mainnet",
                version="0.18.5.5",
            )
            fee_est = FeeEstimate(20, (20, 100, 500, 20_000), 10_000)
            headers = [
                BlockHeader(3_499_970 + i, f"{i:064x}", ts - (30 - i) * 120, 150_000, 150_000, 20, TAIL_EMISSION_ATOMIC, 150_000)
                for i in range(30)
            ]
            pool = [PoolTransaction(tx_hash=f"tx{i}", weight=1500, fee=150_000, receive_time=ts - 10) for i in range(2)]
            return info, fee_est, headers, pool, "backlog"

        async def aclose(self) -> None:
            return None

    cfg = Settings(db_path=str(tmp_path / "warm.db"), history_cache_ttl_s=90)
    app = create_app(settings=cfg, storage=db, rpc=_FakeRpc(), start_collector=False)  # type: ignore[arg-type]

    async def _run_poll_and_wait() -> None:
        await app.state.collector.poll_once()
        if app.state.collector._warm_task is not None:
            await app.state.collector._warm_task

    asyncio.run(_run_poll_and_wait())

    # Every default range should now be served straight from RAM cache with 0 DB queries
    db_calls = 0
    orig_query = db.query_history

    def counted_query(*args, **kwargs):
        nonlocal db_calls
        db_calls += 1
        return orig_query(*args, **kwargs)

    monkeypatch.setattr(db, "query_history", counted_query)
    with TestClient(app) as client:
        for rk in RANGE_PRESETS:
            resp = client.get(f"/api/v1/history?range={rk}")
            assert resp.status_code == 200
    assert db_calls == 0
    assert app.state.collector.history_cache_version == app.state.collector.last_db_write_ts
    db.close()


def test_collector_warm_loop_continues_after_transient_error(tmp_path: Path) -> None:
    import asyncio
    from app.collector import Collector

    seen: list[int | None] = []
    db = TimeSeriesStorage(str(tmp_path / "warm_err.db"))
    cfg = Settings(db_path=str(tmp_path / "warm_err.db"))

    async def flaky_warm(write_ts: int | None) -> None:
        seen.append(write_ts)
        if write_ts == 100:
            # Enqueue a newer timestamp while the first warm fails transiently
            collector._schedule_cache_warm(200)
            raise RuntimeError("transient read error")

    collector = Collector(cfg, None, db, on_db_write=flaky_warm)  # type: ignore[arg-type]

    async def _run() -> None:
        collector._schedule_cache_warm(100)
        assert collector._warm_task is not None
        await collector._warm_task

    asyncio.run(_run())
    assert seen == [100, 200]
    assert collector.history_cache_version == 200
    db.close()
