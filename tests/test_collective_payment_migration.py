from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.migrate_collective_202_to_203 import upgrade
from app.collective_inventory import connect_collective

DDL = ROOT / "tests" / "fixtures" / "schema_202_ddl.sql"


def _statements(sql_text: str) -> list[str]:
    pending = []
    result = []
    for line in sql_text.splitlines(True):
        pending.append(line)
        candidate = "".join(pending)
        if sqlite3.complete_statement(candidate):
            statement = candidate.strip()
            pending = []
            if statement and not statement.startswith("--"):
                result.append(statement)
    if "".join(pending).strip():
        raise AssertionError("Incomplete SQL in schema fixture.")
    return result


def _logical_hash(conn):
    digest = hashlib.sha256()
    for line in conn.iterdump():
        digest.update(line.encode())
        digest.update(b"\n")
    return digest.hexdigest()


def _create_schema_202(path: Path, version: int = 202):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys=ON")
    statements = _statements(DDL.read_text(encoding="utf-8"))
    order = ("CREATE TABLE", "CREATE INDEX", "CREATE UNIQUE INDEX", "CREATE TRIGGER", "CREATE VIEW")
    for prefix in order:
        for statement in statements:
            if statement.upper().startswith(prefix):
                conn.execute(statement)
    conn.execute(f"PRAGMA user_version={int(version)}")
    conn.execute(
        "INSERT INTO schema_migrations(version,version_name,applied_at,checksum_sha256) VALUES(202,?,?,?)",
        ("test-schema-202", "2026-11-30T00:00:00+00:00", "fixture"),
    )
    for index in range(28):
        conn.execute(
            """INSERT INTO collective_migration_reconciliation
               (check_name,source_value,candidate_value,passed,details)
               VALUES(?,?,?,?,?)""",
            (f"check-{index+1:02d}", "1", "1", 1, "test fixture"),
        )
    conn.execute(
        """INSERT INTO customer_payments
           (id,payment_date,amount_paisa,allocation_status,payment_method,created_at)
           VALUES('legacy-receipt','2026-11-20',12345,'DRAFT','CASH','2026-11-20T00:00:00+00:00')"""
    )
    conn.commit()
    conn.close()


class CollectivePaymentMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = self.root / "shop_collective_candidate_v202.db"
        self.output = self.root / "shop_collective_candidate_v203.db"
        self.backup = self.root / "shop_collective_v202_pre_203.db"
        self.report = self.root / "migration_report.json"
        _create_schema_202(self.source)

    def tearDown(self):
        self.tmp.cleanup()

    def test_migration_creates_separate_203_candidate_and_preserves_legacy_rows(self):
        source_conn = sqlite3.connect(self.source)
        before = _logical_hash(source_conn)
        source_conn.close()

        result = upgrade(self.source, self.output, self.backup, self.report)

        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["candidate_schema"], 203)
        self.assertTrue(result["source_unchanged"])
        self.assertEqual(result["preserved_row_counts"]["customer_payments"], 1)
        self.assertEqual(result["new_collective_payment_rows"]["collective_customer_payments"], 0)
        self.assertTrue(self.output.is_file())
        self.assertTrue(self.backup.is_file())
        self.assertTrue(self.report.is_file())

        source_conn = sqlite3.connect(self.source)
        self.assertEqual(source_conn.execute("PRAGMA user_version").fetchone()[0], 202)
        self.assertEqual(_logical_hash(source_conn), before)
        self.assertEqual(source_conn.execute("SELECT COUNT(*) FROM customer_payments").fetchone()[0], 1)
        self.assertEqual(source_conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='collective_customer_payments'").fetchone()[0], 0)
        source_conn.close()

        output_conn = sqlite3.connect(self.output)
        self.assertEqual(output_conn.execute("PRAGMA user_version").fetchone()[0], 203)
        self.assertEqual(output_conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(output_conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(output_conn.execute("SELECT COUNT(*) FROM customer_payments").fetchone()[0], 1)
        self.assertEqual(output_conn.execute("SELECT COUNT(*) FROM collective_customer_payments").fetchone()[0], 0)
        trigger_sql = output_conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger' AND name='trg_invoice_cancellation_guard'"
        ).fetchone()[0]
        self.assertIn("collective_payment_invoice_allocations", trigger_sql)
        self.assertEqual(output_conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE version=203").fetchone()[0], 1)
        output_conn.close()

        collective_conn = connect_collective(self.output)
        try:
            self.assertEqual(collective_conn.execute("PRAGMA user_version").fetchone()[0], 203)
        finally:
            collective_conn.close()

        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertTrue(report["legacy_investor_payment_rows_preserved"])
        self.assertEqual(report["foreign_key_errors"], 0)

    def test_existing_output_is_never_overwritten(self):
        self.output.write_bytes(b"KEEP-THIS-FILE")
        with self.assertRaises(FileExistsError):
            upgrade(self.source, self.output, self.backup, self.report)
        self.assertEqual(self.output.read_bytes(), b"KEEP-THIS-FILE")

    def test_wrong_schema_version_stops_before_creating_candidates(self):
        wrong = self.root / "wrong_schema.db"
        _create_schema_202(wrong, version=201)
        with self.assertRaisesRegex(Exception, "must be 202"):
            upgrade(wrong, self.output, self.backup, self.report)
        self.assertFalse(self.output.exists())
        self.assertFalse(self.backup.exists())

    def test_existing_report_is_never_overwritten(self):
        self.report.write_text("PRESERVE", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            upgrade(self.source, self.output, self.backup, self.report)
        self.assertEqual(self.report.read_text(encoding="utf-8"), "PRESERVE")
        self.assertFalse(self.output.exists())
        self.assertFalse(self.backup.exists())

    def test_backup_path_is_not_overwritten(self):
        self.backup.write_bytes(b"PRESERVE")
        with self.assertRaises(FileExistsError):
            upgrade(self.source, self.output, self.backup, self.report)
        self.assertEqual(self.backup.read_bytes(), b"PRESERVE")
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
