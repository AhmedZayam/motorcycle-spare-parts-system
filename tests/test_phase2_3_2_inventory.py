"""Phase 2.3.2: read-only collective product/investor drilldown and search."""
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
from contextlib import closing
import unittest
from decimal import Decimal

from app.db import connect
from app.inventory_details import product_breakdown
from app.store import save_product, save_investor, inventory_collective, inventory_by_investor
from app.stock_entry import receive_stock, add_motorcycle_model

ROOT = Path(__file__).resolve().parents[1]


class InventoryDetailsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        p = Path(self.tmp.name) / "test.db"
        with closing(sqlite3.connect(p)) as con, con:
            con.executescript((ROOT / "database" / "schema.sql").read_text(encoding="utf8"))
        self.conn = connect(p)
        self.pid = save_product(self.conn, sku="P-01", name="Brake Shoe", unit="pair", selling_price="330.00")
        self.pid2 = save_product(self.conn, sku="P-02", name="Clutch Cable", unit="piece", selling_price="400.00")
        self.a = save_investor(self.conn, code="OWN-A", name="Investor A")
        self.b = save_investor(self.conn, code="OWN-B", name="Investor B")
        self.model_id = add_motorcycle_model(self.conn, make="Honda", model="CG 125", year="2025")
        self.conn.execute("INSERT INTO product_compatibility (product_id,motorcycle_model_id) VALUES (?,?)", (self.pid,self.model_id))
        self.conn.commit()
        receive_stock(self.conn, invoice_number="R-001", invoice_date="2026-11-21", lines=[
            {"product_id":self.pid,"investor_id":self.a,"quantity":"10","unit_cost":"200.00"},
            {"product_id":self.pid,"investor_id":self.b,"quantity":"7","unit_cost":"250.00"},
            {"product_id":self.pid2,"investor_id":self.a,"quantity":"6","unit_cost":"150.00"},
        ])

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_product_collective_owner_costs_and_quantities(self):
        report = product_breakdown(self.conn, self.pid)
        self.assertEqual(report["total_available"], Decimal("17"))
        self.assertEqual(report["total_value_paisa"], 375000)
        self.assertEqual({r["investor_code"] for r in report["owners"]}, {"OWN-A", "OWN-B"})
        self.assertEqual({r["investor_code"]:r["value_paisa"] for r in report["owners"]},
                         {"OWN-A":200000,"OWN-B":175000})
        self.assertIn("CG 125", report["compatible_motorcycles"])
        self.assertEqual(report["total_defective"], 0)

    def test_empty_product_has_zero_owners_and_zero_value(self):
        p = save_product(self.conn, sku="P-03", name="New Item", unit="piece", selling_price="250.00")
        report = product_breakdown(self.conn, p)
        self.assertEqual(report["owners"], [])
        self.assertEqual(report["total_available"], 0)
        self.assertEqual(report["total_value_paisa"], 0)

    def test_nonexistent_product_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "no longer"):
            product_breakdown(self.conn, "no-such-product")

    def test_search_motorcycle_in_both_inventory_views(self):
        collective = inventory_collective(self.conn, "CG 125")
        by_investor = inventory_by_investor(self.conn, "Honda")
        self.assertEqual([r["id"] for r in collective], [self.pid])
        self.assertEqual({r["investor_id"] for r in by_investor}, {self.a,self.b})
        self.assertTrue(all(r["product_id"] == self.pid for r in by_investor))

    def test_product_drilldown_does_not_write_to_database(self):
        self.conn.commit()
        before = self.conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0]
        product_breakdown(self.conn, self.pid)
        after = self.conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0]
        self.assertEqual(before, after)
