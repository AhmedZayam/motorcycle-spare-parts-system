"""Read-only smoke check of the reorganized UI. Never opens a live DB for writing."""
from __future__ import annotations
import argparse
import hashlib
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.collective_inventory import connect_collective
from tests.ui_wait import wait_loaded
from app.collective_desktop import CollectiveDesktop
from app.collective_reports_ui import CollectiveDashboardDetailsTab


def main(source: Path):
    source = source.resolve(strict=True)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    with tempfile.TemporaryDirectory(prefix="msps_phase5b1_ui_") as d:
        db = Path(d) / 'shop.db'
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as src:
            if src.execute('PRAGMA user_version').fetchone()[0] != 204:
                raise RuntimeError('Smoke test requires schema 204.')
            with closing(sqlite3.connect(db)) as dst:
                src.backup(dst)
        snapshot_before = hashlib.sha256(db.read_bytes()).hexdigest()
        conn = connect_collective(db)
        app = None
        try:
            with patch('tkinter.messagebox.showerror', side_effect=AssertionError('unexpected UI error')), \
                    patch('tkinter.messagebox.showwarning', side_effect=AssertionError('unexpected UI warning')):
                app = CollectiveDesktop(conn, connect_factory=lambda: connect_collective(db))
                app.geometry('900x620'); app.update()
                app.page_choice.set('Sales & Payments'); app._navigate_page(); app.update()
                sales = wait_loaded(app, app.sales)
                assert app.tabs.select() == str(app.sales)
                assert sales.active_workspace == 'create' and sales.workspaces['create'].winfo_ismapped()
                sales.customer_name.insert(0, 'UI draft test')
                sales.items.append({'product_id': 'p', 'quantity': '2', 'unit_price': '10.00', 'discounted_price': '9.00'})
                sales.show_preview()
                assert '18.00' in sales.draft_total.get(), sales.draft_total.get()
                for key in ('history', 'expenses', 'create'):
                    sales.select_workspace(key); app.update()
                    assert sales.workspaces[key].winfo_ismapped()
                    assert all(not p.winfo_ismapped() for k, p in sales.workspaces.items() if k != key and p is not None)
                assert sales.customer_name.get() == 'UI draft test' and len(sales.items) == 1
                sales.go_to_step(2, validate=False); app.update()
                assert sales.next_button["text"] == "Finalize invoice"
                assert sales.next_button.winfo_ismapped()
                sales.clear_items(); assert '0.00' in sales.draft_total.get()
                print('PASS: Sales views, draft retention, draft totals, review navigation')

                sales.select_workspace("payments"); app.update()
                pay = sales.workspaces["payments"]
                # Synthetic UI-only rows; never submit or post a receipt.
                pay.invoice_tree.delete(*pay.invoice_tree.get_children())
                pay.invoice_tree.insert('', 'end', iid='fake', values=('TEST', '2026-12-01', '100', '0', '100'))
                pay.invoice_ids_by_label = {'TEST': 'fake'}
                pay.invoices = {'fake': {'outstanding_amount_paisa': 10000}}
                pay.invoice_choice['values'] = ['TEST']
                pay.invoice_tree.selection_set('fake'); pay.use_selected_invoice(); app.update()
                assert pay.invoice_choice.get() == 'TEST'
                pay.payment_amount.set('150.00'); pay.fill_remaining_amount()
                assert pay.invoice_allocation_amount.get() == '100.00' and not pay.staged
                pay.payment_amount.set('40.50'); pay.fill_remaining_amount()
                assert pay.invoice_allocation_amount.get() == '40.50' and not pay.staged
                print('PASS: Selected invoice and capped payment suggestion; no allocation or receipt posted')

                app.page_choice.set('Reports'); app._navigate_page(); app.update()
                reports = wait_loaded(app, app.reports)
                reports.refresh_geometry(); app.update()
                assert reports.scrollbar.winfo_ismapped()
                assert reports.canvas.yview()[1] < 1, reports.canvas.yview()
                details = app._add(CollectiveDashboardDetailsTab, 'Dashboard Details')
                app.tabs.select(details)
                details_page = wait_loaded(app, details)
                details_page.refresh_geometry(); app.update()
                assert details_page.scrollbar.winfo_ismapped()
                assert details_page.canvas.yview()[1] < 1, details.canvas.yview()
                assert app.page_choice.get() == 'Dashboard Details'
                for label, page in app.page_choices.items():
                    app.tabs.select(page); app.update()
                    content = wait_loaded(app, page)
                    if page is app.inventory:
                        for view in content.buttons:
                            content.select_workspace(view)
                            app.update()
                            assert content.pages[view].scrollbar.winfo_ismapped(), view
                    else:
                        assert content.scrollbar.winfo_exists(), label
                print('PASS: Reports/details full-page scrolling and navigation to every page')
        finally:
            if app is not None:
                app.destroy()  # No logout record needed on this disposable snapshot.
            conn.close()
        assert hashlib.sha256(db.read_bytes()).hexdigest() == snapshot_before, 'UI smoke changed snapshot'
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before, 'Source DB changed during test'
    print('PHASE 5B1 UI SMOKE PASS - original test database unchanged')

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--database', type=Path, default=ROOT/'database/shop_collective_test_v204.db')
    main(parser.parse_args().database)
