from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "database" / "shop.db"


def cleanup(db_path: Path, apply: bool) -> int:
    if not db_path.is_file():
        raise FileNotFoundError(f"Database not found: {db_path}")
    cutoff = (datetime.now(timezone.utc) - timedelta(days=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        count = conn.execute(
            "SELECT COUNT(*) FROM activity_logs WHERE event_timestamp < ?",
            (cutoff,),
        ).fetchone()[0]
        print(f"Activity logs older than 60 days: {count}")
        print(f"Cutoff (UTC): {cutoff}")
        if not apply:
            print("DRY RUN: no records were deleted. Re-run with --apply to perform cleanup.")
            return count
        cursor = conn.execute(
            "DELETE FROM activity_logs WHERE event_timestamp < ?",
            (cutoff,),
        )
        conn.commit()
        print(f"Deleted activity log rows: {cursor.rowcount}")
        print("Permanent business transaction records were not modified.")
        return cursor.rowcount
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="Delete activity logs older than the SRS 60-day retention period.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--apply", action="store_true", help="Actually delete expired activity logs. Default is dry-run.")
    args = parser.parse_args()
    try:
        cleanup(args.db, args.apply)
    except Exception as exc:
        print(f"ERROR: {exc}")
        sys.exit(2)


if __name__ == "__main__":
    main()
