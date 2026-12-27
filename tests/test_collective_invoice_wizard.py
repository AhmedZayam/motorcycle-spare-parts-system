"""Exercise the sales wizard using the desktop and a disposable schema-204 database."""
from datetime import date
import os
from pathlib import Path
import shutil
import sys
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

from app.collective_desktop import CollectiveDesktop
from app.collective_inventory import connect_collective, receive_stock
from app.collective_invoice_ui import AddDistributorDialog
from app.collective_master import save_product
from app.collective_sales import invoice_detail
from app.runtime_paths import template_database_path
from tests.ui_wait import wait_loaded


class InvoiceWizardTests(unittest.TestCase):
    def setUp(self):
        if os.name != "nt" and sys.platform != "darwin" and not os.getenv("DISPLAY"):
            self.skipTest("Desktop tests require a graphical display.")
        folder = tempfile.TemporaryDirectory(prefix="MSPS_Invoice_Wizard_")
        self.addCleanup(folder.cleanup)
        options = patch.dict(os.environ, {"APPDATA": folder.name, "LOCALAPPDATA": folder.name})
        options.start()
        self.addCleanup(options.stop)
        path = Path(folder.name) / "test.db"
        shutil.copyfile(template_database_path(), path)
        self.conn = connect_collective(path)
        self.addCleanup(self.conn.close)
        product = save_product(self.conn, sku="CF", name="Carburetor filter", unit="piece",
                               selling_price="500.00")
        receive_stock(self.conn, invoice_number="IN-01", invoice_date=date.today().isoformat(),
                      supplier_id=None, lines=[{"product_id": product, "quantity": "10", "unit_cost": "300"}])
        self.app = CollectiveDesktop(self.conn)
        self.addCleanup(self.app.destroy)
        self.errors = []
        self.app.report_callback_exception = lambda typ, value, tb: self.errors.append(value)
        self.app.geometry("900x620")
        wait_loaded(self.app, self.app.dashboard)
        self.app.tabs.select(self.app.sales)
        self.sales = wait_loaded(self.app, self.app.sales)

    def tearDown(self):
        if hasattr(self, "app"):
            self.assertEqual(self.errors, [])

    def add_distributor(self):
        def fill_dialog():
            dialog = next(child for child in self.sales.winfo_children() if isinstance(child, AddDistributorDialog))
            dialog.name.insert(0, "Test distributor")
            dialog.mobile.insert(0, "0300 1234567")
            dialog.ok()
        self.app.after(60, fill_dialog)
        self.sales.add_distributor()

    def test_quick_distributor_guided_checkout_partial_receipt_and_drafts(self):
        sales = self.sales
        self.assertIn("Sales & Payments", self.app.page_choices)
        self.assertNotIn("Customer Payments", self.app.page_choices)
        self.assertIn(self.app.tabs.tab(self.app.contacts, "text"), ("Distributors / Customers", "Distributor/Customer"))
        self.assertEqual(sales.step, 0)
        self.assertIsNone(sales.workspaces["payments"])
        with patch("app.shop_dialogs.showwarning") as warn:
            sales.next_button.invoke()
            warn.assert_called_once()
            self.assertEqual(sales.step, 0)
        self.add_distributor()
        self.assertIn("Test distributor", sales.distributor.get())
        sales.customer_name.insert(0, "Test customer")
        sales.customer_shop.insert(0, "Test workshop")
        sales.save_customer.set(True)
        sales.next_button.invoke()
        self.app.update()
        self.assertEqual(sales.step, 1)
        self.assertEqual(sales.canvas.xview(), (0.0, 1.0))
        sales.quantity.insert(0, "2")
        sales.stage_item()
        sales.next_button.invoke()
        self.app.update()
        self.assertEqual(sales.step, 2)
        sales.payment_status.set("Partially paid")
        sales.payment_changed()
        sales.amount_paid.insert(0, "450")
        sales.show_preview()
        self.assertIn("Amount pending: Rs. 550.00", sales.payment_preview.get())
        sales.select_workspace("payments")
        self.app.update()
        payments = sales.workspaces["payments"]
        self.assertTrue(payments.winfo_ismapped())
        sales.select_workspace("create")
        self.app.update()
        self.assertEqual(sales.amount_paid.get(), "450")
        self.assertEqual(sales.step, 2)
        self.assertEqual(len(sales.items), 1)
        self.assertTrue(sales.next_button.winfo_ismapped())
        self.assertEqual(sales.canvas.yview()[0], 0.0)
        self.assertLessEqual(sales.next_button.winfo_rooty() + sales.next_button.winfo_height(),
                             self.app.winfo_rooty() + self.app.winfo_height())
        with patch("app.shop_dialogs.askyesno", side_effect=[True, False]) as confirm:
            sales.next_button.invoke()
            self.assertEqual(confirm.call_count, 2)
        wait_loaded(self.app, self.app.sales)
        sale_id = self.conn.execute("SELECT id FROM sales").fetchone()[0]
        invoice = invoice_detail(self.conn, sale_id)
        self.assertEqual(invoice["paid_paisa"], 45000)
        self.assertEqual(invoice["outstanding_paisa"], 55000)
        self.assertEqual(invoice["sale"]["distributor_name_snapshot"], "Test distributor")
        self.app.tabs.select(self.app.contacts)
        contacts = wait_loaded(self.app, self.app.contacts)
        contacts.buttons["distributor"].invoke()
        self.assertEqual(len(contacts.forms["distributor"].records), 1)
        self.assertEqual(sales.step, 0)
        self.assertEqual(sales.payment_status.get(), "Pending")
        self.assertEqual(sales.distributor.get(), "")


if __name__ == "__main__":
    unittest.main()
