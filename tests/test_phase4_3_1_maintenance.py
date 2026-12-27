"""Phase 4.3.1 desktop navigation and report export preference tests."""
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import tempfile
import unittest

from app.navigation_layout import quick_action_columns, quick_action_positions
from app.report_export_preferences import (
    business_report_filename,
    collective_report_filename,
    investor_scope_token,
    last_export_directory,
    remember_export_directory,
    investor_scope_text,
    portal_report_filename,
)


class ResponsiveNavigationTests(unittest.TestCase):
    def test_quick_actions_reflow_without_hiding_any_action(self):
        self.assertEqual(quick_action_columns(560),3)
        self.assertEqual(quick_action_columns(800),4)
        self.assertEqual(quick_action_columns(1140),6)
        for width in (500,560,800,1140):
            positions=quick_action_positions(width,6)
            self.assertEqual(len(positions),6)
            self.assertEqual(len(set(positions)),6)
            self.assertEqual(max(row for row,_ in positions)+1,
                             (6+quick_action_columns(width)-1)//quick_action_columns(width))


class ReportExportPreferenceTests(unittest.TestCase):
    def test_remembers_last_successful_export_directory(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            local=root/'LocalAppData'
            folder=root/'ChosenReports'
            folder.mkdir()
            with patch.dict('os.environ',{'LOCALAPPDATA':str(local),'APPDATA':str(local)}):
                self.assertNotEqual(last_export_directory(),str(folder))
                self.assertTrue(remember_export_directory(folder/'sample.xlsx'))
                self.assertTrue(
                    Path(last_export_directory()).samefile(folder),
                    msg='Saved export directory should resolve to the same Windows folder.',
                )

    def test_business_report_filename_contains_investor_code_and_name(self):
        report=SimpleNamespace(
            title='Sales by Invoice, Product & Investor',
            filters={'investor_id':'investor-uuid',
                     'investor_id_label':'AMD - Ahmed Zayam Adil  [a1b2c3d4]'})
        name=business_report_filename(report,'.xlsx',date(2026,11,28))
        self.assertIn('AMD_Ahmed_Zayam_Adil',name)
        self.assertIn('20261128',name)
        self.assertTrue(name.endswith('.xlsx'))
        self.assertNotIn('a1b2c3d4',name)

    def test_unfiltered_business_report_filename_is_collective(self):
        report=SimpleNamespace(title='Collective Net Business Profit',filters={'investor_id':None})
        self.assertEqual(investor_scope_token(report.filters),'COLLECTIVE')
        name=business_report_filename(report,'.pdf',date(2026,11,28))
        self.assertIn('_COLLECTIVE_',name)
        self.assertTrue(name.endswith('.pdf'))

    def test_collective_expense_filename(self):
        name=collective_report_filename('Business Expenses','.xlsx',date(2026,11,28))
        self.assertEqual(name,'Business_Expenses_COLLECTIVE_20261128.xlsx')

    def test_business_report_scope_metadata_names_investor_or_collective_scope(self):
        investor={'investor_id':'id',
            'investor_id_label':'AMD - Ahmed Zayam Adil  [a1b2c3d4]'}
        collective={'investor_id':None}
        self.assertEqual(investor_scope_text(investor),'Investor: AMD - Ahmed Zayam Adil')
        self.assertEqual(investor_scope_text(collective),'Investor scope: COLLECTIVE')

    def test_expense_report_scope_metadata_is_collective(self):
        self.assertEqual(investor_scope_text({}),'Investor scope: COLLECTIVE')

    def test_investor_portal_filename_contains_investor_identity(self):
        report={'title':'Recent Sales','report':'sales','investor_code':'OWN-001',
                'investor_name':'Private Investor 1'}
        name=portal_report_filename(report,'pdf')
        self.assertIn('OWN_001_Private_Investor_1',name)
        self.assertTrue(name.endswith('.pdf'))

    def test_collective_factory_portal_filename_uses_collective_scope(self):
        report={'title':'Collective Factory Summary','report':'factory',
                'investor_code':'OWN-001','investor_name':'Private Investor 1'}
        self.assertIn('_COLLECTIVE_',portal_report_filename(report,'xlsx'))


if __name__ == '__main__':
    unittest.main()
