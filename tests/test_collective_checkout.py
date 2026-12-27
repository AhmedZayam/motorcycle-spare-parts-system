"""Checkout receipts must reconcile with invoices, stock and both PDF formats."""
from contextlib import closing
from datetime import date
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest

from app.collective_dashboard import financial_snapshot
from app.collective_inventory import connect_collective, inventory_snapshot, receive_stock, save_distributor
from app.collective_master import save_customer, save_product
from app.collective_payments import payment_summary, post_payment, reconcile_customer_payments
from app.collective_sales import invoice_detail, post_collective_sale
from app.invoice_pdf import render_collective_invoice
from app.runtime_paths import template_database_path


class CheckoutTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        file = self.folder / "test.db"
        shutil.copyfile(template_database_path(), file)
        self.conn = connect_collective(file)
        self.addCleanup(self.conn.close)
        self.day = date.today().isoformat()
        self.distributor = save_distributor(self.conn, name="Sample distributor", mobile="03000000000")
        self.product = save_product(self.conn, sku="CF", name="Carburetor filter", unit="piece",
                                    selling_price="500.00")
        receive_stock(self.conn, invoice_number="IN-01", invoice_date=self.day, supplier_id=None,
                      lines=[{"product_id": self.product, "quantity": "10", "unit_cost": "300.00"}])

    def sale(self, **kw):
        options = dict(
            sale_type="DISTRIBUTION_RUN", actual_sale_date=self.day, customer_name="Sample customer",
            distributor_id=self.distributor, customer_shop="Sample workshop",
            lines=[{"product_id": self.product, "quantity": "1", "unit_price": "500", "discounted_price": "450"}],
            invoice_discount="50", tax_percentage="10",
        )
        return post_collective_sale(self.conn, **(options | kw))

    def test_paid_statuses_create_exact_allocations_and_leave_quick_customer_unsaved(self):
        pending = self.sale()
        partial = self.sale(payment_status="Partially paid", amount_paid="100")
        paid = self.sale(payment_status="Paid in full")
        for sale, amount in ((pending, 0), (partial, 10000), (paid, 44000)):
            with self.subTest(invoice=sale["invoice_number"]):
                detail = invoice_detail(self.conn, sale["sale_id"])
                self.assertEqual(detail["sale"]["grand_total_paisa"], 44000)
                self.assertEqual(detail["paid_paisa"], amount)
                self.assertEqual(detail["outstanding_paisa"], 44000 - amount)
                self.assertEqual(sale["outstanding_paisa"], detail["outstanding_paisa"])
                self.assertIsNone(detail["sale"]["customer_id"])
        self.assertEqual(payment_summary(self.conn)["receipt_count"], 2)
        self.assertEqual(payment_summary(self.conn)["collected_paisa"], 54000)
        self.assertEqual(financial_snapshot(self.conn)["customer_outstanding_paisa"], 78000)
        self.assertTrue(reconcile_customer_payments(self.conn)["passed"])
        self.assertEqual(inventory_snapshot(self.conn)["total_available_qty"], 7)
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_save_customer_and_post_later_receipt_to_same_invoice(self):
        sale = self.sale(payment_status="Partially paid", amount_paid="140",
                         payment_method="BANK_TRANSFER", save_customer=True)
        customer_id = invoice_detail(self.conn, sale["sale_id"])["sale"]["customer_id"]
        self.assertIsNotNone(customer_id)
        post_payment(self.conn, customer_key=f"S:{customer_id}", payment_date=self.day,
                     amount="300", payment_method="CASH",
                     invoice_allocations=[{"sale_id": sale["sale_id"], "amount": "300"}])
        invoice = invoice_detail(self.conn, sale["sale_id"])
        self.assertEqual(invoice["paid_paisa"], 44000)
        self.assertEqual(invoice["outstanding_paisa"], 0)

    def test_receipt_failure_rolls_back_invoice_fifo_customer_and_sync_events(self):
        def state():
            return list(self.conn.iterdump())
        before = state()
        self.conn.executescript("""
        CREATE TEMP TRIGGER fail_receipt BEFORE INSERT ON collective_customer_payments
        BEGIN SELECT RAISE(ABORT, 'test rejection'); END;
        """)
        with self.assertRaisesRegex(ValueError, "test rejection"):
            self.sale(payment_status="Paid in full", save_customer=True)
        self.assertEqual(state(), before)
        self.assertFalse(self.conn.in_transaction)
        self.conn.execute("DROP TRIGGER fail_receipt")
        self.assertEqual(self.sale(payment_status="Paid in full")["invoice_number"], "INV-000001")

    def test_bad_partial_amounts_are_rejected_before_stock_is_taken(self):
        for amount in ("", "0", "-1", "440", "500", "100.001"):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                self.sale(payment_status="Partially paid", amount_paid=amount)
        self.assertEqual(inventory_snapshot(self.conn)["total_available_qty"], 10)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 0)

    def test_pdf_displays_status_and_amounts_for_all_three_cases(self):
        try:
            from pypdf import PdfReader
        except ImportError:
            self.skipTest("PDF text extraction requires pypdf.")
        for choice, amount, label, paid, due in (
            ("Pending", "", "Not paid", "0.00", "440.00"),
            ("Partially paid", "100", "Partially paid", "100.00", "340.00"),
            ("Paid in full", "", "Paid in full", "440.00", "0.00"),
        ):
            sale = self.sale(payment_status=choice, amount_paid=amount)
            for paper in ("A4", "THERMAL_80MM"):
                with self.subTest(paper=paper, status=choice):
                    pdf = render_collective_invoice(self.conn, sale["sale_id"], self.folder / "test.pdf", paper=paper)
                    with pdf.open("rb") as stream:
                        extracted = "\n".join(page.extract_text() for page in PdfReader(stream).pages)
                    self.assertIn(label, extracted)
                    self.assertRegex(extracted, rf"Amount paid:?\s+Rs\. {paid.replace('.', '[.]')}")
                    self.assertRegex(extracted, rf"Amount pending:?\s+Rs\. {due.replace('.', '[.]')}")


if __name__ == "__main__":
    unittest.main()
