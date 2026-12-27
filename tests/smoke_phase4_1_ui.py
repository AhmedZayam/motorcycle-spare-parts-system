"""Optional graphical smoke test; run under xvfb-run on Linux or on Windows."""
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import tempfile
import sqlite3
from contextlib import closing

from app.auth import create_initial_account
from app.db import connect
from app.desktop import ShopDesktop

ROOT=Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as temp:
    path=Path(temp)/'shop.db'
    with closing(sqlite3.connect(path)) as c:
        c.executescript((ROOT/'database'/'schema.sql').read_text(encoding='utf-8'))
    with closing(connect(path)) as conn:
        create_initial_account(conn,'shopuser','a-long-test-password')
        app=ShopDesktop(conn)
        try:
            app.geometry('560x620')
            app.update_idletasks();app.update()
            assert 'Cloud Sync Status' in app._section_labels
            app.go_to_section('Cloud Sync Status')
            app.update_idletasks();app.update()
            assert app.section_choice.get()=='Cloud Sync Status'
            assert 'Not connected' in app.cloud_sync.state.get()
            assert 'Never' in app.cloud_sync.last.get()
            assert app.cloud_sync._running is False
            app.cloud_sync.refresh()
            app.geometry('1100x780');app.update_idletasks();app.update()
            print('PHASE 4.1 GUI SMOKE PASS (560px and full size)')
        finally:
            app.shutdown()
