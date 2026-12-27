"""Tests for universal A4 report width allocation and row pagination."""
import unittest

try:
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.units import mm
except ImportError:
    A4 = None
    landscape = None
    mm = None

from app.report_pdf_layout import (
    MAX_REPORT_ROWS_PER_PAGE,
    fit_a4_columns,
    iter_row_chunks,
)


@unittest.skipIf(A4 is None, "ReportLab is optional in the test environment")
class ReportPdfLayoutTests(unittest.TestCase):
    def test_compact_report_uses_a4_portrait_and_full_printable_width(self):
        left = right = 13 * mm
        specs = [
            (18 * mm, 23 * mm, 20 * mm),   # date
            (30 * mm, 48 * mm, 34 * mm),   # description
            (23 * mm, 30 * mm, 25 * mm),   # amount
        ]
        page, widths, usable = fit_a4_columns(
            specs, left_margin=left, right_margin=right, mm=mm
        )
        self.assertEqual(page, A4)
        self.assertAlmostEqual(sum(widths), usable, places=6)
        self.assertGreater(widths[1], widths[0])
        self.assertGreater(widths[1], widths[2])

    def test_wide_report_uses_a4_landscape_and_full_printable_width(self):
        left = right = 13 * mm
        specs = [(20 * mm, 32 * mm, 28 * mm)] * 8
        page, widths, usable = fit_a4_columns(
            specs, left_margin=left, right_margin=right, mm=mm
        )
        self.assertEqual(page, landscape(A4))
        self.assertAlmostEqual(sum(widths), usable, places=6)
        self.assertTrue(all(width > 0 for width in widths))

    def test_extreme_column_count_is_scaled_inside_a4(self):
        left = right = 13 * mm
        specs = [(25 * mm, 30 * mm, 30 * mm)] * 12
        page, widths, usable = fit_a4_columns(
            specs, left_margin=left, right_margin=right, mm=mm
        )
        self.assertEqual(page, landscape(A4))
        self.assertAlmostEqual(sum(widths), usable, places=6)
        self.assertTrue(all(width > 0 for width in widths))

    def test_twenty_row_limit_is_preserved(self):
        rows = list(range(47))
        chunks = list(iter_row_chunks(rows))
        self.assertEqual([len(chunk) for chunk in chunks], [20, 20, 7])
        self.assertEqual([row for chunk in chunks for row in chunk], rows)
        self.assertTrue(all(len(chunk) <= MAX_REPORT_ROWS_PER_PAGE for chunk in chunks))

    def test_empty_report_still_yields_one_empty_chunk(self):
        self.assertEqual(list(iter_row_chunks([])), [[]])

    def test_invalid_row_limit_is_rejected(self):
        with self.assertRaises(ValueError):
            list(iter_row_chunks([1, 2], 0))


if __name__ == "__main__":
    unittest.main()
