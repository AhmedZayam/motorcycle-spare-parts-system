"""Optional graphical smoke test (requires a display). Run with: python tests/smoke_phase2_3_ui.py"""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import sqlite3
import tempfile
from app.db import connect
from app.desktop import ShopDesktop
from app.store import save_product, save_investor
from app.stock_entry import receive_stock

with tempfile.TemporaryDirectory() as temp:
    db = Path(temp) / 'smoke.db'
    with sqlite3.connect(db) as conn:
        conn.executescript((Path(__file__).resolve().parents[1] / 'database' / 'schema.sql').read_text())
    conn = connect(db)
    pid = save_product(conn, sku='SKU-001', name='Brake Shoe', unit='pair', selling_price='350.00')
    inv = save_investor(conn, code='OWN-001', name='Investor A')
    receive_stock(conn, invoice_number='SMOKE-01', invoice_date='2026-11-21',
                  lines=[{'product_id': pid, 'investor_id': inv, 'quantity': '10', 'unit_cost': '240.00'}])
    app = ShopDesktop(conn)
    app.update()
    assert app.tabs.tab(0, 'text') == 'Dashboard'
    assert app.dashboard.data['collective_value_paisa'] == 240000
    assert app.dashboard.total_var.get() == 'Rs. 2,400.00'
    app.dashboard.open_investor(inv)
    app.update()
    w = app.dashboard._details[inv]
    assert w.winfo_exists()
    assert 'Investor A' in w.title_var.get()
    assert w.total_var.get() == 'Rs. 2,400.00'
    assert len(w.tree.get_children()) == 1
    w.search.insert(0, 'Brake')
    w.apply_filter()
    assert len(w.tree.get_children()) == 1
    w.search.delete(0, 'end')
    w.search.insert(0, 'Not Found')
    w.apply_filter()
    assert len(w.tree.get_children()) == 0
    w.search.delete(0, 'end')
    w.apply_filter()
    w.tree.selection_set(pid)
    w.view_layers()
    app.update()
    # Close the cost breakdown and the investor window.
    for child in w.winfo_children():
        if child.winfo_class() == 'Toplevel':
            child.destroy()
    w.destroy()
    app.shutdown()
print('RESULT: PHASE 2.3 GRAPHICAL SMOKE TEST PASS')
