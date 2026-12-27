"""Read-only local dashboard usability at split-screen and full-screen sizes."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from unittest.mock import patch
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.db import connect
from app.desktop import ShopDesktop
from app.backup_service import BackupManager
from app.store import save_product,save_investor

SCHEMA=Path(__file__).resolve().parents[1]/'database'/'schema.sql'
class FakeProtector:
    def protect(self,b): return b'TEST'+b
    def unprotect(self,b): return b[4:]

with tempfile.TemporaryDirectory() as folder:
    db=Path(folder)/'database'/'shop.db'
    db.parent.mkdir()
    with closing(sqlite3.connect(db)) as c:c.executescript(SCHEMA.read_text())
    c=connect(db)
    investor=save_investor(c,code='A',name='Investor A')
    product=save_product(c,sku='ONE',name='Sample Part',unit='piece',selling_price='120',minimum_qty='5')
    with c:
        c.execute("INSERT INTO activity_logs(id,event_type,event_timestamp) VALUES('old','LOGIN','2024-01-01T00:00:00Z')")
    with patch('app.backup_ui.BackupManager',side_effect=lambda path:BackupManager(path,FakeProtector())):
        app=ShopDesktop(c)
    app.geometry('560x650');app.update()
    assert app._phase_label.cget('text').endswith('3.9')
    assert app._expired_activity_logs==1
    assert app.dashboard.daily_pulse.labels['sales_invoices'][0].get()=='0'
    assert app.dashboard._card_cols in (1,2)
    assert app.dashboard.daily_pulse._columns == 1
    win=app.dashboard.open_low_stock()
    app.update()
    assert len(win.overall.get_children()) == 1
    assert len(win.owners.get_children()) == 0
    assert 'Collective: 1' in win.total.get()
    win.destroy()
    app.go_to_section('Reports');app.update()
    app.go_to_section('Dashboard');app.update()
    app.geometry('1160x740');app.update()
    assert app.dashboard.daily_pulse._columns == 4
    app.shutdown()
print('PASS: Phase 3.9 dashboard, low-stock drilldown, recent records, 560px and 1160px')
