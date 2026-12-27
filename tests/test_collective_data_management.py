from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.auth import create_initial_account
from app.backup_service import BackupManager
from app.collective_data_management import (
    DataManagementError,
    _dependency_closure,
    build_deletion_candidate,
    plan_deletion,
    verify_application_password,
)
from scripts.migrate_collective_202_to_203 import apply_schema_203
from scripts.migrate_collective_203_to_204 import apply_schema_204

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_202 = ROOT / "tests" / "fixtures" / "schema_202_ddl.sql"
NOW = "2026-11-30T00:00:00+00:00"


def _statements(source: str) -> list[str]:
    pending: list[str] = []
    result: list[str] = []
    for line in source.splitlines(True):
        pending.append(line)
        candidate = "".join(pending)
        if sqlite3.complete_statement(candidate):
            statement = candidate.strip()
            pending.clear()
            if statement and not statement.startswith("--"):
                result.append(statement)
    if "".join(pending).strip():
        raise AssertionError("Incomplete SQL statement in schema fixture.")
    return result


class _TestProtector:
    def protect(self, value: bytes) -> bytes:
        return value[::-1]

    def unprotect(self, value: bytes) -> bytes:
        return value[::-1]


class CollectiveDataManagementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.database = self.root / "shop_collective_candidate_v204.db"
        self.conn = self._create_database(self.database)
        self.backup_manager = BackupManager(
            db_path=self.database,
            protector=_TestProtector(),
            schema_version=204,
            required_tables={
                "products", "motorcycle_models", "product_compatibility", "sales",
                "sale_items", "collective_inventory_batches", "collective_inventory_balances",
                "collective_fifo_consumptions", "collective_sale_item_financials",
                "collective_sales_return_lines", "collective_credit_note_lines",
                "collective_customer_payments", "collective_payment_invoice_allocations",
                "collective_invoice_balances", "collective_stock_adjustments",
                "collective_stock_adjustment_batch_consumptions", "shop_user", "company_settings",
                "schema_migrations", "collective_migration_reconciliation", "backup_records",
                "activity_logs", "collective_sync_outbox", "collective_sync_state",
            },
        )
        self.backup_manager.setup()

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()

    def _create_database(self, path: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        statements = _statements(SCHEMA_202.read_text(encoding="utf-8"))
        for prefix in ("CREATE TABLE", "CREATE INDEX", "CREATE UNIQUE INDEX", "CREATE TRIGGER", "CREATE VIEW"):
            for statement in statements:
                if statement.upper().startswith(prefix):
                    conn.execute(statement)
        conn.execute("PRAGMA user_version=202")
        conn.execute(
            """INSERT INTO schema_migrations(version,version_name,applied_at,checksum_sha256)
               VALUES(202,'test-schema-202',?,?)""",
            (NOW, "fixture"),
        )
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        apply_schema_203(conn, applied_at="2026-11-30T00:00:01+00:00")
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        apply_schema_204(conn, applied_at="2026-11-30T00:00:02+00:00")
        conn.commit()

        for index in range(28):
            conn.execute(
                """INSERT INTO collective_migration_reconciliation
                   (check_name,source_value,candidate_value,passed,details)
                   VALUES(?,?,?,?,?)""",
                (f"check_{index:02d}", "1", "1", 1, "test fixture"),
            )
        conn.execute(
            """INSERT INTO collective_migration_metadata
               (id,migration_name,source_schema_version,target_schema_version,
                source_sha256,source_backup_path,source_backup_sha256,created_at)
               VALUES(1,'test-migration',101,201,?,?,?,?)""",
            ("a" * 64, "/tmp/source.db", "b" * 64, NOW),
        )

        conn.execute(
            """INSERT INTO products
               (id,sku,product_name,unit_name,default_selling_price_paisa,
                minimum_stock_qty,is_active,created_at,updated_at)
               VALUES('p1','SKU1','Part One','pcs',1000,0,1,?,?)""",
            (NOW, NOW),
        )
        conn.execute(
            "INSERT INTO motorcycle_models(id,make_name,model_name,model_year) VALUES('m1','Honda','CD70','2024')"
        )
        conn.execute(
            "INSERT INTO product_compatibility(product_id,motorcycle_model_id,notes) VALUES('p1','m1','test')"
        )
        conn.execute(
            """INSERT INTO customers
               (id,customer_name,shop_name,phone_number,address,is_active,created_at,updated_at)
               VALUES('c1','Customer One','Shop One','03000000001','Address 1',1,?,?)""",
            (NOW, NOW),
        )
        conn.execute(
            """INSERT INTO distributors
               (id,distributor_name,mobile_number,contact_person,address,is_active,
                registration_date,notes,created_at,updated_at)
               VALUES('d1','Distributor One','03009999999','Contact','Market',1,'2026-11-01',NULL,?,?)""",
            (NOW, NOW),
        )
        conn.execute(
            """INSERT INTO company_settings
               (id,business_name,currency_code,currency_symbol,tax_enabled,tax_percentage,updated_at)
               VALUES(1,'Test Shop','PKR','Rs.',0,0,?)""",
            (NOW,),
        )
        conn.execute("INSERT INTO expense_categories(id,category_name,is_active) VALUES('e1','General',1)")
        conn.commit()
        create_initial_account(conn, "owner", "VeryStrongPass123!")

        conn.execute(
            """INSERT INTO collective_inventory_batches
               (id,purchase_line_id,stock_adjustment_id,sales_return_line_id,product_id,batch_type,
                original_quantity,remaining_quantity,unit_cost_paisa,received_at,source_reference,legacy_inventory_batch_id)
               VALUES('b1',NULL,NULL,NULL,'p1','PURCHASE',10,10,500,?,'PO-1',NULL)""",
            (NOW,),
        )
        self._insert_sale(conn, sale_id="s1", sale_item_id="si1", customer_id="c1",
                          invoice_number="INV-1", entry_time=NOW, quantity=1, batch_consumption_id="fc1")
        conn.execute("INSERT INTO collective_sync_state(id,protocol_version,sync_status) VALUES(1,2,'IDLE')")
        conn.execute("INSERT INTO sync_state(id,sync_status) VALUES(1,'IDLE')")
        conn.commit()
        return conn

    def _insert_sale(self, conn, *, sale_id, sale_item_id, customer_id, invoice_number,
                     entry_time, quantity=1, batch_consumption_id=None, batch_id="b1",
                     batch_unit_cost=500, distributor_id="d1", distributor_name="Distributor One",
                     distributor_mobile="03009999999", distributor_contact="Contact", distributor_address="Market"):
        amount = int(quantity * 10000)
        conn.execute(
            """INSERT INTO sales
               (id,invoice_number,sale_type,actual_sale_date,entry_timestamp,customer_id,
                customer_name_snapshot,customer_shop_snapshot,customer_phone_snapshot,customer_address_snapshot,
                subtotal_paisa,item_discount_total_paisa,invoice_discount_total_paisa,taxable_amount_paisa,
                tax_percentage,tax_amount_paisa,grand_total_paisa,status,remarks,created_at,
                distributor_id,distributor_name_snapshot,distributor_mobile_snapshot,
                distributor_contact_person_snapshot,distributor_address_snapshot,distributor_attribution_status)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'DRAFT',NULL,?,?,?,?,?,?,'ASSIGNED')""",
            (sale_id, invoice_number, "PRE_ORDER", "2026-11-29", entry_time, customer_id,
             "Customer", "Shop", "03000000001", "Address", amount, 0, 0, amount,
             0, 0, amount, entry_time, "d1", "Distributor One", "03009999999", "Contact", "Market"),
        )
        conn.execute(
            """INSERT INTO sale_items
               (id,sale_id,product_id,motorcycle_model_id,product_name_snapshot,sku_snapshot,
                snapshot_quality,motorcycle_make_snapshot,motorcycle_model_snapshot,motorcycle_year_snapshot,
                quantity,unit_name_snapshot,selling_price_per_unit_paisa,gross_amount_paisa,
                item_discount_amount_paisa,line_net_before_invoice_discount_paisa,created_at)
               VALUES(?,?, 'p1','m1','Part One','SKU1','CAPTURED_AT_SALE','Honda','CD70','2024',
                      ?,'pcs',10000,?,0,?,?)""",
            (sale_item_id, sale_id, quantity, amount, amount, entry_time),
        )
        conn.execute(
            """INSERT INTO collective_sale_item_financials
               (sale_item_id,allocated_invoice_discount_paisa,net_sales_revenue_paisa,
                fifo_cogs_paisa,legacy_allocation_count,created_at)
               VALUES(?,0,?, ?,0,?)""",
            (sale_item_id, amount, int(quantity * batch_unit_cost), entry_time),
        )
        conn.execute(
            """INSERT INTO collective_fifo_consumptions
               (id,sale_item_id,inventory_batch_id,quantity_consumed,unit_cost_paisa,total_cost_paisa)
               VALUES(?,?,?,?,?,?)""",
            (batch_consumption_id or f"fc-{sale_id}", sale_item_id, batch_id, quantity,
             batch_unit_cost, int(quantity * batch_unit_cost)),
        )
        current_remaining = conn.execute(
            "SELECT remaining_quantity FROM collective_inventory_batches WHERE id=?", (batch_id,)
        ).fetchone()[0]
        new_remaining = current_remaining - quantity
        conn.execute("UPDATE collective_inventory_batches SET remaining_quantity=? WHERE id=?", (new_remaining, batch_id))
        available_total = conn.execute(
            "SELECT COALESCE(SUM(remaining_quantity),0) FROM collective_inventory_batches WHERE product_id='p1'"
        ).fetchone()[0]
        conn.execute(
            """INSERT INTO collective_inventory_balances
               (product_id,available_qty,defective_qty,updated_at) VALUES('p1',?,0,?)
               ON CONFLICT(product_id) DO UPDATE SET available_qty=excluded.available_qty,updated_at=excluded.updated_at""",
            (available_total, entry_time),
        )
        conn.execute("UPDATE sales SET status='FINALIZED' WHERE id=?", (sale_id,))
        conn.execute(
            """INSERT INTO collective_invoice_balances
               (sale_id,net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa,
                legacy_balance_row_count,updated_at)
               VALUES(?,?,0,?,1,?)""",
            (sale_id, amount, amount, entry_time),
        )

    def _insert_return(self, *, return_id="r1", line_id="rl1", sale_id="s1", created_at="2026-11-30T01:00:00+00:00"):
        self.conn.execute(
            """INSERT INTO sales_returns
               (id,return_reference,idempotency_key,original_sale_id,customer_name_snapshot,
                customer_phone_snapshot,return_date,return_reason,remarks,created_at)
               VALUES(?,?,?,?,'Customer','03000000001','2026-11-30','Test return',NULL,?)""",
            (return_id, f"RET-{return_id}", f"idem-{return_id}", sale_id, created_at),
        )
        self.conn.execute(
            """INSERT INTO collective_sales_return_lines
               (id,sales_return_id,sale_item_id,product_id,quantity_returned,product_condition,
                cost_source_batch_id,restored_batch_id,unit_cost_paisa,returned_cost_paisa,cost_trace_status,created_at)
               VALUES(?,?,?,'p1',1,'GOOD_RESELLABLE','b1','b1',500,500,'SOURCE_BATCH',?)""",
            (line_id, return_id, "si1", created_at),
        )
        current = self.conn.execute("SELECT remaining_quantity FROM collective_inventory_batches WHERE id='b1'").fetchone()[0]
        self.conn.execute("UPDATE collective_inventory_batches SET remaining_quantity=? WHERE id='b1'", (current + 1,))
        self.conn.execute("UPDATE collective_inventory_balances SET available_qty=? WHERE product_id='p1'", (current + 1,))
        self.conn.commit()

    def _candidate(self, categories=(), *, full_reset=False, complete_erasure=False, expected_plan=None):
        return build_deletion_candidate(
            self.conn,
            backup_manager=self.backup_manager,
            categories=categories,
            full_reset=full_reset,
            complete_erasure=complete_erasure,
            expected_plan=expected_plan,
        )

    def test_password_reverification_uses_existing_application_account(self):
        self.assertTrue(verify_application_password(self.conn, "owner", "VeryStrongPass123!"))
        self.assertFalse(verify_application_password(self.conn, "owner", "wrong-password"))

    def test_customer_deletion_includes_linked_invoice_and_restores_fifo_stock(self):
        plan = plan_deletion(self.conn, ["customers"])
        self.assertEqual(plan.delete_rows["sales"], frozenset({("s1",)}))
        self.assertEqual(plan.delete_rows["sale_items"], frozenset({("si1",)}))
        result = self._candidate(["customers"])
        candidate = sqlite3.connect(result["candidate_path"])
        try:
            self.assertEqual(candidate.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 0)
            self.assertEqual(candidate.execute("SELECT COUNT(*) FROM customers").fetchone()[0], 0)
            self.assertEqual(candidate.execute("SELECT remaining_quantity FROM collective_inventory_batches WHERE id='b1'").fetchone()[0], 10)
            self.assertEqual(candidate.execute("SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'").fetchone()[0], 10)
            self.assertEqual(candidate.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(candidate.execute("PRAGMA foreign_key_check").fetchall(), [])
        finally:
            candidate.close()
        # Candidate generation must not mutate the active database.
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 1)

    def test_return_deletion_includes_later_sales_that_consumed_returned_stock(self):
        self._insert_return()
        self.conn.execute(
            """INSERT INTO distributors
               (id,distributor_name,mobile_number,contact_person,address,is_active,registration_date,notes,created_at,updated_at)
               VALUES('d2','Distributor Two','03008888888','Contact 2','Market 2',1,'2026-11-01',NULL,?,?)""",
            ("2026-11-30T02:00:00+00:00", "2026-11-30T02:00:00+00:00"),
        )
        self._insert_sale(self.conn, sale_id="s2", sale_item_id="si2", customer_id="c1",
                          invoice_number="INV-2", entry_time="2026-11-30T02:00:00+00:00",
                          quantity=1, batch_consumption_id="fc2", distributor_id="d2",
                          distributor_name="Distributor Two", distributor_mobile="03008888888",
                          distributor_contact="Contact 2", distributor_address="Market 2")
        self.conn.commit()
        plan = plan_deletion(self.conn, ["returns_credit_notes"])
        self.assertEqual(plan.delete_rows["sales"], frozenset({("s2",)}))
        result = self._candidate(["returns_credit_notes"])
        candidate = sqlite3.connect(result["candidate_path"])
        try:
            self.assertEqual(candidate.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 1)
            self.assertEqual(candidate.execute("SELECT id FROM sales").fetchone()[0], "s1")
            self.assertEqual(candidate.execute("SELECT COUNT(*) FROM sales_returns").fetchone()[0], 0)
            self.assertEqual(candidate.execute("SELECT remaining_quantity FROM collective_inventory_batches WHERE id='b1'").fetchone()[0], 9)
            self.assertEqual(candidate.execute("SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'").fetchone()[0], 9)
        finally:
            candidate.close()

    def test_sales_deletion_removes_returns_and_restores_original_stock(self):
        self._insert_return()
        plan = plan_deletion(self.conn, ["sales"])
        self.assertIn("sales_returns", plan.delete_rows)
        result = self._candidate(["sales"])
        candidate = sqlite3.connect(result["candidate_path"])
        try:
            self.assertEqual(candidate.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 0)
            self.assertEqual(candidate.execute("SELECT COUNT(*) FROM sales_returns").fetchone()[0], 0)
            self.assertEqual(candidate.execute("SELECT remaining_quantity FROM collective_inventory_batches WHERE id='b1'").fetchone()[0], 10)
        finally:
            candidate.close()

    def test_shared_payment_dependency_closure_expands_to_all_allocated_invoices(self):
        self.conn.execute(
            """INSERT INTO distributors
               (id,distributor_name,mobile_number,contact_person,address,is_active,registration_date,notes,created_at,updated_at)
               VALUES('d2','Distributor Two','03008888888','Contact 2','Market 2',1,'2026-11-01',NULL,?,?)""",
            ("2026-11-30T02:00:00+00:00", "2026-11-30T02:00:00+00:00"),
        )
        self._insert_sale(self.conn, sale_id="s2", sale_item_id="si2", customer_id="c1",
                          invoice_number="INV-2", entry_time="2026-11-30T02:00:00+00:00",
                          quantity=1, batch_consumption_id="fc2", distributor_id="d2",
                          distributor_name="Distributor Two", distributor_mobile="03008888888",
                          distributor_contact="Contact 2", distributor_address="Market 2")
        payment_time = "2026-11-30T03:00:00+00:00"
        self.conn.execute(
            """INSERT INTO collective_customer_payments
               (id,idempotency_key,payment_date,amount_paisa,allocation_status,payment_method,
                request_fingerprint,created_at)
               VALUES('pay1','idem-pay1','2026-11-30',2000,'DRAFT','CASH','fingerprint-pay1',?)""",
            (payment_time,),
        )
        self.conn.execute(
            """INSERT INTO collective_payment_invoice_allocations
               (id,payment_id,sale_id,amount_allocated_paisa,created_at)
               VALUES('pa1','pay1','s1',1000,?),('pa2','pay1','s2',1000,?)""",
            (payment_time, payment_time),
        )
        self.conn.execute("UPDATE collective_customer_payments SET allocation_status='ALLOCATED' WHERE id='pay1'")
        self.conn.execute("UPDATE collective_invoice_balances SET amount_paid_paisa=1000,outstanding_amount_paisa=9000 WHERE sale_id IN ('s1','s2')")
        self.conn.commit()

        closure = _dependency_closure(self.conn, {"sales": [("s1",)]})
        self.assertEqual(closure["sales"], frozenset({("s1",), ("s2",)}))
        self.assertEqual(closure["collective_customer_payments"], frozenset({("pay1",)}))
        self.assertEqual(closure["collective_payment_invoice_allocations"], frozenset({("pa1",), ("pa2",)}))

    def test_stock_adjustment_deletion_includes_sales_using_its_increase_batch(self):
        self.conn.execute(
            """INSERT INTO collective_stock_adjustments
               (id,product_id,adjustment_type,quantity,unit_cost_paisa,reason,adjustment_timestamp,created_at,cost_trace_status)
               VALUES('adj1','p1','INCREASE',5,600,'Opening correction','2026-11-30T01:00:00+00:00',
                      '2026-11-30T01:00:00+00:00','COMPLETE')"""
        )
        self.conn.execute(
            """INSERT INTO collective_inventory_batches
               (id,purchase_line_id,stock_adjustment_id,sales_return_line_id,product_id,batch_type,
                original_quantity,remaining_quantity,unit_cost_paisa,received_at,source_reference,legacy_inventory_batch_id)
               VALUES('b2',NULL,'adj1',NULL,'p1','ADJUSTMENT',5,5,600,'2026-11-30T01:00:00+00:00','ADJ-1',NULL)"""
        )
        self.conn.execute("UPDATE collective_inventory_balances SET available_qty=14 WHERE product_id='p1'")
        self.conn.commit()
        self._insert_sale(self.conn, sale_id="s2", sale_item_id="si2", customer_id="c1",
                          invoice_number="INV-2", entry_time="2026-11-30T02:00:00+00:00",
                          quantity=2, batch_consumption_id="fc2", batch_id="b2", batch_unit_cost=600)
        self.conn.commit()

        plan = plan_deletion(self.conn, ["stock_adjustments"])
        self.assertEqual(plan.delete_rows["sales"], frozenset({("s2",)}))
        self.assertIn("collective_inventory_batches", plan.delete_rows)
        result = self._candidate(["stock_adjustments"])
        candidate = sqlite3.connect(result["candidate_path"])
        try:
            self.assertEqual(candidate.execute("SELECT COUNT(*) FROM collective_stock_adjustments").fetchone()[0], 0)
            self.assertEqual(candidate.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 1)
            self.assertEqual(candidate.execute("SELECT COUNT(*) FROM collective_inventory_batches WHERE id='b2'").fetchone()[0], 0)
            self.assertEqual(candidate.execute("SELECT remaining_quantity FROM collective_inventory_batches WHERE id='b1'").fetchone()[0], 9)
            self.assertEqual(candidate.execute("SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'").fetchone()[0], 9)
        finally:
            candidate.close()

    def test_customer_payment_deletion_preserves_invoices_and_recalculates_balances(self):
        payment_time = "2026-11-30T03:00:00+00:00"
        self.conn.execute(
            """INSERT INTO collective_customer_payments
               (id,idempotency_key,payment_date,amount_paisa,allocation_status,payment_method,
                request_fingerprint,created_at)
               VALUES('pay-only','idem-pay-only','2026-11-30',2500,'DRAFT','CASH','fingerprint-pay-only',?)""",
            (payment_time,),
        )
        self.conn.execute(
            """INSERT INTO collective_payment_invoice_allocations
               (id,payment_id,sale_id,amount_allocated_paisa,created_at)
               VALUES('pa-only','pay-only','s1',2500,?)""",
            (payment_time,),
        )
        self.conn.execute(
            "UPDATE collective_customer_payments SET allocation_status='ALLOCATED' WHERE id='pay-only'"
        )
        self.conn.execute(
            """UPDATE collective_invoice_balances
               SET amount_paid_paisa=2500,outstanding_amount_paisa=7500
               WHERE sale_id='s1'"""
        )
        self.conn.commit()

        plan = plan_deletion(self.conn, ["customer_payments"])
        self.assertNotIn("sales", plan.delete_rows)
        self.assertEqual(plan.delete_rows["collective_customer_payments"], frozenset({("pay-only",)}))
        self.assertEqual(plan.delete_rows["collective_payment_invoice_allocations"], frozenset({("pa-only",)}))

        result = self._candidate(["customer_payments"], expected_plan=plan)
        candidate = sqlite3.connect(result["candidate_path"])
        try:
            self.assertEqual(candidate.execute("SELECT COUNT(*) FROM sales WHERE id='s1'").fetchone()[0], 1)
            self.assertEqual(candidate.execute("SELECT COUNT(*) FROM collective_customer_payments").fetchone()[0], 0)
            self.assertEqual(candidate.execute("SELECT COUNT(*) FROM collective_payment_invoice_allocations").fetchone()[0], 0)
            balance = candidate.execute(
                """SELECT amount_paid_paisa,outstanding_amount_paisa
                   FROM collective_invoice_balances WHERE sale_id='s1'"""
            ).fetchone()
            self.assertEqual(balance, (0, 10000))
            self.assertEqual(candidate.execute("PRAGMA foreign_key_check").fetchall(), [])
        finally:
            candidate.close()

    def test_complete_erasure_removes_catalog_and_business_data_but_preserves_login_and_settings(self):
        plan = plan_deletion(self.conn, complete_erasure=True)
        self.assertTrue(plan.complete_erasure)
        self.assertFalse(plan.full_reset)
        self.assertIn("products", plan.counts)
        self.assertIn("motorcycle_models", plan.counts)
        self.assertIn("product_compatibility", plan.counts)

        result = self._candidate(complete_erasure=True, expected_plan=plan)
        candidate = sqlite3.connect(result["candidate_path"])
        try:
            for table in (
                "products", "motorcycle_models", "product_compatibility",
                "sales", "sale_items", "customers", "distributors",
                "collective_inventory_batches", "collective_inventory_balances",
                "collective_fifo_consumptions", "collective_customer_payments",
                "collective_payment_invoice_allocations", "sales_returns",
                "credit_notes", "purchase_entries", "purchase_returns",
                "collective_stock_adjustments", "collective_business_expenses",
                "suppliers", "collective_sync_outbox", "sync_outbox",
            ):
                self.assertEqual(candidate.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)

            for table in (
                "shop_user", "company_settings", "expense_categories",
                "schema_migrations", "collective_migration_metadata",
                "collective_migration_reconciliation", "backup_records",
            ):
                self.assertGreater(candidate.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)

            self.assertTrue(verify_application_password(candidate, "owner", "VeryStrongPass123!"))
            self.assertEqual(candidate.execute("PRAGMA user_version").fetchone()[0], 204)
            self.assertEqual(candidate.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(candidate.execute("PRAGMA foreign_key_check").fetchall(), [])
            audit = candidate.execute(
                "SELECT event_type FROM activity_logs ORDER BY event_timestamp DESC LIMIT 1"
            ).fetchone()
            self.assertEqual(audit[0], "DATA_MANAGEMENT_COMPLETE_ERASURE")
        finally:
            candidate.close()

    def test_selected_deletion_refuses_unreviewed_new_tables(self):
        self.conn.execute("CREATE TABLE future_business_table(id TEXT PRIMARY KEY)")
        self.conn.commit()
        with self.assertRaisesRegex(DataManagementError, "table inventory differs"):
            plan_deletion(self.conn, ["customers"])

    def test_complete_erasure_refuses_unreviewed_new_tables(self):
        self.conn.execute("CREATE TABLE future_business_table(id TEXT PRIMARY KEY)")
        self.conn.commit()
        with self.assertRaisesRegex(DataManagementError, "table inventory differs"):
            plan_deletion(self.conn, complete_erasure=True)

    def test_full_reset_and_complete_erasure_cannot_be_requested_together(self):
        with self.assertRaisesRegex(DataManagementError, "separate operations"):
            plan_deletion(self.conn, full_reset=True, complete_erasure=True)

    def test_missing_encrypted_backup_protection_raises_controlled_error(self):
        isolated_backup_dir = self.root / "no_backup_configured"
        isolated_backup_dir.mkdir()
        manager = BackupManager(
            db_path=isolated_backup_dir / "shop_collective_candidate_v204.db",
            protector=_TestProtector(),
            schema_version=204,
            required_tables=set(self.backup_manager.required_tables),
        )
        with self.assertRaisesRegex(DataManagementError, "Encrypted backup protection is not configured"):
            build_deletion_candidate(self.conn, backup_manager=manager, categories=["customers"])

    def test_full_reset_preserves_catalog_login_company_and_migration_audit(self):
        result = self._candidate(full_reset=True)
        candidate = sqlite3.connect(result["candidate_path"])
        try:
            for table in ("sales", "sale_items", "customers", "distributors", "collective_inventory_batches",
                          "collective_fifo_consumptions", "collective_customer_payments", "collective_sync_outbox"):
                self.assertEqual(candidate.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)
            for table in ("products", "motorcycle_models", "product_compatibility", "shop_user",
                          "company_settings", "expense_categories"):
                self.assertEqual(candidate.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 1, table)
            self.assertEqual(candidate.execute("SELECT COUNT(*) FROM collective_migration_reconciliation").fetchone()[0], 28)
            self.assertEqual(candidate.execute("SELECT COUNT(*) FROM backup_records").fetchone()[0], 1)
            self.assertEqual(candidate.execute("SELECT available_qty,defective_qty FROM collective_inventory_balances WHERE product_id='p1'").fetchone(), (0, 0))
            self.assertTrue(verify_application_password(candidate, "owner", "VeryStrongPass123!"))
            self.assertEqual(candidate.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(candidate.execute("PRAGMA foreign_key_check").fetchall(), [])
        finally:
            candidate.close()

    def test_full_reset_refuses_unreviewed_new_tables(self):
        self.conn.execute("CREATE TABLE future_business_table(id TEXT PRIMARY KEY)")
        self.conn.commit()
        with self.assertRaisesRegex(DataManagementError, "table inventory differs"):
            plan_deletion(self.conn, full_reset=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
