from __future__ import annotations
import inspect
import unittest

from app.collective_desktop import (
    CollectiveDesktop, CollectiveSalesTab, CollectiveDashboard,
    CollectiveMasterTab, CollectiveIncomingTab, CollectiveInventoryTab,
    CollectiveAdjustmentsTab,
)
from app.invoice_pdf import render_collective_invoice


class CollectiveSalesDesktopWiringTests(unittest.TestCase):
    def test_sales_workspace_is_registered_in_collective_desktop(self):
        source = inspect.getsource(CollectiveDesktop.__init__)
        self.assertIn('CollectiveSalesTab', source)
        self.assertIn('"Sales & Payments"', source)

    def test_sales_workspace_exposes_required_workflow_actions(self):
        required = (
            "choose_customer", "on_product", "stage_item", "show_preview",
            "finalize", "show_selected", "print_selected", "edit_company",
        )
        for name in required:
            self.assertTrue(callable(getattr(CollectiveSalesTab, name, None)), name)

    def test_collective_invoice_renderer_is_available(self):
        self.assertTrue(callable(render_collective_invoice))


    def test_every_desktop_page_has_a_vertical_scroll_surface(self):
        from app.collective_payments_ui import CollectivePaymentsTab
        from app.collective_expenses_ui import CollectiveExpensesTab
        from app.collective_data_management_ui import CollectiveDataManagementTab
        from app.collective_returns_ui import CollectiveReturnsTab
        from app.collective_reports_ui import CollectiveReportsTab
        from app.page_scroll import ScrollPage

        scrollable_desktop_pages = (
            CollectiveDashboard,
            CollectiveMasterTab,
            CollectiveIncomingTab,
            CollectiveInventoryTab,
            CollectiveAdjustmentsTab,
        )
        for page in scrollable_desktop_pages:
            source = inspect.getsource(page.__init__)
            self.assertIn("_install_scrollable_page(self", source, page.__name__)

        for page in (CollectiveSalesTab, CollectivePaymentsTab, CollectiveExpensesTab,
                     CollectiveDataManagementTab, CollectiveReturnsTab, CollectiveReportsTab):
            self.assertTrue(issubclass(page, ScrollPage) or page is CollectiveSalesTab,
                            page.__name__)
        sales_source = inspect.getsource(CollectiveSalesTab.__init__)
        self.assertIn("ScrollPage(self, padding=12", sales_source)
        self.assertIn('self.scroll_host.pack(fill=\"both\", expand=True)', inspect.getsource(CollectiveSalesTab.select_workspace))

    def test_sales_uses_the_shared_scroll_router_without_page_local_wheel_bindings(self):
        source = inspect.getsource(CollectiveSalesTab.__init__)
        self.assertIn("ScrollPage(self, padding=12", source)
        self.assertNotIn('bind_all(\"<MouseWheel>\"', source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
