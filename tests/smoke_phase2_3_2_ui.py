"""GUI smoke: xvfb-run -a python tests/smoke_phase2_3_2_ui.py"""
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import sqlite3
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.db import connect
from app.desktop import ShopDesktop
from app.store import save_product, save_investor
from app.stock_entry import receive_stock

with TemporaryDirectory() as folder:
    db=Path(folder)/'smoke.db'
    root=Path(__file__).resolve().parents[1]
    with sqlite3.connect(db) as c:
        c.executescript((root/'database'/'schema.sql').read_text())
    conn=connect(db)
    p1=save_product(conn,sku='PART-1',name='Brake Shoe',unit='pair',selling_price='320.00')
    p2=save_product(conn,sku='PART-2',name='Clutch Cable',unit='piece',selling_price='430.00')
    investor=save_investor(conn,code='INV-A',name='Investor A')
    receive_stock(conn,invoice_number='SMOKE-1',invoice_date='2026-11-21',lines=[
        {'product_id':p1,'investor_id':investor,'quantity':'100','unit_cost':'240.00'},
        {'product_id':p2,'investor_id':investor,'quantity':'50','unit_cost':'300.00'}])
    app=ShopDesktop(conn)
    app.geometry('960x650')
    app.update()
    product_tab=app.editors[0]
    page=product_tab.scroll_host
    app.tabs.select(str(page))
    app.update()
    # Entire page must extend well past a small window, unlike the old fixed list.
    assert page.canvas.bbox(page.window_id)[3]>page.canvas.winfo_height(), (page.canvas.bbox(page.window_id),page.canvas.winfo_height())
    assert page.canvas.yview()[1]<1
    page.canvas.yview_moveto(1)
    app.update()
    assert page.canvas.yview()[0]>0
    page.canvas.yview_moveto(0)
    product_tab.toggle_form()
    app.update()
    assert not product_tab.form.winfo_manager()
    product_tab.toggle_form()
    app.update()
    assert product_tab.form.winfo_manager()=='pack'
    # Stock page: collective product row opens per-owner product window.
    stock=app.stock
    app.tabs.select(str(stock.scroll_host))
    app.update()
    stock.collective.selection_set(p1)
    stock.open_selected()
    app.update()
    win=stock._product_windows[p1]
    assert win.winfo_exists()
    assert win.available.get() == '100 pair', win.available.get()
    assert win.value.get() == 'Rs. 24,000.00'
    assert len(win.tree.get_children())==1
    # Drill onward to investor's full parts list.
    win.tree.selection_set(investor)
    win.open_investor()
    app.update()
    assert investor in app.dashboard._details
    investor_win=app.dashboard._details[investor]
    assert len(investor_win.tree.get_children())==2
    assert investor_win.total_var.get()=='Rs. 39,000.00'
    investor_win.destroy()
    stock._close_product(p1)
    # By-investor inventory row also opens the same full investor part list.
    stock.stock_notebook.select(1)
    app.update()
    pair_key = next(k for k,iid in stock._owner_rows.items() if iid==investor)
    stock.by_investor.selection_set(pair_key)
    stock.open_selected()
    app.update()
    assert investor in app.dashboard._details
    app.dashboard._close_details(investor)
    app.shutdown()
print('RESULT: PHASE 2.3.2 UI AND PAGE SCROLL SMOKE PASS')
