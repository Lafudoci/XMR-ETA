"""Runtime configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


def _env_list(name: str, default: list[str]) -> list[str]:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return list(default)
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass(frozen=True)
class Settings:
    # Monero Daemon RPC connection (default: local monerod RPC)
    monerod_rpc_url: str = field(
        default_factory=lambda: os.getenv("MONEROD_RPC_URL", "http://127.0.0.1:18081").rstrip("/")
    )
    monerod_rpc_user: str = field(default_factory=lambda: os.getenv("MONEROD_RPC_USER", ""))
    monerod_rpc_password: str = field(default_factory=lambda: os.getenv("MONEROD_RPC_PASSWORD", ""))
    rpc_timeout_s: float = field(default_factory=lambda: max(1.0, _env_float("RPC_TIMEOUT_S", 15.0)))

    # Collector schedule
    poll_interval_s: int = field(default_factory=lambda: max(15, _env_int("POLL_INTERVAL_S", 60)))
    block_history_count: int = field(default_factory=lambda: max(100, _env_int("BLOCK_HISTORY_COUNT", 100)))

    # SQLite storage & retention (Docker/compose sets DB_PATH=/data/xmr_eta.db)
    db_path: str = field(default_factory=lambda: os.getenv("DB_PATH", "./data/xmr_eta.db"))
    retention_raw_days: int = field(default_factory=lambda: max(1, _env_int("RETENTION_RAW_DAYS", 7)))
    retention_15m_days: int = field(default_factory=lambda: max(7, _env_int("RETENTION_15M_DAYS", 30)))
    retention_1h_days: int = field(default_factory=lambda: max(0, _env_int("RETENTION_1H_DAYS", 0)))

    # Web server
    host: str = field(default_factory=lambda: os.getenv("HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: _env_int("PORT", 8000))
    cors_origins: list[str] = field(
        default_factory=lambda: _env_list("CORS_ORIGINS", ["https://xmr-tw.org", "https://eta.xmr-tw.org"])
    )
    enable_api_docs: bool = field(default_factory=lambda: _env_bool("ENABLE_API_DOCS", False))
    dashboard_frame_ancestors: str = field(
        default_factory=lambda: os.getenv("DASHBOARD_FRAME_ANCESTORS", "'self' https://xmr-tw.org").strip()
        or "'self' https://xmr-tw.org"
    )
    embed_frame_ancestors: str = field(
        default_factory=lambda: os.getenv("EMBED_FRAME_ANCESTORS", "https: http:").strip() or "https: http:"
    )
    history_cache_ttl_s: int = field(default_factory=lambda: max(0, _env_int("HISTORY_CACHE_TTL_S", 90)))
    api_rate_limit_rpm: int = field(default_factory=lambda: max(0, _env_int("API_RATE_LIMIT_RPM", 120)))
    api_rate_limit_burst: int = field(default_factory=lambda: max(1, _env_int("API_RATE_LIMIT_BURST", 40)))
    public_base_url: str = field(default_factory=lambda: os.getenv("PUBLIC_BASE_URL", "").rstrip("/"))
    default_lang: str = field(default_factory=lambda: os.getenv("DEFAULT_LANG", "zh-TW"))
    default_theme: str = field(default_factory=lambda: os.getenv("DEFAULT_THEME", "dark"))
    default_currency: str = field(default_factory=lambda: os.getenv("DEFAULT_CURRENCY", "TWD").upper())
    price_feed_enabled: bool = field(default_factory=lambda: _env_bool("PRICE_FEED_ENABLED", True))
    price_refresh_s: int = field(default_factory=lambda: max(60, _env_int("PRICE_REFRESH_S", 600)))

    # Public node health monitor (/api/v1/nodes)
    node_health_enabled: bool = field(default_factory=lambda: _env_bool("NODE_HEALTH_ENABLED", True))
    node_monitors_json: str = field(default_factory=lambda: os.getenv("NODE_MONITORS_JSON", ""))
    node_poll_interval_s: int = field(default_factory=lambda: max(15, _env_int("NODE_POLL_INTERVAL_S", 60)))
    node_timeout_s: float = field(default_factory=lambda: max(1.0, _env_float("NODE_TIMEOUT_S", 5.0)))

    log_level: str = field(default_factory=lambda: os.getenv("LOG_LEVEL", "INFO").upper())


def load_settings() -> Settings:
    return Settings()
