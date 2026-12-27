from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.collective_inventory import connect_collective
from app.collective_sales import _require_sales_schema
from app.legacy_invoice_archive import _require_archive_schema
from app.collective_payments import (
    CollectivePaymentError,
    customer_groups,
    customer_invoices,
    customer_payment_history,
    invoice_payment_balance,
    payment_summary,
    post_payment,
    preview_receipt,
    reconcile_customer_payments,
)
from scripts.migrate_collective_202_to_203 import apply_schema_203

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


def _create_schema_203(conn: sqlite3.Connection) -> None:
    statements = _statements(DDL.read_text(encoding="utf-8"))
    order = ("CREATE TABLE", "CREATE INDEX", "CREATE UNIQUE INDEX", "CREATE TRIGGER", "CREATE VIEW")
    for prefix in order:
        for statement in statements:
            if statement.upper().startswith(prefix):
                conn.execute(statement)
    conn.execute("PRAGMA user_version=202")
    conn.execute(
        "INSERT INTO schema_migrations(version,version_name,applied_at,checksum_sha256) VALUES(202,?,?,?)",
        ("test-schema-202", "2026-11-30T00:00:00+00:00", "fixture"),
    )
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    apply_schema_203(conn, applied_at="2026-11-30T00:00:01+00:00")
    conn.commit()


class CollectivePaymentTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        _create_schema_203(self.conn)
        self._seed()

    def tearDown(self):
        self.conn.close()

    def _seed(self):
        now = "2026-11-30T00:00:00+00:00"
        self.conn.execute(
            """INSERT INTO customers
               (id,customer_name,shop_name,phone_number,address,is_active,created_at,updated_at)
               VALUES('c1','Customer One','Shop One','03000000001','Address One',1,?,?)""",
            (now, now),
        )
        self.conn.execute(
            """INSERT INTO customers
               (id,customer_name,shop_name,phone_number,address,is_active,created_at,updated_at)
               VALUES('c2','Customer Two','Shop Two','03000000002','Address Two',1,?,?)""",
            (now, now),
        )
        self.conn.execute(
            """INSERT INTO distributors
               (id,distributor_name,mobile_number,contact_person,address,is_active,
                registration_date,notes,created_at,updated_at)
               VALUES('d1','Distributor One','03009999999','Contact','Market',1,?,NULL,?,?)""",
            ("2026-11-01", now, now),
        )
        self._sale("s1", "INV-000101", "c1", 10000)
        self._sale("s2", "INV-000102", "c1", 15000)
        self._sale("s3", "INV-000103", "c2", 7000)
        self._sale("q1", "INV-000104", None, 9000, customer_name="Quick Customer")
        self._sale("q2", "INV-000105", None, 5000, customer_name="Quick Customer")
        self._sale("legacy", "INV-000001", "c1", 6000, legacy=True)
        self.conn.commit()

    def _sale(self, sale_id, invoice, customer_id, total, *, legacy=False, customer_name=None):
        now = "2026-11-30T00:00:00+00:00"
        attribution = "LEGACY_UNASSIGNED" if legacy else "ASSIGNED"
        distributor_id = None if legacy else "d1"
        distributor_name = None if legacy else "Distributor One"
        distributor_mobile = None if legacy else "03009999999"
        self.conn.execute(
            """INSERT INTO sales
               (id,invoice_number,sale_type,actual_sale_date,entry_timestamp,customer_id,
                customer_name_snapshot,customer_shop_snapshot,customer_phone_snapshot,
                subtotal_paisa,taxable_amount_paisa,grand_total_paisa,status,created_at,
                distributor_id,distributor_name_snapshot,distributor_mobile_snapshot,
                distributor_attribution_status)
               VALUES(?,?,'PRE_ORDER','2026-11-29',?,?,?, ?,?, ?,?,?, 'FINALIZED', ?,?,?,?,?)""",
            (sale_id, invoice, now, customer_id, customer_name or ("Customer One" if customer_id == "c1" else "Customer Two" if customer_id == "c2" else "Quick Customer"),
             "Shop One" if customer_id == "c1" else "Shop Two" if customer_id == "c2" else None,
             "03000000001" if customer_id == "c1" else "03000000002" if customer_id == "c2" else "03000000009",
             total, total, total, now, distributor_id, distributor_name, distributor_mobile, attribution),
        )
        self.conn.execute(
            """INSERT INTO collective_invoice_balances
               (sale_id,net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa,
                legacy_balance_row_count,updated_at)
               VALUES(?,?,0,?,1,?)""",
            (sale_id, total, total, now),
        )

    def _post(self, **overrides):
        args = dict(
            customer_key="S:c1",
            payment_date="2026-11-30",
            amount="60.00",
            payment_method="CASH",
            invoice_allocations=[{"sale_id": "s1", "amount": "60.00"}],
            idempotency_key="receipt-test-001",
        )
        args.update(overrides)
        return post_payment(self.conn, **args)

    def test_partial_payment_updates_collective_balance(self):
        result = self._post()
        self.assertEqual(result["amount_paisa"], 6000)
        balance = invoice_payment_balance(self.conn, "s1")
        self.assertEqual(balance["amount_paid_paisa"], 6000)
        self.assertEqual(balance["outstanding_amount_paisa"], 4000)
        self.assertTrue(reconcile_customer_payments(self.conn)["passed"])

    def test_one_receipt_can_be_allocated_across_multiple_invoices_for_same_customer(self):
        result = self._post(
            amount="200.00",
            invoice_allocations=[
                {"sale_id": "s1", "amount": "100.00"},
                {"sale_id": "s2", "amount": "100.00"},
            ],
        )
        self.assertEqual(result["invoice_count"], 2)
        self.assertEqual(invoice_payment_balance(self.conn, "s1")["outstanding_amount_paisa"], 0)
        self.assertEqual(invoice_payment_balance(self.conn, "s2")["outstanding_amount_paisa"], 5000)
        self.assertEqual(payment_summary(self.conn)["collected_paisa"], 20000)
        self.assertTrue(reconcile_customer_payments(self.conn)["passed"])

    def test_fully_paid_invoice_remains_in_customer_history(self):
        self._post(amount="100.00", invoice_allocations=[{"sale_id": "s1", "amount": "100.00"}])
        invoices = customer_invoices(self.conn, "S:c1", include_paid=True)
        self.assertIn("s1", [row["id"] for row in invoices])
        self.assertNotIn("s1", [row["id"] for row in customer_invoices(self.conn, "S:c1", include_paid=False)])

    def test_same_idempotency_key_and_same_request_returns_original_receipt(self):
        first = self._post()
        outbox_before = self.conn.execute("SELECT COUNT(*) FROM collective_sync_outbox").fetchone()[0]
        second = self._post()
        self.assertEqual(first["payment_id"], second["payment_id"])
        self.assertTrue(second["already_recorded"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM collective_customer_payments").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM collective_sync_outbox").fetchone()[0], outbox_before)

    def test_reusing_idempotency_key_with_different_request_is_rejected(self):
        self._post()
        with self.assertRaisesRegex(ValueError, "different payment details"):
            self._post(amount="50.00", invoice_allocations=[{"sale_id": "s1", "amount": "50.00"}])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM collective_customer_payments").fetchone()[0], 1)

    def test_overpayment_is_rejected_without_partial_write(self):
        with self.assertRaisesRegex(ValueError, "exceeds its outstanding amount"):
            self._post(amount="101.00", invoice_allocations=[{"sale_id": "s1", "amount": "101.00"}])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM collective_customer_payments").fetchone()[0], 0)
        self.assertEqual(invoice_payment_balance(self.conn, "s1")["amount_paid_paisa"], 0)

    def test_one_paisa_payment_is_stored_exactly(self):
        result = self._post(
            amount="0.01",
            invoice_allocations=[{"sale_id": "s1", "amount": "0.01"}],
            idempotency_key="one-paisa-receipt",
        )
        self.assertEqual(result["amount_paisa"], 1)
        self.assertEqual(invoice_payment_balance(self.conn, "s1")["amount_paid_paisa"], 1)

    def test_other_payment_method_requires_a_name(self):
        with self.assertRaisesRegex(ValueError, "Enter a name"):
            self._post(payment_method="OTHER")
        result = self._post(
            payment_method="OTHER", other_method_name="Bank Draft",
            idempotency_key="other-method-receipt",
        )
        self.assertEqual(result["payment_method"], "OTHER")

    def test_payment_must_be_fully_allocated_and_no_advance_is_allowed(self):
        with self.assertRaisesRegex(ValueError, "must equal the sum"):
            self._post(amount="70.00", invoice_allocations=[{"sale_id": "s1", "amount": "60.00"}])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM collective_customer_payments").fetchone()[0], 0)

    def test_duplicate_invoice_in_one_receipt_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "cannot appear twice"):
            self._post(
                amount="20.00",
                invoice_allocations=[
                    {"sale_id": "s1", "amount": "10.00"},
                    {"sale_id": "s1", "amount": "10.00"},
                ],
            )

    def test_cross_customer_invoice_allocation_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "same customer"):
            self._post(
                amount="130.00",
                invoice_allocations=[
                    {"sale_id": "s1", "amount": "60.00"},
                    {"sale_id": "s3", "amount": "70.00"},
                ],
            )
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM collective_customer_payments").fetchone()[0], 0)

    def test_quick_invoices_cannot_be_combined_by_shared_name(self):
        with self.assertRaisesRegex(ValueError, "same customer"):
            self._post(
                customer_key="Q:q1", amount="100.00",
                invoice_allocations=[
                    {"sale_id": "q1", "amount": "90.00"},
                    {"sale_id": "q2", "amount": "10.00"},
                ],
            )

    def test_historical_legacy_invoice_is_not_payable_in_collective_ledger(self):
        with self.assertRaisesRegex(ValueError, "read-only"):
            self._post(
                amount="10.00",
                invoice_allocations=[{"sale_id": "legacy", "amount": "10.00"}],
            )

    def test_invoice_cancellation_is_blocked_after_collective_payment(self):
        self._post()
        with self.assertRaisesRegex(sqlite3.IntegrityError, "collective customer payment"):
            self.conn.execute(
                """INSERT INTO invoice_cancellations(id,sale_id,cancellation_date,reason,created_at)
                   VALUES('cancel-1','s1','2026-11-30','test',?)""",
                ("2026-11-30T00:01:00+00:00",),
            )

    def test_payment_and_allocation_rows_are_immutable(self):
        result = self._post()
        with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
            self.conn.execute(
                "UPDATE collective_payment_invoice_allocations SET amount_allocated_paisa=1 WHERE payment_id=?",
                (result["payment_id"],),
            )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "cannot be deleted"):
            self.conn.execute("DELETE FROM collective_customer_payments WHERE id=?", (result["payment_id"],))

    def test_customer_groups_include_active_saved_customer_without_collective_invoice(self):
        now = "2026-11-30T00:00:00+00:00"
        self.conn.execute(
            """INSERT INTO customers
               (id,customer_name,shop_name,phone_number,address,is_active,created_at,updated_at)
               VALUES('c3','Customer Three','Shop Three','03000000003','Address Three',1,?,?)""",
            (now, now),
        )
        self.conn.commit()

        groups = customer_groups(self.conn, include_fully_paid=True)
        customer = next(row for row in groups if row["key"] == "S:c3")

        self.assertEqual(customer["customer"], "Shop Three")
        self.assertTrue(customer["saved"])
        self.assertEqual(customer["invoice_count"], 0)
        self.assertEqual(customer["outstanding_paisa"], 0)
        self.assertEqual(customer_invoices(self.conn, "S:c3"), [])

    def test_inactive_saved_customer_with_collective_invoice_remains_selectable(self):
        now = "2026-11-30T00:00:00+00:00"
        self.conn.execute(
            """INSERT INTO customers
               (id,customer_name,shop_name,phone_number,address,is_active,created_at,updated_at)
               VALUES('c4','Customer Four','Shop Four','03000000004','Address Four',0,?,?)""",
            (now, now),
        )
        self._sale("s4", "INV-000106", "c4", 12000)
        self.conn.commit()

        groups = customer_groups(self.conn, include_fully_paid=True)
        customer = next(row for row in groups if row["key"] == "S:c4")

        self.assertEqual(customer["invoice_count"], 1)
        self.assertEqual(customer["outstanding_paisa"], 12000)
        self.assertEqual([row["id"] for row in customer_invoices(self.conn, "S:c4")], ["s4"])

    def test_payment_history_and_customer_groups_use_only_assigned_collective_invoices(self):
        self._post()
        groups = customer_groups(self.conn)
        c1 = next(row for row in groups if row["key"] == "S:c1")
        self.assertEqual(c1["outstanding_paisa"], 19000)
        history = customer_payment_history(self.conn, "S:c1")
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["invoice_number"], "INV-000101")
        self.assertNotIn("legacy", [row["id"] for row in customer_invoices(self.conn, "S:c1")])

    def test_legacy_investor_payment_tables_are_not_modified(self):
        now = "2026-11-30T00:00:00+00:00"
        self.conn.execute(
            """INSERT INTO customer_payments
               (id,payment_date,amount_paisa,allocation_status,payment_method,created_at)
               VALUES('legacy-payment','2026-11-20',5000,'DRAFT','CASH',?)""",
            (now,),
        )
        self.conn.commit()
        before = self.conn.execute("SELECT COUNT(*) FROM customer_payments").fetchone()[0]
        self._post()
        after = self.conn.execute("SELECT COUNT(*) FROM customer_payments").fetchone()[0]
        self.assertEqual(before, after)

    def test_reconciliation_detects_manual_balance_corruption(self):
        self._post()
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute("UPDATE collective_invoice_balances SET outstanding_amount_paisa=3999 WHERE sale_id='s1'")
        self.conn.execute("PRAGMA ignore_check_constraints=OFF")
        result = reconcile_customer_payments(self.conn)
        self.assertFalse(result["passed"])
        self.assertTrue(any(issue["type"] == "INVOICE_BALANCE_MISMATCH" for issue in result["issues"]))

    def test_collective_sales_schema_guard_accepts_schema_203(self):
        _require_sales_schema(self.conn)

    def test_historical_invoice_archive_remains_readable_on_schema_203(self):
        _require_archive_schema(self.conn)

    def test_preview_is_read_only(self):
        before = self.conn.execute("SELECT COUNT(*) FROM collective_sync_outbox").fetchone()[0]
        plan = preview_receipt(
            self.conn, customer_key="S:c1", amount="25.00",
            invoice_allocations=[{"sale_id": "s1", "amount": "25.00"}],
        )
        self.assertEqual(plan["total_paisa"], 2500)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM collective_sync_outbox").fetchone()[0], before)


if __name__ == "__main__":
    unittest.main()
