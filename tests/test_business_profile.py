from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from xml.etree import ElementTree
from zipfile import ZipFile

from app.business_profile import business_name, contact_lines, get_business_profile, save_business_profile
from app.business_report_exports import export_xlsx
from app.collective_reports import build_report


ROOT = Path(__file__).resolve().parents[1]
SPREADSHEET = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


class BusinessProfileTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(directory)
        database = self.root / "shop.db"
        shutil.copyfile(ROOT / "database" / "shop_collective_template_v204.db", database)
        self.conn = self.enterContext(closing(sqlite3.connect(database)))
        self.conn.row_factory = sqlite3.Row

    def test_profile_requires_a_business_name_and_survives_reopen(self):
        self.assertEqual(get_business_profile(self.conn), {})
        with self.assertRaisesRegex(ValueError, "Business name is required"):
            save_business_profile(self.conn, business_name="   ")
        save_business_profile(self.conn, business_name="  Riverside Motor Parts  ",
                              address="Main Market", contact_number="03000000100")
        with closing(sqlite3.connect(self.root / "shop.db")) as reopened:
            profile = get_business_profile(reopened)
        self.assertEqual(business_name(profile), "Riverside Motor Parts")
        self.assertEqual(contact_lines(profile), ("Main Market", "Phone: 03000000100"))

    def test_profile_edits_preserve_tax_settings(self):
        save_business_profile(self.conn, business_name="Original name")
        with self.conn:
            self.conn.execute("UPDATE company_settings SET tax_enabled=1, tax_percentage=16")
        save_business_profile(self.conn, business_name="Updated shop", ntn_strn="1234567-8")
        profile = get_business_profile(self.conn)
        self.assertEqual((profile["tax_enabled"], profile["tax_percentage"]), (1, 16))
        self.assertEqual(business_name(profile), "Updated shop")
        self.assertEqual(contact_lines(profile), ("NTN/STRN: 1234567-8",))

    def test_workbook_uses_branding_and_left_alignment_for_numeric_cells(self):
        save_business_profile(self.conn, business_name="Riverside Motor Parts", address="Main Market")
        report = build_report(self.conn, "collective_sales_invoice")
        self.assertEqual(report.company, "Riverside Motor Parts")
        self.assertEqual(report.company_details, ("Main Market",))
        path = export_xlsx(report, self.root / "sales.xlsx")
        with ZipFile(path) as workbook:
            styles = ElementTree.fromstring(workbook.read("xl/styles.xml"))
            cells = ElementTree.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
            summary = workbook.read("xl/worksheets/sheet2.xml")
        for style in styles.findall("s:cellXfs/s:xf", SPREADSHEET):
            self.assertEqual(style.find("s:alignment", SPREADSHEET).get("horizontal"), "left")
        self.assertIn(b"Riverside Motor Parts", summary)
        company_line = cells.find(".//s:c[@r='A1']/s:is/s:t", SPREADSHEET)
        self.assertIn("Riverside Motor Parts", company_line.text)
        self.assertIn("Main Market", company_line.text)
        money = cells.find(".//s:c[@r='F9']/s:v", SPREADSHEET)
        self.assertEqual(money.text, "0")
