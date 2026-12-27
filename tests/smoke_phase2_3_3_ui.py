"""GUI smoke for motorcycle list in collective product details.

Run headlessly on Linux: xvfb-run -a python tests/smoke_phase2_3_3_ui.py
On Windows the regular application uses the same Tk UI.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import sqlite3
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from app.db import connect
from app.desktop import ShopDesktop
from app.store import save_product, save_investor
from app.stock_entry import add_motorcycle_model, receive_stock

with TemporaryDirectory() as folder:
    db = Path(folder) / "ui.db"
    root = Path(__file__).resolve().parents[1]
    with sqlite3.connect(db) as c:
        c.executescript((root / "database" / "schema.sql").read_text())
    conn = connect(db)
    p = save_product(conn,sku="PART-A",name="Front Light",unit="piece",selling_price="550")
    p2 = save_product(conn,sku="PART-B",name="Oil",unit="bottle",selling_price="1200")
    inv = save_investor(conn,code="OWN-A",name="Investor A")
    linked = [
        add_motorcycle_model(conn,make="Honda",model="CD-70",year="2014"),
        add_motorcycle_model(conn,make="Honda",model="CG 125",year="2026"),
        add_motorcycle_model(conn,make="Yamaha",model="YBR G",year="2025"),
    ]
    unlinked = add_motorcycle_model(conn,make="Suzuki",model="GD 110",year="2021")
    for m in linked:
        conn.execute("INSERT INTO product_compatibility(product_id,motorcycle_model_id) VALUES (?,?)",(p,m))
    conn.execute("INSERT INTO product_compatibility(product_id,motorcycle_model_id) VALUES (?,?)",(p2,unlinked))
    conn.commit()
    receive_stock(conn,invoice_number="SMOKE-233",invoice_date="2026-11-21",
                  lines=[{"product_id":p,"investor_id":inv,"quantity":"50","unit_cost":"300.00"}])

    app = ShopDesktop(conn)
    app.geometry("1000x800")
    app.update()
    stock = app.stock
    app.tabs.select(str(stock.scroll_host))
    app.update()
    stock.collective.selection_set(p)
    stock.open_selected()
    app.update()
    win = stock._product_windows[p]
    assert win.winfo_exists()
    assert len(win.model_tree.get_children()) == 3
    assert set(win.model_tree.get_children()) == set(linked)
    assert "3 compatible motorcycle" in win.models_status.get()
    assert win.value.get() == "Rs. 15,000.00"
    assert len(win.tree.get_children()) == 1

    win.model_search_var.set("honda")
    app.update()
    assert set(win.model_tree.get_children()) == set(linked[:2]), list(win.model_tree.get_children())
    assert "Showing 2 of 3" in win.models_status.get()

    win.model_search_var.set("2025")
    app.update()
    assert list(win.model_tree.get_children()) == [linked[2]]

    win.model_search_var.set("Suzuki")
    app.update()
    assert not win.model_tree.get_children()
    assert "No matching" in win.models_status.get()
    assert win.available.get() == "50 piece"  # search never filters stock
    assert len(win.tree.get_children()) == 1

    win.model_search_var.set("")
    app.update()
    assert len(win.model_tree.get_children()) == 3
    win.refresh()
    app.update()
    assert len(win.model_tree.get_children()) == 3

    stock._close_product(p)
    app.shutdown()
print("RESULT: PHASE 2.3.3 SEARCHABLE LINKED MOTORCYCLES GUI PASS")
