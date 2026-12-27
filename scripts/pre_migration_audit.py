from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

try:
    from .database_tools import open_read_only, schema_signature, compare_signatures, expected_signature
except ImportError:
    from database_tools import open_read_only, schema_signature, compare_signatures, expected_signature

ROOT = Path(__file__).resolve().parents[1]
DB_DIR = ROOT / "database"
DEFAULT_DB = DB_DIR / "shop.db"
SCHEMA_V10 = DB_DIR / "schema_v1_0.sql"
SCHEMA_V11 = DB_DIR / "schema.sql"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def audit(db_path: Path, backup_dir: Path) -> dict:
    if not db_path.is_file():
        raise FileNotFoundError(f"Database not found: {db_path}")
    conn = open_read_only(db_path)
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            schema_path = SCHEMA_V10
            expected_version = "1.0"
        elif version == 101:
            schema_path = SCHEMA_V11
            expected_version = "1.1"
        else:
            raise ValueError(f"Unsupported schema version: PRAGMA user_version={version}")
        expected = expected_signature(schema_path)
        actual = schema_signature(conn)
        differences = compare_signatures(expected, actual)
        integrity = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
        fk_errors = [list(r) for r in conn.execute("PRAGMA foreign_key_check").fetchall()]
        row_counts = {
            table: conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            for table in actual["tables"]
        }

        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        backup_path = backup_dir / f"{db_path.stem}_audit_backup_{stamp}.db"
        backup = sqlite3.connect(backup_path)
        try:
            conn.backup(backup, pages=256, sleep=0.1)
            backup.commit()
        finally:
            backup.close()

        verify = sqlite3.connect(backup_path)
        try:
            backup_integrity = [r[0] for r in verify.execute("PRAGMA integrity_check").fetchall()]
            backup_fk = [list(r) for r in verify.execute("PRAGMA foreign_key_check").fetchall()]
            backup_counts = {
                table: verify.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                for table in actual["tables"]
            }
        finally:
            verify.close()

        passed = (
            not differences and integrity == ["ok"] and not fk_errors
            and backup_integrity == ["ok"] and not backup_fk and row_counts == backup_counts
        )
        return {
            "audit_version": "2.0",
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "database": str(db_path),
            "database_sha256": sha256_file(db_path),
            "database_size_bytes": db_path.stat().st_size,
            "schema_version": expected_version,
            "sqlite_user_version": version,
            "table_count": len(actual["tables"]),
            "view_count": len(actual["views"]),
            "trigger_count": len(actual["triggers"]),
            "row_counts": row_counts,
            "structural_differences": differences,
            "integrity_check": integrity,
            "foreign_key_errors": fk_errors,
            "backup": {
                "path": str(backup_path),
                "sha256": sha256_file(backup_path),
                "integrity_check": backup_integrity,
                "foreign_key_errors": backup_fk,
                "row_counts_match": row_counts == backup_counts,
            },
            "passed": passed,
            "source_opened_read_only": True,
        }
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="Full structural audit and verified SQLite backup.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--backup-dir", type=Path, default=DB_DIR / "backups")
    args = parser.parse_args()
    try:
        report = audit(args.db, args.backup_dir)
    except Exception as exc:
        print(f"AUDIT STOPPED: {exc}")
        print("The source database was not modified.")
        sys.exit(2)

    report_path = args.backup_dir / f"database_audit_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("=== FULL DATABASE AUDIT ===")
    print(f"Database: {report['database']}")
    print(f"Schema version: {report['schema_version']}")
    print(f"Tables/views/triggers: {report['table_count']}/{report['view_count']}/{report['trigger_count']}")
    print(f"Structural comparison: {'PASS' if not report['structural_differences'] else 'FAIL'}")
    print(f"Integrity: {'PASS' if report['integrity_check'] == ['ok'] else 'FAIL'}")
    print(f"Foreign key errors: {len(report['foreign_key_errors'])}")
    print(f"Verified backup: {report['backup']['path']}")
    print(f"Audit report: {report_path}")
    print(f"RESULT: {'PASS' if report['passed'] else 'FAIL'}")
    sys.exit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
