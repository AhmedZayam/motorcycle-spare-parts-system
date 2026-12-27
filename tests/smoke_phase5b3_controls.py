"""Visual and non-posting control checks on a disposable DB snapshot."""
from __future__ import annotations
import hashlib
import sqlite3
import sys
import tempfile
import tkinter as tk
from tkinter import font, ttk
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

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
from app.collective_theme import NAVY, WHITE, ACCENT


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


def main():
    source = ROOT / 'database/shop_collective_test_v204.db'
    before = digest(source)
    with tempfile.TemporaryDirectory(prefix='msps_controls_') as folder:
        db = Path(folder) / 'shop.db'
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
                assert not style.layout('TNotebook.Tab')[0][0].startswith('MSPS.')
                for name in ('TButton','Accent.TButton','Danger.TButton','Workspace.TButton','WorkspaceActive.TButton'):
                    assert not style.layout(name)[0][0].startswith('MSPS.')
                    assert style.lookup(name,'background',('disabled',)) == '#E2E8F0'
                    assert style.lookup(name,'background',('active',)) != style.lookup(name,'background',('!active',))
                assert style.lookup('TNotebook.Tab','foreground',('selected',)) == WHITE
                assert style.lookup('TNotebook.Tab','background',('selected',)) == NAVY
                assert style.lookup('WorkspaceActive.TButton','background') == ACCENT
                assert style.lookup('Danger.TButton','background') == '#B4232D'
                assert style.lookup('Treeview.Heading','background') == NAVY
                assert int(style.lookup('Treeview','rowheight')) == 30
                # Native ttk buttons preserve callbacks and disabled-state behavior.
                calls = []
                sample = ttk.Button(app, text='Smoke', command=lambda: calls.append(1), style='Accent.TButton')
                sample.invoke(); sample.state(['disabled']); sample.invoke(); sample.destroy()
                assert calls == [1]
                for w,h in ((1250,820),(900,620),(1250,820)):
                    app.geometry(f'{w}x{h}'); settle(app)
                    assert style.lookup('TNotebook.Tab','padding',('selected',)) == style.lookup('TNotebook.Tab','padding',('!selected',))
                    for key in ('history','expenses','create'):
                        app.tabs.select(app.sales); sales = wait_loaded(app, app.sales)
                        sales.workspace_buttons[key].invoke(); app.update()
                        assert sales.active_workspace == key
                        for name,button in sales.workspace_buttons.items():
                            assert button.cget('style') == ('WorkspaceActive.TButton' if name == key else 'Workspace.TButton')
                            assert button.winfo_ismapped()
                    # Confirm all top tabs remain reachable by the page selector,
                    # regardless of Windows DPI / available screen width.
                    for label,page in app.page_choices.items():
                        app.page_choice.set(label); app._navigate_page(); app.update()
                        assert app.tabs.select() == str(page), label
                    if w == 1250:
                        # At normal DPI verify that every navigation caption fits.
                        f = font.Font(root=app,font=style.lookup('TNotebook.Tab','font'))
                        needed = sum(f.measure(app.tabs.tab(i,'text'))+16 for i in range(len(app.tabs.tabs())))
                        if needed <= app.tabs.winfo_width():
                            spans={}
                            for x in range(app.tabs.winfo_width()):
                                try: i=app.tabs.index(f'@{x},18')
                                except tk.TclError: continue
                                spans[i]=spans.get(i,0)+1
                            assert len(spans)==len(app.tabs.tabs()), spans
                            for i,width in spans.items():
                                assert width>=f.measure(app.tabs.tab(i,'text')), (i,width)
                # Build the protected panel with a mock auth success only on this
                # disposable test UI. Never invoke any destructive action.
                app.tabs.select(app.data_management)
                dm = wait_loaded(app, app.data_management)
                with patch.object(dm, '_password_ok', return_value=True):
                    dm.unlock()
                app.update()
                assert app.tabs.tab(app.data_management, "text") == "Data"
                buttons = {str(b.cget('text')): b for b in descendants(dm) if isinstance(b, ttk.Button)}
                for text in ('Delete selected data','Full Business Reset','Complete Data Erasure'):
                    assert buttons[text].cget('style') == 'Danger.TButton', text
                assert buttons['Export Complete Business Data'].cget('style') == 'Accent.TButton'
                assert buttons['Preview selected deletion'].cget('style') == 'Accent.TButton'
                dm._show_locked(); app.update()
                assert app.tabs.tab(app.data_management,'text') == 'Data (Locked)'
                print('PASS: lightweight native styles, button states, navigation alignment, workspace selection, protected actions, export control')
        finally:
            if app is not None:
                app.destroy()
            conn.close()
        assert digest(db)==snapshot_before, 'smoke snapshot changed'
    assert digest(source)==before, 'source database changed'
    print('PHASE 5B3 CONTROL SMOKE PASS - original test database unchanged')

if __name__ == '__main__':
    main()
