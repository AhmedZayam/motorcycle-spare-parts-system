from __future__ import annotations
import sqlite3
import unittest

from tests.test_collective_migration import CollectiveMigrationTests, MIGRATION
from app.collective_desktop import verify_candidate_foundation
from app.collective_inventory import CollectiveDatabaseNotReady


class CollectiveDesktopFoundationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = CollectiveMigrationTests()
        self.fixture.setUp()
        MIGRATION.migrate(self.fixture.source, self.fixture.candidate, self.fixture.backup)
        self.conn = sqlite3.connect(self.fixture.candidate)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")

    def tearDown(self):
        self.conn.close()
        self.fixture.tearDown()

    def test_clean_candidate_foundation_is_accepted(self):
        verify_candidate_foundation(self.conn)

    def test_failed_reconciliation_blocks_desktop_startup(self):
        self.conn.execute("UPDATE collective_migration_reconciliation SET passed=0 WHERE check_name='inventory_product_set'")
        self.conn.commit()
        with self.assertRaisesRegex(CollectiveDatabaseNotReady, "failed=1"):
            verify_candidate_foundation(self.conn)

    def test_incomplete_reconciliation_blocks_desktop_startup(self):
        self.conn.execute("DELETE FROM collective_migration_reconciliation WHERE check_name='inventory_product_set'")
        self.conn.commit()
        with self.assertRaisesRegex(CollectiveDatabaseNotReady, "checks=27"):
            verify_candidate_foundation(self.conn)


if __name__ == "__main__":
    unittest.main()
