from __future__ import annotations
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "app" / "collective_payments_ui.py"
DESKTOP = ROOT / "app" / "collective_desktop.py"


class CollectivePaymentsUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ui_source = UI.read_text(encoding="utf-8")
        cls.desktop_source = DESKTOP.read_text(encoding="utf-8")
        cls.ui_ast = ast.parse(cls.ui_source)
        cls.desktop_ast = ast.parse(cls.desktop_source)

    def test_payment_tab_class_exists(self):
        names = {node.name for node in self.ui_ast.body if isinstance(node, ast.ClassDef)}
        self.assertIn("CollectivePaymentsTab", names)

    def test_payment_tab_uses_collective_payment_service(self):
        for name in ("customer_groups", "customer_invoices", "customer_payment_history",
                     "payment_summary", "preview_receipt", "post_payment"):
            self.assertIn(name, self.ui_source)

    def test_payment_post_requires_confirmation(self):
        self.assertIn("messagebox.askyesno", self.ui_source)
        self.assertIn("post_payment(", self.ui_source)

    def test_payment_post_uses_idempotency_key(self):
        self.assertIn("idempotency_key=str(uuid.uuid4())", self.ui_source)

    def test_investor_allocation_ui_is_not_reused(self):
        self.assertNotIn("investor_receivables", self.ui_source)
        self.assertNotIn("payment_investor_allocations", self.ui_source)

    def test_desktop_registers_customer_payments_tab(self):
        self.assertIn("from .collective_payments_ui import CollectivePaymentsTab", self.desktop_source)
        self.assertIn('("payments", "Customer Payment")', self.desktop_source)
        self.assertIn('CollectivePaymentsTab(self, self.app)', self.desktop_source)
        self.assertNotIn('self._add(CollectivePaymentsTab', self.desktop_source)


    def test_payment_workspace_uses_the_universal_scroll_page(self):
        self.assertIn('from .page_scroll import ScrollPage', self.ui_source)
        self.assertIn('class CollectivePaymentsTab(ScrollPage):', self.ui_source)
        self.assertIn('super().__init__(master, padding=(12, 8), background=theme.BG)', self.ui_source)
        self.assertNotIn('bind_all("<MouseWheel>"', self.ui_source)

    def test_customer_selector_uses_customer_master_groups(self):
        self.assertIn('customer_groups(self.app.conn, include_fully_paid=True)', self.ui_source)
        self.assertIn('No eligible invoices', self.ui_source)
        self.assertIn('Historical investor-linked invoices', self.ui_source)

    def test_sales_workspace_exposes_invoice_financial_position(self):
        self.assertIn('Invoice Financial Position', self.desktop_source)
        self.assertIn('collective_financial_summary', self.desktop_source)
        self.assertNotIn('legacy_financial_summary', self.desktop_source)
        self.assertIn('Invoice total (PKR)', self.desktop_source)
        self.assertIn('Outstanding (PKR)', self.desktop_source)

    def test_payment_history_is_present(self):
        self.assertIn("Payment history", self.ui_source)
        self.assertIn("customer_payment_history", self.ui_source)


if __name__ == "__main__":
    unittest.main()
