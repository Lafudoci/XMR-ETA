"""Unit tests for SQLite WAL storage, multi-tier rollups, pruning, and ThingSpeak import."""

from __future__ import annotations

from pathlib import Path

from app.eta_engine import TAIL_EMISSION_ATOMIC, compute_snapshot
from app.models import BlockHeader, FeeEstimate, NetworkInfo, PoolTransaction
from app.storage import TimeSeriesStorage


def _sample_snapshot(ts: int, height: int, load_weight: int = 120_000) -> object:
    info = NetworkInfo(
        height=height,
        top_block_hash="b" * 64,
        difficulty=300_000_000_000,
        target_block_time_s=120,
        tx_pool_size=5,
        block_weight_limit=600_000,
        block_weight_median=300_000,
        synchronized=True,
        nettype="mainnet",
        version="0.18.5.5",
    )
    fee_est = FeeEstimate(base_fee_per_byte=20, fees_per_byte=(20, 100, 500, 20_000), quantization_mask=10_000)
    headers = [
        BlockHeader(
            height=height - 30 + i,
            hash=f"{i:064x}",
            timestamp=ts - (30 - i) * 120,
            block_weight=load_weight,
            block_size=load_weight,
            num_txes=25,
            reward=TAIL_EMISSION_ATOMIC,
            long_term_weight=load_weight,
        )
        for i in range(30)
    ]
    pool = [PoolTransaction(tx_hash=f"tx{i}", weight=1500, fee=150_000, receive_time=ts - 30) for i in range(5)]
    return compute_snapshot(info, fee_est, headers, pool, now_ts=ts)


def test_insert_rollups_and_queries(tmp_path: Path) -> None:
    db_file = tmp_path / "test_xmr_eta.db"
    store = TimeSeriesStorage(str(db_file))
    try:
        base_ts = 1_750_000_800  # aligned cleanly
        # Insert 10 samples across two 15-min buckets
        for i in range(10):
            snap = _sample_snapshot(ts=base_ts + i * 180, height=3_500_000 + i)
            store.insert_snapshot(snap)  # type: ignore[arg-type]

        stats = store.get_stats()
        assert stats["samples_raw"] == 10
        assert stats["samples_15m"] >= 2
        assert stats["samples_1h"] >= 1

        hist_24h = store.query_history("24h", now_ts=base_ts + 2000)
        assert hist_24h["resolution"] == "raw"
        assert hist_24h["count"] == 10
        assert len(hist_24h["series"]["eta_normal_p50_min"]) == 10

        hist_7d = store.query_history("7d", now_ts=base_ts + 2000)
        assert hist_7d["resolution"] == "15m"
        assert hist_7d["count"] >= 2

        # SQL-level downsampling enforces <= max_points, preserves ascending ts & max height,
        # and uses numbered parameters so SQLite avoids a redundant TEMP B-TREE FOR ORDER BY
        hist_ds = store.query_history("24h", now_ts=base_ts + 2000, max_points=4)
        assert 1 <= hist_ds["count"] <= 4
        assert hist_ds["series"]["ts"] == sorted(hist_ds["series"]["ts"])
        assert max(hist_ds["series"]["height"]) == 3_500_009

        from app.storage import _HISTORY_AGG_SQL

        with store._read_conn() as conn:
            plan_rows = conn.execute(
                f"""
                EXPLAIN QUERY PLAN
                SELECT MIN(ts), {_HISTORY_AGG_SQL}
                FROM samples_raw
                WHERE ts >= ?1 AND ts <= ?2
                GROUP BY (ts - ?1) / ?3
                ORDER BY (ts - ?1) / ?3 ASC
                """,
                (base_ts, base_ts + 2000, 500),
            ).fetchall()
            plan_text = " ".join(str(r[3]) for r in plan_rows)
            assert "USE TEMP B-TREE FOR ORDER BY" not in plan_text

        # Prune everything older than 1 day using a future timestamp
        deleted = store.prune_old_data(
            retention_raw_days=1,
            retention_15m_days=1,
            retention_1h_days=0,  # keep 1h forever
            now_ts=base_ts + 3 * 86400,
        )
        assert deleted["samples_raw"] == 10
        assert deleted["samples_15m"] >= 2
        assert deleted["samples_1h"] == 0
    finally:
        store.close()


def test_thingspeak_csv_import(tmp_path: Path) -> None:
    csv_file = tmp_path / "thingspeak.csv"
    csv_file.write_text(
        "created_at,entry_id,field1,field2,field3,field4,field5,field6,field7\n"
        "2024-05-01 10:05:00 UTC,1,120.5,600.0,180.0,60.0,2400,4,45\n"
        "2024-05-01 10:35:00 UTC,2,140.5,600.0,200.0,66.0,2600,6,55\n"
        "2024-05-01 11:10:00 UTC,3,80.0,600.0,150.0,50.0,2000,2,20\n",
        encoding="utf-8",
    )
    store = TimeSeriesStorage(str(tmp_path / "import.db"))
    try:
        imported = store.import_thingspeak_csv(str(csv_file))
        assert imported == 2  # 10:00 and 11:00 hourly buckets
        hist = store.query_history("all")
        assert hist["count"] == 2
        # Average of 120.5 and 140.5 in 10:00 bucket = 130.5
        assert hist["series"]["mempool_weight_kb"][0] == 130.5

        # Overlay deterministic monerod backfill: updates on-chain metrics while keeping ThingSpeak mempool
        ts_10 = hist["series"]["ts"][0]
        updated, inserted = store.upsert_onchain_backfill(
            [
                {
                    "ts": ts_10,
                    "height": 3_140_000,
                    "block_weight_limit_kb": 612.0,
                    "block_weight_median_kb": 306.0,
                    "avg_30_weight_kb": 195.0,
                    "med_10_weight_kb": 200.0,
                    "block_usage_pct": 65.4,
                    "tph": 2550.0,
                    "avg_block_interval_s": 114.2,
                },
                {
                    "ts": ts_10 + 7200,
                    "height": 3_140_060,
                    "block_weight_limit_kb": 600.0,
                    "block_weight_median_kb": 300.0,
                    "avg_30_weight_kb": 150.0,
                    "med_10_weight_kb": 150.0,
                    "block_usage_pct": 50.0,
                    "tph": 1800.0,
                    "avg_block_interval_s": 128.5,
                },
            ],
            target_table="samples_1h",
        )
        assert updated == 1
        assert inserted == 1
        hist2 = store.query_history("all")
        assert hist2["count"] == 3
        # Preserved ThingSpeak mempool_weight_kb, updated height & real block interval
        assert hist2["series"]["mempool_weight_kb"][0] == 130.5
        assert hist2["series"]["height"][0] == 3_140_000
        assert hist2["series"]["avg_block_interval_s"][0] == 114.2
    finally:
        store.close()


def test_recent_context_ewma_from_live_samples(tmp_path: Path) -> None:
    store = TimeSeriesStorage(str(tmp_path / "ctx.db"))
    try:
        base_ts = 1_750_000_000
        for i in range(5):
            snap = _sample_snapshot(ts=base_ts + i * 60, height=3_500_000 + i, load_weight=150_000)
            store.insert_snapshot(snap)  # type: ignore[arg-type]

        ctx = store.get_recent_context(window_s=7200, now_ts=base_ts + 300)
        assert ctx.prev_status_level == "smooth"
        assert ctx.ewma_tier_shares is not None
        assert abs(sum(ctx.ewma_tier_shares) - 1.0) < 1e-6
        assert ctx.ewma_tier_spill_probs is not None
        assert len(ctx.ewma_tier_spill_probs) == 4
        store.checkpoint()
    finally:
        store.close()


def test_collector_skips_db_write_when_unsynchronized_and_redacts_url(tmp_path: Path) -> None:
    import asyncio
    from app.collector import Collector, _redact_url_credentials
    from app.config import Settings

    assert _redact_url_credentials("http://user:secret@127.0.0.1:18081/rpc") == "http://127.0.0.1:18081/rpc"
    assert _redact_url_credentials("http://127.0.0.1:18081") == "http://127.0.0.1:18081"

    class _FakeRpc:
        async def fetch_bundle(self, block_count: int = 100):
            info = NetworkInfo(
                height=100_000,
                top_block_hash="e" * 64,
                difficulty=1000,
                target_block_time_s=120,
                tx_pool_size=0,
                block_weight_limit=600_000,
                block_weight_median=300_000,
                synchronized=False,
                nettype="mainnet",
                version="0.18.5.5",
            )
            fee_est = FeeEstimate(20, (20, 100, 500, 20_000), 10_000)
            headers = [
                BlockHeader(100_000 - 10 + i, f"{i:064x}", 1_750_000_000 + i * 120, 100_000, 100_000, 10, TAIL_EMISSION_ATOMIC, 100_000)
                for i in range(10)
            ]
            return info, fee_est, headers, [], "backlog"

    store = TimeSeriesStorage(str(tmp_path / "sync_guard.db"))
    try:
        cfg = Settings(db_path=str(tmp_path / "sync_guard.db"))
        collector = Collector(cfg, _FakeRpc(), store)  # type: ignore[arg-type]
        snap = asyncio.run(collector.poll_once())
        assert snap.synchronized is False
        assert collector.latest_snapshot is snap
        assert collector.last_db_write_ts is None
        # Unsynchronized snapshot must NOT pollute persistent history tables
        assert store.get_stats()["samples_raw"] == 0
    finally:
        store.close()
