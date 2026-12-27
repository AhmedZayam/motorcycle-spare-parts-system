from __future__ import annotations
import sqlite3
import unittest

from tests.test_collective_migration import CollectiveMigrationTests, MIGRATION
from app.collective_master import (
    list_products, save_product, list_customers, save_customer,
    list_motorcycle_models, save_motorcycle_model, product_model_ids,
)


class CollectiveMasterTests(unittest.TestCase):
    def setUp(self):
        self.fixture = CollectiveMigrationTests()
        self.fixture.setUp()
        MIGRATION.migrate(self.fixture.source, self.fixture.candidate, self.fixture.backup)
        self.conn = sqlite3.connect(self.fixture.candidate)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")

    def tearDown(self):
        self.conn.close()
        self.fixture.tearDown()

    def test_product_create_writes_collective_outbox_and_compatibility(self):
        model_id = save_motorcycle_model(self.conn, make="Honda", model="CD 70", year="2026")
        product_id = save_product(
            self.conn, sku="NEW-001", name="Brake Lever", unit="piece",
            selling_price="125.50", minimum_qty="2.500", model_ids=[model_id],
        )
        row = self.conn.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
        self.assertEqual(row["default_selling_price_paisa"], 12550)
        self.assertEqual(str(row["minimum_stock_qty"]), "2.5")
        self.assertEqual(product_model_ids(self.conn, product_id), [model_id])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM collective_sync_outbox WHERE entity_type='products'").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM collective_sync_outbox WHERE entity_type='motorcycle_models'").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0], 1)

    def test_product_update_preserves_id_and_replaces_compatibility(self):
        m1 = save_motorcycle_model(self.conn, make="Honda", model="CD 70")
        m2 = save_motorcycle_model(self.conn, make="Yamaha", model="YB 125")
        product_id = save_product(self.conn, sku="NEW-002", name="Mirror", unit="pair", selling_price="300", model_ids=[m1])
        updated = save_product(self.conn, sku="NEW-002", name="Mirror Set", unit="pair", selling_price="350", active=False, model_ids=[m2], row_id=product_id)
        self.assertEqual(updated, product_id)
        self.assertEqual(product_model_ids(self.conn, product_id), [m2])
        row = self.conn.execute("SELECT product_name,is_active,default_selling_price_paisa FROM products WHERE id=?", (product_id,)).fetchone()
        self.assertEqual((row["product_name"], row["is_active"], row["default_selling_price_paisa"]), ("Mirror Set", 0, 35000))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM collective_sync_outbox WHERE entity_type='products'").fetchone()[0], 2)

    def test_duplicate_sku_rejected_without_partial_write(self):
        before = self.conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        with self.assertRaisesRegex(ValueError, "SKU is already registered"):
            save_product(self.conn, sku="SKU-1", name="Duplicate", unit="piece", selling_price="10")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM products").fetchone()[0], before)

    def test_invalid_minimum_stock_rejected(self):
        with self.assertRaisesRegex(ValueError, "Minimum stock"):
            save_product(self.conn, sku="NEW-003", name="Test", unit="piece", selling_price="10", minimum_qty="-1")

    def test_customer_create_update_and_collective_outbox(self):
        customer_id = save_customer(self.conn, name="New Workshop", shop="New Shop", phone="03001234567", address="Karachi")
        self.assertEqual(list_customers(self.conn, "New Workshop")[0]["id"], customer_id)
        save_customer(self.conn, name="New Workshop Updated", shop="New Shop", phone="03007654321", address="Karachi", active=False, row_id=customer_id)
        row = self.conn.execute("SELECT customer_name,phone_number,is_active FROM customers WHERE id=?", (customer_id,)).fetchone()
        self.assertEqual(tuple(row), ("New Workshop Updated", "03007654321", 0))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM collective_sync_outbox WHERE entity_type='customers'").fetchone()[0], 2)

    def test_duplicate_motorcycle_model_rejected_case_insensitively(self):
        save_motorcycle_model(self.conn, make="Honda", model="CD 70", year="2026")
        with self.assertRaisesRegex(ValueError, "already exists"):
            save_motorcycle_model(self.conn, make="HONDA", model="cd 70", year="2026")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM motorcycle_models WHERE LOWER(model_name)='cd 70'").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
