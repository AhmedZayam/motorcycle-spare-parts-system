"""Linux/Xvfb graphical test. Windows operator performs final UX verification."""
from contextlib import closing
from datetime import date
from pathlib import Path
import sqlite3
import tempfile
from unittest.mock import patch
from app.db import connect
from app.desktop import ShopDesktop

SCHEMA=Path(__file__).resolve().parents[1]/'database'/'schema.sql'

with tempfile.TemporaryDirectory() as folder:
    source=Path(folder)/'shop.db'
    with closing(sqlite3.connect(source)) as db:
        db.executescript(SCHEMA.read_text(encoding='utf-8'))
    app=ShopDesktop(connect(source))
    app.geometry('560x650')
    app.update()
    app.section_choice.set('Business Expenses')
    app._choose_section();app.update()
    tab=app.expenses
    assert tab.date_preset.get()=='All dates'
    assert tab.scroll_host.hscrollbar.winfo_exists()
    assert tab.from_date.winfo_exists() and tab.to_date.winfo_exists()
    tab.from_date.show_calendar();app.update()
    popup=tab.from_date._popup
    assert popup.winfo_exists()
    print('COMBO_STATE:',tab.from_date.month_combo['state'])
    tab.from_date._change_month(-1);app.update()
    tab.from_date._choose(date(2026,11,18));app.update()
    assert tab.from_date.get()=='2026-11-18'
    assert tab.date_preset.get()=='Custom dates'
    tab.to_date.show_calendar();app.update()
    tab.to_date._choose(date(2026,11,22));app.update()
    assert tab.to_date.get()=='2026-11-22'
    tab.date_preset.set('This Week')
    tab._apply_preset();app.update()
    start=date.today()-__import__('datetime').timedelta(days=date.today().weekday())
    assert tab.from_date.get()==start.isoformat()
    assert tab.to_date.get()==(start+__import__('datetime').timedelta(days=6)).isoformat()
    tab.clear_filters();app.update()
    assert tab.from_date.get()==tab.to_date.get()==''
    assert tab.date_preset.get()=='All dates'
    tab.when.show_calendar();app.update()
    tab.when._choose(date(2026,10,20));app.update()
    assert tab.when.get()=='2026-10-20'
    with patch('app.expenses_ui.filedialog.asksaveasfilename',return_value=str(Path(folder)/'expense_report.xlsx')), \
         patch('app.expenses_ui.messagebox.showinfo'):
        tab.export_xlsx()
    assert (Path(folder)/'expense_report.xlsx').exists()
    with patch('app.expenses_ui.filedialog.asksaveasfilename',return_value=str(Path(folder)/'expense_report.pdf')), \
         patch('app.expenses_ui.messagebox.showinfo'):
        tab.export_pdf()
    assert (Path(folder)/'expense_report.pdf').exists()
    app.shutdown()
print('RESULT: PHASE 3.5.1 UI SMOKE PASS')
