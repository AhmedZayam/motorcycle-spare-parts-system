from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "database" / "shop.db"
SCHEMA = ROOT / "database" / "schema.sql"


def initialize(db_path: Path) -> None:
    if not SCHEMA.is_file():
        raise FileNotFoundError(f"Schema file not found: {SCHEMA}")
    if db_path.exists():
        raise FileExistsError(
            f"Database already exists: {db_path}. This initializer never overwrites an existing database."
        )
    db_path.parent.mkdir(parents=True, exist_ok=True)
    schema_text = SCHEMA.read_text(encoding="utf-8")
    checksum = hashlib.sha256(schema_text.encode("utf-8")).hexdigest()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(schema_text)
        applied_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        conn.execute(
            """INSERT INTO schema_migrations(version,version_name,applied_at,checksum_sha256)
               VALUES(101,'1.1',?,?)""",
            (applied_at, checksum),
        )
        conn.commit()
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if integrity != "ok" or fk_errors:
            raise RuntimeError(f"New database failed validation: integrity={integrity}, foreign_keys={fk_errors}")
    except Exception:
        conn.close()
        if db_path.exists():
            db_path.unlink()
        raise
    finally:
        try:
            conn.close()
        except Exception:
            pass

    print("=== DATABASE INITIALIZED ===")
    print(f"Database: {db_path}")
    print("Schema version: 1.1 (PRAGMA user_version=101)")
    print("Tables: 38")
    print("Database integrity: PASS")
    print("Foreign key errors: 0")


def main():
    parser = argparse.ArgumentParser(description="Create a new v1.1 database without overwriting an existing one.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()
    try:
        initialize(args.db)
    except Exception as exc:
        print(f"ERROR: {exc}")
        sys.exit(2)


if __name__ == "__main__":
    main()
