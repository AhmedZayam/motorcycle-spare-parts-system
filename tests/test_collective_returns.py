from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.collective_inventory import (
    inventory_snapshot,
    receive_stock,
    save_distributor,
)
from app.collective_master import save_customer
from app.collective_sales import post_collective_sale
from app.collective_payments import post_payment
from app.collective_returns import (
    CollectiveReturnError,
    cancel_collective_unpaid_invoice,
    credit_note_history,
    issue_collective_credit_note,
    post_collective_sales_return,
    reconcile_collective_returns,
    return_history,
    returnable_sources,
)
from scripts.migrate_collective_203_to_204 import apply_schema_204, upgrade
from tests.test_collective_payments import _create_schema_203


class CollectiveReturnsTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        _create_schema_203(self.conn)
        self.conn.execute("BEGIN IMMEDIATE")
        apply_schema_204(self.conn, applied_at="2026-11-30T00:00:02+00:00")
        self.conn.commit()
        self._seed_sale()

    def tearDown(self):
        self.conn.close()

    def _seed_sale(self):
        now = "2026-11-30T00:00:00+00:00"
        self.conn.execute(
            """INSERT INTO products
               (id,sku,product_name,unit_name,default_selling_price_paisa,
                minimum_stock_qty,is_active,created_at,updated_at)
               VALUES('p1','SKU-1','Brake Shoe','pair',2000,1,1,?,?)""",
            (now, now),
        )
        self.conn.commit()
        self.customer_id = save_customer(
            self.conn, name="Customer One", shop="Workshop One",
            phone="03000000001", address="Test Address",
        )
        self.distributor_id = save_distributor(
            self.conn, name="Distributor One", mobile="03000000002",
        )
        receive_stock(
            self.conn,
            invoice_number="FACTORY-001",
            invoice_date="2026-11-29",
            supplier_id=None,
            lines=[{"product_id": "p1", "quantity": "10", "unit_cost": "5.00"}],
        )
        result = post_collective_sale(
            self.conn,
            sale_type="PRE_ORDER",
            actual_sale_date="2026-11-30",
            lines=[{
                "product_id": "p1",
                "quantity": "4",
                "unit_price": "20.00",
                "discounted_price": "20.00",
            }],
            distributor_id=self.distributor_id,
            customer_id=self.customer_id,
            customer_name="Customer One",
            customer_shop="Workshop One",
        )
        self.sale_id = result["sale_id"]
        self.invoice_number = result["invoice_number"]
        self.sale_item_id = self.conn.execute(
            "SELECT id FROM sale_items WHERE sale_id=?", (self.sale_id,)
        ).fetchone()[0]
        self.batch_id = self.conn.execute(
            "SELECT inventory_batch_id FROM collective_fifo_consumptions WHERE sale_item_id=?",
            (self.sale_item_id,),
        ).fetchone()[0]
        self.customer_key = "S:" + self.customer_id

    def _post_return(self, quantity="1", condition="GOOD_RESELLABLE", key="return-001"):
        return post_collective_sales_return(
            self.conn,
            sale_id=self.sale_id,
            return_date="2026-11-30",
            lines=[{
                "sale_item_id": self.sale_item_id,
                "source_batch_id": self.batch_id,
                "quantity": quantity,
                "condition": condition,
            }],
            reason="Customer returned product",
            idempotency_key=key,
        )

    def test_good_return_restores_original_fifo_batch_and_keeps_receivable_unchanged(self):
        before_stock = self.conn.execute(
            "SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'"
        ).fetchone()[0]
        before_due = self.conn.execute(
            "SELECT outstanding_amount_paisa FROM collective_invoice_balances WHERE sale_id=?",
            (self.sale_id,),
        ).fetchone()[0]
        before_legacy_lines = self.conn.execute(
            "SELECT COUNT(*) FROM sales_return_lines"
        ).fetchone()[0]
        before_legacy_batches = self.conn.execute(
            "SELECT COUNT(*) FROM inventory_batches"
        ).fetchone()[0]

        result = self._post_return("1", "GOOD_RESELLABLE")

        after_stock = self.conn.execute(
            "SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'"
        ).fetchone()[0]
        after_due = self.conn.execute(
            "SELECT outstanding_amount_paisa FROM collective_invoice_balances WHERE sale_id=?",
            (self.sale_id,),
        ).fetchone()[0]
        batch = self.conn.execute(
            "SELECT remaining_quantity FROM collective_inventory_batches WHERE id=?",
            (self.batch_id,),
        ).fetchone()[0]

        self.assertEqual(result["line_count"], 1)
        self.assertEqual(after_stock, before_stock + 1)
        self.assertEqual(batch, 7)
        self.assertEqual(after_due, before_due)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM sales_return_lines").fetchone()[0],
            before_legacy_lines,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM inventory_batches").fetchone()[0],
            before_legacy_batches,
        )
        self.assertEqual(returnable_sources(self.conn, self.sale_id)[0]["returnable_quantity"], 3)
        self.assertEqual(reconcile_collective_returns(self.conn)["status"], "PASS")

    def test_defective_return_increases_defective_only(self):
        before = self.conn.execute(
            "SELECT available_qty,defective_qty FROM collective_inventory_balances WHERE product_id='p1'"
        ).fetchone()
        self._post_return("1", "DEFECTIVE")
        after = self.conn.execute(
            "SELECT available_qty,defective_qty FROM collective_inventory_balances WHERE product_id='p1'"
        ).fetchone()
        self.assertEqual(after["available_qty"], before["available_qty"])
        self.assertEqual(after["defective_qty"], before["defective_qty"] + 1)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM collective_inventory_batches WHERE batch_type='RETURN'"
            ).fetchone()[0],
            0,
        )

    def test_over_return_rolls_back_header_lines_and_stock(self):
        before_headers = self.conn.execute("SELECT COUNT(*) FROM sales_returns").fetchone()[0]
        before_lines = self.conn.execute(
            "SELECT COUNT(*) FROM collective_sales_return_lines"
        ).fetchone()[0]
        before_stock = self.conn.execute(
            "SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'"
        ).fetchone()[0]
        with self.assertRaisesRegex(ValueError, "Over-return"):
            self._post_return("5", "GOOD_RESELLABLE")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sales_returns").fetchone()[0], before_headers)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM collective_sales_return_lines").fetchone()[0],
            before_lines,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'"
            ).fetchone()[0],
            before_stock,
        )

    def test_duplicate_return_request_key_is_rejected(self):
        self._post_return("1", "DEFECTIVE", "same-key")
        with self.assertRaisesRegex(ValueError, "already been used"):
            self._post_return("1", "DEFECTIVE", "same-key")
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM collective_sales_return_lines").fetchone()[0],
            1,
        )

    def test_manual_return_requires_customer_verification(self):
        args = dict(
            sale_id=None,
            return_date="2026-11-30",
            lines=[{
                "product_id": "p1", "quantity": "2",
                "condition": "GOOD_RESELLABLE", "manual_unit_cost": "4.25",
            }],
            customer_name="Walk-in Customer",
            reason="Unmatched manual return",
        )
        with self.assertRaisesRegex(ValueError, "explicit verification"):
            post_collective_sales_return(self.conn, **args)
        result = post_collective_sales_return(
            self.conn, **args, manual_confirmed=True, idempotency_key="manual-001"
        )
        batch = self.conn.execute(
            """SELECT original_quantity,remaining_quantity,unit_cost_paisa,batch_type
               FROM collective_inventory_batches WHERE sales_return_line_id=(
                 SELECT id FROM collective_sales_return_lines WHERE sales_return_id=?
               )""",
            (result["id"],),
        ).fetchone()
        self.assertEqual(tuple(batch), (2, 2, 425, "RETURN"))
        self.assertEqual(
            self.conn.execute(
                "SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'"
            ).fetchone()[0],
            8,
        )

    def test_manual_defective_return_does_not_create_available_fifo_batch(self):
        before = self.conn.execute(
            "SELECT available_qty,defective_qty FROM collective_inventory_balances WHERE product_id='p1'"
        ).fetchone()
        post_collective_sales_return(
            self.conn,
            sale_id=None,
            return_date="2026-11-30",
            lines=[{
                "product_id": "p1", "quantity": "1.5",
                "condition": "DEFECTIVE", "manual_unit_cost": "4.25",
            }],
            customer_name="Walk-in Customer",
            reason="Manual defective return",
            manual_confirmed=True,
        )
        after = self.conn.execute(
            "SELECT available_qty,defective_qty FROM collective_inventory_balances WHERE product_id='p1'"
        ).fetchone()
        self.assertEqual(after["available_qty"], before["available_qty"])
        self.assertEqual(after["defective_qty"], before["defective_qty"] + 1.5)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM collective_inventory_batches WHERE batch_type='RETURN'"
            ).fetchone()[0],
            0,
        )

    def test_credit_note_does_not_change_stock_or_receivable(self):
        before_stock = self.conn.execute(
            "SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'"
        ).fetchone()[0]
        before_balance = tuple(self.conn.execute(
            """SELECT net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa
               FROM collective_invoice_balances WHERE sale_id=?""",
            (self.sale_id,),
        ).fetchone())
        before_legacy_lines = self.conn.execute(
            "SELECT COUNT(*) FROM credit_note_lines"
        ).fetchone()[0]
        result = issue_collective_credit_note(
            self.conn,
            sale_id=self.sale_id,
            issue_date="2026-11-30",
            sale_item_id=self.sale_item_id,
            amount="20.00",
            reason="Price correction authorized separately",
        )
        after_stock = self.conn.execute(
            "SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'"
        ).fetchone()[0]
        after_balance = tuple(self.conn.execute(
            """SELECT net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa
               FROM collective_invoice_balances WHERE sale_id=?""",
            (self.sale_id,),
        ).fetchone())
        self.assertEqual(result["amount_paisa"], 2000)
        self.assertEqual(after_stock, before_stock)
        self.assertEqual(after_balance, before_balance)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM credit_note_lines").fetchone()[0],
            before_legacy_lines,
        )
        self.assertEqual(len(credit_note_history(self.conn)), 1)
        self.assertEqual(reconcile_collective_returns(self.conn)["status"], "PASS")

    def test_credit_note_cannot_exceed_remaining_invoice_line_revenue(self):
        with self.assertRaisesRegex(ValueError, "exceeds the remaining"):
            issue_collective_credit_note(
                self.conn,
                sale_id=self.sale_id,
                issue_date="2026-11-30",
                sale_item_id=self.sale_item_id,
                amount="81.00",
                reason="Too large",
            )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM credit_notes").fetchone()[0],
            0,
        )

    def test_credit_note_can_link_one_physical_return_line_only_once(self):
        result = self._post_return("1", "GOOD_RESELLABLE")
        return_line_id = self.conn.execute(
            "SELECT id FROM collective_sales_return_lines WHERE sales_return_id=?",
            (result["id"],),
        ).fetchone()[0]
        issue_collective_credit_note(
            self.conn,
            sale_id=self.sale_id,
            issue_date="2026-11-30",
            sale_item_id=self.sale_item_id,
            amount="5.00",
            reason="Credit for returned item",
            sales_return_line_id=return_line_id,
        )
        with self.assertRaisesRegex(ValueError, "already been linked"):
            issue_collective_credit_note(
                self.conn,
                sale_id=self.sale_id,
                issue_date="2026-11-30",
                sale_item_id=self.sale_item_id,
                amount="1.00",
                reason="Duplicate linked credit",
                sales_return_line_id=return_line_id,
            )

    def test_unpaid_invoice_cancellation_restores_fifo_and_zeroes_balance(self):
        before = self.conn.execute(
            "SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'"
        ).fetchone()[0]
        result = cancel_collective_unpaid_invoice(
            self.conn,
            sale_id=self.sale_id,
            cancellation_date="2026-11-30",
            reason="Order cancelled before payment",
        )
        after = self.conn.execute(
            "SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'"
        ).fetchone()[0]
        sale_status = self.conn.execute(
            "SELECT status FROM sales WHERE id=?", (self.sale_id,)
        ).fetchone()[0]
        balance = tuple(self.conn.execute(
            """SELECT net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa
               FROM collective_invoice_balances WHERE sale_id=?""",
            (self.sale_id,),
        ).fetchone())
        self.assertEqual(result["status"], "CANCELLED")
        self.assertEqual(sale_status, "CANCELLED")
        self.assertEqual(after, before + 4)
        self.assertEqual(balance, (0, 0, 0))
        self.assertEqual(inventory_snapshot(self.conn)["products"][0]["available_qty"], 10)

    def test_invoice_cancellation_is_blocked_after_collective_payment(self):
        post_payment(
            self.conn,
            customer_key=self.customer_key,
            payment_date="2026-11-30",
            amount="1.00",
            payment_method="CASH",
            invoice_allocations=[{"sale_id": self.sale_id, "amount": "1.00"}],
            idempotency_key="payment-before-cancel",
        )
        with self.assertRaisesRegex(ValueError, "payment"):
            cancel_collective_unpaid_invoice(
                self.conn, sale_id=self.sale_id,
                cancellation_date="2026-11-30", reason="Attempt after payment",
            )

    def test_invoice_cancellation_is_blocked_after_physical_return(self):
        self._post_return("1", "DEFECTIVE")
        with self.assertRaisesRegex(ValueError, "physical return"):
            cancel_collective_unpaid_invoice(
                self.conn, sale_id=self.sale_id,
                cancellation_date="2026-11-30", reason="Attempt after return",
            )

    def test_invoice_cancellation_is_blocked_after_credit_note(self):
        issue_collective_credit_note(
            self.conn,
            sale_id=self.sale_id,
            issue_date="2026-11-30",
            sale_item_id=self.sale_item_id,
            amount="1.00",
            reason="Credit before cancellation",
        )
        with self.assertRaisesRegex(ValueError, "credit note"):
            cancel_collective_unpaid_invoice(
                self.conn, sale_id=self.sale_id,
                cancellation_date="2026-11-30", reason="Attempt after credit",
            )

    def test_collective_return_and_credit_lines_are_immutable(self):
        result = self._post_return("1", "DEFECTIVE")
        line_id = self.conn.execute(
            "SELECT id FROM collective_sales_return_lines WHERE sales_return_id=?",
            (result["id"],),
        ).fetchone()[0]
        with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
            self.conn.execute(
                "UPDATE collective_sales_return_lines SET quantity_returned=2 WHERE id=?",
                (line_id,),
            )
        self.conn.rollback()
        issue_collective_credit_note(
            self.conn, sale_id=self.sale_id, issue_date="2026-11-30",
            sale_item_id=self.sale_item_id, amount="1.00", reason="Credit",
        )
        credit_line_id = self.conn.execute(
            "SELECT id FROM collective_credit_note_lines LIMIT 1"
        ).fetchone()[0]
        with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
            self.conn.execute(
                "UPDATE collective_credit_note_lines SET amount_paisa=2 WHERE id=?",
                (credit_line_id,),
            )
        self.conn.rollback()


class CollectiveReturnsMigrationTests(unittest.TestCase):
    def test_schema_204_migration_preserves_source_and_business_rows(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "shop_collective_v203.db"
            output = root / "shop_collective_v204.db"
            backup = root / "pre_204_backup.db"
            report = root / "migration_report.json"

            conn = sqlite3.connect(source)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            _create_schema_203(conn)
            conn.executemany(
                """INSERT INTO collective_migration_reconciliation
                   (check_name,source_value,candidate_value,passed,details)
                   VALUES(?,?,?,?,?)""",
                [
                    (f"check-{index:02d}", "1", "1", 1, "test")
                    for index in range(28)
                ],
            )
            conn.commit()
            conn.close()

            import hashlib
            source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
            result = upgrade(source, output, backup, report)
            self.assertEqual(result["candidate_schema"], 204)
            self.assertTrue(result["source_unchanged"])
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), source_hash)
            self.assertTrue(backup.is_file())
            self.assertTrue(report.is_file())

            migrated = sqlite3.connect(output)
            try:
                self.assertEqual(migrated.execute("PRAGMA user_version").fetchone()[0], 204)
                self.assertEqual(migrated.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(migrated.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(
                    migrated.execute("SELECT COUNT(*) FROM schema_migrations WHERE version=204").fetchone()[0],
                    1,
                )
                self.assertEqual(
                    migrated.execute("SELECT COUNT(*) FROM collective_sales_return_lines").fetchone()[0],
                    0,
                )
                self.assertEqual(
                    migrated.execute("SELECT COUNT(*) FROM collective_credit_note_lines").fetchone()[0],
                    0,
                )
            finally:
                migrated.close()

    def test_migration_refuses_existing_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source.db"
            output = root / "existing.db"
            conn = sqlite3.connect(source)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            _create_schema_203(conn)
            conn.executemany(
                """INSERT INTO collective_migration_reconciliation
                   (check_name,source_value,candidate_value,passed,details)
                   VALUES(?,?,?,?,?)""",
                [(f"check-{i}", "1", "1", 1, None) for i in range(28)],
            )
            conn.commit()
            conn.close()
            output.write_bytes(b"do not overwrite")
            with self.assertRaises(FileExistsError):
                upgrade(source, output)
            self.assertEqual(output.read_bytes(), b"do not overwrite")

    def test_apply_schema_204_requires_schema_203(self):
        conn = sqlite3.connect(":memory:")
        try:
            with self.assertRaisesRegex(RuntimeError, "requires schema 203"):
                apply_schema_204(conn)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
