"""Simple responsive investor-account management smoke test (no network)."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app.auth import create_initial_account
from app.db import connect
from app.desktop import ShopDesktop

with tempfile.TemporaryDirectory() as d:
    path=Path(d)/'shop.db'
    with closing(sqlite3.connect(path)) as c:c.executescript((ROOT/'database'/'schema.sql').read_text())
    with closing(connect(path)) as conn:
        create_initial_account(conn,'shopuser','a-long-test-password')
        app=ShopDesktop(conn)
        try:
            for width in (560,1100):
                app.geometry(f'{width}x700')
                app.update_idletasks();app.update()
                assert 'Investor Accounts' in app._section_labels
                app.go_to_section('Investor Accounts')
                app.update_idletasks();app.update()
                assert app.section_choice.get()=='Investor Accounts'
                assert 'Not connected' in app.investor_accounts.notice.get()
                app.investor_accounts.refresh()
                assert app.investor_accounts.pending is False
            print('PHASE 4.2 GUI SMOKE PASS (560px / 1100px, disconnected, no data uploads)')
        finally:app.shutdown()
