from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SOURCE_SCHEMA = Path(os.environ.get('MSPS_TEST_SCHEMA', ROOT / 'database' / 'schema.sql'))
SPEC = importlib.util.spec_from_file_location(
    'migrate_v1_1_to_collective', ROOT / 'scripts' / 'migrate_v1_1_to_collective.py'
)
MIGRATION = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MIGRATION)


class CollectiveMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = self.root / 'shop.db'
        self.backup = self.root / 'shop_pre_collective_test.db'
        self.candidate = self.root / 'shop_collective_candidate.db'
        self._build_source()
        self._make_backup()

    def tearDown(self):
        self.tmp.cleanup()

    def _build_source(self):
        conn = sqlite3.connect(self.source)
        conn.execute('PRAGMA foreign_keys=ON')
        conn.executescript(SOURCE_SCHEMA.read_text(encoding='utf-8'))
        # Simulate the actual additive v1.1 expense-ownership runtime migration.
        conn.execute('ALTER TABLE business_expenses ADD COLUMN investor_id TEXT REFERENCES investors(id) ON DELETE RESTRICT')
        conn.execute('CREATE INDEX idx_business_expenses_investor_date ON business_expenses(investor_id,expense_date,created_at)')
        # Disable guards only while constructing a compact, internally consistent fixture.
        triggers = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()]
        for name in triggers:
            conn.execute('DROP TRIGGER "' + name.replace('"', '""') + '"')

        conn.execute("INSERT INTO schema_migrations(version,version_name,applied_at,checksum_sha256) VALUES(101,'1.1','2026-11-30T00:00:00Z','test')")
        conn.execute("INSERT INTO investors(id,investor_code,full_name,is_active,created_at,updated_at) VALUES('inv1','I-1','Legacy Investor One',1,'t','t')")
        conn.execute("INSERT INTO investors(id,investor_code,full_name,is_active,created_at,updated_at) VALUES('inv2','I-2','Legacy Investor Two',1,'t','t')")
        conn.execute("INSERT INTO products(id,sku,product_name,unit_name,default_selling_price_paisa,minimum_stock_qty,is_active,created_at,updated_at) VALUES('p1','SKU-1','Brake Shoe','piece',5000,0,1,'t','t')")
        conn.execute("INSERT INTO customers(id,customer_name,shop_name,phone_number,is_active,created_at,updated_at) VALUES('c1','Customer One','Shop One','03000000000',1,'t','t')")
        conn.execute("INSERT INTO expense_categories(id,category_name,is_active) VALUES('ec1','Rent',1)")
        conn.execute("INSERT INTO purchase_entries(id,supplier_id,supplier_invoice_number,supplier_invoice_date,entry_timestamp,created_at) VALUES('pe1',NULL,'SUP-1','2026-11-20','2026-11-20T10:00:00Z','t')")
        conn.execute("INSERT INTO purchase_lines(id,purchase_entry_id,product_id,investor_id,quantity_received,purchase_price_per_unit_paisa,line_total_paisa,created_at) VALUES('pl1','pe1','p1','inv1',5,2000,10000,'t')")
        conn.execute("INSERT INTO stock_adjustments(id,product_id,investor_id,adjustment_type,quantity,unit_cost_paisa,reason,adjustment_timestamp,created_at,cost_trace_status) VALUES('adj1','p1','inv2','INCREASE',1,300,'opening correction','2026-11-20','t','NOT_REQUIRED')")
        conn.execute("INSERT INTO inventory_batches(id,purchase_line_id,product_id,investor_id,batch_type,original_quantity,remaining_quantity,unit_cost_paisa,received_at,source_reference) VALUES('b1','pl1','p1','inv1','PURCHASE',5,3,2000,'2026-11-20T10:00:00Z','SUP-1')")
        conn.execute("INSERT INTO inventory_batches(id,stock_adjustment_id,product_id,investor_id,batch_type,original_quantity,remaining_quantity,unit_cost_paisa,received_at,source_reference) VALUES('b2','adj1','p1','inv2','ADJUSTMENT',1,1,300,'2026-11-20T11:00:00Z','adj1')")
        conn.execute("INSERT INTO inventory_balances(product_id,investor_id,available_qty,defective_qty,updated_at) VALUES('p1','inv1',3,1,'t')")
        conn.execute("INSERT INTO inventory_balances(product_id,investor_id,available_qty,defective_qty,updated_at) VALUES('p1','inv2',1,0,'t')")

        conn.execute("""INSERT INTO sales(id,invoice_number,sale_type,actual_sale_date,entry_timestamp,customer_id,
            customer_name_snapshot,customer_shop_snapshot,customer_phone_snapshot,customer_address_snapshot,
            subtotal_paisa,item_discount_total_paisa,invoice_discount_total_paisa,taxable_amount_paisa,
            tax_percentage,tax_amount_paisa,grand_total_paisa,status,created_at)
            VALUES('s1','INV-0001','PRE_ORDER','2026-11-21','2026-11-21T12:00:00Z','c1',
            'Customer One','Shop One','03000000000',NULL,10000,0,0,10000,0,0,10000,'FINALIZED','t')""")
        conn.execute("""INSERT INTO sale_items(id,sale_id,product_id,product_name_snapshot,sku_snapshot,snapshot_quality,
            quantity,unit_name_snapshot,selling_price_per_unit_paisa,gross_amount_paisa,item_discount_amount_paisa,
            line_net_before_invoice_discount_paisa,created_at)
            VALUES('si1','s1','p1','Brake Shoe','SKU-1','CAPTURED_AT_SALE',2,'piece',5000,10000,0,10000,'t')""")
        conn.execute("""INSERT INTO sale_allocations(id,sale_item_id,investor_id,quantity,allocated_invoice_discount_paisa,
            net_sales_revenue_paisa,fifo_cogs_paisa,investor_consent_confirmed,created_at)
            VALUES('sa1','si1','inv1',1,0,5000,2000,1,'t')""")
        conn.execute("""INSERT INTO sale_allocations(id,sale_item_id,investor_id,quantity,allocated_invoice_discount_paisa,
            net_sales_revenue_paisa,fifo_cogs_paisa,investor_consent_confirmed,created_at)
            VALUES('sa2','si1','inv2',1,0,5000,2000,1,'t')""")
        conn.execute("INSERT INTO fifo_consumptions(id,sale_allocation_id,inventory_batch_id,quantity_consumed,unit_cost_paisa,total_cost_paisa) VALUES('fc1','sa1','b1',1,2000,2000)")
        conn.execute("INSERT INTO fifo_consumptions(id,sale_allocation_id,inventory_batch_id,quantity_consumed,unit_cost_paisa,total_cost_paisa) VALUES('fc2','sa2','b1',1,2000,2000)")
        conn.execute("INSERT INTO invoice_investor_balances(id,sale_id,investor_id,net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa) VALUES('ib1','s1','inv1',5000,2000,3000)")
        conn.execute("INSERT INTO invoice_investor_balances(id,sale_id,investor_id,net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa) VALUES('ib2','s1','inv2',5000,0,5000)")
        conn.execute("INSERT INTO customer_payments(id,payment_date,amount_paisa,allocation_status,payment_method,created_at) VALUES('pay1','2026-11-22',2000,'ALLOCATED','CASH','t')")
        conn.execute("INSERT INTO payment_invoice_allocations(id,payment_id,sale_id,amount_allocated_paisa) VALUES('pia1','pay1','s1',2000)")
        conn.execute("INSERT INTO payment_investor_allocations(id,payment_invoice_allocation_id,investor_id,amount_allocated_paisa) VALUES('piaa1','pia1','inv1',2000)")

        conn.execute("INSERT INTO sales_returns(id,return_reference,idempotency_key,original_sale_id,return_date,created_at) VALUES('sr1','SR-1','sr1','s1','2026-11-22','t')")
        conn.execute("""INSERT INTO sales_return_lines(id,sales_return_id,sale_item_id,product_id,investor_id,quantity_returned,
            product_condition,cost_source_batch_id,restored_batch_id,unit_cost_paisa,returned_cost_paisa,cost_trace_status,created_at)
            VALUES('srl1','sr1','si1','p1','inv1',0.5,'DEFECTIVE','b1',NULL,2000,1000,'SOURCE_BATCH','t')""")
        conn.execute("INSERT INTO purchase_returns(id,return_reference,purchase_entry_id,return_date,created_at) VALUES('pr1','PR-1','pe1','2026-11-23','t')")
        conn.execute("""INSERT INTO purchase_return_lines(id,purchase_return_id,purchase_line_id,inventory_batch_id,product_id,investor_id,
            quantity_returned,unit_cost_paisa,line_total_paisa,created_at)
            VALUES('prl1','pr1','pl1','b1','p1','inv1',0.25,2000,500,'t')""")
        conn.execute("INSERT INTO credit_notes(id,credit_note_number,original_sale_id,sales_return_id,issue_date,total_amount_paisa,created_at) VALUES('cn1','CN-1','s1','sr1','2026-11-23',1000,'t')")
        conn.execute("""INSERT INTO credit_note_lines(id,credit_note_id,sale_item_id,product_id,investor_id,sales_return_line_id,
            attribution_status,quantity,amount_paisa) VALUES('cnl1','cn1','si1','p1','inv1','srl1','CONFIRMED',0.5,1000)""")
        conn.execute("INSERT INTO business_expenses(id,expense_date,category_id,description,amount_paisa,payment_method,remarks,created_at,investor_id) VALUES('e1','2026-11-24','ec1','Rent',150000,'CASH',NULL,'t',NULL)")
        conn.execute("INSERT INTO sync_outbox(id,idempotency_key,entity_type,entity_id,operation,payload_json,created_at,sync_status,retry_count,last_error) VALUES('sync1','sync1','sales','s1','INSERT','{}','t','FAILED',19,'Cannot connect')")
        conn.execute("INSERT INTO sync_state(id,last_attempt_at,sync_status,last_error) VALUES(1,'t','FAILED','Cannot connect')")
        conn.commit()

        # Restore all schema triggers and views so the candidate preserves a realistic v1.1 schema.
        conn.executescript(SOURCE_SCHEMA.read_text(encoding='utf-8'))
        conn.commit()
        conn.close()

    def _make_backup(self):
        src = sqlite3.connect(self.source)
        dst = sqlite3.connect(self.backup)
        try:
            src.backup(dst)
            dst.commit()
        finally:
            src.close()
            dst.close()

    def test_migration_preserves_legacy_and_creates_collective_mirrors(self):
        report = MIGRATION.migrate(self.source, self.candidate, self.backup)
        self.assertEqual(report['candidate_schema_version'], 201)
        self.assertEqual(report['integrity_check'], 'ok')
        self.assertEqual(report['foreign_key_errors'], 0)
        self.assertEqual(report['reconciliation_failed'], 0)
        self.assertFalse(report['original_database_replaced'])
        self.assertTrue(report['source_unchanged'])

        conn = sqlite3.connect(self.candidate)
        try:
            self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], 201)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM distributors').fetchone()[0], 0)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM collective_inventory_batches').fetchone()[0], 2)
            self.assertEqual(conn.execute('SELECT available_qty,defective_qty FROM collective_inventory_balances WHERE product_id="p1"').fetchone(), (4, 1))
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM collective_fifo_consumptions').fetchone()[0], 2)
            self.assertEqual(conn.execute('SELECT net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa FROM collective_invoice_balances WHERE sale_id="s1"').fetchone(), (10000, 2000, 8000))
            self.assertEqual(conn.execute('SELECT distributor_attribution_status FROM sales WHERE id="s1"').fetchone()[0], 'LEGACY_UNASSIGNED')
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM collective_business_expenses').fetchone()[0], 1)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM sync_outbox').fetchone()[0], 1)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM collective_sync_outbox').fetchone()[0], 0)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM collective_credit_note_lines').fetchone()[0], 1)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM collective_sales_return_lines').fetchone()[0], 1)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM collective_purchase_return_lines').fetchone()[0], 1)
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])
        finally:
            conn.close()


    def test_distributor_rules_are_enforced_on_candidate(self):
        MIGRATION.migrate(self.source, self.candidate, self.backup)
        conn = sqlite3.connect(self.candidate)
        try:
            conn.execute("DROP TRIGGER trg_sale_finalize_guard")
            conn.execute("""INSERT INTO distributors
                (id,distributor_name,mobile_number,is_active,registration_date,created_at,updated_at)
                VALUES('d1','Distributor One','03001112222',1,'2026-11-30','t','t')""")
            conn.execute("""INSERT INTO sales
                (id,invoice_number,sale_type,actual_sale_date,entry_timestamp,subtotal_paisa,
                 item_discount_total_paisa,invoice_discount_total_paisa,taxable_amount_paisa,
                 tax_percentage,tax_amount_paisa,grand_total_paisa,status,created_at)
                VALUES('s2','INV-0002','PRE_ORDER','2026-11-30','2026-11-30T10:00:00Z',
                       1000,0,0,1000,0,0,1000,'DRAFT','t')""")
            conn.commit()
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'distributor must be selected'):
                conn.execute("UPDATE sales SET status='FINALIZED' WHERE id='s2'")
            conn.rollback()
            conn.execute("""UPDATE sales SET distributor_id='d1',
                distributor_name_snapshot='Distributor One',
                distributor_mobile_snapshot='03001112222',
                distributor_attribution_status='ASSIGNED'
                WHERE id='s2'""")
            conn.execute("UPDATE sales SET status='FINALIZED' WHERE id='s2'")
            conn.commit()
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE sales SET distributor_name_snapshot='Changed' WHERE id='s2'")
            conn.rollback()
            conn.execute("UPDATE distributors SET distributor_name='Distributor One Updated' WHERE id='d1'")
            snapshot = conn.execute("SELECT distributor_name_snapshot FROM sales WHERE id='s2'").fetchone()[0]
            self.assertEqual(snapshot, 'Distributor One')
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM distributors WHERE id='d1'")
            conn.rollback()
            for table in (
                'collective_purchase_lines','collective_inventory_batches','collective_inventory_balances',
                'collective_stock_adjustments','collective_sales_return_lines','collective_purchase_return_lines',
                'collective_credit_note_lines','collective_business_expenses'
            ):
                cols = {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
                self.assertNotIn('investor_id', cols, table)
        finally:
            conn.close()

    def test_existing_candidate_is_never_overwritten(self):
        self.candidate.write_bytes(b'preserve-me')
        with self.assertRaises(FileExistsError):
            MIGRATION.migrate(self.source, self.candidate, self.backup)
        self.assertEqual(self.candidate.read_bytes(), b'preserve-me')


    def test_mismatched_backup_stops_without_candidate(self):
        conn = sqlite3.connect(self.source)
        conn.execute("INSERT INTO investors(id,investor_code,full_name,is_active,created_at,updated_at) VALUES('inv3','I-3','Late Investor',1,'t','t')")
        conn.commit()
        conn.close()
        with self.assertRaisesRegex(ValueError, 'does not exactly match live source'):
            MIGRATION.migrate(self.source, self.candidate, self.backup)
        self.assertFalse(self.candidate.exists())

    def test_wrong_schema_version_stops_without_candidate(self):
        conn = sqlite3.connect(self.source)
        conn.execute('PRAGMA user_version=100')
        conn.commit()
        conn.close()
        with self.assertRaises(ValueError):
            MIGRATION.migrate(self.source, self.candidate, self.backup)
        self.assertFalse(self.candidate.exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
