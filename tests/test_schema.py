from pathlib import Path
import hashlib
import sqlite3
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "database" / "schema.sql"
sys.path.insert(0, str(ROOT / "scripts"))
from database_tools import schema_signature, expected_signature, compare_signatures


class SchemaV11Tests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA.read_text(encoding="utf-8"))

    def tearDown(self):
        self.conn.close()

    def test_schema_version_and_expected_table_count(self):
        self.assertEqual(self.conn.execute("PRAGMA user_version").fetchone()[0], 101)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchone()[0],
            38,
        )

    def test_schema_has_business_rule_triggers_and_reporting_views(self):
        self.assertGreaterEqual(
            self.conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='trigger'").fetchone()[0],
            50,
        )
        views = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='view'")}
        self.assertIn("v_investor_sales_profit", views)
        self.assertIn("v_credit_note_attribution_review", views)
        self.assertIn("v_factory_payment_summary", views)
        self.assertIn("v_sales_return_cost_review", views)

    def test_money_columns_are_integer_paisa(self):
        product_columns = {
            row[1]: row[2].upper()
            for row in self.conn.execute("PRAGMA table_info(products)")
        }
        self.assertEqual(product_columns["default_selling_price_paisa"], "INTEGER")
        self.conn.execute(
            """INSERT INTO investors(id,investor_code,full_name,created_at,updated_at)
               VALUES('inv','OWN-001','Investor', 'now','now')"""
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                """INSERT INTO products
                   (id,sku,product_name,unit_name,default_selling_price_paisa,
                    minimum_stock_qty,is_active,created_at,updated_at)
                   VALUES('p','SKU-1','Product','piece',350.5,0,1,'now','now')"""
            )

    def test_unique_sku_is_enforced(self):
        self.conn.execute(
            """INSERT INTO products
               (id,sku,product_name,unit_name,default_selling_price_paisa,
                minimum_stock_qty,is_active,created_at,updated_at)
               VALUES('p1','SKU-1','Product 1','piece',10000,0,1,'now','now')"""
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                """INSERT INTO products
                   (id,sku,product_name,unit_name,default_selling_price_paisa,
                    minimum_stock_qty,is_active,created_at,updated_at)
                   VALUES('p2','SKU-1','Product 2','piece',10000,0,1,'now','now')"""
            )

    def test_full_schema_signature_matches_reference(self):
        expected = expected_signature(SCHEMA)
        actual = schema_signature(self.conn)
        self.assertEqual(compare_signatures(expected, actual), [])

    def test_integrity_and_foreign_keys(self):
        self.assertEqual(self.conn.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])


    def test_supplierless_factory_invoice_reference_is_still_unique(self):
        self.conn.execute(
            """INSERT INTO purchase_entries
               (id,supplier_id,supplier_invoice_number,supplier_invoice_date,
                entry_timestamp,remarks,created_at)
               VALUES('pe-1',NULL,'FACT-X','2026-11-20','now',NULL,'now')"""
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                """INSERT INTO purchase_entries
                   (id,supplier_id,supplier_invoice_number,supplier_invoice_date,
                    entry_timestamp,remarks,created_at)
                   VALUES('pe-2',NULL,'FACT-X','2026-11-20','now',NULL,'now')"""
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
