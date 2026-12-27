"""Desktop tests for the guided customer receipt workflow."""
from datetime import date
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from app.collective_desktop import CollectiveDesktop
from app.collective_inventory import connect_collective, receive_stock, save_distributor
from app.collective_master import save_customer, save_product
from app.collective_payments import reconcile_customer_payments
from app.collective_sales import invoice_detail, post_collective_sale
from app.runtime_paths import template_database_path
from tests.ui_wait import wait_loaded


class PaymentWorkflowTests(unittest.TestCase):
    def setUp(self):
        if os.name != "nt" and sys.platform != "darwin" and not os.getenv("DISPLAY"):
            self.skipTest("Desktop tests require a graphical display.")
        folder = tempfile.TemporaryDirectory(prefix="MSPS_Payment_Workflow_")
        self.addCleanup(folder.cleanup)
        options = patch.dict(os.environ, {"APPDATA": folder.name, "LOCALAPPDATA": folder.name})
        options.start()
        self.addCleanup(options.stop)
        path = Path(folder.name) / "test.db"
        shutil.copyfile(template_database_path(), path)
        self.conn = connect_collective(path)
        self.addCleanup(self.conn.close)
        day = date.today().isoformat()
        product = save_product(self.conn, sku="CF", name="Carburetor filter", unit="piece",
                               selling_price="250.00")
        distributor = save_distributor(self.conn, name="Test distributor", mobile="03000000000")
        customer = save_customer(self.conn, name="Test customer")
        receive_stock(self.conn, invoice_number="IN-01", invoice_date=day, supplier_id=None,
                      lines=[{"product_id": product, "quantity": "10", "unit_cost": "50"}])
        self.invoice_ids = []
        for amount in ("150", "250"):
            sale = post_collective_sale(
                self.conn, sale_type="DISTRIBUTION_RUN", actual_sale_date=day,
                customer_id=customer, customer_name="Test customer", distributor_id=distributor,
                lines=[{"product_id": product, "quantity": "1", "unit_price": amount, "discounted_price": amount}],
            )
            self.invoice_ids.append(sale["sale_id"])
        self.app = CollectiveDesktop(self.conn)
        self.addCleanup(self.app.destroy)
        self.errors = []
        self.app.report_callback_exception = lambda typ, value, tb: self.errors.append(value)
        self.app.geometry("900x620")
        self.app.tabs.select(self.app.sales)
        sales = wait_loaded(self.app, self.app.sales)
        self.assertEqual(sales.workspace_buttons["payments"]["text"], "Customer Payment")
        sales.workspace_buttons["payments"].invoke()
        self.app.update()
        self.pay = sales.workspaces["payments"]

    def tearDown(self):
        if hasattr(self, "app"):
            self.assertEqual(self.errors, [])

    def test_split_payment_posts_one_receipt_and_updates_summary_in_place(self):
        pay = self.pay
        self.assertEqual(pay.step, "receipt")
        self.assertFalse(pay.other_row.winfo_ismapped())
        self.assertEqual(pay.receipt_count_var.get(), "0")
        with patch("app.shop_dialogs.showwarning") as warn:
            pay.primary_button.invoke()
            warn.assert_called_once()
            self.assertEqual(pay.step, "receipt")
        pay.payment_amount.set("220")
        pay.payment_method.set("Other")
        self.app.update()
        self.assertTrue(pay.other_row.winfo_ismapped())
        with patch("app.shop_dialogs.showwarning") as warn:
            pay.primary_button.invoke()
            warn.assert_called_once()
            self.assertEqual(pay.step, "receipt")
        pay.other_method.set("Money order")
        pay.reference.set("REF-220")
        pay.remarks.set("Sample split receipt")
        pay.primary_button.invoke()
        self.app.update()
        self.assertEqual(pay.step, "allocate")
        self.assertTrue(pay.primary_button.winfo_ismapped())
        self.assertLessEqual(pay.add_button.winfo_rooty() + pay.add_button.winfo_height(),
                             pay.canvas.winfo_rooty() + pay.canvas.winfo_height())
        self.assertEqual(pay.canvas.yview()[0], 0.0)
        self.assertEqual(pay.canvas.xview(), (0.0, 1.0))
        pay.invoice_choice.set(next(label for label, uid in pay.invoice_ids_by_label.items()
                                    if uid == self.invoice_ids[0]))
        pay.fill_remaining_amount()
        self.assertEqual(pay.invoice_allocation_amount.get(), "150.00")
        self.assertEqual(pay.staged, [])
        pay.add_allocation()
        pay.invoice_choice.set(next(label for label, uid in pay.invoice_ids_by_label.items()
                                    if uid == self.invoice_ids[1]))
        pay.fill_remaining_amount()
        self.assertEqual(pay.invoice_allocation_amount.get(), "70.00")
        pay.add_allocation()

        pay.step_buttons["history"].invoke()
        self.assertEqual(pay.step, "history")
        pay.primary_button.invoke()
        self.assertEqual(pay.step, "allocate")
        self.assertEqual(len(pay.staged), 2)
        with patch("app.shop_dialogs.askyesno", return_value=False):
            pay.primary_button.invoke()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM collective_customer_payments").fetchone()[0], 0)
        self.assertEqual(len(pay.staged), 2)

        with patch("app.shop_dialogs.askyesno", return_value=True), patch("app.shop_dialogs.showinfo"):
            pay.primary_button.invoke()
        wait_loaded(self.app, self.app.sales)
        self.assertEqual(pay.step, "receipt")
        self.assertEqual(pay.receipt_count_var.get(), "1")
        self.assertEqual(pay.collected_var.get(), "Rs. 220.00")
        self.assertEqual(pay.staged, [])
        self.assertEqual(pay.payment_amount.get(), "")
        receipt = self.conn.execute(
            "SELECT amount_paisa, payment_method, other_method_name, reference_number, remarks "
            "FROM collective_customer_payments"
        ).fetchone()
        self.assertEqual(tuple(receipt), (22000, "OTHER", "Money order", "REF-220", "Sample split receipt"))
        self.assertEqual(invoice_detail(self.conn, self.invoice_ids[0])["outstanding_paisa"], 0)
        self.assertEqual(invoice_detail(self.conn, self.invoice_ids[1])["outstanding_paisa"], 18000)
        self.assertEqual(len(pay.history_tree.get_children()), 2)
        self.assertTrue(reconcile_customer_payments(self.conn)["passed"])


if __name__ == "__main__":
    unittest.main()
