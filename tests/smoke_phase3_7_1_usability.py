"""Visual + event smoke checks; run with xvfb-run on Linux, normal Python on Windows."""
from pathlib import Path
from contextlib import closing
import sqlite3
import tempfile
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.db import connect
from app.desktop import ShopDesktop

SCHEMA=Path(__file__).resolve().parents[1]/'database'/'schema.sql'
with tempfile.TemporaryDirectory() as tmp:
    db=Path(tmp)/'shop.db'
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript(SCHEMA.read_text(encoding='utf-8'))
    conn=connect(db)
    app=ShopDesktop(conn)
    app.geometry('560x640')
    app.update()
    assert len(app._quick_actions)==6
    assert sum(bool(b.winfo_manager()) for b in app._quick_actions)==6
    assert 'Reports' in app.section_choice['values']
    assert app.section_choice['values'][0]=='Reports'
    assert app.open_reports_button.winfo_exists()
    app.open_reports_button.invoke();app.update()
    assert app.tabs.select()==str(app._scroll_pages[str(app.reports)])
    assert app.tabs.cget('style')=='Easy.TNotebook'
    assert 'Stock Adjustments' in app.section_choice['values']
    app.go_to_section('Sales & Invoices');app.update()
    assert app.tabs.index(app.tabs.select())==app._section_labels.index('Sales & Invoices')
    assert 'Create a sale' in app.section_explanation.get()
    app.section_choice.set('Business Expenses');app._choose_section();app.update()
    assert 'rent' in app.section_explanation.get()
    app.go_to_section('Stock Adjustments');app.update()
    assert 'stock count' in app.section_explanation.get()
    assert str(app.adjustments.scroll_host.canvas.cget('yscrollincrement'))=='12'
    assert str(app.adjustments.scroll_host.canvas.cget('xscrollincrement'))=='12'
    app.geometry('1140x700');app.update()
    assert sum(bool(b.winfo_manager()) for b in app._quick_actions)==6
    assert 'Reports' in app.section_choice['values']
    app.shutdown()
print('PASS: quick navigation, plain help, compact tabs, smooth scrolling at narrow/full widths')
