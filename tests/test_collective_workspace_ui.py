"""Integration checks for on-demand loading and the combined contact forms."""
from contextlib import closing
import os
from pathlib import Path
import shutil
import sys
import tempfile
import tkinter as tk
from tkinter import font, ttk
import unittest
from unittest.mock import patch

from app.collective_desktop import CollectiveDesktop
from app.collective_inventory import connect_collective, inventory_snapshot, CollectiveInventoryError
from app.collective_master import save_motorcycle_model, save_product
from app.runtime_paths import template_database_path
from tests.ui_wait import wait_loaded


class WorkspaceUITests(unittest.TestCase):
    def setUp(self):
        if os.name != "nt" and sys.platform != "darwin" and not os.getenv("DISPLAY"):
            self.skipTest("Desktop tests require a graphical display.")
        folder = tempfile.TemporaryDirectory(prefix="MSPS_Workspace_Test_")
        self.addCleanup(folder.cleanup)
        options = patch.dict(os.environ, {"APPDATA": folder.name, "LOCALAPPDATA": folder.name})
        options.start()
        self.addCleanup(options.stop)
        path = Path(folder.name) / "test.db"
        shutil.copyfile(template_database_path(), path)
        self.conn = connect_collective(path)
        self.addCleanup(self.conn.close)
        self.errors = []
        self.app = CollectiveDesktop(self.conn)
        self.addCleanup(self.app.destroy)
        self.app.report_callback_exception = lambda typ, value, tb: self.errors.append(value)

    def tearDown(self):
        if hasattr(self, "app"):
            self.assertEqual(self.errors, [])
            self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def open(self, slot):
        self.app.tabs.select(slot)
        return wait_loaded(self.app, slot)

    def test_startup_builds_only_dashboard_and_visits_reuse_existing_forms(self):
        app = self.app
        self.assertEqual(len(app.tabs.tabs()), 6)
        self.assertEqual(app.tabs.select(), str(app.dashboard))
        self.assertTrue(all(slot.content is None for slot in app.page_choices.values()))
        self.assertEqual(app.dashboard.notice.winfo_manager(), "pack")
        dashboard = wait_loaded(app, app.dashboard)
        self.assertEqual(dashboard.current_period_label, "This Month")
        self.assertEqual([slot.title for slot in app.page_choices.values() if slot.content], ["Dashboard"])
        self.assertEqual(dashboard.filters.heading["style"], "Page.TLabel")
        self.assertEqual(font.Font(root=app, font=ttk.Style(app).lookup("Page.TLabel", "font"))["size"], 17)
        sales = self.open(app.sales)
        sales.customer_name.insert(0, "Draft customer")
        self.open(app.inventory)
        self.assertIs(self.open(app.sales), sales)
        self.assertEqual(sales.customer_name.get(), "Draft customer")
        self.assertIsNone(sales.workspaces["payments"])

    def test_switching_away_cancels_pending_page_work_and_errors_can_retry(self):
        app = self.app
        wait_loaded(app, app.dashboard)
        app.tabs.select(app.reports)
        app._sync_page_choice()
        app.tabs.select(app.dashboard)
        done = tk.BooleanVar(app)
        app.after(25, done.set, True)
        app.wait_variable(done)
        self.assertIsNone(app.reports.content)

        original = app.inventory.factory
        with patch.object(app.inventory, "factory", side_effect=ValueError("test loading error")):
            app.tabs.select(app.inventory)
            app._sync_page_choice()
            app._sync_page_choice()
            done = tk.BooleanVar(app)
            app.after(30, done.set, True)
            app.wait_variable(done)
        retry = app.inventory.notice.winfo_children()[-1]
        self.assertEqual(retry["text"], "Try again")
        self.assertIs(app.inventory.factory, original)
        retry.invoke()
        self.assertIsNotNone(wait_loaded(app, app.inventory))

    def test_only_selected_view_refreshes_after_a_write(self):
        app = self.app
        dashboard = wait_loaded(app, app.dashboard)
        inventory = self.open(app.inventory)
        self.assertEqual(inventory.current, "stock")
        self.assertEqual(set(inventory.pages), {"stock"})
        inventory.select_workspace("products")
        products = inventory.pages["products"]
        with patch.object(dashboard, "refresh", wraps=dashboard.refresh) as monitor:
            save_product(self.conn, sku="PREVIEW", name="Preview part", unit="piece",
                         selling_price="25", minimum_qty="2")
            app.refresh_all()
            wait_loaded(app, app.inventory)
            monitor.assert_not_called()
            self.assertTrue(any(r["sku"] == "PREVIEW" for r in products.records.values()))
            self.open(app.dashboard)
            monitor.assert_called_once()
            self.assertEqual(dashboard.metrics["low"].get(), "1")
            self.open(app.inventory)
            self.open(app.dashboard)
            monitor.assert_called_once()

    def test_stock_lists_saved_fitment_and_opens_full_product_editor(self):
        honda = save_motorcycle_model(self.conn, make="Honda", model="CD 70")
        suzuki = save_motorcycle_model(self.conn, make="Suzuki", model="GD 110", year="2025")
        first = save_product(self.conn, sku="CF-001", name="Carburetor filter", unit="piece",
                             selling_price="25", model_ids=[honda])
        second = save_product(self.conn, sku="CF-002", name="Carburetor filter", unit="piece",
                              selling_price="25", model_ids=[suzuki])

        inventory = self.open(self.app.inventory)
        self.assertEqual(list(inventory.buttons), ["stock", "incoming", "returns", "adjustments"])
        self.assertEqual(inventory.buttons["incoming"]["text"], "Receive Delivery")
        stock = inventory.pages["stock"]
        self.app.update()
        self.assertEqual(stock.tree.columns[2][:2], ("models", "Compatible motorcycle models"))
        self.assertEqual(dict(stock.tree._rows)[first][2], ["Honda CD 70"])
        self.assertEqual(dict(stock.tree._rows)[second][2], ["Suzuki GD 110 (2025)"])
        self.assertTrue(stock.add_product.winfo_ismapped())

        stock.add_product.invoke()
        editor = inventory.pages["products"]
        self.assertEqual(inventory.current, "products")
        for key, value in (("sku", "NEW-01"), ("name", "Gear pin"), ("unit", "piece"), ("price", "32.50")):
            editor.entries[key].insert(0, value)
        with patch("app.shop_dialogs.showerror", side_effect=AssertionError):
            editor.save_new()
        wait_loaded(self.app, self.app.inventory)
        inventory.buttons["stock"].invoke()
        self.app.update()
        self.assertEqual(inventory.current, "stock")
        displayed = {values[0]: values for _, values in stock.tree._rows}
        self.assertIn("NEW-01", displayed)
        self.assertEqual(displayed["NEW-01"][2], [])
        self.assertIn("No models linked", [stock.tree.canvas.itemcget(item, "text")
                                          for item in stock.tree.canvas.find_withtag("models")])

    def test_contact_forms_keep_fields_and_drafts_and_update_sales_choices(self):
        app = self.app
        self.open(app.sales)
        contacts = self.open(app.contacts)
        self.assertEqual(app.page_choice.get(), "Distributors / Customers")
        self.assertEqual(contacts.forms, {})
        contacts.buttons["distributor"].invoke()
        dist = contacts.forms["distributor"]
        self.assertEqual(set(dist.entries), {"name", "mobile", "contact", "address", "notes"})
        dist.entries["name"].insert(0, "Test Distribution")
        with patch("app.shop_dialogs.showerror") as invalid:
            dist.save(None)
            invalid.assert_called_once()
        contacts.buttons["customer"].invoke()
        customer = contacts.forms["customer"]
        self.assertEqual(set(customer.entries), {"name", "shop", "phone", "address"})
        self.assertFalse(dist.winfo_ismapped())
        customer.entries["name"].insert(0, "Test customer")
        customer.entries["shop"].insert(0, "Test workshop")
        customer.save(None)
        wait_loaded(app, app.contacts)
        contacts.buttons["distributor"].invoke()
        self.assertEqual(dist.entries["name"].get(), "Test Distribution")
        dist.entries["mobile"].insert(0, "0300 1234567")
        dist.entries["contact"].insert(0, "Dispatch desk")
        dist.entries["notes"].insert(0, "Morning deliveries")
        dist.save(None)
        wait_loaded(app, app.contacts)
        self.assertEqual(len(dist.records), 1)
        sales = self.open(app.sales)
        self.assertTrue(any("Test Distribution" in label for label in sales.distributor_map))
        self.open(app.contacts)
        ident = next(iter(dist.records))
        dist.tree.selection_set(ident)
        app.update()
        self.assertEqual(dist.entries["notes"].get(), "Morning deliveries")
        self.assertEqual(dist.entries["contact"].get(), "Dispatch desk")
        dist.active.set(False)
        dist.update_button.invoke()
        wait_loaded(app, app.contacts)
        sales = self.open(app.sales)
        self.assertTrue(any("Test workshop" in label for label in sales.customer_map))
        self.assertFalse(any("Test Distribution" in label for label in sales.distributor_map))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM distributors").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT notes FROM distributors").fetchone()[0], "Morning deliveries")


class InventoryTotalsTests(unittest.TestCase):
    def test_summary_retains_exact_value_rounding_and_mismatch_detection(self):
        from app.collective_inventory import receive_stock
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "test.db"
            shutil.copyfile(template_database_path(), target)
            with closing(connect_collective(target)) as conn:
                product = save_product(conn, sku="CF", name="Carburetor filter", unit="piece",
                                       selling_price="100", minimum_qty="1")
                receive_stock(conn, invoice_number="IN-01", invoice_date="2026-12-01",
                              supplier_id=None, lines=[{"product_id": product, "quantity": ".333", "unit_cost": ".01"}] * 2)
                detailed = inventory_snapshot(conn)
                self.assertEqual(len(detailed.pop("products")[0]["layers"]), 2)
                summary = inventory_snapshot(conn, include_details=False)
                self.assertEqual(summary.pop("products"), [])
                self.assertEqual(summary, detailed)
                self.assertEqual(summary["collective_value_paisa"], 0)
                conn.execute("UPDATE collective_inventory_balances SET available_qty = 5")
                with self.assertRaises(CollectiveInventoryError):
                    inventory_snapshot(conn, include_details=False)


if __name__ == "__main__":
    unittest.main()
