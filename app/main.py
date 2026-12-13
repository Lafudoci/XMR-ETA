"""FastAPI web application serving dashboard, embeddable charts, and REST API."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import html
import ipaddress
import json
import logging
import math
import os
import re
import time
import weakref
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Path as FastAPIPath, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.collector import Collector
from app.config import Settings, load_settings
from app.monero_rpc import MoneroRpcClient
from app.node_monitor import NodeHealthMonitor, parse_node_targets
from app.price_feed import PriceFeedClient
from app.storage import RANGE_PRESETS, TimeSeriesStorage

STATIC_DIR = Path(__file__).resolve().parent / "static"

VALID_EMBED_CHARTS = {
    "wait-time",
    "block-usage",
    "block-size",
    "mempool",
    "mempool-tiers",
    "tph",
    "summary",
}

HISTORY_MAX_POINTS_TIERS: tuple[int, ...] = (500, 1000, 2000, 3000)
HISTORY_DEFAULT_MAX_POINTS = 1000
HISTORY_MAX_CONCURRENT_QUERIES = 2
HISTORY_CACHE_MAX_ENTRIES = 64
API_RATE_LIMIT_MAX_CLIENTS = 4096
_STATIC_ASSET_RE = re.compile(r'(/static/(?:css|js)/[^"\'?]+)(?:\?v=[^"\']*)?')
_VENDOR_ASSET_RE = re.compile(r'(/static/vendor/[^"\'?]+)(?:\?v=[^"\']*)?')


def _compute_asset_version(static_dir: Path) -> str:
    """Short deterministic content hash over app CSS/JS for automatic cache-busting."""
    digest = hashlib.sha256()
    for subdir in ("css", "js"):
        folder = static_dir / subdir
        if not folder.exists():
            continue
        for asset in sorted(folder.glob("*")):
            if asset.is_file():
                digest.update(asset.name.encode("utf-8"))
                digest.update(b"\0")
                digest.update(asset.read_bytes())
                digest.update(b"\0")
    return digest.hexdigest()[:10]


def _compute_vendor_version(static_dir: Path) -> str | None:
    """Short deterministic content hash over vendored assets (e.g. ECharts) if present."""
    folder = static_dir / "vendor"
    if not folder.exists():
        return None
    files = [f for f in sorted(folder.glob("*")) if f.is_file()]
    if not files:
        return None
    digest = hashlib.sha256()
    for asset in files:
        digest.update(asset.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(asset.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()[:10]


def _extract_concrete_origins(frame_ancestors: str) -> list[str]:
    """Extract explicit http(s) origins from a CSP frame-ancestors directive for frontend postMessage checks."""
    origins: list[str] = []
    for token in frame_ancestors.split():
        try:
            parsed = urlsplit(token)
        except ValueError:
            continue
        if parsed.scheme in ("http", "https") and parsed.netloc and "*" not in parsed.netloc:
            origin = f"{parsed.scheme}://{parsed.netloc}".lower()
            if origin not in origins:
                origins.append(origin)
    return origins


def _render_versioned_html(
    path: Path,
    asset_version: str,
    vendor_version: str | None = None,
    allowed_parents: list[str] | None = None,
) -> str:
    raw = path.read_text(encoding="utf-8")
    rendered = _STATIC_ASSET_RE.sub(rf"\1?v={asset_version}", raw)
    if vendor_version:
        rendered = _VENDOR_ASSET_RE.sub(rf"\1?v={vendor_version}", rendered)
    if allowed_parents is not None and "</head>" in rendered:
        meta_val = html.escape(" ".join(allowed_parents), quote=True)
        meta_tag = f'  <meta name="xmr-eta-frame-ancestors" content="{meta_val}" />\n'
        rendered = rendered.replace("</head>", f"{meta_tag}</head>", 1)
    return rendered


def _accepts_gzip(accept_encoding: str) -> bool:
    """Return True iff the client accepts gzip encoding (respecting q=0 opt-outs)."""
    for part in accept_encoding.lower().split(","):
        segments = [seg.strip() for seg in part.split(";") if seg.strip()]
        if not segments or segments[0] != "gzip":
            continue
        q_val = 1.0
        for param in segments[1:]:
            if param.startswith("q="):
                try:
                    q_val = float(param[2:].strip())
                except ValueError:
                    q_val = 0.0
        if q_val > 0.0:
            return True
    return False


def _safe_public_base_url(raw: str | None) -> str:
    """Validate and sanitize PUBLIC_BASE_URL for safe inclusion in robots.txt and sitemap.xml."""
    candidate = (raw or "").strip().rstrip("/")
    if not candidate or any(ch in candidate for ch in ("\r", "\n", '"', "'", "<", ">")):
        return "https://eta.xmr-tw.org"
    parsed = urlsplit(candidate)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return "https://eta.xmr-tw.org"
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")


def _sanitize_csp_directive_value(raw: str, fallback: str) -> str:
    cleaned = " ".join(raw.replace("\r", " ").replace("\n", " ").replace(";", " ").split())
    return cleaned or fallback


def _normalize_max_points(max_points: int) -> int:
    """Snap requested max_points to a small fixed set of tiers to prevent cache-key explosion."""
    selected = HISTORY_MAX_POINTS_TIERS[0]
    for tier in HISTORY_MAX_POINTS_TIERS:
        if max_points >= tier:
            selected = tier
        else:
            break
    return selected


def _normalize_client_key(client_ip: str) -> str:
    """Normalize client IP for rate limiting: unwrap IPv4-mapped IPv6 and bucket IPv6 by /64."""
    raw = (client_ip or "").strip()
    if not raw:
        return "unknown"
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return raw
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return str(addr.ipv4_mapped)
        return str(ipaddress.IPv6Network((addr, 64), strict=False))
    return str(addr)


class _ApiRateLimiter:
    """Bounded-memory per-IP token-bucket rate limiter for /api/ routes."""

    def __init__(
        self,
        rpm: int = 120,
        burst: int = 40,
        max_clients: int = API_RATE_LIMIT_MAX_CLIENTS,
    ) -> None:
        self.rpm = max(0, int(rpm))
        self.burst = max(1, int(burst))
        self.rate_per_s = self.rpm / 60.0
        self.max_clients = max(64, int(max_clients))
        # normalized_client_key -> (tokens, last_monotonic_ts)
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def allow(self, client_key: str, now: float | None = None) -> tuple[bool, int]:
        if self.rpm <= 0:
            return True, 0
        norm_key = _normalize_client_key(client_key)
        t = time.monotonic() if now is None else now
        bucket = self._buckets.get(norm_key)
        if bucket is None:
            tokens = float(self.burst)
        else:
            prev_tokens, prev_t = bucket
            elapsed = max(0.0, t - prev_t)
            tokens = min(float(self.burst), prev_tokens + elapsed * self.rate_per_s)

        if tokens >= 1.0:
            self._buckets[norm_key] = (tokens - 1.0, t)
            self._buckets.move_to_end(norm_key)
            while len(self._buckets) > self.max_clients:
                self._buckets.popitem(last=False)
            return True, 0

        retry_after = max(1, int(math.ceil((1.0 - tokens) / self.rate_per_s)))
        self._buckets[norm_key] = (tokens, t)
        self._buckets.move_to_end(norm_key)
        return False, retry_after


class _HistoryCache:
    """Bounded LRU + TTL + versioned single-flight cache with global concurrency limit."""

    def __init__(
        self,
        ttl_s: int = 90,
        max_entries: int = HISTORY_CACHE_MAX_ENTRIES,
        max_concurrent_loads: int = HISTORY_MAX_CONCURRENT_QUERIES,
    ) -> None:
        self.ttl_s = max(0, int(ttl_s))
        self.max_entries = max(8, int(max_entries))
        self._max_concurrent_loads = max(1, int(max_concurrent_loads))
        # key (range_key, max_points) -> (monotonic_ts, data_version, raw_json_bytes, gzip_json_bytes)
        self._entries: OrderedDict[tuple[str, int], tuple[float, int | None, bytes, bytes]] = OrderedDict()
        # WeakValueDictionary automatically reclaims idle locks once all waiting coroutines finish
        self._locks: weakref.WeakValueDictionary[tuple[str, int], asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )
        self._semaphore: asyncio.Semaphore | None = None
        self._semaphore_loop: asyncio.AbstractEventLoop | None = None

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._semaphore is None or self._semaphore_loop is not loop:
            self._semaphore = asyncio.Semaphore(self._max_concurrent_loads)
            self._semaphore_loop = loop
        return self._semaphore

    def _is_fresh(
        self,
        cached: tuple[float, int | None, bytes, bytes] | None,
        version: int | None,
        now: float,
    ) -> bool:
        if cached is None or (now - cached[0]) >= self.ttl_s:
            return False
        if version is None:
            return True
        cached_version = cached[1]
        return cached_version is not None and cached_version >= version

    async def get_or_compute(
        self,
        key: tuple[str, int],
        loader: Any,
        version: int | None = None,
    ) -> tuple[bytes, bytes]:
        def _encode(payload: dict[str, Any]) -> tuple[bytes, bytes]:
            raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            gz = gzip.compress(raw, compresslevel=5) if len(raw) >= 1024 else b""
            return raw, gz

        if self.ttl_s <= 0:
            async with self._get_semaphore():
                payload = await loader()
                return await asyncio.to_thread(_encode, payload)

        now = time.monotonic()
        cached = self._entries.get(key)
        if self._is_fresh(cached, version, now):
            self._entries.move_to_end(key)
            assert cached is not None
            return cached[2], cached[3]

        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock

        async with lock:
            now = time.monotonic()
            cached = self._entries.get(key)
            if self._is_fresh(cached, version, now):
                self._entries.move_to_end(key)
                assert cached is not None
                return cached[2], cached[3]

            async with self._get_semaphore():
                payload = await loader()
                raw, gz = await asyncio.to_thread(_encode, payload)

            self._entries[key] = (time.monotonic(), version, raw, gz)
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
            return raw, gz


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


def _snapshot_from_db_row(row: dict[str, Any]) -> dict[str, Any]:
    """Reconstruct a /api/v1/status payload from SQLite before the first live poll finishes."""
    return {
        "ts": int(row["ts"]),
        "height": int(row["height"]),
        "top_block_hash": str(row.get("top_block_hash", "")),
        "nettype": "mainnet",
        "synchronized": True,
        "status_level": str(row.get("status_level", "smooth")),
        "recommendation": {
            "tier": "fast" if row.get("status_level") == "congested" else "normal",
            "code": "congested_fast" if row.get("status_level") == "congested" else "smooth_any",
        },
        "mempool": {
            "txs": int(row["mempool_txs"]),
            "weight_kb": round(float(row["mempool_weight_kb"]), 2),
            "median_tx_weight_kb": 0.0,
            "longest_wait_s": int(row["longest_wait_s"]),
            "longest_wait_fee_xmr": 0.0,
            "longest_wait_weight_kb": 0.0,
            "buckets": {
                "slow": {"tier": "slow", "tx_count": int(row["tier_slow_txs"]), "weight_kb": float(row["tier_slow_kb"])},
                "normal": {"tier": "normal", "tx_count": int(row["tier_normal_txs"]), "weight_kb": float(row["tier_normal_kb"])},
                "fast": {"tier": "fast", "tx_count": int(row["tier_fast_txs"]), "weight_kb": float(row["tier_fast_kb"])},
                "fastest": {"tier": "fastest", "tx_count": int(row["tier_fastest_txs"]), "weight_kb": float(row["tier_fastest_kb"])},
            },
        },
        "blocks": {
            "weight_limit_kb": round(float(row["block_weight_limit_kb"]), 2),
            "weight_median_kb": round(float(row["block_weight_median_kb"]), 2),
            "raw_m100_kb": round(float(row["block_weight_median_kb"]), 2),
            "med_30_weight_kb": round(float(row["avg_30_weight_kb"]), 2),
            "med_10_weight_kb": round(float(row["med_10_weight_kb"]), 2),
            "avg_30_weight_kb": round(float(row["avg_30_weight_kb"]), 2),
            "usage_pct": round(float(row["block_usage_pct"]), 2),
            "predicted_mb_per_day": round(float(row["avg_30_weight_kb"]) * 720.0 / 1024.0, 2),
            "tph": round(float(row["tph"]), 1),
            "avg_interval_s": round(float(row["avg_block_interval_s"]), 1),
        },
        "fees": {
            "base_fee_per_byte": int(row["base_fee_per_byte"]),
            "tiers": {
                tier: {
                    "tier": tier,
                    "multiplier": mult,
                    "fee_per_byte": int(row["base_fee_per_byte"]) * mult,
                    "typical_fee_xmr": 0.0,
                    "est_blocks": int(round(float(row[f"eta_{tier}_blocks"]))),
                    "mean_min": round(float(row[f"eta_{tier}_blocks"]) * 2.0, 1),
                    "p50_min": round(float(row[f"eta_{tier}_p50_min"]), 1),
                    "p90_min": round(float(row[f"eta_{tier}_p90_min"]), 1),
                    "capped": False,
                    "spill_prob": 1.0 if float(row[f"eta_{tier}_blocks"]) >= 2.0 else 0.0,
                }
                for tier, mult in (("slow", 1), ("normal", 4), ("fast", 16), ("fastest", 200))
            },
        },
    }


def create_app(
    settings: Settings | None = None,
    storage: TimeSeriesStorage | None = None,
    rpc: MoneroRpcClient | None = None,
    node_monitor: NodeHealthMonitor | None = None,
    start_collector: bool | None = None,
) -> FastAPI:
    cfg = settings or load_settings()
    _configure_logging(cfg.log_level)

    should_start_collector = (
        start_collector
        if start_collector is not None
        else os.getenv("XMR_ETA_DISABLE_COLLECTOR", "0") != "1"
    )

    db = storage or TimeSeriesStorage(cfg.db_path)
    rpc_client = rpc or MoneroRpcClient(
        rpc_url=cfg.monerod_rpc_url,
        username=cfg.monerod_rpc_user,
        password=cfg.monerod_rpc_password,
        timeout_s=cfg.rpc_timeout_s,
    )
    price_feed = PriceFeedClient(
        enabled=cfg.price_feed_enabled,
        refresh_interval_s=cfg.price_refresh_s,
    )
    history_cache = _HistoryCache(
        ttl_s=cfg.history_cache_ttl_s,
        max_entries=HISTORY_CACHE_MAX_ENTRIES,
        max_concurrent_loads=HISTORY_MAX_CONCURRENT_QUERIES,
    )
    api_rate_limiter = _ApiRateLimiter(
        rpm=cfg.api_rate_limit_rpm,
        burst=cfg.api_rate_limit_burst,
    )

    async def _warm_default_history(version: int | None) -> None:
        if history_cache.ttl_s <= 0:
            return
        for rk in RANGE_PRESETS:
            if collector.last_db_write_ts != version:
                return
            await history_cache.get_or_compute(
                (rk, HISTORY_DEFAULT_MAX_POINTS),
                lambda r=rk: asyncio.to_thread(
                    db.query_history,
                    range_key=r,
                    max_points=HISTORY_DEFAULT_MAX_POINTS,
                ),
                version=version,
            )

    collector = Collector(
        cfg,
        rpc_client,
        db,
        price_feed=price_feed,
        on_db_write=_warm_default_history,
    )

    def _ref_mainnet_height() -> int | None:
        snap = collector.latest_snapshot
        if snap is not None and snap.nettype == "mainnet" and snap.synchronized:
            return snap.height
        return None

    monitor = node_monitor or NodeHealthMonitor(
        targets=parse_node_targets(cfg.node_monitors_json) if cfg.node_health_enabled else [],
        poll_interval_s=cfg.node_poll_interval_s,
        timeout_s=cfg.node_timeout_s,
        reference_mainnet_height_fn=_ref_mainnet_height,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if should_start_collector:
            collector.start()
            if cfg.node_health_enabled:
                monitor.start()
        try:
            yield
        finally:
            await monitor.stop()
            await monitor.aclose()
            await collector.stop()
            await rpc_client.aclose()
            await price_feed.aclose()
            if storage is None:
                db.close()

    app = FastAPI(
        title="XMR-ETA",
        description="Monero transaction confirmation ETA estimator & charts",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs" if cfg.enable_api_docs else None,
        redoc_url="/redoc" if cfg.enable_api_docs else None,
        openapi_url="/openapi.json" if cfg.enable_api_docs else None,
    )

    dashboard_frame_ancestors = _sanitize_csp_directive_value(
        cfg.dashboard_frame_ancestors, "'self' https://xmr-tw.org"
    )
    embed_frame_ancestors = _sanitize_csp_directive_value(cfg.embed_frame_ancestors, "https: http:")
    base_csp = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "base-uri 'self'"
    )
    dashboard_csp = f"{base_csp}; frame-ancestors {dashboard_frame_ancestors}"
    embed_csp = f"{base_csp}; frame-ancestors {embed_frame_ancestors}"
    svg_csp = "default-src 'none'; sandbox"

    app.state.settings = cfg
    app.state.storage = db
    app.state.rpc = rpc_client
    app.state.price_feed = price_feed
    app.state.collector = collector
    app.state.node_monitor = monitor
    app.state.history_cache = history_cache
    app.state.api_rate_limiter = api_rate_limiter

    app.add_middleware(GZipMiddleware, minimum_size=1024)

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next: Any) -> Response:
        path = request.url.path
        if path.startswith("/api/") and request.method != "OPTIONS" and api_rate_limiter.rpm > 0:
            client_ip = request.client.host if request.client and request.client.host else "unknown"
            allowed, retry_after = api_rate_limiter.allow(client_ip)
            if not allowed:
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Too many requests. Please slow down."},
                    headers={
                        "Retry-After": str(retry_after),
                        "Cache-Control": "no-store",
                        "X-Content-Type-Options": "nosniff",
                    },
                )

        response = await call_next(request)

        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy",
            "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
        )

        if path == "/":
            response.headers.setdefault("Content-Security-Policy", dashboard_csp)
        elif path.startswith("/embed/"):
            response.headers.setdefault("Content-Security-Policy", embed_csp)
        elif path == "/api/v1/badge/eta.svg" or (path.startswith("/static/") and path.endswith(".svg")):
            response.headers.setdefault("Content-Security-Policy", svg_csp)

        if response.status_code in (200, 304) and path.startswith("/static/"):
            if path.startswith("/static/vendor/"):
                response.headers.setdefault("Cache-Control", "public, max-age=2592000, immutable")
            elif path.startswith("/static/img/"):
                response.headers.setdefault("Cache-Control", "public, max-age=86400")
            else:
                response.headers.setdefault("Cache-Control", "public, max-age=3600")

        return response

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "HEAD", "OPTIONS"],
        allow_headers=["Accept", "Content-Type"],
    )

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    asset_version = _compute_asset_version(STATIC_DIR)
    vendor_version = _compute_vendor_version(STATIC_DIR)
    allowed_dashboard_parents = _extract_concrete_origins(dashboard_frame_ancestors)
    index_html = _render_versioned_html(
        STATIC_DIR / "index.html",
        asset_version,
        vendor_version=vendor_version,
        allowed_parents=allowed_dashboard_parents,
    )
    embed_html = _render_versioned_html(
        STATIC_DIR / "embed.html",
        asset_version,
        vendor_version=vendor_version,
    )

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    async def index(embedded: str | None = Query(default=None, max_length=16)) -> HTMLResponse:
        headers = {"Cache-Control": "no-cache"}
        if embedded and embedded.lower() in ("1", "true"):
            headers["X-Robots-Tag"] = "noindex, nofollow"
        return HTMLResponse(content=index_html, headers=headers)

    @app.api_route("/robots.txt", methods=["GET", "HEAD"], include_in_schema=False)
    async def robots_txt() -> Response:
        base = _safe_public_base_url(cfg.public_base_url)
        body = (
            "User-agent: *\n"
            "Allow: /\n"
            "Disallow: /embed/\n"
            "Disallow: /api/\n"
            "Disallow: /health\n\n"
            f"Sitemap: {base}/sitemap.xml\n"
        )
        return Response(
            content=body,
            media_type="text/plain; charset=utf-8",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @app.api_route("/sitemap.xml", methods=["GET", "HEAD"], include_in_schema=False)
    async def sitemap_xml() -> Response:
        base = html.escape(_safe_public_base_url(cfg.public_base_url), quote=True)
        xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
        xmlns:xhtml="http://www.w3.org/1999/xhtml">
  <url>
    <loc>{base}/</loc>
    <xhtml:link rel="alternate" hreflang="zh-Hant" href="{base}/?lang=zh-TW" />
    <xhtml:link rel="alternate" hreflang="en" href="{base}/?lang=en" />
    <xhtml:link rel="alternate" hreflang="x-default" href="{base}/" />
    <changefreq>hourly</changefreq>
    <priority>1.0</priority>
  </url>
</urlset>
"""
        return Response(
            content=xml,
            media_type="application/xml; charset=utf-8",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @app.api_route("/embed/{chart_id}", methods=["GET", "HEAD"], include_in_schema=False)
    async def embed_chart(chart_id: str = FastAPIPath(..., max_length=32)) -> HTMLResponse:
        if chart_id not in VALID_EMBED_CHARTS:
            raise HTTPException(
                status_code=404,
                detail=f"Unknown chart. Valid charts: {sorted(VALID_EMBED_CHARTS)}",
            )
        return HTMLResponse(
            content=embed_html,
            headers={
                "Cache-Control": "no-cache",
                "X-Robots-Tag": "noindex, nofollow",
            },
        )

    @app.get("/api/v1/status")
    @app.head("/api/v1/status", include_in_schema=False)
    async def api_status(response: Response) -> dict[str, Any]:
        now_ts = int(time.time())
        stale_threshold = max(300, cfg.poll_interval_s * 5)
        snap = collector.latest_snapshot
        if snap is not None:
            data = snap.to_api_dict()
            age_s = max(0, now_ts - snap.ts)
            is_stale = age_s > stale_threshold
            meta: dict[str, Any] = {
                "source": "live",
                "synchronized": snap.synchronized,
                "data_age_s": age_s,
                "stale": is_stale,
            }
        else:
            row = await asyncio.to_thread(db.get_latest_raw)
            data = _snapshot_from_db_row(row) if row else None
            if data is not None:
                age_s = max(0, now_ts - int(data["ts"]))
                is_stale = age_s > stale_threshold
                meta = {
                    "source": "db_cache",
                    "synchronized": False,
                    "data_age_s": age_s,
                    "stale": is_stale,
                }
            else:
                is_stale = True
                meta = {
                    "source": "empty",
                    "synchronized": False,
                    "data_age_s": None,
                    "stale": True,
                }

        response.headers["Cache-Control"] = "no-cache" if (data is None or is_stale) else "public, max-age=15"
        response.headers["X-Robots-Tag"] = "noindex"

        quote = price_feed.latest_quote
        price_payload = None
        if quote is not None and not price_feed.is_quote_expired(quote):
            price_payload = quote.to_dict()

        return {
            "data": data,
            "meta": meta,
            "price": price_payload,
            "ui": {
                "default_lang": cfg.default_lang,
                "default_theme": cfg.default_theme,
                "default_currency": cfg.default_currency,
                "public_base_url": _safe_public_base_url(cfg.public_base_url) if cfg.public_base_url else "",
                "embed_charts": sorted(VALID_EMBED_CHARTS),
            },
        }

    @app.get("/api/v1/history")
    @app.head("/api/v1/history", include_in_schema=False)
    async def api_history(
        request: Request,
        range: str = Query(default="24h", max_length=16, description=f"One of: {', '.join(RANGE_PRESETS)}"),
        max_points: int = Query(
            default=1000,
            ge=500,
            le=3000,
            description=f"Snapped downward to fixed tiers: {', '.join(map(str, HISTORY_MAX_POINTS_TIERS))}",
        ),
    ) -> Response:
        range_key = range.lower()
        if range_key not in RANGE_PRESETS:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid range. Allowed: {list(RANGE_PRESETS.keys())}",
            )

        # Snap max_points downward to fixed tiers (500/1000/2000/3000) so at most 28 (range, tier) keys exist
        effective_max_points = _normalize_max_points(max_points)
        cache_key = (range_key, effective_max_points)
        raw_bytes, gz_bytes = await history_cache.get_or_compute(
            cache_key,
            lambda: asyncio.to_thread(db.query_history, range_key=range_key, max_points=effective_max_points),
            version=collector.history_cache_version,
        )
        headers = {
            "Cache-Control": "public, max-age=30",
            "X-Robots-Tag": "noindex",
            "Vary": "Accept-Encoding",
        }
        accept_enc = request.headers.get("accept-encoding", "")
        if gz_bytes and _accepts_gzip(accept_enc):
            headers["Content-Encoding"] = "gzip"
            return Response(content=gz_bytes, media_type="application/json", headers=headers)
        return Response(content=raw_bytes, media_type="application/json", headers=headers)

    @app.get("/api/v1/blocks")
    @app.head("/api/v1/blocks", include_in_schema=False)
    async def api_blocks(
        response: Response,
        limit: int = Query(default=30, ge=1, le=100),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "public, max-age=15"
        response.headers["X-Robots-Tag"] = "noindex"
        snap = collector.latest_snapshot
        blocks = snap.recent_blocks[:limit] if snap else []
        return {
            "count": len(blocks),
            "blocks": blocks,
        }

    @app.get("/api/v1/nodes")
    @app.head("/api/v1/nodes", include_in_schema=False)
    async def api_nodes(response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "public, max-age=30"
        response.headers["X-Robots-Tag"] = "noindex"
        return monitor.to_api_dict()

    @app.api_route("/api/v1/badge/eta.svg", methods=["GET", "HEAD"], include_in_schema=False)
    async def api_badge_svg(lang: str = Query(default="zh-TW", max_length=16)) -> Response:
        now_ts = int(time.time())
        stale_threshold = max(300, cfg.poll_interval_s * 5)
        snap = collector.latest_snapshot

        status = "unknown"
        eta_text = "--"
        load_text = "--"

        if snap is not None and snap.synchronized and (now_ts - snap.ts) <= stale_threshold:
            normal = snap.tiers["normal"]
            load_pct = snap.block_usage_pct
            status = snap.status_level
            eta_text = f">{normal.mean_min:.0f}m" if normal.capped else f"~{normal.mean_min:.0f}-{normal.p90_min:.0f}m"
            load_text = f"{load_pct:.0f}%"
        elif snap is None:
            row = await asyncio.to_thread(db.get_latest_raw)
            if row is not None and (now_ts - int(row["ts"])) <= max(1800, stale_threshold):
                status = str(row.get("status_level", "smooth"))
                mean_m = float(row["eta_normal_blocks"]) * 2.0
                p90_m = float(row["eta_normal_p90_min"])
                eta_text = f"~{mean_m:.0f}-{p90_m:.0f}m"
                load_text = f"{float(row['block_usage_pct']):.0f}%"

        color_map = {
            "smooth": "#10b981",
            "busy": "#f59e0b",
            "congested": "#ef4444",
            "unknown": "#64748b",
        }
        badge_color = color_map.get(status, "#64748b")
        label = "XMR-ETA" if lang.lower().startswith("en") else "XMR 預估確認"
        value = f"{eta_text} | Load {load_text}" if lang.lower().startswith("en") else f"{eta_text} | 負載 {load_text}"

        svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="260" height="28" role="img" aria-label="{label}: {value}">
  <rect width="96" height="28" rx="6" fill="#1e293b"/>
  <rect x="92" width="168" height="28" rx="6" fill="{badge_color}"/>
  <rect x="92" width="6" height="28" fill="{badge_color}"/>
  <g fill="#ffffff" font-family="system-ui,-apple-system,sans-serif" font-size="12" font-weight="600" text-anchor="middle">
    <text x="47" y="18">{label}</text>
    <text x="176" y="18">{value}</text>
  </g>
</svg>"""
        cache_hdr = "no-cache" if status == "unknown" else "public, max-age=30"
        return Response(
            content=svg,
            media_type="image/svg+xml",
            headers={"Cache-Control": cache_hdr, "X-Robots-Tag": "noindex"},
        )

    @app.get("/health")
    @app.head("/health", include_in_schema=False)
    async def health() -> JSONResponse:
        info = collector.health_info()
        snap = collector.latest_snapshot
        payload = {
            "status": info["state"],
            "height": snap.height if snap else None,
            "synchronized": snap.synchronized if snap else None,
            "last_sample_age_s": info["last_sample_age_s"],
        }
        status_code = 200 if info["healthy"] else 503
        return JSONResponse(
            content=payload,
            status_code=status_code,
            headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"},
        )

    return app
