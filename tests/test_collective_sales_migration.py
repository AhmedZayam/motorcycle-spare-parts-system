from __future__ import annotations
import sqlite3
import unittest
from pathlib import Path

from scripts.migrate_collective_201_to_202 import upgrade, UpgradeError
from tests.test_collective_migration import CollectiveMigrationTests, MIGRATION


class CollectiveSalesSchemaMigrationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = CollectiveMigrationTests()
        self.fixture.setUp()
        MIGRATION.migrate(self.fixture.source, self.fixture.candidate, self.fixture.backup)
        self.output = self.fixture.root / "shop_collective_candidate_v202.db"

    def tearDown(self):
        self.fixture.tearDown()

    def test_upgrade_creates_separate_v202_and_preserves_v201(self):
        before = self.fixture.candidate.read_bytes()
        report = upgrade(self.fixture.candidate, self.output)
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["candidate_schema_version"], 202)
        self.assertTrue(report["source_unchanged"])
        self.assertEqual(self.fixture.candidate.read_bytes(), before)
        conn = sqlite3.connect(self.output)
        try:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 202)
            names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
            self.assertNotIn("trg_sale_finalize_guard", names)
            self.assertIn("trg_collective_sale_finalize_guard", names)
            self.assertIn("trg_collective_sales_require_distributor", names)
            self.assertIn("trg_collective_invoice_balance_insert_guard", names)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM collective_migration_reconciliation WHERE passed=1").fetchone()[0], 28)
        finally:
            conn.close()

    def test_existing_v202_output_is_never_overwritten(self):
        self.output.write_bytes(b"protected")
        with self.assertRaises(FileExistsError):
            upgrade(self.fixture.candidate, self.output)
        self.assertEqual(self.output.read_bytes(), b"protected")

    def test_wrong_source_version_stops(self):
        conn = sqlite3.connect(self.fixture.candidate)
        conn.execute("PRAGMA user_version=199")
        conn.commit(); conn.close()
        with self.assertRaisesRegex(UpgradeError, "expected 201"):
            upgrade(self.fixture.candidate, self.output)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
