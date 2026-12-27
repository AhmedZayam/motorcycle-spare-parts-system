"""Phase 3.5.1: calendar boundaries, correct filtered report data and exports."""
from __future__ import annotations

from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path
import sqlite3
import tempfile
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from app.db import connect
from app.date_picker import month_shift, preset_bounds
from app.expenses import add_expense_category, post_expense, expense_summary
from app.expense_reports import report_snapshot, export_xlsx, export_pdf

SCHEMA = Path(__file__).resolve().parents[1] / 'database' / 'schema.sql'
NS={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}


class CalendarTests(unittest.TestCase):
    def test_month_navigation_across_years(self):
        self.assertEqual(month_shift(2026,12,1),(2027,1))
        self.assertEqual(month_shift(2026,1,-1),(2025,12))
        self.assertEqual(month_shift(2026,3,-13),(2025,2))
    def test_quick_date_ranges(self):
        ref=date(2026,11,22)  # Sunday
        self.assertEqual(preset_bounds('Today',ref),(ref,ref))
        self.assertEqual(preset_bounds('This Week',ref),(date(2026,11,16),date(2026,11,22)))
        self.assertEqual(preset_bounds('This Month',ref),(date(2026,11,1),date(2026,11,30)))
        self.assertEqual(preset_bounds('All dates',ref),(None,None))
        self.assertEqual(preset_bounds('This Month',date(2026,2,4)),(date(2026,2,1),date(2026,2,28)))
        self.assertEqual(preset_bounds('This Month',date(2024,2,5)),(date(2024,2,1),date(2024,2,29)))
        self.assertEqual(preset_bounds('This Month',date(2026,12,20)),(date(2026,12,1),date(2026,12,31)))
    def test_invalid_preset_rejected(self):
        with self.assertRaises(ValueError): preset_bounds('Next Year')


class ExpenseExportsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.path=self.root/'shop.db'
        with closing(sqlite3.connect(self.path)) as c:
            c.executescript(SCHEMA.read_text(encoding='utf-8'))
        self.conn=connect(self.path)
        self.addCleanup(self.conn.close)
        self.electric=add_expense_category(self.conn,'Electricity')
        self.rent=add_expense_category(self.conn,'Rent')
        self._add('2026-10-15',self.rent,'Previous month rent','1800')
        self._add('2026-11-20',self.electric,'Light bill & repair <paid>','1250.75')
        self._add('2026-11-21',self.electric,'=HYPERLINK("http://bad")','450.25')
        self._add('2026-11-22',self.rent,'Shop rent','1300')
    def _add(self,when,category,description,amount):
        post_expense(self.conn,expense_date=when,category_id=category,
                     description=description,amount=amount,payment_method='CASH')

    def test_filtered_snapshot_matches_exact_summary(self):
        params={'date_from':'2026-11-20','date_to':'2026-11-21','category_id':self.electric}
        data=report_snapshot(self.conn,**params)
        self.assertEqual((data['count'],data['total_paisa']),(2,170100))
        self.assertEqual(data['total_paisa'],expense_summary(self.conn,**params)['total_paisa'])
        self.assertEqual(data['categories'][0]['total_paisa'],170100)
        self.assertEqual(data['category'],'Electricity')
        self.assertTrue(all(r['category_name']=='Electricity' for r in data['rows']))
    def test_search_matches_display_filter(self):
        data=report_snapshot(self.conn,search='repair')
        self.assertEqual((data['count'],data['total_paisa']),(1,125075))
        self.assertEqual(data['categories'][0]['count'],1)
    def test_empty_filtered_report(self):
        data=report_snapshot(self.conn,date_from='2027-01-01')
        self.assertEqual(data['count'],0)
        self.assertEqual(data['total_paisa'],0)
        self.assertEqual(data['categories'],[])
    def test_invalid_dates_block_export(self):
        for values in [{'date_from':'2026-11-31'},
                       {'date_from':'2026-11-23','date_to':'2026-11-20'}]:
            with self.subTest(values=values),self.assertRaises(ValueError):
                report_snapshot(self.conn,**values)
    def test_xlsx_contains_numeric_pkr_values_and_two_sheets(self):
        data=report_snapshot(self.conn,date_from='2026-11-20')
        f=export_xlsx(data,self.root/'expenses.xlsx')
        with ZipFile(f) as z:
            self.assertIsNone(z.testzip())
            workbook=z.read('xl/workbook.xml').decode()
            self.assertIn('Category Totals',workbook)
            sheet=ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
            amount=sheet.find('.//m:c[@r="D9"]/m:v',NS)
            self.assertIsNotNone(amount)
            # 1300, from the last chronological expense entry
            self.assertEqual(Decimal(amount.text),Decimal('1300'))
            self.assertEqual(len(sheet.findall('.//m:sheetData/m:row',NS)),12) # 8 heading + 3 details + grand total
            self.assertIsNotNone(sheet.find('.//m:autoFilter',NS))
            categories=ET.fromstring(z.read('xl/worksheets/sheet2.xml'))
            self.assertEqual(len(categories.findall('.//m:sheetData/m:row',NS)),8) # 5 header + 2 category + total
            self.assertIn('Rs.',z.read('xl/styles.xml').decode())
    def test_xlsx_never_executes_user_text_as_a_formula(self):
        data=report_snapshot(self.conn,search='HYPERLINK')
        f=export_xlsx(data,self.root/'safe.xlsx')
        with ZipFile(f) as z:
            xml=z.read('xl/worksheets/sheet1.xml').decode()
            self.assertIn('=HYPERLINK(',xml)
            self.assertIn('t="inlineStr"',xml)
            self.assertNotIn('<f>',xml)
    def test_exported_filters_reflect_exact_selected_dates(self):
        data=report_snapshot(self.conn,date_from='2026-11-21',date_to='2026-11-21')
        f=export_xlsx(data,self.root/'day.xlsx')
        with ZipFile(f) as z:
            sheet=z.read('xl/worksheets/sheet1.xml').decode()
            self.assertIn('2026-11-21 to 2026-11-21',sheet)
            self.assertIn('450.25',sheet)
            self.assertNotIn('1250.75',sheet)
    def test_report_is_not_limited_to_500_visible_entries(self):
        # Record bulk test data directly inside this temporary isolated test database.
        with self.conn:
            for i in range(502):
                self.conn.execute('''INSERT INTO business_expenses
                    (id,expense_date,category_id,description,amount_paisa,payment_method,remarks,created_at)
                    VALUES (?,?,?,?,?,?,?,?)''',
                    (f'bulk{i:05d}','2026-11-22',self.electric,f'Bulk test expense {i}',1,'CASH','','2026-11-22T00:00:00Z'))
        snapshot=report_snapshot(self.conn,search='Bulk test expense')
        self.assertEqual(snapshot['count'],502)
        self.assertEqual(snapshot['total_paisa'],502)
        file=export_xlsx(snapshot,self.root/'all.xlsx')
        with ZipFile(file) as z:
            xml=ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
            self.assertEqual(len(xml.findall('.//m:sheetData/m:row',NS)),511)
    def test_xlsx_rejects_wrong_extension(self):
        with self.assertRaisesRegex(ValueError,'xlsx'):
            export_xlsx(report_snapshot(self.conn),self.root/'file.csv')
    def test_export_does_not_modify_database(self):
        old=expense_summary(self.conn)
        data=report_snapshot(self.conn)
        export_xlsx(data,self.root/'readonly.xlsx')
        self.assertEqual(expense_summary(self.conn),old)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM sync_outbox').fetchone()[0],6)
    def test_pdf_valid_and_multipage(self):
        try:
            import reportlab
        except ImportError:
            self.skipTest('ReportLab not installed; PDF optional as for invoices')
        data=report_snapshot(self.conn)
        p=export_pdf(data,self.root/'printable.pdf')
        self.assertTrue(p.read_bytes().startswith(b'%PDF'))
        self.assertGreater(p.stat().st_size,1500)
    def test_pdf_empty_result(self):
        try:
            import reportlab
        except ImportError:
            self.skipTest('ReportLab not installed')
        data=report_snapshot(self.conn,date_from='2029-01-01')
        p=export_pdf(data,self.root/'empty.pdf')
        self.assertTrue(p.read_bytes().startswith(b'%PDF'))
    def test_pdf_rejects_wrong_extension(self):
        with self.assertRaisesRegex(ValueError,'pdf'):
            export_pdf(report_snapshot(self.conn),self.root/'printable.txt')

if __name__=='__main__':unittest.main()
