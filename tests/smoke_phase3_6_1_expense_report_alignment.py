"""Xvfb graphical test. Reproduce screenshot: 4 entries, Rs. 15,300 visible.

Operator types 'Monthly Report' into expense search AFTER applying dates, then
prints. The report must still contain the 4 visible entries, not zero.
"""
from __future__ import annotations
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from unittest.mock import patch
from zipfile import ZipFile

from app.db import connect
from app.desktop import ShopDesktop
from app.expenses import add_expense_category, post_expense

SCHEMA=Path(__file__).resolve().parents[1]/'database'/'schema.sql'

with tempfile.TemporaryDirectory() as td:
    folder=Path(td)
    path=folder/'shop.db'
    with closing(sqlite3.connect(path)) as db:
        db.executescript(SCHEMA.read_text(encoding='utf-8'))
    db=connect(path)
    electric=add_expense_category(db,'Electricity Bill')
    rent=add_expense_category(db,'Rent')
    for cat,desc,amount in [(electric,'warehouse bill','4000'),
                           (rent,'Vehicle Rent','5000'),
                           (rent,'Warehouse Rent','2300'),
                           (electric,'Electricity Bill for month of september','4000')]:
        post_expense(db,expense_date='2026-11-22',category_id=cat,
                     description=desc,amount=amount,payment_method='CASH')
    app=ShopDesktop(db)
    try:
        app.geometry('560x720')
        app.update()
        app.section_choice.set('Business Expenses')
        app._choose_section()
        app.update()
        tab=app.expenses
        tab.from_date.delete(0,'end');tab.from_date.insert(0,'2026-11-01')
        tab.to_date.delete(0,'end');tab.to_date.insert(0,'2026-11-27')
        tab.refresh()
        app.update()
        assert len(tab.table.get_children())==4
        assert 'Rs. 15,300.00 (4 entries)' in tab.totals.get(),tab.totals.get()
        tab.search.insert(0,'Monthly Report') # NOT applied
        assert tab.search.get()=='Monthly Report'
        pdf=folder/'matched_report.pdf'
        xlsx=folder/'matched_report.xlsx'
        with patch('app.expenses_ui.filedialog.asksaveasfilename',return_value=str(pdf)),\
             patch('app.expenses_ui.messagebox.showinfo'),\
             patch('app.expenses_ui.messagebox.showerror') as errors:
            tab.export_pdf()
            errors.assert_not_called()
        assert pdf.is_file() and pdf.read_bytes()[:4]==b'%PDF'
        with patch('app.expenses_ui.filedialog.asksaveasfilename',return_value=str(xlsx)),\
             patch('app.expenses_ui.messagebox.showinfo'),\
             patch('app.expenses_ui.messagebox.showerror') as errors:
            tab.export_xlsx()
            errors.assert_not_called()
        assert xlsx.is_file()
        with ZipFile(xlsx) as z:
            assert z.testzip() is None
            raw=z.read('xl/worksheets/sheet1.xml').decode('utf-8')
            assert '15,300.00' in raw or '15300' in raw
            assert 'Warehouse Rent' in raw and 'Vehicle Rent' in raw
            assert 'Monthly Report' not in raw
        # Applying the pending text intentionally filters to zero; this is expected.
        tab.refresh()
        assert len(tab.table.get_children())==0
        assert tab._export_data()['count']==0
        print('RESULT: PHASE 3.6.1 FOUR-EXPENSE PDF/EXCEL ALIGNMENT SMOKE PASS')
    finally:
        app.shutdown()
