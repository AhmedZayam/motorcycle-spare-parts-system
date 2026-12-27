from __future__ import annotations
from decimal import Decimal
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.collective_inventory import save_distributor, connect_collective
from app.collective_sales import (
    preview_collective_sale, post_collective_sale, invoice_list,
    invoice_detail, invoice_detail_summary, sale_products, sale_distributors,
)
from app.invoice_pdf import render_collective_invoice
from scripts.migrate_collective_201_to_202 import upgrade
from scripts.money import format_pkr
from tests.test_collective_migration import CollectiveMigrationTests, MIGRATION


class CollectiveSalesTests(unittest.TestCase):
    def setUp(self):
        self.fixture = CollectiveMigrationTests()
        self.fixture.setUp()
        MIGRATION.migrate(self.fixture.source, self.fixture.candidate, self.fixture.backup)
        self.v202 = self.fixture.root / "shop_collective_candidate_v202.db"
        upgrade(self.fixture.candidate, self.v202)
        self.conn = connect_collective(self.v202)
        self.distributor_id = save_distributor(
            self.conn, name="Distributor One", mobile="03001234567",
            contact_person="Contact One", address="Market Road"
        )

    def tearDown(self):
        self.conn.close()
        self.fixture.tearDown()

    def _sale(self, **overrides):
        args = dict(
            sale_type="PRE_ORDER", actual_sale_date="2026-11-30",
            lines=[{"product_id": "p1", "quantity": "3.5", "unit_price": "50.00", "discounted_price": "48.50"}],
            distributor_id=self.distributor_id, customer_id="c1",
            customer_name="Customer One", customer_shop="Shop One",
            customer_phone="03000000000", invoice_discount="2.00", tax_percentage="5.50",
            remarks="Test invoice",
        )
        args.update(overrides)
        return post_collective_sale(self.conn, **args)

    def test_preview_uses_final_discounted_unit_price_and_paisa_rounding(self):
        preview = preview_collective_sale(
            [{"product_id": "p1", "quantity": "3.5", "unit_price": "50", "discounted_price": "48.50"}],
            invoice_discount="2.00", tax_percentage="5.50",
        )
        self.assertEqual(preview["subtotal_paisa"], 17500)
        self.assertEqual(preview["item_discount_total_paisa"], 525)
        self.assertEqual(preview["invoice_discount_total_paisa"], 200)
        self.assertEqual(preview["taxable_amount_paisa"], 16775)
        self.assertEqual(preview["tax_amount_paisa"], 923)
        self.assertEqual(preview["grand_total_paisa"], 17698)

    def test_mandatory_distributor_and_mobile_are_enforced(self):
        before_sales = self.conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0]
        before_stock = self.conn.execute("SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'").fetchone()[0]
        with self.assertRaisesRegex(ValueError, "Distributor"):
            self._sale(distributor_id=None)
        with self.assertRaisesRegex(ValueError, "mobile number"):
            save_distributor(self.conn, name="No Mobile", mobile="")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], before_sales)
        self.assertEqual(self.conn.execute("SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'").fetchone()[0], before_stock)

    def test_finalized_sale_consumes_collective_fifo_and_records_sold_by(self):
        result = self._sale()
        self.assertEqual(result["invoice_number"], "INV-000002")
        self.assertEqual(result["grand_total_paisa"], 17698)
        self.assertEqual(result["total_fifo_cogs_paisa"], 6150)
        self.assertEqual(result["distributor_name"], "Distributor One")
        sale = self.conn.execute("SELECT * FROM sales WHERE id=?", (result["sale_id"],)).fetchone()
        self.assertEqual(sale["status"], "FINALIZED")
        self.assertEqual(sale["distributor_attribution_status"], "ASSIGNED")
        self.assertEqual(sale["distributor_mobile_snapshot"], "03001234567")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sale_allocations WHERE sale_item_id IN (SELECT id FROM sale_items WHERE sale_id=?)", (result["sale_id"],)).fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM collective_fifo_consumptions WHERE sale_item_id IN (SELECT id FROM sale_items WHERE sale_id=?)", (result["sale_id"],)).fetchone()[0], 2)
        self.assertEqual(self.conn.execute("SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'").fetchone()[0], 0.5)
        self.assertEqual(self.conn.execute("SELECT remaining_quantity FROM collective_inventory_batches WHERE id='b1'").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT remaining_quantity FROM collective_inventory_batches WHERE id='b2'").fetchone()[0], 0.5)
        balance = self.conn.execute("SELECT * FROM collective_invoice_balances WHERE sale_id=?", (result["sale_id"],)).fetchone()
        self.assertEqual((balance["net_receivable_paisa"], balance["amount_paid_paisa"], balance["outstanding_amount_paisa"]), (17698, 0, 17698))
        event = self.conn.execute("SELECT payload_json FROM collective_sync_outbox WHERE entity_type='sales' AND entity_id=?", (result["sale_id"],)).fetchone()
        payload = json.loads(event[0])
        self.assertEqual(payload["sale"]["distributor_name_snapshot"], "Distributor One")
        self.assertEqual(payload["items"][0]["fifo_consumptions"][0]["unit_cost_paisa"], 2000)

    def test_inactive_distributor_is_rejected(self):
        from app.collective_inventory import save_distributor
        save_distributor(self.conn, distributor_id=self.distributor_id, name="Distributor One", mobile="03001234567", active=False)
        with self.assertRaisesRegex(ValueError, "active distributor"):
            self._sale()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM collective_invoice_balances WHERE sale_id LIKE 'never'").fetchone()[0], 0)

    def test_insufficient_stock_rolls_back_invoice_and_fifo(self):
        before_sales = self.conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0]
        before_outbox = self.conn.execute("SELECT COUNT(*) FROM collective_sync_outbox").fetchone()[0]
        with self.assertRaisesRegex(ValueError, "Insufficient stock"):
            self._sale(lines=[{"product_id": "p1", "quantity": "99", "unit_price": "50", "discounted_price": "50"}])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], before_sales)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM collective_sync_outbox").fetchone()[0], before_outbox)
        self.assertEqual(self.conn.execute("SELECT available_qty FROM collective_inventory_balances WHERE product_id='p1'").fetchone()[0], 4)

    def test_invalid_discount_or_invoice_discount_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "cannot exceed"):
            preview_collective_sale([{"product_id":"p1","quantity":"1","unit_price":"50","discounted_price":"51"}])
        with self.assertRaisesRegex(ValueError, "cannot exceed the net subtotal"):
            preview_collective_sale([{"product_id":"p1","quantity":"1","unit_price":"50","discounted_price":"49"}], invoice_discount="100")

    def test_customer_can_be_saved_during_invoice(self):
        result = self._sale(customer_id=None, customer_name="New Customer", customer_shop="New Shop", save_customer=True)
        customer = self.conn.execute("SELECT customer_name,shop_name FROM customers WHERE id=(SELECT customer_id FROM sales WHERE id=?)", (result["sale_id"],)).fetchone()
        self.assertEqual(tuple(customer), ("New Customer", "New Shop"))

    def test_invoice_detail_and_history_show_distributor(self):
        result = self._sale()
        detail = invoice_detail(self.conn, result["sale_id"])
        self.assertEqual(detail["sale"]["distributor_name_snapshot"], "Distributor One")
        self.assertEqual(detail["outstanding_paisa"], result["grand_total_paisa"])
        rows = invoice_list(self.conn)
        current = next(row for row in rows if row["id"] == result["sale_id"])
        self.assertEqual(current["distributor"], "Distributor One")
        summary = invoice_detail_summary(self.conn, result["sale_id"])
        self.assertEqual(summary["total_fifo_cogs_paisa"], 6150)

    def test_customer_invoice_pdf_a4_and_thermal_include_sold_by(self):
        result = self._sale()
        a4 = self.fixture.root / "invoice_a4.pdf"
        thermal = self.fixture.root / "invoice_80mm.pdf"
        self.assertEqual(Path(render_collective_invoice(self.conn, result["sale_id"], a4, paper="A4")).resolve(), a4.resolve())
        self.assertEqual(Path(render_collective_invoice(self.conn, result["sale_id"], thermal, paper="THERMAL_80MM")).resolve(), thermal.resolve())
        self.assertGreater(a4.stat().st_size, 1000)
        self.assertGreater(thermal.stat().st_size, 500)
        try:
            from pypdf import PdfReader
        except ImportError:
            self.skipTest("Optional pypdf text extraction package is not installed.")
        a4_text = "\n".join(page.extract_text() or "" for page in PdfReader(str(a4)).pages)
        thermal_text = "\n".join(page.extract_text() or "" for page in PdfReader(str(thermal)).pages)
        self.assertIn("SOLD BY", a4_text)
        self.assertIn("Distributor One", a4_text)
        self.assertIn("SOLD BY", thermal_text)
        self.assertIn("03001234567", thermal_text)

    def test_finalized_distributor_attribution_is_immutable(self):
        result = self._sale()
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "UPDATE sales SET distributor_id='another-id' WHERE id=?",
                (result["sale_id"],),
            )

    def test_multiple_lines_share_invoice_discount_without_rounding_loss(self):
        result = self._sale(
            lines=[
                {"product_id": "p1", "quantity": "1", "unit_price": "50", "discounted_price": "49.99"},
                {"product_id": "p1", "quantity": "1", "unit_price": "50", "discounted_price": "49.98"},
            ],
            invoice_discount="0.01", tax_percentage="0",
        )
        rows = self.conn.execute(
            """SELECT SUM(allocated_invoice_discount_paisa),SUM(net_sales_revenue_paisa)
               FROM collective_sale_item_financials f JOIN sale_items si ON si.id=f.sale_item_id
               WHERE si.sale_id=?""", (result["sale_id"],)
        ).fetchone()
        self.assertEqual(rows[0], 1)
        self.assertEqual(rows[1], result["taxable_amount_paisa"])
        self.assertEqual(result["grand_total_paisa"], result["taxable_amount_paisa"])

    def test_historical_invoice_remains_legacy_unassigned(self):
        rows = invoice_list(self.conn)
        legacy = next(row for row in rows if row["invoice_number"] == "INV-0001")
        self.assertEqual(legacy["distributor"], "Legacy / Unassigned")


if __name__ == "__main__":
    unittest.main(verbosity=2)
