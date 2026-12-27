"""Visual and layout smoke checks against a disposable SQLite snapshot."""
from __future__ import annotations
import hashlib, sqlite3, sys, tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from tkinter import ttk

def settle(app):
    import tkinter as tk
    done = tk.BooleanVar(master=app, value=False)
    app.update()
    app.after(180, lambda: done.set(True))
    app.wait_variable(done)
    app.update()

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tests.ui_wait import wait_loaded
from app.collective_desktop import CollectiveDesktop
from app.collective_inventory import connect_collective
from app.collective_theme import NAVY, ACCENT, WHITE

def main():
    source = ROOT/'database/shop_collective_test_v204.db'
    digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    before = digest(source)
    with tempfile.TemporaryDirectory(prefix='msps_theme_') as folder:
        db = Path(folder)/'shop.db'
        with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro', uri=True)) as src:
            with closing(sqlite3.connect(db)) as dst:
                src.backup(dst)
        snapshot_before = digest(db)
        conn = connect_collective(db)
        app = None
        try:
            with patch('tkinter.messagebox.showerror', side_effect=AssertionError('unexpected UI error')), patch('tkinter.messagebox.showwarning', side_effect=AssertionError('unexpected UI warning')):
                app = CollectiveDesktop(conn, connect_factory=lambda: connect_collective(db))
                style = ttk.Style(app)
                assert style.lookup('Treeview.Heading', 'background') == NAVY
                assert style.lookup('Treeview.Heading', 'foreground') == WHITE
                assert 'bold' in str(style.lookup('TLabelframe.Label','font'))
                assert 'bold' in str(style.lookup('Page.TLabel','font'))
                assert style.lookup('Accent.TButton','background') == ACCENT
                assert style.lookup('TNotebook.Tab','foreground',('selected',)) == WHITE
                assert style.lookup('Danger.TButton','background') != ACCENT
                assert app.tabs.tab(app.sales, 'text') == 'Sales & Payments'
                assert app.tabs.tab(app.data_management, 'text') == 'Data (Locked)'
                assert app.page_choices['Sales & Payments'] is app.sales
                app.tabs.select(app.dashboard)
                dashboard = wait_loaded(app, app.dashboard)
                for width, height in ((1250, 820), (900, 620), (1250, 820)):
                    app.geometry(f'{width}x{height}'); settle(app)
                    figures = dashboard.figures
                    cards = figures.cards.values()
                    assert len(cards) == 4 and len(figures.metrics) == 17
                    cols = {int(card.grid_info()['column']) for card in cards}
                    assert len(cols) in (2, 4), (width, cols)
                    assert dashboard.canvas.xview() == (0.0, 1.0)
                    for card in cards:
                        assert card.winfo_ismapped()
                        assert card.title.bind('<Button-1>') and card.value.bind('<Button-1>')
                    assert app.page_choice.winfo_ismapped() and app.page_choice.winfo_width() > 100
                dashboard.figures.rows["expenses"][0].title.event_generate('<Button-1>')
                app.update()
                assert app.dashboard_details is not None
                assert app.tabs.tab(app.dashboard_details, 'text') == 'Details'
                for label,page in app.page_choices.items():
                    app.tabs.select(page); app.update()
                    content = wait_loaded(app, page)
                    if page is app.inventory:
                        for view in content.buttons:
                            content.select_workspace(view)
                            app.update()
                            assert content.pages[view].scrollbar.winfo_ismapped(), view
                    else:
                        assert content.scrollbar.winfo_exists(), label
                print('PASS: theme colors, bold headings, responsive KPI cards, clickable detail, and navigation')
        finally:
            if app is not None:
                app.destroy()
            conn.close()
        assert digest(db)==snapshot_before, 'snapshot modified'
    assert digest(source)==before, 'source modified'
    print('PHASE 5B2 THEME SMOKE PASS - original database unchanged')

if __name__ == '__main__':
    main()
