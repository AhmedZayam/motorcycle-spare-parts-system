"""Phase 2.3.3: only linked motorcycle types appear in a product detail list."""
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
from contextlib import closing
import unittest

from app.db import connect
from app.inventory_details import compatible_models, filter_compatible_models, product_breakdown
from app.store import save_product, save_investor
from app.stock_entry import add_motorcycle_model, receive_stock

ROOT = Path(__file__).resolve().parents[1]


class ProductCompatibleListTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        db = Path(self.temp.name) / "test.db"
        with closing(sqlite3.connect(db)) as c, c:
            c.executescript((ROOT / "database" / "schema.sql").read_text(encoding="utf8"))
        self.conn = connect(db)
        self.brake = save_product(self.conn, sku="BR-01", name="Brake Shoe", unit="pair", selling_price="300")
        self.other = save_product(self.conn, sku="OL-01", name="Engine Oil", unit="bottle", selling_price="700")
        self.empty = save_product(self.conn, sku="X-01", name="Not linked", unit="piece", selling_price="100")
        self.honda_70 = add_motorcycle_model(self.conn, make="Honda", model="CD-70", year="2014")
        self.honda_125 = add_motorcycle_model(self.conn, make="Honda", model="CG 125", year="2026")
        self.yamaha = add_motorcycle_model(self.conn, make="Yamaha", model="YBR G", year="2025")
        self.unlinked = add_motorcycle_model(self.conn, make="Suzuki", model="GD 110", year="2019")
        for model_id in (self.honda_70, self.honda_125, self.yamaha):
            self.conn.execute("INSERT INTO product_compatibility(product_id,motorcycle_model_id) VALUES(?,?)",(self.brake,model_id))
        self.conn.execute("INSERT INTO product_compatibility(product_id,motorcycle_model_id) VALUES(?,?)",(self.other,self.unlinked))
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()

    def test_only_current_product_compatibilities_appear(self):
        rows = compatible_models(self.conn, self.brake)
        self.assertEqual({r["id"] for r in rows}, {self.honda_70,self.honda_125,self.yamaha})
        self.assertNotIn(self.unlinked,{r["id"] for r in rows})
        self.assertEqual(len(rows),3)

    def test_search_make_case_insensitive(self):
        rows = compatible_models(self.conn,self.brake)
        self.assertEqual({r["id"] for r in filter_compatible_models(rows,"  hOnDa ")},
                         {self.honda_70,self.honda_125})

    def test_search_model_and_year(self):
        rows = compatible_models(self.conn,self.brake)
        self.assertEqual([r["id"] for r in filter_compatible_models(rows,"CG 125")],[self.honda_125])
        self.assertEqual([r["id"] for r in filter_compatible_models(rows,"2014")],[self.honda_70])
        self.assertEqual([r["id"] for r in filter_compatible_models(rows,"YBR G (2025)")],[self.yamaha])

    def test_search_never_leaks_unlinked_makes(self):
        rows = compatible_models(self.conn,self.brake)
        self.assertEqual(filter_compatible_models(rows,"Suzuki"),[])
        self.assertEqual(filter_compatible_models(rows,"GD 110"),[])
        self.assertEqual(filter_compatible_models(rows,"' OR 1=1 --"),[])

    def test_blank_search_shows_every_linked_model(self):
        rows = compatible_models(self.conn,self.brake)
        self.assertEqual(filter_compatible_models(rows," "),rows)
        self.assertEqual(filter_compatible_models(rows,""),rows)

    def test_product_with_no_models_has_empty_list(self):
        self.assertEqual(compatible_models(self.conn,self.empty),[])
        self.assertEqual(product_breakdown(self.conn,self.empty)["compatible_motorcycle_rows"],[])
        self.assertEqual(product_breakdown(self.conn,self.empty)["compatible_motorcycles"],"—")

    def test_compatibility_stays_visible_when_product_out_of_stock(self):
        result = product_breakdown(self.conn,self.brake)
        self.assertEqual(result["total_available"],0)
        self.assertEqual(len(result["compatible_motorcycle_rows"]),3)

    def test_refresh_reflects_changed_links(self):
        before = compatible_models(self.conn,self.brake)
        self.conn.execute("DELETE FROM product_compatibility WHERE product_id=? AND motorcycle_model_id=?",
                          (self.brake,self.honda_125))
        self.conn.commit()
        after = compatible_models(self.conn,self.brake)
        self.assertEqual({r["id"] for r in after},{self.honda_70,self.yamaha})
        self.assertEqual(len(before),3)

    def test_inventory_values_are_unaffected(self):
        investor = save_investor(self.conn,code="I-1",name="Investor One")
        receive_stock(self.conn,invoice_number="X-INV-100",invoice_date="2026-11-21",
                      lines=[{"product_id":self.brake,"investor_id":investor,
                              "quantity":"10","unit_cost":"240.00"}])
        before = product_breakdown(self.conn,self.brake)
        cnt_before = self.conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0]
        filter_compatible_models(before["compatible_motorcycle_rows"],"Honda")
        after = product_breakdown(self.conn,self.brake)
        cnt_after = self.conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0]
        self.assertEqual(before["total_value_paisa"],240000)
        self.assertEqual(after["total_value_paisa"],240000)
        self.assertEqual(before["total_available"],after["total_available"])
        self.assertEqual(cnt_before,cnt_after)


if __name__ == "__main__":
    unittest.main()
