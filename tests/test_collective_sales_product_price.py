from __future__ import annotations
import unittest

from app.collective_inventory import connect_collective
from app.collective_sales import sale_products
from scripts.migrate_collective_201_to_202 import upgrade
from tests.test_collective_migration import CollectiveMigrationTests, MIGRATION


class CollectiveSaleProductPriceContractTests(unittest.TestCase):
    def setUp(self):
        self.fixture = CollectiveMigrationTests()
        self.fixture.setUp()
        MIGRATION.migrate(
            self.fixture.source,
            self.fixture.candidate,
            self.fixture.backup,
        )
        self.v202 = self.fixture.root / "shop_collective_candidate_v202.db"
        upgrade(self.fixture.candidate, self.v202)
        self.conn = connect_collective(self.v202)

    def tearDown(self):
        self.conn.close()
        self.fixture.tearDown()

    def test_sale_products_include_default_selling_price_paisa(self):
        products = sale_products(self.conn)
        self.assertTrue(products, "Fixture should contain at least one product with stock.")
        product = next(row for row in products if row["id"] == "p1")
        self.assertIn("default_selling_price_paisa", product)
        self.assertEqual(product["default_selling_price_paisa"], 5000)
        self.assertEqual(str(product["available_qty"]), "4")

    def test_each_sale_product_price_matches_products_master(self):
        products = sale_products(self.conn)
        for product in products:
            expected = self.conn.execute(
                "SELECT default_selling_price_paisa FROM products WHERE id=?",
                (product["id"],),
            ).fetchone()[0]
            self.assertEqual(product["default_selling_price_paisa"], expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
