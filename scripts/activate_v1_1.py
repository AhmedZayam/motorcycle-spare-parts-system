from __future__ import annotations

"""Safely promote a verified Schema v1.1 migration candidate to shop.db.

The command is a NO-WRITE preflight unless --apply is explicitly supplied.
Never use this while the shop application or SQLite Explorer has the database open.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import uuid

try:
    from .database_tools import (
        compare_signatures, expected_signature, open_read_only, schema_signature
    )
except ImportError:
    from database_tools import (
        compare_signatures, expected_signature, open_read_only, schema_signature
    )

ROOT = Path(__file__).resolve().parents[1]
DB_DIR = ROOT / "database"
BACKUP_DIR = DB_DIR / "backups"
DEFAULT_ACTIVE = DB_DIR / "shop.db"
DEFAULT_CANDIDATE = DB_DIR / "shop_v1_1_candidate.db"
V10_SCHEMA = DB_DIR / "schema_v1_0.sql"
V11_SCHEMA = DB_DIR / "schema.sql"


class PromotionError(Exception):
    pass


def sha256_file(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def resolved_report_file(path: str) -> Path:
    candidate = Path(path)
    return candidate.resolve() if candidate.is_absolute() else (ROOT / candidate).resolve()


def verify_db(path: Path, schema_path: Path, version: int) -> dict:
    if not path.is_file():
        raise PromotionError(f"Database not found: {path}")
    expected = expected_signature(schema_path)
    db = open_read_only(path)
    try:
        actual = schema_signature(db)
        differences = compare_signatures(expected, actual)
        actual_version = db.execute("PRAGMA user_version").fetchone()[0]
        integrity = db.execute("PRAGMA integrity_check").fetchall()
        fk_errors = db.execute("PRAGMA foreign_key_check").fetchall()
        journal_mode = db.execute("PRAGMA journal_mode").fetchone()[0]
        table_counts = {
            table: db.execute('SELECT COUNT(*) FROM "' + table.replace('"', '""') + '"').fetchone()[0]
            for table in actual["tables"]
        }
        if differences:
            raise PromotionError(f"Schema mismatch in {path.name}: {differences[:5]}")
        if actual_version != version:
            raise PromotionError(f"Wrong schema version in {path.name}: {actual_version}, expected {version}")
        if integrity != [("ok",)]:
            raise PromotionError(f"Database integrity failed for {path.name}: {integrity}")
        if fk_errors:
            raise PromotionError(f"Foreign-key errors in {path.name}: {fk_errors[:5]}")
        if journal_mode.lower() != "delete":
            raise PromotionError(f"Stop: {path.name} has journal_mode={journal_mode}. Close the app, safely checkpoint/change mode first.")
        if version == 101:
            migration = db.execute(
                "SELECT version, version_name FROM schema_migrations ORDER BY version DESC LIMIT 1"
            ).fetchone()
            if migration != (101, "1.1"):
                raise PromotionError(f"Invalid schema_migrations record: {migration}")
        return {
            "path": str(path),
            "version": actual_version,
            "tables": len(actual["tables"]),
            "views": len(actual["views"]),
            "triggers": len(actual["triggers"]),
            "table_counts": table_counts,
            "file_sha256": sha256_file(path),
        }
    finally:
        db.close()


def verify_legacy_content_unchanged(active: Path, original_backup: Path, tables: list[str]) -> None:
    """Compare every v1.0 business row against the backup from migration time.

    Row order is normalized before comparison, and duplicate rows are preserved.
    This catches value changes even when counts remain identical.
    """
    current = open_read_only(active)
    previous = open_read_only(original_backup)
    try:
        for table in tables:
            quoted = '"' + table.replace('"', '""') + '"'
            sql = f"SELECT * FROM {quoted}"
            def canonical_rows(connection):
                return sorted(
                    json.dumps(row, ensure_ascii=False, separators=(",", ":"), default=str)
                    for row in connection.execute(sql)
                )
            if canonical_rows(current) != canonical_rows(previous):
                raise PromotionError(
                    f"Original database content changed since candidate migration: {table}"
                )
    finally:
        current.close()
        previous.close()


def verify_no_sidecars(path: Path) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists():
            raise PromotionError(
                f"SQLite sidecar exists: {sidecar}. Close all DB users and resolve the journal safely before activation."
            )


def report_for(active: Path, candidate: Path, candidate_digest: str) -> tuple[Path, dict]:
    files = sorted(BACKUP_DIR.glob("migration_v1_0_to_v1_1_*.json"), reverse=True)
    for path in files:
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
            if report.get("migration") != "v1.0_to_v1.1":
                continue
            if resolved_report_file(report.get("source_database", "")) != active:
                continue
            if resolved_report_file(report.get("candidate_database", "")) != candidate:
                continue
            if report.get("candidate_sha256") != candidate_digest:
                continue
        except (ValueError, TypeError, OSError):
            continue
        return path, report
    raise PromotionError(
        "No matching migration report found for this source and candidate hash. "
        "Do not promote: recreate and verify a new candidate first."
    )


def preflight(active: Path, candidate: Path) -> dict:
    active = active.resolve()
    candidate = candidate.resolve()
    if active == candidate:
        raise PromotionError("Active and candidate paths must be different.")
    if active != DEFAULT_ACTIVE.resolve() or candidate != DEFAULT_CANDIDATE.resolve():
        raise PromotionError(
            "For safety, activation only supports this project's standard "
            "database/shop.db and database/shop_v1_1_candidate.db paths."
        )
    verify_no_sidecars(active)
    verify_no_sidecars(candidate)
    original = verify_db(active, V10_SCHEMA, 0)
    pending = verify_db(candidate, V11_SCHEMA, 101)
    report_path, report = report_for(active, candidate, pending["file_sha256"])

    required_report_checks = {
        "legacy_row_counts_match": True,
        "candidate_table_count": 38,
        "candidate_user_version": 101,
        "integrity_check": "ok",
        "foreign_key_errors": 0,
        "requires_manual_review": False,
        "original_database_replaced": False,
    }
    for key, expected in required_report_checks.items():
        if report.get(key) != expected:
            raise PromotionError(f"Migration report has {key}={report.get(key)!r}; expected {expected!r}")
    if report.get("warnings"):
        raise PromotionError(f"Migration report contains warnings: {report['warnings']}")
    for table, count in original["table_counts"].items():
        if pending["table_counts"].get(table) != count:
            raise PromotionError(f"Legacy records differ for {table}: old {count}, candidate {pending['table_counts'].get(table)}")
        if report.get("source_row_counts", {}).get(table) != count:
            raise PromotionError(f"Original database changed since migration: {table} row count differs from report")
        if report.get("candidate_legacy_row_counts", {}).get(table) != count:
            raise PromotionError(f"Candidate record count differs from report for {table}")

    backup_in_report = resolved_report_file(report.get("source_backup", ""))
    if not backup_in_report.is_file():
        raise PromotionError(f"Migration's pre-upgrade backup is missing: {backup_in_report}")
    if sha256_file(backup_in_report) != report.get("source_backup_sha256"):
        raise PromotionError("Migration's source backup checksum does not match the migration report")
    backup_info = verify_db(backup_in_report, V10_SCHEMA, 0)
    if backup_info["table_counts"] != original["table_counts"]:
        raise PromotionError("Original database row counts changed since candidate creation")
    verify_legacy_content_unchanged(active, backup_in_report, sorted(original["table_counts"]))

    return {
        "active": original,
        "candidate": pending,
        "report_path": str(report_path),
        "previous_migration_backup": str(backup_in_report),
    }


def create_verified_backup(original: Path, backup_path: Path, source_summary: dict) -> None:
    origin = open_read_only(original)
    try:
        target = sqlite3.connect(backup_path)
        try:
            origin.backup(target)
            target.commit()
        finally:
            target.close()
    finally:
        origin.close()
    backup = verify_db(backup_path, V10_SCHEMA, 0)
    if backup["table_counts"] != source_summary["table_counts"]:
        raise PromotionError("Fresh backup row counts differ from original database")


def activate(active: Path, candidate: Path, summary: dict) -> tuple[Path, Path]:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    saved_original = BACKUP_DIR / f"shop_pre_activation_v1_0_{stamp}.db"
    receipt = BACKUP_DIR / f"activation_v1_1_{stamp}.json"
    staged: Path | None = None
    old_hash = summary["active"]["file_sha256"]
    candidate_hash = summary["candidate"]["file_sha256"]

    try:
        create_verified_backup(active, saved_original, summary["active"])
        fd, tmp_name = tempfile.mkstemp(prefix=".shop_promotion_", suffix=".db", dir=active.parent)
        os.close(fd)
        staged = Path(tmp_name)
        shutil.copyfile(candidate, staged)
        if sha256_file(staged) != candidate_hash:
            raise PromotionError("Staged database bytes do not match the verified candidate")
        verify_db(staged, V11_SCHEMA, 101)

        # Check the input files again before the irreversible rename.
        verify_no_sidecars(active)
        verify_no_sidecars(candidate)
        if sha256_file(active) != old_hash:
            raise PromotionError("shop.db changed during activation. No replacement performed.")
        if sha256_file(candidate) != candidate_hash:
            raise PromotionError("Candidate changed during activation. No replacement performed.")
        os.replace(staged, active)  # Atomic on the same filesystem; source backup is retained.
        staged = None

        verified = verify_db(active, V11_SCHEMA, 101)
        if verified["table_counts"] != summary["candidate"]["table_counts"]:
            raise PromotionError("Post-activation row counts differ from verified candidate")
        receipt.write_text(
            json.dumps({
                "activated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "active_database": str(active),
                "schema_version": 101,
                "pre_activation_backup": str(saved_original),
                "migration_report": summary["report_path"],
                "candidate_sha256": candidate_hash,
                "activated_sha256": verified["file_sha256"],
                "legacy_records_preserved": True,
                "integrity": "ok",
                "foreign_key_errors": 0,
            }, indent=2), encoding="utf-8"
        )
        return saved_original, receipt
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Promote verified v1.1 candidate; dry run by default.")
    parser.add_argument("--apply", action="store_true", help="Perform activation after all checks and fresh backup")
    args = parser.parse_args()

    active = DEFAULT_ACTIVE.resolve()
    candidate = DEFAULT_CANDIDATE.resolve()
    try:
        summary = preflight(active, candidate)
        print("=== V1.1 ACTIVATION PRE-FLIGHT ===")
        print(f"Active: {active} (v1.0)")
        print(f"Candidate: {candidate} (v1.1)")
        print("Full schema checks: PASS")
        print("Legacy row counts: MATCH")
        print("Migration report: VERIFIED")
        print(f"Migration report file: {summary['report_path']}")
        print("Manual review required: NO")

        if not args.apply:
            print("RESULT: READY TO ACTIVATE (DRY RUN, NO FILES CHANGED)")
            print("Run: python -u .\\scripts\\activate_v1_1.py --apply")
            return 0

        backup_path, receipt_path = activate(active, candidate, summary)
        print(f"Fresh v1.0 backup: {backup_path}")
        print(f"Activation receipt: {receipt_path}")
        print("RESULT: V1.1 ACTIVATED AND VERIFIED")
        print("The original v1.0 database is kept in backups. Candidate remains available.")
        return 0
    except (PromotionError, OSError, sqlite3.DatabaseError, json.JSONDecodeError) as exc:
        print(f"RESULT: ACTIVATION STOPPED — {exc}")
        print("Do not delete shop.db, the candidate, or any backup. Diagnose before retrying.")
        return 2


if __name__ == "__main__":
    sys.exit(main())


