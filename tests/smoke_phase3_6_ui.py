"""Run with xvfb-run -a python tests/smoke_phase3_6_ui.py; never uses live shop.db."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import sqlite3
from xml.etree import ElementTree
from zipfile import ZipFile
from app.db import connect
from app.desktop import ShopDesktop

with TemporaryDirectory() as td:
    path=Path(td)/'shop.db'
    with closing(sqlite3.connect(path)) as db:
        db.executescript((Path(__file__).resolve().parents[1]/'database'/'schema.sql').read_text())
    app=ShopDesktop(connect(path))
    try:
        app.geometry('560x630');app.update()
        app.section_choice.set('Reports');app._choose_section();app.update()
        assert app.tabs.select()==str(app._scroll_pages[str(app.reports)])
        view=app.reports
        assert view.scroll_host.hscrollbar.winfo_exists()
        assert view.report_choice.get()=='Sales by Invoice, Product & Investor'
        view.report_choice.set('Collective Stock Valuation');view._report_changed();app.update()
        assert str(view.start.entry['state'])=='disabled'
        view.report_choice.set('FIFO Gross Profit Activity');view._report_changed();app.update()
        assert str(view.start.entry['state'])=='normal'
        view.quick.set('This Month');view._quick_changed();app.update()
        assert view.start.get() and view.end.get()
        view.clear_filters();app.update()
        assert view.start.get()==view.end.get()==''
        for report in ('Customer Invoice & Payment Ledger','Collective Factory Register','Stock Adjustment Audit','Collective Net Business Profit'):
            view.report_choice.set(report);view._report_changed();app.update()
            assert view.current_report is not None
        view.report_choice.set('Sales by Invoice, Product & Investor');view._report_changed();app.update()
        x=Path(td)/'sales.xlsx';p=Path(td)/'sales.pdf'
        with patch('app.business_reports_ui.filedialog.asksaveasfilename',return_value=str(x)), \
             patch('app.business_reports_ui.messagebox.showinfo'), \
             patch('app.business_reports_ui.messagebox.showerror',side_effect=AssertionError('export error')):
            view.export_xlsx()
        assert x.is_file()
        with ZipFile(x) as z:
            assert z.testzip() is None
            ElementTree.fromstring(z.read('xl/worksheets/sheet1.xml'))
        with patch('app.business_reports_ui.filedialog.asksaveasfilename',return_value=str(p)), \
             patch('app.business_reports_ui.messagebox.showinfo'), \
             patch('app.business_reports_ui.messagebox.showerror',side_effect=AssertionError('export error')):
            view.export_pdf()
        assert p.read_bytes().startswith(b'%PDF')
        print('RESULT: PHASE 3.6 NARROW UI AND EXPORT SMOKE PASS')
    finally:
        app.shutdown()
