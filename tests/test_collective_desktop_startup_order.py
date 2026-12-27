from __future__ import annotations

import inspect
import unittest

from app.collective_desktop import CollectiveDesktop


class CollectiveDesktopStartupOrderTests(unittest.TestCase):
    def test_status_variable_exists_before_any_tab_is_constructed(self):
        source = inspect.getsource(CollectiveDesktop.__init__)
        status_position = source.index("self.status = tk.StringVar")
        dashboard_position = source.index('self.dashboard = self._add(CollectiveDashboard')
        sales_position = source.index('self.sales = self._add(CollectiveSalesTab')
        self.assertLess(status_position, dashboard_position)
        self.assertLess(status_position, sales_position)

    def test_status_bar_uses_the_initialized_status_variable(self):
        source = inspect.getsource(CollectiveDesktop.__init__)
        self.assertEqual(source.count("self.status = tk.StringVar"), 1)
        self.assertIn("textvariable=self.status", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
