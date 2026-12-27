from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.collective_inventory import (
    CollectiveDatabaseNotReady,
    CollectiveInventoryError,
    add_supplier,
    connect_collective,
    inventory_snapshot,
    list_distributors,
    post_stock_adjustment,
    receive_stock,
    save_distributor,
)
from tests.test_collective_migration import CollectiveMigrationTests, MIGRATION


class CollectiveInventoryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = CollectiveMigrationTests()
        self.fixture.setUp()
        self.candidate = self.fixture.candidate
        MIGRATION.migrate(self.fixture.source, self.candidate, self.fixture.backup)
        self.conn = sqlite3.connect(self.candidate)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")

    def tearDown(self):
        self.conn.close()
        self.fixture.tearDown()

    def test_connect_collective_requires_schema_201(self):
        conn = connect_collective(self.candidate)
        try:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 201)
        finally:
            conn.close()

        with self.assertRaises(CollectiveDatabaseNotReady):
            connect_collective(self.fixture.source)

    def test_inventory_snapshot_reconciles_batches_and_values(self):
        snapshot = inventory_snapshot(self.conn)
        p1 = next(row for row in snapshot["products"] if row["id"] == "p1")
        self.assertEqual(p1["available_qty"], 4)
        self.assertEqual(p1["defective_qty"], 1)
        self.assertEqual(p1["actual_purchase_cost_paisa"], 6300)
        self.assertTrue(snapshot["defective_excluded_from_valuation"])

    def test_inventory_snapshot_rejects_balance_batch_mismatch(self):
        self.conn.execute(
            "UPDATE collective_inventory_balances SET available_qty=99 WHERE product_id='p1'"
        )
        self.conn.commit()
        with self.assertRaises(CollectiveInventoryError):
            inventory_snapshot(self.conn)

    def test_incoming_stock_posts_collective_batch_and_outbox_atomically(self):
        result = receive_stock(
            self.conn,
            invoice_number="FACTORY-NEW-001",
            invoice_date="2026-11-30",
            supplier_id=None,
            remarks="Collective receipt test",
            lines=[{"product_id": "p1", "quantity": "2.500", "unit_cost": "25.50"}],
        )
        self.assertEqual(result["line_count"], 1)
        self.assertEqual(result["total_paisa"], 6375)
        self.assertEqual(
            self.conn.execute(
                "SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'"
            ).fetchone()[0],
            6.5,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM collective_purchase_lines").fetchone()[0],
            2,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM collective_sync_outbox").fetchone()[0],
            4,
        )
        # New operations must not write investor-era purchase or inventory rows.
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM purchase_lines").fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM inventory_batches").fetchone()[0],
            2,
        )

    def test_duplicate_invoice_with_null_supplier_is_rejected_without_partial_write(self):
        args = dict(
            invoice_number="FACTORY-DUP-001",
            invoice_date="2026-11-30",
            supplier_id=None,
            lines=[{"product_id": "p1", "quantity": "1", "unit_cost": "10"}],
        )
        receive_stock(self.conn, **args)
        before_lines = self.conn.execute(
            "SELECT COUNT(*) FROM collective_purchase_lines"
        ).fetchone()[0]
        before_batches = self.conn.execute(
            "SELECT COUNT(*) FROM collective_inventory_batches"
        ).fetchone()[0]
        with self.assertRaisesRegex(ValueError, "already recorded"):
            receive_stock(self.conn, **args)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM collective_purchase_lines").fetchone()[0],
            before_lines,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM collective_inventory_batches").fetchone()[0],
            before_batches,
        )

    def test_duplicate_invoice_for_supplier_is_rejected(self):
        supplier_id = add_supplier(self.conn, name="Factory Test")
        args = dict(
            invoice_number="SUPPLIER-DUP-001",
            invoice_date="2026-11-30",
            supplier_id=supplier_id,
            lines=[{"product_id": "p1", "quantity": "1", "unit_cost": "10"}],
        )
        receive_stock(self.conn, **args)
        with self.assertRaisesRegex(ValueError, "already recorded"):
            receive_stock(self.conn, **args)

    def test_collective_fifo_stock_decrease_uses_oldest_batch(self):
        result = post_stock_adjustment(
            self.conn,
            product_id="p1",
            adjustment_type="DECREASE",
            quantity="2.5",
            reason="Physical count correction",
        )
        self.assertEqual(result["before_qty"], "4")
        self.assertEqual(result["after_qty"], "1.5")
        self.assertEqual(result["signed_stock_value_paisa"], -5000)
        first_batch = self.conn.execute(
            "SELECT remaining_quantity FROM collective_inventory_batches WHERE id='b1'"
        ).fetchone()[0]
        second_batch = self.conn.execute(
            "SELECT remaining_quantity FROM collective_inventory_batches WHERE id='b2'"
        ).fetchone()[0]
        self.assertEqual(first_batch, 0.5)
        self.assertEqual(second_batch, 1)
        consumption = self.conn.execute(
            """SELECT quantity_consumed,total_cost_paisa
               FROM collective_stock_adjustment_batch_consumptions"""
        ).fetchone()
        self.assertEqual(consumption["quantity_consumed"], 2.5)
        self.assertEqual(consumption["total_cost_paisa"], 5000)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM collective_stock_adjustments"
            ).fetchone()[0],
            2,
        )

    def test_collective_stock_increase_requires_manual_cost_and_creates_fifo_batch(self):
        with self.assertRaisesRegex(ValueError, "manual unit purchase cost"):
            post_stock_adjustment(
                self.conn, product_id="p1", adjustment_type="INCREASE",
                quantity="1", reason="Correction"
            )
        result = post_stock_adjustment(
            self.conn, product_id="p1", adjustment_type="INCREASE",
            quantity="1.25", unit_cost="4.50", reason="Physical count correction"
        )
        self.assertEqual(result["signed_stock_value_paisa"], 563)
        self.assertEqual(result["after_qty"], "5.25")
        batch = self.conn.execute(
            """SELECT original_quantity,remaining_quantity,unit_cost_paisa,batch_type
               FROM collective_inventory_batches
               WHERE stock_adjustment_id=?""",
            (result["id"],),
        ).fetchone()
        self.assertEqual(tuple(batch), (1.25, 1.25, 450, "ADJUSTMENT"))

    def test_stock_decrease_rejects_manual_cost_and_insufficient_quantity(self):
        with self.assertRaisesRegex(ValueError, "Leave the manual cost blank"):
            post_stock_adjustment(
                self.conn, product_id="p1", adjustment_type="DECREASE",
                quantity="1", unit_cost="10", reason="Correction"
            )
        with self.assertRaisesRegex(ValueError, "exceeds available stock"):
            post_stock_adjustment(
                self.conn, product_id="p1", adjustment_type="DECREASE",
                quantity="99", reason="Correction"
            )
        self.assertEqual(
            self.conn.execute(
                "SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'"
            ).fetchone()[0],
            4,
        )

    def test_distributor_create_update_and_deactivation(self):
        distributor_id = save_distributor(
            self.conn, name="Distributor One", mobile="03001234567",
            contact_person="Contact One", address="Karachi"
        )
        row = list_distributors(self.conn)[0]
        self.assertEqual(row["id"], distributor_id)
        self.assertEqual(row["mobile_number"], "03001234567")
        save_distributor(
            self.conn, distributor_id=distributor_id,
            name="Distributor One Updated", mobile="03007654321", active=False
        )
        self.assertEqual(list_distributors(self.conn), [])
        historical = list_distributors(self.conn, only_active=False)[0]
        self.assertEqual(historical["distributor_name"], "Distributor One Updated")
        self.assertEqual(historical["mobile_number"], "03007654321")

    def test_new_collective_events_do_not_enter_legacy_sync_queue(self):
        receive_stock(
            self.conn, invoice_number="SYNC-NEW-001", invoice_date="2026-11-30",
            supplier_id=None,
            lines=[{"product_id": "p1", "quantity": "1", "unit_cost": "10"}],
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0], 1
        )
        self.assertGreater(
            self.conn.execute("SELECT COUNT(*) FROM collective_sync_outbox").fetchone()[0],
            0,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
