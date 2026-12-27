from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.collective_sales import invoice_list
from app.invoice_pdf import render_collective_invoice
from app.legacy_invoice_archive import (
    LegacyInvoiceArchiveError,
    legacy_invoice_detail,
    list_legacy_invoices,
)

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DDL = ROOT / "tests" / "fixtures" / "schema_202_ddl.sql"


def _schema_statements(text: str) -> list[str]:
    """Parse complete SQLite statements and create tables before dependent objects."""
    statements = []
    buffer = ""
    for line in text.splitlines(True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            statement = buffer.strip()
            if statement:
                statements.append(statement)
            buffer = ""
    if buffer.strip():
        raise AssertionError("Incomplete SQL in schema fixture.")

    def rank(statement: str) -> int:
        import re
        match = re.match(r"(?is)CREATE\s+(?:UNIQUE\s+)?(\w+)", statement)
        kind = match.group(1).upper() if match else "OTHER"
        return {"TABLE": 0, "INDEX": 1, "TRIGGER": 2, "VIEW": 3}.get(kind, 4)

    return sorted(statements, key=rank)


class LegacyInvoiceArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "schema_202_archive_test.db"
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript("\n\n".join(_schema_statements(
            SCHEMA_DDL.read_text(encoding="utf-8")
        )))
        self.conn.execute("PRAGMA user_version=202")

        # The tests exercise archive reads, not transaction posting. Disable
        # business triggers only while creating a compact, synthetic fixture.
        triggers = [
            row[0] for row in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )
        ]
        for name in triggers:
            self.conn.execute('DROP TRIGGER "' + name.replace('"', '""') + '"')

        self._insert_fixture()
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _insert_fixture(self):
        self.conn.execute("""
            INSERT INTO investors
              (id,investor_code,full_name,is_active,created_at,updated_at)
            VALUES ('inv1','I-001','Legacy Investor One',1,'t','t')
        """)
        self.conn.execute("""
            INSERT INTO investors
              (id,investor_code,full_name,is_active,created_at,updated_at)
            VALUES ('inv2','I-002','Legacy Investor Two',1,'t','t')
        """)
        self.conn.execute("""
            INSERT INTO products
              (id,sku,product_name,unit_name,default_selling_price_paisa,
               minimum_stock_qty,is_active,created_at,updated_at)
            VALUES ('p1','SKU-1','Brake Shoe','piece',5000,0,1,'t','t')
        """)
        self.conn.execute("""
            INSERT INTO distributors
              (id,distributor_name,mobile_number,is_active,registration_date,created_at,updated_at)
            VALUES ('d1','New Distributor','03001112222',1,'2026-11-30','t','t')
        """)
        self.conn.execute("""
            INSERT INTO sales
              (id,invoice_number,sale_type,actual_sale_date,entry_timestamp,customer_name_snapshot,
               customer_shop_snapshot,customer_phone_snapshot,subtotal_paisa,item_discount_total_paisa,
               invoice_discount_total_paisa,taxable_amount_paisa,tax_percentage,tax_amount_paisa,
               grand_total_paisa,status,created_at,distributor_attribution_status)
            VALUES
              ('s1','OLD-INV-001','PRE_ORDER','2026-11-21','2026-11-21T12:00:00Z',
               'Customer One','Shop One','03000000000',10000,0,0,10000,0,0,10000,
               'FINALIZED','t','LEGACY_UNASSIGNED')
        """)
        self.conn.execute("""
            INSERT INTO sale_items
              (id,sale_id,product_id,product_name_snapshot,sku_snapshot,snapshot_quality,
               quantity,unit_name_snapshot,selling_price_per_unit_paisa,gross_amount_paisa,
               item_discount_amount_paisa,line_net_before_invoice_discount_paisa,created_at)
            VALUES
              ('si1','s1','p1','Brake Shoe','SKU-1','CAPTURED_AT_SALE',
               2,'piece',5000,10000,0,10000,'t')
        """)
        self.conn.executemany("""
            INSERT INTO sale_allocations
              (id,sale_item_id,investor_id,quantity,allocated_invoice_discount_paisa,
               net_sales_revenue_paisa,fifo_cogs_paisa,investor_consent_confirmed,created_at)
            VALUES (?,?,?,?,?,?,?,?,?)
        """, [
            ('sa1','si1','inv1',1,0,5000,2000,1,'t'),
            ('sa2','si1','inv2',1,0,5000,2000,1,'t'),
        ])
        self.conn.executemany("""
            INSERT INTO inventory_batches
              (id,product_id,investor_id,batch_type,original_quantity,remaining_quantity,
               unit_cost_paisa,received_at,source_reference)
            VALUES (?,?,?,?,?,?,?,?,?)
        """, [
            ('b1','p1','inv1','ADJUSTMENT',1,0,2000,'2026-11-20T10:00:00Z','OLD-BATCH-1'),
            ('b2','p1','inv2','ADJUSTMENT',1,0,2000,'2026-11-20T10:00:00Z','OLD-BATCH-2'),
        ])
        self.conn.executemany("""
            INSERT INTO fifo_consumptions
              (id,sale_allocation_id,inventory_batch_id,quantity_consumed,unit_cost_paisa,total_cost_paisa)
            VALUES (?,?,?,?,?,?)
        """, [
            ('fc1','sa1','b1',1,2000,2000),
            ('fc2','sa2','b2',1,2000,2000),
        ])
        self.conn.executemany("""
            INSERT INTO invoice_investor_balances
              (id,sale_id,investor_id,net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa)
            VALUES (?,?,?,?,?,?)
        """, [
            ('ib1','s1','inv1',5000,2000,3000),
            ('ib2','s1','inv2',5000,0,5000),
        ])
        self.conn.execute("""
            INSERT INTO collective_invoice_balances
              (sale_id,net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa,
               legacy_balance_row_count,updated_at)
            VALUES ('s1',10000,2000,8000,2,'t')
        """)
        self.conn.execute("""
            INSERT INTO collective_sale_item_financials
              (sale_item_id,allocated_invoice_discount_paisa,net_sales_revenue_paisa,
               fifo_cogs_paisa,legacy_allocation_count,created_at)
            VALUES ('si1',0,10000,4000,2,'t')
        """)
        self.conn.execute("""
            INSERT INTO collective_inventory_batches
              (id,product_id,batch_type,original_quantity,remaining_quantity,unit_cost_paisa,
               received_at,source_reference)
            VALUES ('cb1','p1','PURCHASE',2,0,2000,'2026-11-20T10:00:00Z','OLD-PURCHASE-1')
        """)
        self.conn.executemany("""
            INSERT INTO collective_fifo_consumptions
              (id,sale_item_id,inventory_batch_id,quantity_consumed,unit_cost_paisa,total_cost_paisa,
               legacy_sale_allocation_id)
            VALUES (?,?,?,?,?,?,?)
        """, [
            ('cfc1','si1','cb1',1,2000,2000,'sa1'),
            ('cfc2','si1','cb1',1,2000,2000,'sa2'),
        ])

        self.conn.execute("""
            INSERT INTO customer_payments
              (id,payment_date,amount_paisa,allocation_status,payment_method,reference_number,created_at)
            VALUES ('pay1','2026-11-22',2000,'ALLOCATED','CASH','CASH-001','t')
        """)
        self.conn.execute("""
            INSERT INTO payment_invoice_allocations
              (id,payment_id,sale_id,amount_allocated_paisa)
            VALUES ('pia1','pay1','s1',2000)
        """)
        self.conn.execute("""
            INSERT INTO payment_investor_allocations
              (id,payment_invoice_allocation_id,investor_id,amount_allocated_paisa)
            VALUES ('piaa1','pia1','inv1',2000)
        """)

        self.conn.execute("""
            INSERT INTO sales_returns
              (id,return_reference,idempotency_key,original_sale_id,return_date,return_reason,created_at)
            VALUES ('sr1','SR-001','sr1','s1','2026-11-23','Defective item','t')
        """)
        self.conn.execute("""
            INSERT INTO sales_return_lines
              (id,sales_return_id,sale_item_id,product_id,investor_id,quantity_returned,
               product_condition,unit_cost_paisa,returned_cost_paisa,cost_trace_status,created_at)
            VALUES ('srl1','sr1','si1','p1','inv1',0.5,'DEFECTIVE',2000,1000,'SOURCE_BATCH','t')
        """)
        self.conn.execute("""
            INSERT INTO collective_sales_return_lines
              (id,sales_return_id,sale_item_id,product_id,quantity_returned,product_condition,
               unit_cost_paisa,returned_cost_paisa,cost_trace_status,created_at,legacy_sales_return_line_id)
            VALUES ('srl1','sr1','si1','p1',0.5,'DEFECTIVE',2000,1000,'SOURCE_BATCH','t','srl1')
        """)
        self.conn.execute("""
            INSERT INTO credit_notes
              (id,credit_note_number,original_sale_id,sales_return_id,issue_date,reason,total_amount_paisa,created_at)
            VALUES ('cn1','CN-001','s1','sr1','2026-11-24','Return credit',1000,'t')
        """)
        self.conn.execute("""
            INSERT INTO credit_note_lines
              (id,credit_note_id,sale_item_id,product_id,investor_id,sales_return_line_id,
               attribution_status,quantity,amount_paisa)
            VALUES ('cnl1','cn1','si1','p1','inv1','srl1','CONFIRMED',0.5,1000)
        """)
        self.conn.execute("""
            INSERT INTO collective_credit_note_lines
              (id,credit_note_id,sale_item_id,product_id,sales_return_line_id,quantity,
               amount_paisa,legacy_attribution_status,legacy_credit_note_line_id)
            VALUES ('cnl1','cn1','si1','p1','srl1',0.5,1000,'CONFIRMED','cnl1')
        """)

        # A new collective invoice must not appear in the legacy archive.
        self.conn.execute("""
            INSERT INTO sales
              (id,invoice_number,sale_type,actual_sale_date,entry_timestamp,subtotal_paisa,
               item_discount_total_paisa,invoice_discount_total_paisa,taxable_amount_paisa,
               tax_percentage,tax_amount_paisa,grand_total_paisa,status,created_at,
               distributor_id,distributor_name_snapshot,distributor_mobile_snapshot,
               distributor_attribution_status)
            VALUES ('s2','NEW-INV-002','PRE_ORDER','2026-11-25','2026-11-25T10:00:00Z',
                    1000,0,0,1000,0,0,1000,'FINALIZED','t',
                    'd1','New Distributor','03001112222','ASSIGNED')
        """)

    def test_archive_lists_only_legacy_unassigned_invoices(self):
        rows = list_legacy_invoices(self.conn)
        self.assertEqual([row["id"] for row in rows], ["s1"])
        self.assertEqual(rows[0]["invoice_number"], "OLD-INV-001")
        self.assertEqual(rows[0]["archive_status"], "OK")
        self.assertEqual(rows[0]["item_count"], 1)
        self.assertEqual(rows[0]["investor_allocation_count"], 2)
        self.assertEqual(rows[0]["payment_count"], 1)
        self.assertEqual(rows[0]["return_count"], 1)
        self.assertEqual(rows[0]["credit_note_count"], 1)

    def test_search_filters_historical_archive(self):
        self.assertEqual(len(list_legacy_invoices(self.conn, search="OLD-INV")), 1)
        self.assertEqual(list_legacy_invoices(self.conn, search="not-found"), [])

    def test_sales_history_exposes_attribution_to_split_collective_and_legacy(self):
        rows = {row["id"]: dict(row) for row in invoice_list(self.conn)}
        self.assertEqual(rows["s1"]["distributor_attribution_status"], "LEGACY_UNASSIGNED")
        self.assertEqual(rows["s1"]["distributor_id"], None)
        self.assertEqual(rows["s2"]["distributor_attribution_status"], "ASSIGNED")
        self.assertEqual(rows["s2"]["distributor_id"], "d1")

    def test_detail_preserves_original_investor_and_financial_history(self):
        detail = legacy_invoice_detail(self.conn, "s1")
        self.assertEqual(detail["sale"]["invoice_number"], "OLD-INV-001")
        self.assertEqual(detail["balance"]["amount_paid_paisa"], 2000)
        self.assertEqual(len(detail["items"]), 1)
        self.assertEqual(len(detail["investor_allocations"]), 2)
        self.assertEqual(len(detail["investor_balances"]), 2)
        self.assertEqual(len(detail["payments"]), 1)
        self.assertEqual(len(detail["payment_investor_allocations"]), 1)
        self.assertEqual(len(detail["returns"]), 1)
        self.assertEqual(len(detail["credit_notes"]), 1)
        self.assertEqual(len(detail["fifo_consumptions"]), 2)
        self.assertEqual(detail["archive_status"], "OK")

    def test_detail_rejects_collective_invoice(self):
        with self.assertRaises(ValueError):
            legacy_invoice_detail(self.conn, "s2")

    def test_historical_invoice_pdf_uses_existing_a4_and_80mm_layouts(self):
        import importlib.util
        if not importlib.util.find_spec("reportlab"):
            self.skipTest("ReportLab is not installed in this test environment.")
        from pypdf import PdfReader

        self.conn.set_authorizer(
            lambda action, arg1, arg2, db_name, trigger_name:
                sqlite3.SQLITE_DENY if action in {
                    sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE
                } else sqlite3.SQLITE_OK
        )
        try:
            for paper, suffix in (("A4", "A4"), ("THERMAL_80MM", "80mm")):
                with self.subTest(paper=paper):
                    output = Path(self.tmp.name) / f"OLD-INV-001_{suffix}.pdf"
                    created = render_collective_invoice(
                        self.conn, "s1", output, paper=paper
                    )
                    self.assertTrue(created.is_file())
                    self.assertGreater(created.stat().st_size, 1000)
                    self.assertTrue(created.read_bytes().startswith(b"%PDF"))
                    extracted = "\\n".join(
                        page.extract_text() or ""
                        for page in PdfReader(str(created)).pages
                    )
                    self.assertIn("OLD-INV-001", extracted)
                    self.assertIn("Shop One", extracted)
        finally:
            self.conn.set_authorizer(None)

    def test_archive_is_select_only_under_sqlite_authorizer(self):
        writes = {
            sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
            sqlite3.SQLITE_CREATE_INDEX, sqlite3.SQLITE_CREATE_TABLE,
            sqlite3.SQLITE_CREATE_TRIGGER, sqlite3.SQLITE_CREATE_VIEW,
            sqlite3.SQLITE_DROP_INDEX, sqlite3.SQLITE_DROP_TABLE,
            sqlite3.SQLITE_DROP_TRIGGER, sqlite3.SQLITE_DROP_VIEW,
            sqlite3.SQLITE_ALTER_TABLE, sqlite3.SQLITE_REINDEX,
            sqlite3.SQLITE_ANALYZE,
        }

        def authorizer(action, arg1, arg2, db_name, trigger_name):
            return sqlite3.SQLITE_DENY if action in writes else sqlite3.SQLITE_OK

        self.conn.set_authorizer(authorizer)
        try:
            self.assertEqual(len(list_legacy_invoices(self.conn)), 1)
            detail = legacy_invoice_detail(self.conn, "s1")
            self.assertEqual(detail["sale"]["id"], "s1")
        finally:
            self.conn.set_authorizer(None)

    def test_missing_balance_is_flagged_instead_of_hidden(self):
        self.conn.execute("DELETE FROM collective_invoice_balances WHERE sale_id='s1'")
        self.conn.commit()
        row = list_legacy_invoices(self.conn)[0]
        self.assertEqual(row["archive_status"], "REVIEW REQUIRED")
        self.assertTrue(any("balance mirror is missing" in x for x in row["archive_warnings"]))

    def test_balance_mismatch_is_flagged(self):
        self.conn.execute("""
            UPDATE collective_invoice_balances
            SET amount_paid_paisa=2500, outstanding_amount_paisa=7500
            WHERE sale_id='s1'
        """)
        self.conn.commit()
        row = list_legacy_invoices(self.conn)[0]
        self.assertEqual(row["archive_status"], "REVIEW REQUIRED")
        self.assertTrue(any(
            "investor balances" in x or "Payment-to-invoice" in x
            for x in row["archive_warnings"]
        ))

    def test_wrong_schema_is_rejected(self):
        self.conn.execute("PRAGMA user_version=201")
        with self.assertRaises(LegacyInvoiceArchiveError):
            list_legacy_invoices(self.conn)


if __name__ == "__main__":
    unittest.main(verbosity=2)
