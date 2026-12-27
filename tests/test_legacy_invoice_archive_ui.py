from __future__ import annotations

import inspect
import unittest

from app.collective_desktop import CollectiveSalesTab
from app.legacy_invoice_archive import legacy_invoice_detail, list_legacy_invoices


class LegacyInvoiceArchiveDesktopTests(unittest.TestCase):
    def test_sales_screen_has_collective_history_only(self):
        source = inspect.getsource(CollectiveSalesTab.__init__)
        self.assertIn("Recorded invoices", source)
        self.assertNotIn("Historical archive", source)
        self.assertNotIn("legacy_history", source)

    def test_archive_action_handlers_are_removed(self):
        for name in ("show_legacy_selected", "print_legacy_selected", "_open_legacy_detail_window"):
            self.assertFalse(hasattr(CollectiveSalesTab, name), name)

    def test_history_refresh_filters_collective_invoices(self):
        source = inspect.getsource(CollectiveSalesTab.refresh)
        self.assertIn('distributor_attribution_status"] == "ASSIGNED"', source)
        self.assertIn("self.history.insert", source)
        self.assertNotIn("list_legacy_invoices", source)

    def test_read_only_legacy_service_remains_available(self):
        self.assertTrue(callable(list_legacy_invoices))
        self.assertTrue(callable(legacy_invoice_detail))

    def test_history_treeview_uses_visible_wrapper_as_actual_parent(self):
        source = inspect.getsource(CollectiveSalesTab.__init__)
        self.assertRegex(source, r"self\.history\s*=\s*ttk\.Treeview\(\s*history_wrap")
        self.assertNotRegex(source, r"\.pack\(\s*in_\s*=")


if __name__ == "__main__":
    unittest.main(verbosity=2)
