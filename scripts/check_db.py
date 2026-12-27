from __future__ import annotations

import argparse
from pathlib import Path
import sys

try:
    from .database_tools import open_read_only, schema_signature, compare_signatures, expected_signature
except ImportError:
    from database_tools import open_read_only, schema_signature, compare_signatures, expected_signature

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "database" / "shop.db"
SCHEMA = ROOT / "database" / "schema.sql"


def check_database(db_path: Path) -> int:
    if not db_path.is_file():
        print(f"ERROR: Database not found: {db_path}")
        return 2

    expected = expected_signature(SCHEMA)
    conn = open_read_only(db_path)
    try:
        actual = schema_signature(conn)
        differences = compare_signatures(expected, actual)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        integrity = conn.execute("PRAGMA integrity_check").fetchall()
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        migration = conn.execute(
            "SELECT version,version_name FROM schema_migrations ORDER BY version DESC LIMIT 1"
        ).fetchone()
        row_counts = {
            table: conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            for table in actual["tables"]
        }

        print("=== STRUCTURAL DATABASE CHECK ===")
        print(f"Database: {db_path}")
        print(f"SQLite user_version: {version} (expected 101)")
        print(f"Tables: {len(actual['tables'])} (expected 38)")
        print(f"Views: {len(actual['views'])} (expected 5)")
        print(f"Triggers: {len(actual['triggers'])} (expected {len(expected['triggers'])})")
        print(f"Latest schema migration: {migration}")
        print(f"Full structure comparison: {'PASS' if not differences else 'FAIL'}")
        print(f"Integrity check: {'PASS' if integrity == [('ok',)] else 'FAIL'}")
        print(f"Foreign key check: {'PASS' if not fk_errors else 'FAIL'}")

        if differences:
            print("\nSTRUCTURE DIFFERENCES:")
            for difference in differences:
                print(f"  - {difference}")
        if fk_errors:
            print("\nFOREIGN KEY ERRORS:")
            for error in fk_errors[:20]:
                print(f"  - {error}")

        passed = (
            version == 101
            and len(actual["tables"]) == 38
            and len(actual["views"]) == 5
            and migration == (101, "1.1")
            and not differences
            and integrity == [("ok",)]
            and not fk_errors
        )
        print("\nRESULT:", "PASS" if passed else "FAIL")
        if passed:
            print("\nTABLE ROW COUNTS:")
            for table, count in sorted(row_counts.items()):
                print(f"  {table}: {count}")
        return 0 if passed else 1
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="Compare a v1.1 database against the full expected schema.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()
    sys.exit(check_database(args.db))


if __name__ == "__main__":
    main()
