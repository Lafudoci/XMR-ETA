#!/usr/bin/env python3
"""Backfill deterministic on-chain history directly from local monerod RPC.

Reads historical block headers via `get_block_headers_range` and computes exact:
  - height
  - M100 penalty-free median & 2*M100 hard ceiling
  - 30-block avg weight, 10-block median weight, dynamic block load (%)
  - true transactions per hour (TPH)
  - true average block interval (seconds)

Hybrid behavior:
  - Existing ThingSpeak rows (`height == 0`) have ONLY their on-chain columns
    calibrated while keeping ThingSpeak's historical mempool & ETA snapshots!
  - Missing buckets (ThingSpeak outage gaps) are filled with on-chain data.
  - Live v2 collector rows (`height > 0`) are never overwritten.

Examples:
    python scripts/backfill_from_monerod.py --rpc http://127.0.0.1:18081 --db ./data/dev.db --days 365
    python scripts/backfill_from_monerod.py --rpc http://127.0.0.1:18081 --db /data/xmr_eta.db --since 2017-08-24
"""

from __future__ import annotations

import argparse
import os
import statistics
import sys
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.eta_engine import MIN_PENALTY_FREE_WEIGHT
from app.storage import BUCKET_15M, BUCKET_1H, TimeSeriesStorage

BATCH_SIZE = 1000
BLOCKS_PER_DAY = 720


def _rpc(client: httpx.Client, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": "0", "method": method}
    if params:
        payload["params"] = params
    resp = client.post("/json_rpc", json=payload)
    resp.raise_for_status()
    data = resp.json()
    if data.get("error"):
        raise RuntimeError(f"RPC {method} error: {data['error']}")
    return data["result"]


def _find_start_height(client: httpx.Client, top_height: int, target_ts: int) -> int:
    """Binary search monerod headers for the first block with timestamp >= target_ts."""
    lo, hi = 1, top_height
    while lo < hi:
        mid = (lo + hi) // 2
        res = _rpc(client, "get_block_headers_range", {"start_height": mid, "end_height": mid})
        hdrs = res.get("headers") or []
        if not hdrs:
            break
        if int(hdrs[0]["timestamp"]) < target_ts:
            lo = mid + 1
        else:
            hi = mid
    return max(1, lo)


def _aggregate_buckets(raw_points: dict[int, list[dict[str, float]]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for bucket_ts, items in sorted(raw_points.items()):
        n = len(items)
        avg = lambda k: sum(i[k] for i in items) / n
        out.append(
            {
                "ts": bucket_ts,
                "sample_count": n,
                "height": max(int(i["height"]) for i in items),
                "block_weight_limit_kb": avg("limit_kb"),
                "block_weight_median_kb": avg("median_kb"),
                "avg_30_weight_kb": avg("avg_30_kb"),
                "med_10_weight_kb": avg("med_10_kb"),
                "block_usage_pct": avg("usage_pct"),
                "tph": avg("tph"),
                "avg_block_interval_s": avg("interval_s"),
            }
        )
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill deterministic on-chain metrics from monerod RPC")
    parser.add_argument(
        "--rpc",
        default=os.getenv("MONEROD_RPC_URL", "http://127.0.0.1:18081"),
        help="monerod RPC URL (default: $MONEROD_RPC_URL or http://127.0.0.1:18081)",
    )
    parser.add_argument("--db", default="/data/xmr_eta.db", help="SQLite DB path")
    parser.add_argument("--days", type=int, default=365, help="Days of history to backfill (default: 365)")
    parser.add_argument("--since", default="", help="Optional ISO date YYYY-MM-DD (overrides --days)")
    args = parser.parse_args()

    t0 = time.time()
    storage = TimeSeriesStorage(args.db)
    client = httpx.Client(base_url=args.rpc.rstrip("/"), timeout=httpx.Timeout(30.0))

    try:
        info = _rpc(client, "get_info")
        top_height = int(info["height"]) - 1
        now = datetime.now(timezone.utc)

        if args.since:
            since_dt = datetime.fromisoformat(args.since).replace(tzinfo=timezone.utc)
        else:
            since_dt = now - timedelta(days=args.days)

        since_ts = int(since_dt.timestamp())
        m15_cutoff_ts = int((now - timedelta(days=30)).timestamp())

        start_height = _find_start_height(client, top_height, since_ts)
        warmup_start = max(1, start_height - 100)
        total_blocks = top_height - warmup_start + 1

        print(
            f"Backfilling from monerod ({args.rpc}) | height {start_height:,}..{top_height:,} "
            f"(+{start_height - warmup_start} warmup blocks, total {total_blocks:,} blocks)",
            flush=True,
        )

        w100: deque[int] = deque(maxlen=100)
        w30: deque[tuple[int, int, int]] = deque(maxlen=30)  # (weight, num_txes, ts)
        w10: deque[int] = deque(maxlen=10)

        buckets_1h: dict[int, list[dict[str, float]]] = {}
        buckets_15m: dict[int, list[dict[str, float]]] = {}

        processed = 0
        for batch_start in range(warmup_start, top_height + 1, BATCH_SIZE):
            batch_end = min(top_height, batch_start + BATCH_SIZE - 1)
            res = _rpc(
                client,
                "get_block_headers_range",
                {"start_height": batch_start, "end_height": batch_end},
            )
            headers = res.get("headers") or []
            for h in headers:
                height = int(h["height"])
                ts = int(h["timestamp"])
                weight = int(h.get("block_weight") or h.get("block_size") or 0)
                num_txes = int(h.get("num_txes", 0))

                w100.append(weight)
                w30.append((weight, num_txes, ts))
                w10.append(weight)

                if height < start_height or ts < since_ts:
                    continue

                raw_m100 = statistics.median(w100)
                eff_m100 = max(float(MIN_PENALTY_FREE_WEIGHT), float(raw_m100))
                med_10 = statistics.median(w10)
                avg_30 = sum(x[0] for x in w30) / len(w30)
                usage_pct = (med_10 / eff_m100) * 100.0

                if len(w30) >= 2:
                    elapsed_s = max(60, w30[-1][2] - w30[0][2])
                    interval_s = min(1200.0, max(10.0, elapsed_s / (len(w30) - 1)))
                    txs_30 = sum(x[1] for x in w30)
                    tph = txs_30 * (3600.0 / elapsed_s)
                else:
                    interval_s = 120.0
                    tph = 0.0

                point = {
                    "height": float(height),
                    "limit_kb": (2.0 * eff_m100) / 1024.0,
                    "median_kb": eff_m100 / 1024.0,
                    "avg_30_kb": avg_30 / 1024.0,
                    "med_10_kb": med_10 / 1024.0,
                    "usage_pct": usage_pct,
                    "tph": tph,
                    "interval_s": interval_s,
                }

                b1h = (ts // BUCKET_1H) * BUCKET_1H
                buckets_1h.setdefault(b1h, []).append(point)
                if ts >= m15_cutoff_ts:
                    b15 = (ts // BUCKET_15M) * BUCKET_15M
                    buckets_15m.setdefault(b15, []).append(point)

            processed += len(headers)
            if processed % 50_000 < BATCH_SIZE or batch_end == top_height:
                pct = (processed / max(1, total_blocks)) * 100.0
                print(
                    f"  scanned {processed:,}/{total_blocks:,} blocks ({pct:.1f}%) "
                    f"-> 1h buckets={len(buckets_1h):,}, 15m buckets={len(buckets_15m):,}",
                    flush=True,
                )

        agg_1h = _aggregate_buckets(buckets_1h)
        agg_15m = _aggregate_buckets(buckets_15m)

        u1h, i1h = storage.upsert_onchain_backfill(agg_1h, target_table="samples_1h")
        u15, i15 = storage.upsert_onchain_backfill(agg_15m, target_table="samples_15m")

        elapsed = time.time() - t0
        print(f"\nDone in {elapsed:.1f}s!")
        print(f"  samples_1h : updated={u1h:,} (calibrated ThingSpeak), inserted={i1h:,} (filled gaps)")
        print(f"  samples_15m: updated={u15:,} (calibrated ThingSpeak), inserted={i15:,} (filled gaps)")
        print(f"  DB stats   : {storage.get_stats()}")
    finally:
        client.close()
        storage.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
