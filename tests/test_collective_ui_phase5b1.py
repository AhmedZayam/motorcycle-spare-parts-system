"""Wiring tests for the incremental Phase 5B1 UI patch."""
import inspect
import unittest
from app.collective_desktop import CollectiveDesktop, CollectiveSalesTab
from app.collective_payments_ui import CollectivePaymentsTab
from app.collective_expenses_ui import CollectiveExpensesTab
from app.collective_data_management_ui import CollectiveDataManagementTab
from app.collective_returns_ui import CollectiveReturnsTab
from app.collective_reports_ui import CollectiveReportsTab, CollectiveDashboardDetailsTab
from app.page_scroll import ScrollPage


class Phase5B1Tests(unittest.TestCase):
    def test_sales_views_keep_widgets_and_draft(self):
        source = inspect.getsource(CollectiveSalesTab.select_workspace)
        self.assertIn('pack_forget()', source)
        self.assertNotIn('.destroy()', source)
        self.assertNotIn('clear_items()', source)
        self.assertIn('draft_total', inspect.getsource(CollectiveSalesTab.show_preview))

    def test_payment_suggestion_does_not_post_or_allocate(self):
        source = inspect.getsource(CollectivePaymentsTab.fill_remaining_amount)
        self.assertIn('min(remaining, due)', source)
        self.assertNotIn('post_payment(', source)
        self.assertNotIn('add_allocation(', source)
        self.assertNotIn('self.staged.append', source)

    def test_all_long_form_collective_tabs_use_shared_page_scrolling(self):
        for cls in (CollectivePaymentsTab, CollectiveExpensesTab, CollectiveDataManagementTab,
                    CollectiveReturnsTab, CollectiveReportsTab, CollectiveDashboardDetailsTab):
            self.assertTrue(issubclass(cls, ScrollPage), cls.__name__)
        for cls in (CollectiveReportsTab, CollectiveDashboardDetailsTab):
            self.assertIn('self.install_content(content)', inspect.getsource(cls.__init__))

    def test_universal_router_is_used_for_sales_and_legacy_desktop_tabs(self):
        sales = inspect.getsource(CollectiveSalesTab.__init__)
        desktop = inspect.getsource(CollectiveDesktop._add)
        self.assertIn('ScrollPage(self, padding=12', sales)
        self.assertIn('self.tabs.add(page, text=label)', desktop)

    def test_main_page_navigation_uses_existing_pages(self):
        source = inspect.getsource(CollectiveDesktop._navigate_page)
        self.assertIn('self.tabs.select(page)', source)
        self.assertNotIn('_add(', source)

if __name__ == '__main__':
    unittest.main()
