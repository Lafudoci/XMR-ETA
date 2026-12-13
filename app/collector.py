"""Background async collector polling local monerod and persisting snapshots."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from app.config import Settings
from app.eta_engine import compute_snapshot
from app.models import EtaSnapshot
from app.monero_rpc import MoneroRpcClient, MoneroRpcError
from app.price_feed import PriceFeedClient
from app.storage import TimeSeriesStorage

logger = logging.getLogger(__name__)


def _redact_url_credentials(url: str) -> str:
    """Strip embedded userinfo from URLs before writing to logs."""
    try:
        parts = urlsplit(url)
        if parts.username is None and parts.password is None:
            return url
        host = parts.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        netloc = f"{host}:{parts.port}" if parts.port else host
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    except ValueError:
        return "<invalid-url>"


class Collector:
    """Periodically polls monerod RPC, computes ETA snapshots, and persists to SQLite."""

    def __init__(
        self,
        settings: Settings,
        rpc: MoneroRpcClient,
        storage: TimeSeriesStorage,
        price_feed: PriceFeedClient | None = None,
        on_db_write: Callable[[int | None], Awaitable[None]] | None = None,
    ) -> None:
        self.settings = settings
        self.rpc = rpc
        self.storage = storage
        self.price_feed = price_feed
        self._on_db_write = on_db_write

        self.latest_snapshot: EtaSnapshot | None = None
        self.last_success_ts: int | None = None
        self.last_db_write_ts: int | None = None
        self.history_cache_version: int | None = None
        self.last_error: str | None = None
        self.consecutive_errors: int = 0
        self.started_ts: int = int(time.time())

        self._task: asyncio.Task[None] | None = None
        self._price_task: asyncio.Task[None] | None = None
        self._warm_task: asyncio.Task[None] | None = None
        self._pending_warm: tuple[bool, int | None] = (False, None)
        self._stop_event = asyncio.Event()
        # Delay initial prune until ~5 minutes after startup so cold start stays fast
        self._last_prune_ts: int = self.started_ts - 3300

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._run_loop(), name="xmr-eta-collector")

    async def stop(self) -> None:
        self._stop_event.set()
        for attr in ("_task", "_price_task", "_warm_task"):
            task = getattr(self, attr)
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                setattr(self, attr, None)

    def _schedule_cache_warm(self, write_ts: int | None) -> None:
        if self._on_db_write is None:
            return
        self._pending_warm = (True, write_ts)
        if self._warm_task is not None and not self._warm_task.done():
            return

        async def _run_warm() -> None:
            assert self._on_db_write is not None
            while self._pending_warm[0]:
                _, target_ts = self._pending_warm
                self._pending_warm = (False, None)
                try:
                    await self._on_db_write(target_ts)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug("History cache pre-warm skipped: %s", exc)
                finally:
                    # Advance served cache version after pre-warming (or on failure so stale entries expire)
                    if target_ts is not None and (
                        self.history_cache_version is None or target_ts > self.history_cache_version
                    ):
                        self.history_cache_version = target_ts

        self._warm_task = asyncio.create_task(_run_warm(), name="xmr-eta-history-warm")

    def _schedule_price_refresh(self) -> None:
        if self.price_feed is None or not self.price_feed.enabled:
            return
        if self._price_task is not None and not self._price_task.done():
            return

        async def _run_price() -> None:
            try:
                assert self.price_feed is not None
                await self.price_feed.refresh_if_due()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Price feed refresh skipped: %s", exc)

        self._price_task = asyncio.create_task(_run_price(), name="xmr-eta-price-feed")

    async def poll_once(self) -> EtaSnapshot:
        """Execute a single collection cycle (also useful for tests/manual refresh)."""
        info, fee_est, headers, pool_txs, mempool_mode = await self.rpc.fetch_bundle(
            block_count=self.settings.block_history_count
        )
        hist_ctx = await asyncio.to_thread(self.storage.get_recent_context)
        snap = await asyncio.to_thread(
            compute_snapshot,
            info=info,
            fee_est=fee_est,
            headers=headers,
            pool_txs=pool_txs,
            mempool_mode=mempool_mode,
            context=hist_ctx,
        )

        # Avoid polluting persistent history tables while local monerod is still catching up
        if snap.synchronized:
            await asyncio.to_thread(self.storage.insert_snapshot, snap)
            self.last_db_write_ts = snap.ts
            if self._on_db_write is None:
                self.history_cache_version = snap.ts
            else:
                self._schedule_cache_warm(snap.ts)
        else:
            logger.warning(
                "Local monerod is still syncing (height=%d); updating live state without writing to history DB",
                snap.height,
            )

        self.latest_snapshot = snap
        self.last_success_ts = snap.ts
        self.last_error = None
        self.consecutive_errors = 0

        # Trigger optional fiat reference price refresh asynchronously so external API latency never stalls polling
        self._schedule_price_refresh()

        # Prune expired rows & passive WAL checkpoint at most once per hour (failure-isolated)
        if snap.ts - self._last_prune_ts >= 3600:
            try:
                deleted = await asyncio.to_thread(
                    self.storage.prune_old_data,
                    retention_raw_days=self.settings.retention_raw_days,
                    retention_15m_days=self.settings.retention_15m_days,
                    retention_1h_days=self.settings.retention_1h_days,
                    now_ts=snap.ts,
                )
                await asyncio.to_thread(self.storage.checkpoint)
                self._last_prune_ts = snap.ts
                if any(deleted.values()):
                    logger.info("Pruned expired rows: %s", deleted)
            except Exception as exc:
                logger.warning("Prune/checkpoint skipped: %s", exc)

        logger.info(
            "Snapshot height=%d mempool=%d (%.1fkB, %s) load=%.1f%% normal_eta=%dblk (%.1f-%.1fm) status=%s sync=%s",
            snap.height,
            snap.mempool_txs,
            snap.mempool_weight_kb,
            snap.mempool_mode,
            snap.block_usage_pct,
            snap.tiers["normal"].est_blocks,
            snap.tiers["normal"].p50_min,
            snap.tiers["normal"].p90_min,
            snap.status_level,
            snap.synchronized,
        )
        return snap

    async def _run_loop(self) -> None:
        logger.info(
            "Starting collector loop: rpc=%s poll=%ds",
            _redact_url_credentials(self.settings.monerod_rpc_url),
            self.settings.poll_interval_s,
        )
        # Pre-warm history cache from existing DB data before the first live RPC poll completes
        self._schedule_cache_warm(self.last_db_write_ts)
        while not self._stop_event.is_set():
            try:
                await self.poll_once()
                wait_s = self.settings.poll_interval_s
            except asyncio.CancelledError:
                raise
            except (MoneroRpcError, Exception) as exc:
                self.consecutive_errors += 1
                self.last_error = str(exc)
                # Exponential backoff capped at poll_interval_s (max 60s)
                wait_s = min(self.settings.poll_interval_s, 5 * (2 ** min(self.consecutive_errors - 1, 4)))
                logger.warning(
                    "Collection failed (attempt %d): %s — retrying in %ds",
                    self.consecutive_errors,
                    exc,
                    wait_s,
                )

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=wait_s)
            except asyncio.TimeoutError:
                continue

    def health_info(self) -> dict[str, Any]:
        now = int(time.time())
        age_s = (now - self.last_success_ts) if self.last_success_ts else None
        stale_threshold = max(300, self.settings.poll_interval_s * 5)
        in_startup_grace = (now - self.started_ts) < 90

        if self.last_success_ts is None:
            healthy = in_startup_grace
            state = "starting" if in_startup_grace else "disconnected"
        elif age_s is not None and age_s > stale_threshold:
            healthy = False
            state = "stale"
        else:
            healthy = True
            state = "ok"

        return {
            "healthy": healthy,
            "state": state,
            "last_success_ts": self.last_success_ts,
            "last_sample_age_s": age_s,
            "consecutive_errors": self.consecutive_errors,
            "poll_interval_s": self.settings.poll_interval_s,
        }
