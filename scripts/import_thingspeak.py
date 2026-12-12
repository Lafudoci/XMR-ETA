#!/usr/bin/env python3
"""Import legacy ThingSpeak CSV export (Channel 321751) into XMR-ETA SQLite DB.

Usage:
    python scripts/import_thingspeak.py --csv feeds.csv --db /data/xmr_eta.db
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.storage import TimeSeriesStorage


def main() -> int:
    parser = argparse.ArgumentParser(description="Import ThingSpeak CSV into XMR-ETA SQLite DB")
    parser.add_argument("--csv", required=True, help="Path to ThingSpeak CSV export file")
    parser.add_argument("--db", default="/data/xmr_eta.db", help="Path to SQLite DB file")
    args = parser.parse_args()

    storage = TimeSeriesStorage(args.db)
    try:
        imported = storage.import_thingspeak_csv(args.csv)
        print(f"Imported {imported} hourly rollup buckets into {args.db}")
    finally:
        storage.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
