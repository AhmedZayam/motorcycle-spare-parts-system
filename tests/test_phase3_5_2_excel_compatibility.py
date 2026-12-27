"""Regression coverage: an XLSX can be valid XML yet violate Excel's OOXML element sequence.

The Phase 3.5.1 exporter used <mergeCells> before <autoFilter> in sheet1.xml.
Microsoft Excel treats that as corrupt worksheet content and offers to repair the workbook.
"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from app.expense_reports import export_xlsx

NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}


def snapshot(rows):
    amount = sum(r['amount_paisa'] for r in rows)
    return {
        'company': 'Motorcycle Spare Parts',
        'generated_at': '2026-11-22 13:45',
        'date_from': '2026-11-01',
        'date_to': '2026-11-22',
        'category': 'All categories',
        'search': '',
        'count': len(rows),
        'total_paisa': amount,
        'rows': rows,
        'categories': ([{'category_name': 'Rent', 'count': len(rows), 'total_paisa': amount}]
                       if rows else []),
    }


def sample_row():
    return {'id': 'expense-1', 'expense_date': '2026-11-22',
            'category_name': 'Rent',
            'description': 'Shop rent & electricity <November> | =HYPERLINK("bad")',
            'amount_paisa': 123456, 'payment_method': 'CASH',
            'remarks': 'Paid, verified by manager'}


class ExcelCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name) / 'Business_Expenses_20261122.xlsx'

    def _verify_package(self):
        with ZipFile(self.output) as z:
            self.assertIsNone(z.testzip(), 'ZIP compressed member checksum failure')
            self.assertIn('xl/worksheets/sheet1.xml', z.namelist())
            self.assertIn('xl/worksheets/sheet2.xml', z.namelist())
            for name in z.namelist():
                if name.endswith('.xml') or name.endswith('.rels'):
                    ET.fromstring(z.read(name))
            expenses = ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
            categories = ET.fromstring(z.read('xl/worksheets/sheet2.xml'))
            return expenses, categories, z.read('xl/worksheets/sheet1.xml')

    def test_excel_worksheet_sequence_places_autofilter_before_mergecells(self):
        """Prevent exact Office repair dialog captured by the customer."""
        export_xlsx(snapshot([sample_row()]), self.output)
        sheet, second, _ = self._verify_package()
        first_children = [element.tag.rsplit('}', 1)[-1] for element in sheet]
        self.assertIn('autoFilter', first_children)
        self.assertIn('mergeCells', first_children)
        self.assertLess(first_children.index('sheetData'), first_children.index('autoFilter'))
        self.assertLess(first_children.index('autoFilter'), first_children.index('mergeCells'))
        second_children = [element.tag.rsplit('}', 1)[-1] for element in second]
        self.assertIn('mergeCells', second_children)
        self.assertNotIn('autoFilter', second_children)

    def test_export_retains_numeric_pkr_and_text_escaping(self):
        export_xlsx(snapshot([sample_row()]), self.output)
        sheet, _, xml = self._verify_package()
        value = sheet.find('.//m:c[@r="D9"]/m:v', NS)
        self.assertIsNotNone(value)
        self.assertEqual(Decimal(value.text), Decimal('1234.56'))
        desc = sheet.find('.//m:c[@r="C9"]/m:is/m:t', NS)
        self.assertIn('=HYPERLINK("bad")', desc.text)
        self.assertNotIn(b'<f>', xml)
        self.assertIn('2026-11-01 to 2026-11-22', xml.decode())

    def test_empty_expenses_produce_valid_two_sheet_workbook(self):
        export_xlsx(snapshot([]), self.output)
        sheet, second, _ = self._verify_package()
        self.assertEqual(len(sheet.findall('.//m:sheetData/m:row', NS)), 9)
        self.assertEqual(len(second.findall('.//m:sheetData/m:row', NS)), 6)

    def test_many_records_keep_all_rows_and_filter(self):
        rows = [{**sample_row(), 'id': str(i), 'amount_paisa': i+1}
                for i in range(550)]
        export_xlsx(snapshot(rows), self.output)
        sheet, _, _ = self._verify_package()
        self.assertEqual(len(sheet.findall('.//m:sheetData/m:row', NS)), 559)
        self.assertIsNotNone(sheet.find('.//m:autoFilter', NS))
        last = sheet.find('.//m:c[@r="D558"]/m:v', NS)
        self.assertEqual(Decimal(last.text), Decimal('5.50'))


if __name__ == '__main__':
    unittest.main()
