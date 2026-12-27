"""Regression checks for pixel-based, high-precision scrolling."""
import unittest
from types import SimpleNamespace
from app.page_scroll import ScrollPage


class ScrollUnitsTest(unittest.TestCase):
    def setUp(self):
        self.page = ScrollPage.__new__(ScrollPage)
        self.page._wheel_remainder = {}

    def test_windows_wheel_is_small_fixed_increments(self):
        self.assertEqual(self.page._units(SimpleNamespace(delta=-120, num=None), 'page_y', 4), 4)
        self.assertEqual(self.page._units(SimpleNamespace(delta=120, num=None), 'page_y', 4), -4)
        self.assertEqual(self.page.PIXELS_PER_UNIT, 12)
        self.assertEqual(self.page.PAGE_UNITS_PER_NOTCH * self.page.PIXELS_PER_UNIT, 48)

    def test_trackpad_small_delta_is_not_discarded(self):
        steps = [self.page._units(SimpleNamespace(delta=-15, num=None), 'page_y', 4)
                 for _ in range(8)]
        self.assertEqual(sum(steps), 4)
        self.assertTrue(all(abs(s) <= 1 for s in steps), steps)

    def test_opposite_deltas_cancel_fractional_remainder(self):
        self.assertEqual(self.page._units(SimpleNamespace(delta=-15, num=None), 'page_x', 4), 0)
        self.assertEqual(self.page._units(SimpleNamespace(delta=15, num=None), 'page_x', 4), 0)
        self.assertEqual(self.page._wheel_remainder['page_x'], 0.0)

    def test_horizontal_and_vertical_trackpad_accumulators_independent(self):
        self.page._units(SimpleNamespace(delta=-15, num=None), 'page_y', 4)
        self.assertEqual(self.page._units(SimpleNamespace(delta=-30, num=None), 'page_x', 4), 1)
        self.assertEqual(self.page._wheel_remainder['page_y'], .5)
        self.assertEqual(self.page._wheel_remainder['page_x'], 0.0)

    def test_nested_tables_move_fewer_rows(self):
        self.assertEqual(self.page._units(SimpleNamespace(delta=-120, num=None), ('nested','tree'), 2), 2)
        self.assertEqual(self.page._units(SimpleNamespace(delta=120, num=None), ('nested','tree'), 2), -2)

    def test_linux_wheel_buttons(self):
        self.assertEqual(self.page._units(SimpleNamespace(delta=0, num=4), 'page_y', 4), -4)
        self.assertEqual(self.page._units(SimpleNamespace(delta=0, num=5), 'page_y', 4), 4)


if __name__ == '__main__':
    unittest.main()
