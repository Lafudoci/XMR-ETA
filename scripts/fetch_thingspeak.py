#!/usr/bin/env python3
"""Pull historical data directly from ThingSpeak Channel 321751 into XMR-ETA SQLite DB.

Uses ThingSpeak server-side averaging (`average=15` and `average=60`) with
date-window pagination so multi-year history (2017–present) imports quickly
into all 3 resolution tiers without overwriting live monerod samples.

Examples:
    # Backfill last 1 year (~15 seconds)
    python scripts/fetch_thingspeak.py --db ./data/dev.db --days 365

    # Backfill full 9-year history since 2017-08-24 (~2 minutes)
    python scripts/fetch_thingspeak.py --db /data/xmr_eta.db --all
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.storage import TimeSeriesStorage

FMT = "%Y-%m-%d %H:%M:%S"


def _fmt_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(FMT)


def _parse_iso(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def _fetch_page(
    client: httpx.Client,
    channel_id: int,
    start: datetime,
    end: datetime,
    average: int | None = None,
    api_key: str = "",
) -> list[dict]:
    params: dict[str, str | int] = {
        "start": _fmt_utc(start),
        "end": _fmt_utc(end),
    }
    if average is not None:
        params["average"] = average
    if api_key:
        params["api_key"] = api_key

    url = f"https://api.thingspeak.com/channels/{channel_id}/feeds.json"
    for attempt in range(1, 5):
        try:
            resp = client.get(url, params=params)
            if resp.status_code == 429:
                wait = attempt * 3
                print(f"  [rate-limit] sleeping {wait}s...", flush=True)
                time.sleep(wait)
                continue
            resp.raise_for_status()
            return resp.json().get("feeds") or []
        except Exception as exc:
            if attempt == 4:
                raise
            print(f"  [retry {attempt}] {exc}", flush=True)
            time.sleep(attempt * 2)
    return []


def backfill_window(
    client: httpx.Client,
    storage: TimeSeriesStorage,
    channel_id: int,
    target_table: str,
    since: datetime,
    until: datetime,
    average: int | None,
    window_days: int,
    api_key: str = "",
    delay_s: float = 0.25,
) -> int:
    total_inserted = 0
    cursor_end = until
    req_count = 0

    while cursor_end > since:
        window_start = max(since, cursor_end - timedelta(days=window_days))
        feeds = _fetch_page(
            client=client,
            channel_id=channel_id,
            start=window_start,
            end=cursor_end,
            average=average,
            api_key=api_key,
        )
        req_count += 1

        if feeds:
            inserted = storage.import_thingspeak_feeds(feeds, target_table=target_table)
            total_inserted += inserted
            earliest = _parse_iso(feeds[0]["created_at"])
            # Advance backward cleanly past earliest returned bucket
            next_end = earliest - timedelta(seconds=1)
            # Guard against stagnant loop
            if next_end >= cursor_end:
                next_end = window_start - timedelta(seconds=1)
            print(
                f"  [{target_table}] #{req_count:03d} {earliest.strftime('%Y-%m-%d')} .. {cursor_end.strftime('%Y-%m-%d')} "
                f"-> fetched {len(feeds)}, inserted {inserted} (total {total_inserted})",
                flush=True,
            )
            cursor_end = next_end
        else:
            print(
                f"  [{target_table}] #{req_count:03d} {window_start.strftime('%Y-%m-%d')} .. {cursor_end.strftime('%Y-%m-%d')} -> empty",
                flush=True,
            )
            cursor_end = window_start - timedelta(seconds=1)

        if delay_s > 0:
            time.sleep(delay_s)

    return total_inserted


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill XMR-ETA SQLite DB from ThingSpeak API")
    parser.add_argument("--channel", type=int, default=321751, help="ThingSpeak channel ID (default: 321751)")
    parser.add_argument("--db", default="/data/xmr_eta.db", help="Path to SQLite DB file")
    parser.add_argument("--days", type=int, default=365, help="Days of hourly history to pull (ignored with --all)")
    parser.add_argument("--all", action="store_true", help="Pull entire channel history since creation date")
    parser.add_argument("--api-key", default="", help="Optional ThingSpeak Read API Key (if channel is private)")
    parser.add_argument("--delay", type=float, default=0.25, help="Delay between API requests in seconds")
    args = parser.parse_args()

    storage = TimeSeriesStorage(args.db)
    client = httpx.Client(timeout=httpx.Timeout(30.0), headers={"User-Agent": "XMR-ETA-Backfill/2.0"})

    try:
        meta_resp = client.get(
            f"https://api.thingspeak.com/channels/{args.channel}/feeds.json",
            params={"results": 1, **({"api_key": args.api_key} if args.api_key else {})},
        )
        meta_resp.raise_for_status()
        channel_info = meta_resp.json().get("channel") or {}
        created_at = _parse_iso(channel_info.get("created_at", "2017-08-24T00:00:00Z"))
        now = datetime.now(timezone.utc)

        print(
            f"Channel #{args.channel} ({channel_info.get('name', 'unknown')}) | "
            f"created={created_at.strftime('%Y-%m-%d')} | last_entry_id={channel_info.get('last_entry_id')}",
            flush=True,
        )

        # 1) Last 7 days raw -> samples_raw
        print("\n[1/3] Fetching last 7 days raw samples...", flush=True)
        raw_n = backfill_window(
            client, storage, args.channel, "samples_raw",
            since=now - timedelta(days=7), until=now,
            average=None, window_days=7, api_key=args.api_key, delay_s=args.delay,
        )

        # 2) Last 30 days 15-min averages -> samples_15m
        print("\n[2/3] Fetching last 30 days 15-minute averages...", flush=True)
        m15_n = backfill_window(
            client, storage, args.channel, "samples_15m",
            since=now - timedelta(days=30), until=now,
            average=15, window_days=20, api_key=args.api_key, delay_s=args.delay,
        )

        # 3) Hourly history -> samples_1h
        hourly_since = created_at if args.all else max(created_at, now - timedelta(days=args.days))
        print(
            f"\n[3/3] Fetching hourly history since {hourly_since.strftime('%Y-%m-%d')}...",
            flush=True,
        )
        h1_n = backfill_window(
            client, storage, args.channel, "samples_1h",
            since=hourly_since, until=now,
            average=60, window_days=20, api_key=args.api_key, delay_s=args.delay,
        )

        print("\nBackfill complete!")
        print(f"  Inserted: raw={raw_n}, 15m={m15_n}, 1h={h1_n}")
        print(f"  DB stats: {storage.get_stats()}")
    finally:
        client.close()
        storage.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
