"""Run with xvfb-run on Linux or a logged-in Windows desktop."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
import sqlite3
import tempfile
from decimal import Decimal

from app.db import connect
from app.store import save_investor,save_product
from app.stock_entry import receive_stock
from app.desktop import ShopDesktop
from app.stock_adjustments import stock_position

SCHEMA=Path(__file__).resolve().parents[1]/'database'/'schema.sql'
with tempfile.TemporaryDirectory() as folder:
    db=Path(folder)/'shop.db'
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript(SCHEMA.read_text(encoding='utf-8'))
    conn=connect(db)
    owner=save_investor(conn,code='INV-1',name='Investor One')
    product=save_product(conn,sku='SHOE',name='Brake Shoe',unit='pair',selling_price='250')
    receive_stock(conn,invoice_number='FAC-1',invoice_date='2026-11-20',lines=[
        {'investor_id':owner,'product_id':product,'quantity':'12','unit_cost':'90'}])
    app=ShopDesktop(conn)
    app.geometry('560x650')
    app.update()
    tab=app.adjustments
    app.tabs.select(app._scroll_pages[str(tab)])
    app.update()
    assert tab.product.get() and tab.investor.get()
    tab.movement.set('DECREASE')
    tab._cost_mode()
    tab.quantity.insert(0,'2')
    tab.explanation.insert(0,'Counted two damaged pairs')
    with patch('app.stock_adjustments_ui.messagebox.askyesno',return_value=True),\
         patch('app.stock_adjustments_ui.messagebox.showinfo',return_value=None):
        tab.post()
    app.update()
    qty=Decimal(str(stock_position(conn,product_id=product,investor_id=owner)['available_qty']))
    assert qty==Decimal('10'),qty
    assert len(tab.tree.get_children())==1
    assert tab._reason()
    # Check all tabs remain selectable at half-screen via dropdown.
    assert 'Stock Adjustments' in app.section_choice['values']
    app._step_tab(1)
    app.update()
    app.shutdown()
    print('SMOKE PASS: half-screen stock adjustment posting, refreshed ledger, navigation')
