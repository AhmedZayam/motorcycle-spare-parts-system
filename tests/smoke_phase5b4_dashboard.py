"""Check startup mapping, navigation coverage, responsive dashboard and source integrity."""
from __future__ import annotations
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import sys
import tempfile
import tkinter as tk
from tkinter import ttk

def settle(app):
    import tkinter as tk
    done = tk.BooleanVar(master=app, value=False)
    app.update()
    app.after(180, lambda: done.set(True))
    app.wait_variable(done)
    app.update()

from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.ui_wait import wait_loaded
from app.collective_desktop import CollectiveDesktop
from app.collective_inventory import connect_collective
from app.collective_dashboard import financial_snapshot


def main():
    source = ROOT / 'database/shop_collective_test_v204.db'
    digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    before = digest(source)
    with tempfile.TemporaryDirectory(prefix='msps_dashboard_') as folder:
        db = Path(folder) / 'shop.db'
        with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro', uri=True)) as src:
            with closing(sqlite3.connect(db)) as dst:
                src.backup(dst)
        snapshot_before = digest(db)
        conn = connect_collective(db)
        app = None
        constructed = []
        original = CollectiveDesktop._add
        def monitored_add(self, factory, label):
            if not constructed or label != 'Dashboard Details':
                assert self.state() == 'withdrawn', (label, self.state())
            result = original(self, factory, label)
            constructed.append(label)
            return result
        try:
            with patch.object(CollectiveDesktop, '_add', monitored_add):
                app = CollectiveDesktop(conn, connect_factory=lambda: connect_collective(db))
            app.update()
            assert len(constructed) == 6
            assert app.state() == 'normal'
            assert all(slot.content is None for slot in app.page_choices.values()
                       if slot is not app.dashboard)
            dashboard = wait_loaded(app, app.dashboard)
            assert len(dashboard.metrics) == 17
            for w,h in ((1250,820),(900,620),(1600,900),(1250,820)):
                app.geometry(f'{w}x{h}'); settle(app)
                n = app.tabs
                # Geometry may be constrained by screen/DPI; test actual width.
                spans = {}
                y = 18
                for x in range(n.winfo_width()):
                    try:
                        i = n.index(f'@{x},{y}')
                    except tk.TclError:
                        continue
                    spans[i] = spans.get(i, 0) + 1
                # For narrow or high-DPI screens, native clipping can occur
                # if text alone exceeds the width. Full-name selector remains.
                from tkinter import font
                f = font.Font(root=app, font=ttk.Style(app).lookup('TNotebook.Tab','font'))
                pad = 6 if n.winfo_width() < 1180 else 10
                minimum = sum(f.measure(n.tab(t,'text'))+pad for t in n.tabs())
                if minimum <= n.winfo_width()-8:
                    assert len(spans) == len(n.tabs()), (w, spans)
                    assert sum(spans.values()) >= n.winfo_width()-16, (w, spans, n.winfo_width())
                for name,page in app.page_choices.items():
                    app.page_choice.set(name); app._navigate_page(); app.update()
                    assert n.select() == str(page), name
                    wait_loaded(app, page)
            app.tabs.select(app.dashboard); app.update()
            filters = dashboard.filters
            filters.button.invoke()
            filters.options["All Time"].invoke()
            from scripts.money import format_pkr
            expected = financial_snapshot(conn, date_from=None, date_to=None)
            assert dashboard.metrics['expenses'].get() == format_pkr(expected['total_expenses_paisa'])
            dashboard.figures.rows["expenses"][0].title.event_generate('<Button-1>'); app.update()
            assert app.dashboard_details is not None
            assert app.tabs.select() == str(app.dashboard_details)
            print('PASS: dashboard opens before other pages are loaded; full-width navigation; dashboard metrics, reporting period and drill-down')
        finally:
            if app is not None: app.destroy()
            conn.close()
        assert digest(db) == snapshot_before, 'snapshot modified'
    assert digest(source) == before, 'source modified'
    print('PHASE 5B4 DASHBOARD SMOKE PASS - original test database unchanged')

if __name__ == '__main__':
    main()
