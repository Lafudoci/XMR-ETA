"""Lightweight SQLite (WAL) time-series storage with 3-tier automatic rollups.

Tables:
  - samples_raw: 1-minute (configurable) high-resolution snapshots (default 7d retention)
  - samples_15m: 15-minute aggregated buckets (default 30d retention)
  - samples_1h:  1-hour aggregated buckets (long-term / legacy ThingSpeak history)
"""

from __future__ import annotations

import contextlib
import csv
import math
import os
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from app.models import EtaSnapshot, HistoricalContext

BUCKET_15M = 900
BUCKET_1H = 3600

# Range presets -> (window_seconds_or_None, preferred_table)
RANGE_PRESETS: dict[str, tuple[int | None, str]] = {
    "6h": (6 * 3600, "samples_raw"),
    "24h": (24 * 3600, "samples_raw"),
    "7d": (7 * 86400, "samples_15m"),
    "30d": (30 * 86400, "samples_15m"),
    "90d": (90 * 86400, "samples_1h"),
    "1y": (365 * 86400, "samples_1h"),
    "all": (None, "samples_1h"),
}

METRIC_COLUMNS = (
    "height",
    "mempool_txs",
    "mempool_weight_kb",
    "block_weight_limit_kb",
    "block_weight_median_kb",
    "avg_30_weight_kb",
    "med_10_weight_kb",
    "block_usage_pct",
    "tph",
    "avg_block_interval_s",
    "longest_wait_s",
    "base_fee_per_byte",
    "eta_slow_blocks",
    "eta_slow_p50_min",
    "eta_slow_p90_min",
    "eta_normal_blocks",
    "eta_normal_p50_min",
    "eta_normal_p90_min",
    "eta_fast_blocks",
    "eta_fast_p50_min",
    "eta_fast_p90_min",
    "eta_fastest_blocks",
    "eta_fastest_p50_min",
    "eta_fastest_p90_min",
    "tier_slow_txs",
    "tier_normal_txs",
    "tier_fast_txs",
    "tier_fastest_txs",
    "tier_slow_kb",
    "tier_normal_kb",
    "tier_fast_kb",
    "tier_fastest_kb",
)

_HISTORY_COLS_SQL = ", ".join(["ts", *METRIC_COLUMNS])
_HISTORY_AGG_SQL = ", ".join(
    f"MAX({col})" if col == "height" else f"ROUND(AVG({col}), 2)"
    for col in METRIC_COLUMNS
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS samples_raw (
    ts INTEGER PRIMARY KEY,
    height INTEGER NOT NULL,
    top_block_hash TEXT NOT NULL DEFAULT '',
    status_level TEXT NOT NULL DEFAULT 'smooth',
    mempool_txs INTEGER NOT NULL,
    mempool_weight_kb REAL NOT NULL,
    block_weight_limit_kb REAL NOT NULL,
    block_weight_median_kb REAL NOT NULL,
    avg_30_weight_kb REAL NOT NULL,
    med_10_weight_kb REAL NOT NULL,
    block_usage_pct REAL NOT NULL,
    tph REAL NOT NULL,
    avg_block_interval_s REAL NOT NULL,
    longest_wait_s INTEGER NOT NULL,
    base_fee_per_byte INTEGER NOT NULL,
    eta_slow_blocks REAL NOT NULL,
    eta_slow_p50_min REAL NOT NULL,
    eta_slow_p90_min REAL NOT NULL,
    eta_normal_blocks REAL NOT NULL,
    eta_normal_p50_min REAL NOT NULL,
    eta_normal_p90_min REAL NOT NULL,
    eta_fast_blocks REAL NOT NULL,
    eta_fast_p50_min REAL NOT NULL,
    eta_fast_p90_min REAL NOT NULL,
    eta_fastest_blocks REAL NOT NULL,
    eta_fastest_p50_min REAL NOT NULL,
    eta_fastest_p90_min REAL NOT NULL,
    tier_slow_txs REAL NOT NULL DEFAULT 0,
    tier_normal_txs REAL NOT NULL DEFAULT 0,
    tier_fast_txs REAL NOT NULL DEFAULT 0,
    tier_fastest_txs REAL NOT NULL DEFAULT 0,
    tier_slow_kb REAL NOT NULL DEFAULT 0,
    tier_normal_kb REAL NOT NULL DEFAULT 0,
    tier_fast_kb REAL NOT NULL DEFAULT 0,
    tier_fastest_kb REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS samples_15m (
    ts INTEGER PRIMARY KEY,
    sample_count INTEGER NOT NULL DEFAULT 1,
    height INTEGER NOT NULL,
    mempool_txs REAL NOT NULL,
    mempool_weight_kb REAL NOT NULL,
    block_weight_limit_kb REAL NOT NULL,
    block_weight_median_kb REAL NOT NULL,
    avg_30_weight_kb REAL NOT NULL,
    med_10_weight_kb REAL NOT NULL,
    block_usage_pct REAL NOT NULL,
    tph REAL NOT NULL,
    avg_block_interval_s REAL NOT NULL,
    longest_wait_s REAL NOT NULL,
    base_fee_per_byte REAL NOT NULL,
    eta_slow_blocks REAL NOT NULL,
    eta_slow_p50_min REAL NOT NULL,
    eta_slow_p90_min REAL NOT NULL,
    eta_normal_blocks REAL NOT NULL,
    eta_normal_p50_min REAL NOT NULL,
    eta_normal_p90_min REAL NOT NULL,
    eta_fast_blocks REAL NOT NULL,
    eta_fast_p50_min REAL NOT NULL,
    eta_fast_p90_min REAL NOT NULL,
    eta_fastest_blocks REAL NOT NULL,
    eta_fastest_p50_min REAL NOT NULL,
    eta_fastest_p90_min REAL NOT NULL,
    tier_slow_txs REAL NOT NULL DEFAULT 0,
    tier_normal_txs REAL NOT NULL DEFAULT 0,
    tier_fast_txs REAL NOT NULL DEFAULT 0,
    tier_fastest_txs REAL NOT NULL DEFAULT 0,
    tier_slow_kb REAL NOT NULL DEFAULT 0,
    tier_normal_kb REAL NOT NULL DEFAULT 0,
    tier_fast_kb REAL NOT NULL DEFAULT 0,
    tier_fastest_kb REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS samples_1h (
    ts INTEGER PRIMARY KEY,
    sample_count INTEGER NOT NULL DEFAULT 1,
    height INTEGER NOT NULL,
    mempool_txs REAL NOT NULL,
    mempool_weight_kb REAL NOT NULL,
    block_weight_limit_kb REAL NOT NULL,
    block_weight_median_kb REAL NOT NULL,
    avg_30_weight_kb REAL NOT NULL,
    med_10_weight_kb REAL NOT NULL,
    block_usage_pct REAL NOT NULL,
    tph REAL NOT NULL,
    avg_block_interval_s REAL NOT NULL,
    longest_wait_s REAL NOT NULL,
    base_fee_per_byte REAL NOT NULL,
    eta_slow_blocks REAL NOT NULL,
    eta_slow_p50_min REAL NOT NULL,
    eta_slow_p90_min REAL NOT NULL,
    eta_normal_blocks REAL NOT NULL,
    eta_normal_p50_min REAL NOT NULL,
    eta_normal_p90_min REAL NOT NULL,
    eta_fast_blocks REAL NOT NULL,
    eta_fast_p50_min REAL NOT NULL,
    eta_fast_p90_min REAL NOT NULL,
    eta_fastest_blocks REAL NOT NULL,
    eta_fastest_p50_min REAL NOT NULL,
    eta_fastest_p90_min REAL NOT NULL,
    tier_slow_txs REAL NOT NULL DEFAULT 0,
    tier_normal_txs REAL NOT NULL DEFAULT 0,
    tier_fast_txs REAL NOT NULL DEFAULT 0,
    tier_fastest_txs REAL NOT NULL DEFAULT 0,
    tier_slow_kb REAL NOT NULL DEFAULT 0,
    tier_normal_kb REAL NOT NULL DEFAULT 0,
    tier_fast_kb REAL NOT NULL DEFAULT 0,
    tier_fastest_kb REAL NOT NULL DEFAULT 0
);
"""


def _safe_float(val: str | None, default: float = 0.0) -> float:
    if val is None:
        return default
    text = val.strip()
    if not text:
        return default
    try:
        return float(text)
    except ValueError:
        return default


class TimeSeriesStorage:
    """Thread-safe SQLite WAL storage for XMR-ETA metrics."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        try:
            self._conn = sqlite3.connect(db_path, check_same_thread=False)
        except sqlite3.OperationalError as exc:
            p = Path(db_path)
            parent = p.parent
            detail = (
                f"{exc} (path={db_path!r}, uid={os.geteuid()}, gid={os.getegid()}, "
                f"parent_exists={parent.exists()}, parent_writable={os.access(parent, os.W_OK)}, "
                f"target_exists={p.exists()}, target_is_dir={p.is_dir()})"
            )
            raise sqlite3.OperationalError(detail) from exc
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA temp_store=MEMORY;")
            cur.execute("PRAGMA busy_timeout=5000;")
            cur.execute("PRAGMA journal_size_limit=67108864;")
            cur.executescript(SCHEMA_SQL)
            self._conn.commit()

    @contextlib.contextmanager
    def _read_conn(self) -> Iterator[sqlite3.Connection]:
        """Provide a concurrent read-only WAL connection for file-backed DBs, avoiding write-lock contention."""
        if self.db_path == ":memory:":
            with self._lock:
                yield self._conn
            return
        uri = f"{Path(self.db_path).resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA query_only=ON;")
            yield conn
        finally:
            conn.close()

    def checkpoint(self) -> None:
        """Run a non-blocking passive WAL checkpoint to keep -wal size bounded."""
        if self.db_path == ":memory:":
            return
        with self._lock:
            self._conn.execute("PRAGMA wal_checkpoint(PASSIVE);")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def insert_snapshot(self, snap: EtaSnapshot) -> None:
        """Insert a raw snapshot and refresh its 15m and 1h rollup buckets."""
        slow = snap.tiers["slow"]
        normal = snap.tiers["normal"]
        fast = snap.tiers["fast"]
        fastest = snap.tiers["fastest"]
        b_slow = snap.pool_buckets["slow"]
        b_normal = snap.pool_buckets["normal"]
        b_fast = snap.pool_buckets["fast"]
        b_fastest = snap.pool_buckets["fastest"]

        row_values = (
            snap.ts,
            snap.height,
            snap.top_block_hash,
            snap.status_level,
            snap.mempool_txs,
            round(snap.mempool_weight_kb, 2),
            round(snap.block_weight_limit_kb, 2),
            round(snap.block_weight_median_kb, 2),
            round(snap.avg_30_weight_kb, 2),
            round(snap.med_10_weight_kb, 2),
            round(snap.block_usage_pct, 2),
            round(snap.tph, 1),
            round(snap.avg_block_interval_s, 1),
            snap.longest_wait_s,
            snap.base_fee_per_byte,
            slow.est_blocks,
            slow.p50_min,
            slow.p90_min,
            normal.est_blocks,
            normal.p50_min,
            normal.p90_min,
            fast.est_blocks,
            fast.p50_min,
            fast.p90_min,
            fastest.est_blocks,
            fastest.p50_min,
            fastest.p90_min,
            b_slow.tx_count,
            b_normal.tx_count,
            b_fast.tx_count,
            b_fastest.tx_count,
            b_slow.weight_kb,
            b_normal.weight_kb,
            b_fast.weight_kb,
            b_fastest.weight_kb,
        )

        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO samples_raw (
                    ts, height, top_block_hash, status_level,
                    mempool_txs, mempool_weight_kb,
                    block_weight_limit_kb, block_weight_median_kb,
                    avg_30_weight_kb, med_10_weight_kb, block_usage_pct,
                    tph, avg_block_interval_s, longest_wait_s, base_fee_per_byte,
                    eta_slow_blocks, eta_slow_p50_min, eta_slow_p90_min,
                    eta_normal_blocks, eta_normal_p50_min, eta_normal_p90_min,
                    eta_fast_blocks, eta_fast_p50_min, eta_fast_p90_min,
                    eta_fastest_blocks, eta_fastest_p50_min, eta_fastest_p90_min,
                    tier_slow_txs, tier_normal_txs, tier_fast_txs, tier_fastest_txs,
                    tier_slow_kb, tier_normal_kb, tier_fast_kb, tier_fastest_kb
                ) VALUES (
                    ?, ?, ?, ?,
                    ?, ?,
                    ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?
                )
                """,
                row_values,
            )
            self._update_rollup_bucket("samples_15m", "samples_raw", snap.ts, BUCKET_15M)
            self._update_rollup_bucket("samples_1h", "samples_raw", snap.ts, BUCKET_1H)

    def _update_rollup_bucket(
        self,
        target_table: str,
        source_table: str,
        sample_ts: int,
        bucket_seconds: int,
    ) -> None:
        bucket_ts = (sample_ts // bucket_seconds) * bucket_seconds
        bucket_end = bucket_ts + bucket_seconds
        agg_exprs = ", ".join(
            "MAX(height)" if col == "height" else f"ROUND(AVG({col}), 2)"
            for col in METRIC_COLUMNS
        )
        cols = ", ".join(METRIC_COLUMNS)
        self._conn.execute(
            f"""
            INSERT OR REPLACE INTO {target_table} (ts, sample_count, {cols})
            SELECT ?, COUNT(*), {agg_exprs}
            FROM {source_table}
            WHERE ts >= ? AND ts < ?
            HAVING COUNT(*) > 0
            """,
            (bucket_ts, bucket_ts, bucket_end),
        )

    def prune_old_data(
        self,
        retention_raw_days: int = 7,
        retention_15m_days: int = 30,
        retention_1h_days: int = 1825,
        now_ts: int | None = None,
    ) -> dict[str, int]:
        """Remove expired rows according to tier retention settings."""
        now = int(now_ts if now_ts is not None else time.time())
        deleted: dict[str, int] = {}
        with self._lock, self._conn:
            for table, days in (
                ("samples_raw", retention_raw_days),
                ("samples_15m", retention_15m_days),
                ("samples_1h", retention_1h_days),
            ):
                if days <= 0:
                    deleted[table] = 0
                    continue
                cutoff = now - days * 86400
                cur = self._conn.execute(f"DELETE FROM {table} WHERE ts < ?", (cutoff,))
                deleted[table] = cur.rowcount
        return deleted

    def get_latest_raw(self) -> dict[str, Any] | None:
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM samples_raw ORDER BY ts DESC LIMIT 1"
            ).fetchone()
            return dict(row) if row else None

    def get_recent_context(
        self,
        window_s: int = 7200,
        half_life_s: float = 2700.0,
        now_ts: int | None = None,
    ) -> HistoricalContext:
        """Compute exponentially decayed fee-tier mix, spillover rates, and recent status.

        Uses live collector snapshots (`height > 0`) within the last `window_s` seconds
        (default 2 hours, half-life 45 minutes) so low-frequency waves persist smoothly
        without snapping to zero immediately after a block clears the mempool.
        """
        now = int(now_ts if now_ts is not None else time.time())
        cutoff = now - max(60, window_s)
        with self._read_conn() as conn:
            rows = conn.execute(
                """
                SELECT ts, status_level,
                       eta_slow_blocks, eta_normal_blocks, eta_fast_blocks, eta_fastest_blocks,
                       tier_slow_kb, tier_normal_kb, tier_fast_kb, tier_fastest_kb
                FROM samples_raw
                WHERE ts >= ? AND height > 0
                ORDER BY ts ASC
                """,
                (cutoff,),
            ).fetchall()

        if not rows:
            return HistoricalContext()

        decay = math.log(2.0) / max(60.0, half_life_s)
        tier_kb = [0.0, 0.0, 0.0, 0.0]
        spill_num = [0.0, 0.0, 0.0, 0.0]
        weight_sum = 0.0

        for row in rows:
            age = max(0.0, float(now - int(row["ts"])))
            w = math.exp(-decay * age)
            weight_sum += w

            tier_kb[0] += w * max(0.0, float(row["tier_slow_kb"]))
            tier_kb[1] += w * max(0.0, float(row["tier_normal_kb"]))
            tier_kb[2] += w * max(0.0, float(row["tier_fast_kb"]))
            tier_kb[3] += w * max(0.0, float(row["tier_fastest_kb"]))

            if float(row["eta_slow_blocks"]) >= 2.0:
                spill_num[0] += w
            if float(row["eta_normal_blocks"]) >= 2.0:
                spill_num[1] += w
            if float(row["eta_fast_blocks"]) >= 2.0:
                spill_num[2] += w
            if float(row["eta_fastest_blocks"]) >= 2.0:
                spill_num[3] += w

        kb_total = sum(tier_kb)
        ewma_shares = (
            (tier_kb[0] / kb_total, tier_kb[1] / kb_total, tier_kb[2] / kb_total, tier_kb[3] / kb_total)
            if kb_total > 0
            else None
        )
        ewma_spills = (
            (
                spill_num[0] / weight_sum,
                spill_num[1] / weight_sum,
                spill_num[2] / weight_sum,
                spill_num[3] / weight_sum,
            )
            if weight_sum > 0
            else None
        )
        latest = rows[-1]
        prev_status = (
            str(latest["status_level"])
            if (now - int(latest["ts"])) <= 600 and latest["status_level"] in ("smooth", "busy", "congested")
            else None
        )

        return HistoricalContext(
            ewma_tier_shares=ewma_shares,
            ewma_tier_spill_probs=ewma_spills,
            prev_status_level=prev_status,
        )

    def get_stats(self) -> dict[str, Any]:
        with self._read_conn() as conn:
            raw_count = conn.execute("SELECT COUNT(*) FROM samples_raw").fetchone()[0]
            m15_count = conn.execute("SELECT COUNT(*) FROM samples_15m").fetchone()[0]
            h1_count = conn.execute("SELECT COUNT(*) FROM samples_1h").fetchone()[0]
            db_size_bytes = (
                Path(self.db_path).stat().st_size
                if self.db_path != ":memory:" and Path(self.db_path).exists()
                else 0
            )
            return {
                "samples_raw": int(raw_count),
                "samples_15m": int(m15_count),
                "samples_1h": int(h1_count),
                "db_size_kb": round(db_size_bytes / 1024.0, 1),
            }

    def query_history(
        self,
        range_key: str = "24h",
        now_ts: int | None = None,
        max_points: int = 1000,
    ) -> dict[str, Any]:
        """Query time-series metrics in columnar format optimized for ECharts.

        Downsampling is executed inside SQLite via time-bucket GROUP BY so large
        multi-year tables (e.g. 80k+ hourly rows) never materialize in Python memory.
        """
        key = range_key.lower() if range_key.lower() in RANGE_PRESETS else "24h"
        window_s, table = RANGE_PRESETS[key]
        now = int(now_ts if now_ts is not None else time.time())
        start_ts = (now - window_s) if window_s is not None else 0

        with self._read_conn() as conn:
            orig_factory = conn.row_factory
            conn.row_factory = None
            try:
                total, min_ts, max_ts = conn.execute(
                    f"SELECT COUNT(*), MIN(ts), MAX(ts) FROM {table} WHERE ts >= ?",
                    (start_ts,),
                ).fetchone()

                # If rollup table has fewer than 2 points (e.g. freshly started service), fall back to raw
                if total < 2 and table != "samples_raw":
                    fb_total, fb_min_ts, fb_max_ts = conn.execute(
                        "SELECT COUNT(*), MIN(ts), MAX(ts) FROM samples_raw WHERE ts >= ?",
                        (start_ts,),
                    ).fetchone()
                    if fb_total > total:
                        table = "samples_raw"
                        total, min_ts, max_ts = fb_total, fb_min_ts, fb_max_ts

                if total == 0 or min_ts is None or max_ts is None:
                    rows: list[tuple[Any, ...]] = []
                elif max_points > 0 and total > max_points:
                    min_i = int(min_ts)
                    max_i = int(max_ts)
                    span = max(1, (max_i - min_i) + 1)
                    bucket_s = max(1, (span + max_points - 1) // max_points)
                    rows = conn.execute(
                        f"""
                        SELECT MIN(ts), {_HISTORY_AGG_SQL}
                        FROM {table}
                        WHERE ts >= ? AND ts <= ?
                        GROUP BY (ts - ?) / ?
                        ORDER BY (ts - ?) / ? ASC
                        """,
                        (start_ts, max_i, min_i, bucket_s, min_i, bucket_s),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        f"SELECT {_HISTORY_COLS_SQL} FROM {table} WHERE ts >= ? ORDER BY ts ASC",
                        (start_ts,),
                    ).fetchall()
            finally:
                conn.row_factory = orig_factory

        series: dict[str, list[Any]] = {"ts": [int(r[0]) for r in rows]}
        for idx, col in enumerate(METRIC_COLUMNS, start=1):
            series[col] = [round(val, 2) if isinstance((val := r[idx]), float) else val for r in rows]

        return {
            "range": key,
            "resolution": table.replace("samples_", ""),
            "count": len(series["ts"]),
            "series": series,
        }

    def import_thingspeak_feeds(
        self,
        feeds: list[dict[str, Any]],
        target_table: str = "samples_1h",
    ) -> int:
        """Import ThingSpeak JSON/CSV feed dicts into samples_raw, samples_15m, or samples_1h.

        Uses INSERT OR IGNORE so live monerod data is never overwritten.
        """
        if target_table not in ("samples_raw", "samples_15m", "samples_1h"):
            raise ValueError(f"Unsupported target_table: {target_table}")

        parsed: list[tuple[int, dict[str, float]]] = []
        for row in feeds:
            created = str(row.get("created_at") or "").strip()
            if not created:
                continue
            ts = _parse_thingspeak_timestamp(created)
            if ts is None:
                continue
            limit_kb = _safe_float(str(row.get("field2") or ""))
            wait_min = _safe_float(str(row.get("field6") or ""))
            pool_kb = _safe_float(str(row.get("field1") or ""))
            avg30_kb = _safe_float(str(row.get("field3") or ""))
            usage_pct = _safe_float(str(row.get("field4") or ""))
            tph = _safe_float(str(row.get("field5") or ""))
            txs = _safe_float(str(row.get("field7") or ""))
            # Skip completely empty/null ThingSpeak rows
            if limit_kb <= 0 and avg30_kb <= 0 and usage_pct <= 0 and tph <= 0 and pool_kb <= 0:
                continue
            wait_blocks = max(1.0, round(wait_min / 2.0, 1)) if wait_min > 0 else 1.0
            parsed.append(
                (
                    ts,
                    {
                        "mempool_weight_kb": pool_kb,
                        "block_weight_limit_kb": limit_kb,
                        "block_weight_median_kb": limit_kb / 2.0 if limit_kb > 0 else 300.0,
                        "avg_30_weight_kb": avg30_kb,
                        "block_usage_pct": usage_pct,
                        "tph": tph,
                        "eta_normal_p50_min": max(1.4, wait_min) if wait_min > 0 else 1.4,
                        "eta_normal_blocks": wait_blocks,
                        "mempool_txs": txs,
                    },
                )
            )

        if not parsed:
            return 0

        if target_table == "samples_raw":
            inserted = 0
            with self._lock, self._conn:
                for ts, item in parsed:
                    wait_min = item["eta_normal_p50_min"]
                    wait_blocks = item["eta_normal_blocks"]
                    status = "congested" if item["block_usage_pct"] >= 105 else ("busy" if item["block_usage_pct"] >= 80 else "smooth")
                    cur = self._conn.execute(
                        """
                        INSERT OR IGNORE INTO samples_raw (
                            ts, height, top_block_hash, status_level,
                            mempool_txs, mempool_weight_kb,
                            block_weight_limit_kb, block_weight_median_kb,
                            avg_30_weight_kb, med_10_weight_kb, block_usage_pct,
                            tph, avg_block_interval_s, longest_wait_s, base_fee_per_byte,
                            eta_slow_blocks, eta_slow_p50_min, eta_slow_p90_min,
                            eta_normal_blocks, eta_normal_p50_min, eta_normal_p90_min,
                            eta_fast_blocks, eta_fast_p50_min, eta_fast_p90_min,
                            eta_fastest_blocks, eta_fastest_p50_min, eta_fastest_p90_min
                        ) VALUES (
                            ?, 0, '', ?,
                            ?, ?,
                            ?, ?,
                            ?, ?, ?,
                            ?, 120.0, 0, 0,
                            ?, ?, ?,
                            ?, ?, ?,
                            ?, ?, ?,
                            1, 1.4, 4.6
                        )
                        """,
                        (
                            ts,
                            status,
                            int(round(item["mempool_txs"])),
                            round(item["mempool_weight_kb"], 2),
                            round(item["block_weight_limit_kb"], 2),
                            round(item["block_weight_median_kb"], 2),
                            round(item["avg_30_weight_kb"], 2),
                            round(item["avg_30_weight_kb"], 2),
                            round(item["block_usage_pct"], 2),
                            round(item["tph"], 1),
                            wait_blocks,
                            round(wait_min, 2),
                            round(max(4.6, wait_min * 1.6), 2),
                            wait_blocks,
                            round(wait_min, 2),
                            round(max(4.6, wait_min * 1.6), 2),
                            max(1.0, round(wait_blocks * 0.5, 1)),
                            round(max(1.4, wait_min * 0.5), 2),
                            round(max(4.6, wait_min * 0.9), 2),
                        ),
                    )
                    inserted += cur.rowcount
            return inserted

        bucket_size = BUCKET_15M if target_table == "samples_15m" else BUCKET_1H
        buckets: dict[int, list[dict[str, float]]] = {}
        for ts, item in parsed:
            bucket_ts = (ts // bucket_size) * bucket_size
            buckets.setdefault(bucket_ts, []).append(item)

        inserted = 0
        with self._lock, self._conn:
            for bucket_ts, items in sorted(buckets.items()):
                n = len(items)
                avg = lambda k: round(sum(i[k] for i in items) / n, 2)
                wait_min = avg("eta_normal_p50_min")
                wait_blocks = avg("eta_normal_blocks")
                cur = self._conn.execute(
                    f"""
                    INSERT OR IGNORE INTO {target_table} (
                        ts, sample_count, height,
                        mempool_txs, mempool_weight_kb,
                        block_weight_limit_kb, block_weight_median_kb,
                        avg_30_weight_kb, med_10_weight_kb, block_usage_pct,
                        tph, avg_block_interval_s, longest_wait_s, base_fee_per_byte,
                        eta_slow_blocks, eta_slow_p50_min, eta_slow_p90_min,
                        eta_normal_blocks, eta_normal_p50_min, eta_normal_p90_min,
                        eta_fast_blocks, eta_fast_p50_min, eta_fast_p90_min,
                        eta_fastest_blocks, eta_fastest_p50_min, eta_fastest_p90_min
                    ) VALUES (
                        ?, ?, 0,
                        ?, ?,
                        ?, ?,
                        ?, ?, ?,
                        ?, 120.0, 0, 0,
                        ?, ?, ?,
                        ?, ?, ?,
                        ?, ?, ?,
                        1, 1.4, 4.6
                    )
                    """,
                    (
                        bucket_ts,
                        n,
                        avg("mempool_txs"),
                        avg("mempool_weight_kb"),
                        avg("block_weight_limit_kb"),
                        avg("block_weight_median_kb"),
                        avg("avg_30_weight_kb"),
                        avg("avg_30_weight_kb"),
                        avg("block_usage_pct"),
                        avg("tph"),
                        wait_blocks,
                        wait_min,
                        round(max(4.6, wait_min * 1.6), 2),
                        wait_blocks,
                        wait_min,
                        round(max(4.6, wait_min * 1.6), 2),
                        max(1.0, round(wait_blocks * 0.5, 1)),
                        round(max(1.4, wait_min * 0.5), 2),
                        round(max(4.6, wait_min * 0.9), 2),
                    ),
                )
                inserted += cur.rowcount
        return inserted

    def upsert_onchain_backfill(
        self,
        buckets: list[dict[str, Any]],
        target_table: str = "samples_1h",
    ) -> tuple[int, int]:
        """Overlay deterministic monerod on-chain metrics onto historical rollup buckets.

        - For existing ThingSpeak-imported rows (`height == 0`): updates ONLY on-chain
          metrics (height, block limits/median/usage, TPH, real avg_block_interval_s),
          preserving ThingSpeak's mempool & ETA snapshots.
        - For missing buckets (e.g. ThingSpeak outage gaps): inserts a clean on-chain row.
        - Existing live v2 rows (`height > 0`) are untouched.

        Returns (updated_count, inserted_count).
        """
        if target_table not in ("samples_15m", "samples_1h"):
            raise ValueError(f"Unsupported target_table: {target_table}")

        updated = 0
        inserted = 0
        with self._lock, self._conn:
            for b in buckets:
                ts = int(b["ts"])
                cur = self._conn.execute(
                    f"""
                    UPDATE {target_table}
                    SET height = ?,
                        block_weight_limit_kb = ?,
                        block_weight_median_kb = ?,
                        avg_30_weight_kb = ?,
                        med_10_weight_kb = ?,
                        block_usage_pct = ?,
                        tph = ?,
                        avg_block_interval_s = ?
                    WHERE ts = ? AND height = 0
                    """,
                    (
                        int(b["height"]),
                        round(float(b["block_weight_limit_kb"]), 2),
                        round(float(b["block_weight_median_kb"]), 2),
                        round(float(b["avg_30_weight_kb"]), 2),
                        round(float(b["med_10_weight_kb"]), 2),
                        round(float(b["block_usage_pct"]), 2),
                        round(float(b["tph"]), 1),
                        round(float(b["avg_block_interval_s"]), 1),
                        ts,
                    ),
                )
                if cur.rowcount > 0:
                    updated += cur.rowcount
                    continue

                cur_ins = self._conn.execute(
                    f"""
                    INSERT OR IGNORE INTO {target_table} (
                        ts, sample_count, height,
                        mempool_txs, mempool_weight_kb,
                        block_weight_limit_kb, block_weight_median_kb,
                        avg_30_weight_kb, med_10_weight_kb, block_usage_pct,
                        tph, avg_block_interval_s, longest_wait_s, base_fee_per_byte,
                        eta_slow_blocks, eta_slow_p50_min, eta_slow_p90_min,
                        eta_normal_blocks, eta_normal_p50_min, eta_normal_p90_min,
                        eta_fast_blocks, eta_fast_p50_min, eta_fast_p90_min,
                        eta_fastest_blocks, eta_fastest_p50_min, eta_fastest_p90_min
                    ) VALUES (
                        ?, ?, ?,
                        0, 0,
                        ?, ?,
                        ?, ?, ?,
                        ?, ?, 0, 0,
                        1, 1.4, 4.6,
                        1, 1.4, 4.6,
                        1, 1.4, 4.6,
                        1, 1.4, 4.6
                    )
                    """,
                    (
                        ts,
                        int(b.get("sample_count", 1)),
                        int(b["height"]),
                        round(float(b["block_weight_limit_kb"]), 2),
                        round(float(b["block_weight_median_kb"]), 2),
                        round(float(b["avg_30_weight_kb"]), 2),
                        round(float(b["med_10_weight_kb"]), 2),
                        round(float(b["block_usage_pct"]), 2),
                        round(float(b["tph"]), 1),
                        round(float(b["avg_block_interval_s"]), 1),
                    ),
                )
                inserted += cur_ins.rowcount
        return updated, inserted

    def import_thingspeak_csv(self, csv_path: str) -> int:
        """Import legacy ThingSpeak channel 321751 CSV export into samples_1h."""
        with open(csv_path, "r", encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        return self.import_thingspeak_feeds(rows, target_table="samples_1h")


def _parse_thingspeak_timestamp(text: str) -> int | None:
    cleaned = text.replace(" UTC", "+00:00").replace("Z", "+00:00")
    try:
        return int(datetime.fromisoformat(cleaned).timestamp())
    except ValueError:
        return None
