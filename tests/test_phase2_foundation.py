"""Phase 2 master-data and offline desktop service regression tests."""
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from app.db import connect, DatabaseNotReady
from app.auth import create_initial_account, authenticate, has_shop_account
from app.store import (save_product, save_investor, save_customer,
                       list_records, inventory_collective, inventory_by_investor)

ROOT = Path(__file__).resolve().parents[1]


class Phase2FoundationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "test_shop.db"
        connection = sqlite3.connect(self.path)
        connection.execute("PRAGMA foreign_keys=ON")
        connection.executescript((ROOT / "database" / "schema.sql").read_text(encoding="utf-8"))
        connection.commit()
        connection.close()
        self.conn = connect(self.path)

    def tearDown(self):
        self.conn.close()
        self.directory.cleanup()

    def test_v11_version_required_and_database_not_created(self):
        missing = Path(self.directory.name) / "nonexistent.db"
        with self.assertRaises(DatabaseNotReady):
            connect(missing)
        self.assertFalse(missing.exists())
        with closing(sqlite3.connect(self.path)) as unversioned, unversioned:
            unversioned.execute("PRAGMA user_version=0")
        with self.assertRaises(DatabaseNotReady):
            connect(self.path)

    def test_shop_login_secure_hash_and_single_account(self):
        self.assertFalse(has_shop_account(self.conn))
        create_initial_account(self.conn,"storeadmin","Sensible-pass123")
        self.assertTrue(authenticate(self.conn,"storeadmin","Sensible-pass123"))
        self.assertFalse(authenticate(self.conn,"storeadmin","badpass"))
        row = self.conn.execute("SELECT password_hash FROM shop_user").fetchone()[0]
        self.assertTrue(row.startswith("pbkdf2_sha256$"))
        self.assertNotIn("Sensible-pass123",row)
        with self.assertRaises(ValueError):
            create_initial_account(self.conn,"secondshop","Sensible-pass123")

    def test_weak_password_rejected(self):
        with self.assertRaises(ValueError):
            create_initial_account(self.conn,"admin","too-short")
        self.assertFalse(has_shop_account(self.conn))

    def test_product_price_paisa_and_search(self):
        ident = save_product(self.conn,sku="SHOE-001",name="Shoepads",unit="pair",selling_price="350.75",minimum_qty="5.125")
        row = self.conn.execute("SELECT * FROM products WHERE id=?",(ident,)).fetchone()
        self.assertEqual(row["default_selling_price_paisa"],35075)
        self.assertEqual(row["minimum_stock_qty"],5.125)
        self.assertEqual(len(list_records(self.conn,"products","shoe")),1)
        self.assertEqual(len(list_records(self.conn,"products","unrelated")),0)

    def test_update_preserves_entity_and_creates_separate_events(self):
        ident = save_product(self.conn,sku="BRK",name="Brake",unit="piece",selling_price="25.00")
        save_product(self.conn,sku="BRK",name="Brake New",unit="piece",selling_price="26.00",active=False,row_id=ident)
        row = self.conn.execute("SELECT * FROM products WHERE id=?",(ident,)).fetchone()
        self.assertEqual((row["is_active"],row["default_selling_price_paisa"]),(0,2600))
        outbox = self.conn.execute("SELECT idempotency_key,operation,payload_json FROM sync_outbox ORDER BY rowid").fetchall()
        self.assertEqual([r[1] for r in outbox],["INSERT","UPDATE"])
        self.assertNotEqual(outbox[0][0],outbox[1][0])
        self.assertIn("Brake New",outbox[1][2])

    def test_invalid_product_does_not_create_sync_event(self):
        for bad_price in ("3.456","-1","nan","infinity","abc"):
            with self.subTest(bad_price=bad_price), self.assertRaises(ValueError):
                save_product(self.conn,sku="P-001",name="P",unit="pair",selling_price=bad_price)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM products").fetchone()[0],0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0],0)

    def test_duplicate_sku_rolled_back_without_outbox_entry(self):
        save_product(self.conn,sku="U-1",name="One",unit="piece",selling_price="1")
        with self.assertRaises(sqlite3.IntegrityError):
            save_product(self.conn,sku="U-1",name="Two",unit="piece",selling_price="2")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM products").fetchone()[0],1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0],1)

    def test_investor_and_customer_master_data(self):
        investor_id = save_investor(self.conn,code="OWN-001",name="Investor A",phone="03000000000")
        customer_id = save_customer(self.conn,name="Shop contact",shop="Spare Parts Shop",phone="03110000000")
        self.assertEqual(len(list_records(self.conn,"investors","OWN-001")),1)
        self.assertEqual(len(list_records(self.conn,"customers","Spare")),1)
        save_investor(self.conn,code="OWN-001",name="Investor A",active=False,row_id=investor_id)
        save_customer(self.conn,name="Shop contact",shop="New Shop",active=False,row_id=customer_id)
        self.assertEqual(self.conn.execute("SELECT is_active FROM investors WHERE id=?",(investor_id,)).fetchone()[0],0)
        self.assertEqual(self.conn.execute("SELECT is_active FROM customers WHERE id=?",(customer_id,)).fetchone()[0],0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0],4)

    def test_inventory_view_only_reflects_persisted_balances(self):
        product_id = save_product(self.conn,sku="SP-10",name="Shoepads",unit="pair",selling_price="350")
        investor_id = save_investor(self.conn,code="OWN-001",name="Investor A")
        self.assertEqual(inventory_collective(self.conn)[0]["available"],0)
        self.assertEqual(len(inventory_by_investor(self.conn)),0)
        with self.conn:
            self.conn.execute("""
                INSERT INTO inventory_balances(product_id,investor_id,available_qty,defective_qty,updated_at)
                VALUES(?,?,25,2,'2026-11-21T00:00:00Z')
            """,(product_id,investor_id))
        summary = inventory_collective(self.conn)
        detail = inventory_by_investor(self.conn)
        self.assertEqual((summary[0]["available"],summary[0]["defective"]),(25,2))
        self.assertEqual((detail[0]["available_qty"],detail[0]["defective_qty"]),(25,2))
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(),[])

    def test_invalid_table_name_rejected(self):
        with self.assertRaises(ValueError):
            list_records(self.conn,"sqlite_master")


if __name__ == "__main__":
    unittest.main(verbosity=2)
