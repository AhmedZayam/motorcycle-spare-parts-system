"""Phase 2.3 read-only, owner-safe FIFO stock valuation regression tests."""
from decimal import Decimal
from pathlib import Path
import sqlite3
from contextlib import closing
import tempfile
import unittest

from app.db import connect
from app.store import save_product, save_investor
from app.stock_entry import receive_stock, add_motorcycle_model
from app.valuation import snapshot, investor_products, StockValuationError, quantity_text

ROOT = Path(__file__).resolve().parents[1]


class StockValuationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "test_shop.db"
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.executescript((ROOT / "database" / "schema.sql").read_text(encoding="utf-8"))
        self.c = connect(self.db)
        self.brake = save_product(self.c, sku="BRK-01", name="Brake Shoe", unit="pair", selling_price="320", minimum_qty="25")
        self.oil = save_product(self.c, sku="OIL-01", name="Engine Oil", unit="bottle", selling_price="750", minimum_qty="5")
        self.a = save_investor(self.c, code="OWN-001", name="Investor A")
        self.b = save_investor(self.c, code="OWN-002", name="Investor B")
        self.invoices = 0

    def tearDown(self):
        self.c.close()
        self.tmp.cleanup()

    def receive(self, lines):
        self.invoices += 1
        return receive_stock(self.c, invoice_number=f"FACT-{self.invoices}", invoice_date="2026-11-21", lines=lines)

    def line(self, product, investor, qty, cost):
        return {"product_id": product, "investor_id": investor, "quantity": str(qty), "unit_cost": str(cost)}

    def test_empty_dashboard_uses_zero_and_all_active_investors(self):
        s = snapshot(self.c)
        self.assertEqual(s["collective_value_paisa"], 0)
        self.assertEqual(s["active_stock_product_count"], 0)
        self.assertEqual(s["investor_count"], 2)
        self.assertEqual(s["low_stock_count"], 2)
        self.assertEqual(len(s["products_by_investor"]), 0)

    def test_each_investors_stock_cost_is_separate(self):
        self.receive([self.line(self.brake, self.a, 100, "240"), self.line(self.brake, self.b, 80, "250")])
        s = snapshot(self.c)
        sums = {i["code"]: i["value_paisa"] for i in s["investors"]}
        self.assertEqual(sums, {"OWN-001": 2400000, "OWN-002": 2000000})
        self.assertEqual(s["collective_value_paisa"], 4400000)
        self.assertEqual(s["active_stock_product_count"], 1)
        self.assertEqual(s["low_stock_count"], 1)  # Engine Oil is still empty.

    def test_same_owner_product_two_fifo_cost_layers(self):
        self.receive([self.line(self.brake, self.a, 12, "240.00")])
        self.receive([self.line(self.brake, self.a, 7, "260.00")])
        _, rows = investor_products(self.c, self.a)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["available"], Decimal("19"))
        self.assertEqual(rows[0]["value_paisa"], 470000)
        self.assertEqual([p["unit_cost_paisa"] for p in rows[0]["layers"]], [24000, 26000])

    def test_partial_batch_remaining_stock_revalues_without_old_cost(self):
        self.receive([self.line(self.brake, self.a, 10, "240"), self.line(self.brake, self.a, 10, "260")])
        first = self.c.execute("SELECT id FROM inventory_batches ORDER BY received_at, id LIMIT 1").fetchone()[0]
        with self.c:
            self.c.execute("UPDATE inventory_batches SET remaining_quantity=5 WHERE id=?", (first,))
            self.c.execute("UPDATE inventory_balances SET available_qty=15 WHERE product_id=? AND investor_id=?", (self.brake, self.a))
        _, rows = investor_products(self.c, self.a)
        self.assertEqual(rows[0]["value_paisa"], 380000)
        self.assertEqual(rows[0]["available"], Decimal("15"))

    def test_quantities_and_cost_round_each_remaining_batch_to_paisa(self):
        self.receive([self.line(self.oil, self.a, "0.125", "0.12")])
        _, rows = investor_products(self.c, self.a)
        self.assertEqual(rows[0]["value_paisa"], 2)  # 0.125 * 12 paisa = 1.5 -> 2.
        self.assertEqual(quantity_text(rows[0]["available"]), "0.125")

    def test_multiple_product_types_have_separate_units_and_values(self):
        self.receive([self.line(self.brake, self.a, 10, 200), self.line(self.oil, self.a, 3, 500)])
        owner, rows = investor_products(self.c, self.a)
        self.assertEqual(owner["product_count"], 2)
        self.assertEqual(owner["value_paisa"], 350000)
        self.assertEqual([(r["sku"], r["unit"]) for r in rows], [("BRK-01", "pair"), ("OIL-01", "bottle")])
        # Do NOT aggregate 10 pairs + 3 bottles as a meaningful single count.

    def test_defective_stock_displayed_but_not_valued(self):
        self.receive([self.line(self.brake, self.a, 8, 100)])
        with self.c:
            self.c.execute("UPDATE inventory_balances SET defective_qty=4 WHERE product_id=? AND investor_id=?", (self.brake, self.a))
        owner, rows = investor_products(self.c, self.a)
        self.assertEqual(owner["value_paisa"], 80000)
        self.assertEqual(rows[0]["defective"], Decimal("4"))
        self.assertEqual(snapshot(self.c)["collective_value_paisa"], 80000)

    def test_defective_only_product_visible_even_with_zero_fifo(self):
        with self.c:
            self.c.execute("INSERT INTO inventory_balances(product_id, investor_id, available_qty, defective_qty, updated_at) VALUES(?,?,0,3,'2026-11-21')", (self.brake,self.a))
        owner, rows = investor_products(self.c, self.a)
        self.assertEqual(owner["product_count"], 0)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["value_paisa"], 0)
        self.assertEqual(rows[0]["defective"], Decimal("3"))

    def test_search_by_name_sku_and_compatible_motorcycles(self):
        h = add_motorcycle_model(self.c, make="Honda", model="CD-70", year="2014")
        with self.c:
            self.c.execute("INSERT INTO product_compatibility(product_id,motorcycle_model_id) VALUES (?,?)", (self.brake,h))
        self.receive([self.line(self.brake,self.a,10,200), self.line(self.oil,self.a,4,500)])
        _, by_model = investor_products(self.c, self.a, "cd-70")
        self.assertEqual([r["sku"] for r in by_model], ["BRK-01"])
        self.assertEqual(investor_products(self.c, self.a, "OIL-01")[1][0]["unit"], "bottle")
        self.assertEqual(investor_products(self.c, self.a, "not-exist")[1], [])

    def test_inactive_investor_with_stock_remains_visible(self):
        self.receive([self.line(self.brake,self.a,10,100)])
        with self.c:
            self.c.execute("UPDATE investors SET is_active=0 WHERE id=?", (self.a,))
        s = snapshot(self.c)
        owner = next(i for i in s["investors"] if i["id"] == self.a)
        self.assertFalse(owner["is_active"])
        self.assertEqual(owner["value_paisa"], 100000)

    def test_positive_balance_with_no_batch_is_rejected(self):
        with self.c:
            self.c.execute("INSERT INTO inventory_balances(product_id, investor_id, available_qty, defective_qty, updated_at) VALUES(?,?,9,0,'now')", (self.brake,self.a))
        with self.assertRaisesRegex(StockValuationError,"Stock mismatch"):
            snapshot(self.c)

    def test_partial_mismatch_is_rejected_instead_of_showing_wrong_total(self):
        self.receive([self.line(self.brake,self.a,10,100)])
        with self.c:
            self.c.execute("UPDATE inventory_balances SET available_qty=12 WHERE product_id=? AND investor_id=?", (self.brake,self.a))
        with self.assertRaisesRegex(StockValuationError,"Stock mismatch"):
            investor_products(self.c,self.a)

    def test_batch_without_balance_is_rejected(self):
        self.receive([self.line(self.brake,self.a,10,100)])
        with self.c:
            self.c.execute("DELETE FROM inventory_balances WHERE product_id=? AND investor_id=?",(self.brake,self.a))
        with self.assertRaisesRegex(StockValuationError,"Stock mismatch"):
            snapshot(self.c)

    def test_read_only_does_not_change_business_or_sync_rows(self):
        self.receive([self.line(self.brake,self.a,6,200)])
        before = self.c.total_changes
        before_outbox = self.c.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0]
        s = snapshot(self.c)
        owner, products = investor_products(self.c, self.a)
        self.assertEqual(s["collective_value_paisa"], owner["value_paisa"])
        self.assertEqual(self.c.total_changes, before)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0], before_outbox)
        self.assertEqual(self.c.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_refresh_after_reopening_database(self):
        self.receive([self.line(self.brake,self.a,11,200)])
        self.c.close()
        self.c = connect(self.db)
        self.assertEqual(snapshot(self.c)["collective_value_paisa"], 220000)

    def test_invalid_investor_selection_not_replaced_with_other_owners_stock(self):
        self.receive([self.line(self.brake,self.b,9,300)])
        with self.assertRaises(ValueError):
            investor_products(self.c, "does-not-exist")
        _, a_products = investor_products(self.c, self.a)
        self.assertEqual(a_products, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
