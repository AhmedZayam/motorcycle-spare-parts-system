"""Validate coalesced resize work, reusable spacers, and unaffected business data."""
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
import hashlib
import sqlite3
import sys
import tempfile
import tkinter as tk
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.ui_wait import wait_loaded
from app.collective_desktop import CollectiveDesktop
from app.collective_inventory import connect_collective
from app.collective_theme import CompactNotebook


def settle(app):
    app.update()
    done = tk.BooleanVar(master=app, value=False)
    app.after(250, lambda: done.set(True))
    app.wait_variable(done)
    app.update()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    source = ROOT/'database/shop_collective_test_v204.db'
    before = digest(source)
    with tempfile.TemporaryDirectory(prefix='msps_perf_') as folder:
        db = Path(folder)/'shop.db'
        with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro', uri=True)) as src:
            with closing(sqlite3.connect(db)) as dst:
                src.backup(dst)
        snapshot_before = digest(db)
        conn = connect_collective(db)
        app = None
        calls = []
        original_fit = CompactNotebook._fit_captions
        def tracked_fit(self):
            calls.append(self.winfo_width())
            return original_fit(self)
        try:
            with patch.object(CompactNotebook, '_fit_captions', tracked_fit):
                start = time.perf_counter()
                app = CollectiveDesktop(conn, connect_factory=lambda: connect_collective(db))
                settle(app)
                print(f'Startup incl. test settling wait: {time.perf_counter()-start:.3f}s')
                assert len(app.tabs._nav_images) == len(app.tabs.tabs())
                initial_images = {tab: str(image) for tab, image in app.tabs._nav_images.items()}
                calls.clear()
                # Simulate a burst of Configure events before idle processing.
                for width in range(1200, 1300):
                    event = type('Resize', (), {'width': width})()
                    app.tabs._queue_fit(event)
                assert not calls, calls
                app.geometry('1300x780')
                settle(app)
                assert len(calls) <= 2, calls
                assert initial_images == {tab: str(image) for tab, image in app.tabs._nav_images.items()}
                calls.clear()
                current_width = app.winfo_width()
                app.geometry(f'{current_width}x700'); settle(app)
                assert not calls, ('Height-only resize unexpectedly refit tabs', calls)
                assert all(card.grid_info()["row"] == 0
                           for card in app.dashboard.content.figures.cards.values())
                calls.clear()
                for label, page in app.page_choices.items():
                    app.tabs.select(page); wait_loaded(app, page)
                    assert app.tabs.select() == str(page), label
                assert not calls, ('Page switches refit tabs unexpectedly', calls)
                print('PASS: resize burst coalesced, image handles reused, height-only resize and tab switching do not refit navigation')
        finally:
            if app is not None: app.destroy()
            conn.close()
        assert digest(db) == snapshot_before
    assert digest(source) == before
    print('PHASE 5B5 PERFORMANCE SMOKE PASS - original test database unchanged')

if __name__ == '__main__':
    main()
