"""Manual desktop smoke. Run with xvfb-run on Linux; Windows normal python."""
from pathlib import Path
from contextlib import closing
import sqlite3, tempfile, time
from unittest.mock import patch
from app.db import connect
from app.desktop import ShopDesktop
from app.backup_service import BackupManager

SCHEMA=Path(__file__).resolve().parents[1]/'database'/'schema.sql'
class TestProtector:
    def protect(self,s):return b'FAKE'+s
    def unprotect(self,s):
        if not s.startswith(b'FAKE'):raise ValueError('wrong')
        return s[4:]

with tempfile.TemporaryDirectory() as folder:
    db=Path(folder)/'database'/'shop.db';db.parent.mkdir()
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript(SCHEMA.read_text('utf-8'))
    with patch('app.backup_ui.BackupManager',side_effect=lambda path: BackupManager(path,TestProtector())):
        app=ShopDesktop(connect(db))
    app.geometry('560x620')
    app.update()
    assert 'Backup & Recovery' in app.section_choice['values']
    app.go_to_section('Backup & Recovery')
    app.update()
    assert 'encrypted' in app.section_explanation.get()
    assert app.backups.manager.db_path==db
    assert str(app.backups.setup_button.cget('state')) in ('normal','')
    with patch.object(app.backups,'_recover_code_dialog',return_value=None), \
         patch('app.backup_ui.messagebox.showinfo',return_value=None):
        app.backups.setup_key()
    app.update()
    for _ in range(80):
        app.update()
        if not app._backup_running: break
        time.sleep(0.1)
    assert not app._backup_running
    assert app.backups.manager.is_setup()
    assert str(app.backups.setup_button.cget('state'))=='disabled'
    assert str(app.backups.reveal_button.cget('state'))=='normal'
    with patch('app.backup_ui.messagebox.showinfo',return_value=None):
        app.backups.backup_now()
    app.backups.refresh()
    assert len(app.backups.tree.get_children())>=1
    app.after(2000,lambda:None)
    app.geometry('1050x720');app.update()
    assert len(app.backups.tree.get_children())>=1
    # Test selection and verification without a real modal dialog.
    app.backups.tree.selection_set(app.backups.tree.get_children()[0])
    with patch('app.backup_ui.messagebox.showinfo',return_value=None):
        app.backups.verify_selected()
    app.shutdown()
print('PASS: backup setup, local encrypted copy, history, verify, narrow/wide navigation')

# A separate end-to-end guarded restore through the real UI on a test-only DB.
with tempfile.TemporaryDirectory() as folder:
    db=Path(folder)/'database'/'shop.db';db.parent.mkdir()
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript(SCHEMA.read_text('utf-8'))
    with patch('app.backup_ui.BackupManager',side_effect=lambda path:BackupManager(path,TestProtector())):
        app=ShopDesktop(connect(db))
    code=app.backups.manager.setup()
    archive=app.backups.manager.create_backup()
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("INSERT INTO investors (id,investor_code,full_name,created_at,updated_at) "
                     "VALUES ('temp-investor','TMP','Temp Investor',datetime('now'),datetime('now'))")
        conn.commit()
    app.go_to_section('Backup & Recovery');app.update()
    with patch('app.backup_ui.messagebox.askyesno',return_value=True), \
         patch('app.backup_ui.simpledialog.askstring',return_value='RESTORE'), \
         patch('app.backup_ui.messagebox.showinfo',return_value=None), \
         patch('app.backup_ui.messagebox.showerror',side_effect=AssertionError('Restore failed unexpectedly')):
        app.backups._restore(archive)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute('SELECT count(*) FROM investors').fetchone()[0]==0
    assert any((db.parent/'backups').glob('spareparts_before-restore_*.msbk'))
print('PASS: guarded UI restore, safety backup, closed active SQLite connection')
