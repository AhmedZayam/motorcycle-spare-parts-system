"""Backup/restore safety, crypto integrity, snapshot correctness and daily behavior."""
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from app.backup_service import (BackupManager, BackupError, key_from_recovery_code,
                                recovery_code_from_key, validate_sqlite)
from app.db import SCHEMA_VERSION

SCHEMA = Path(__file__).resolve().parents[1] / 'database' / 'schema.sql'


class FakeDPAPI:
    """Test-only protector injection. Production uses Windows DPAPI."""
    def protect(self, value): return b'TESTPROTECTED'+value
    def unprotect(self, value):
        if not value.startswith(b'TESTPROTECTED'): raise BackupError('Invalid test protection.')
        return value[len(b'TESTPROTECTED'):]


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root=Path(self.temporary.name)
        dbdir=root/'database';dbdir.mkdir()
        self.db=dbdir/'shop.db'
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.executescript(SCHEMA.read_text(encoding='utf-8'))
            self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)
        self.manager=BackupManager(self.db, protector=FakeDPAPI())
        self.recovery=self.manager.setup()

    def _marker(self):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            return conn.execute('SELECT count(*) FROM investors').fetchone()[0]

    def _add_marker(self):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            n=conn.execute('SELECT count(*) FROM investors').fetchone()[0]
            conn.execute("INSERT INTO investors (id, investor_code, full_name, created_at, updated_at) "
                         "VALUES (?, ?, ?, datetime('now'), datetime('now'))",
                         (f'INV-TEST-{n}', f'X{n:02d}', f'Investor {n}'))

    def test_first_time_setup_and_code_roundtrip(self):
        self.assertTrue(self.manager.is_setup())
        self.assertEqual(self.manager.show_recovery_code(), self.recovery)
        self.assertEqual(len(key_from_recovery_code(self.recovery)),32)
        self.assertEqual(recovery_code_from_key(key_from_recovery_code(self.recovery)),self.recovery)
        self.assertIn(b'MSPDPAPI1\x00TESTPROTECTED', self.manager.key_file.read_bytes())  # Test protector is deliberately reversible
        with self.assertRaises(BackupError): self.manager.setup()
        with self.assertRaises(BackupError): key_from_recovery_code('abc')

    def test_encrypted_backup_and_sqlite_integrity(self):
        self._add_marker()
        archive=self.manager.create_backup()
        self.assertEqual(archive.suffix,'.msbk')
        data=archive.read_bytes()
        self.assertTrue(data.startswith(b'MSPBAK1\x00'))
        self.assertNotIn(b'Investor 0',data)
        details=self.manager.verify(archive)
        self.assertEqual(details['schema'],SCHEMA_VERSION)
        self.assertEqual(details['kind'],'manual')
        self.assertEqual(details['bytes'] % 1024,0)
        self.assertEqual(len(self.manager.list_local_backups()),1)

    def test_backup_matches_transactional_snapshot_not_original_file_copy(self):
        self._add_marker()
        archive=self.manager.create_backup()
        self._add_marker()
        self.assertEqual(self._marker(),2)
        decrypted=Path(self.temporary.name)/'verify_snapshot.db'
        self.manager.decrypt_and_validate(archive,decrypted,key_from_recovery_code(self.recovery))
        with closing(sqlite3.connect(decrypted)) as conn, conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM investors').fetchone()[0],1)

    def test_wrong_recovery_code_is_rejected(self):
        archive=self.manager.create_backup()
        wrong=recovery_code_from_key(bytes([42])*32)
        with self.assertRaisesRegex(BackupError, 'incorrect recovery code'):
            self.manager.verify(archive,recovery_code=wrong)
        self.assertEqual(self._marker(),0)

    def test_modifying_ciphertext_is_detected(self):
        archive=self.manager.create_backup()
        data=bytearray(archive.read_bytes());data[-50] ^= 0x30
        archive.write_bytes(data)
        with self.assertRaisesRegex(BackupError,'incorrect recovery code or damaged'):
            self.manager.verify(archive)

    def test_truncation_is_detected(self):
        archive=self.manager.create_backup()
        archive.write_bytes(archive.read_bytes()[:-100])
        with self.assertRaises(BackupError):self.manager.verify(archive)

    def test_plain_sqlite_file_rejected(self):
        with self.assertRaisesRegex(BackupError,'not a supported encrypted'):
            self.manager.verify(self.db)

    def test_restore_and_safety_backup(self):
        self._add_marker()
        good=self.manager.create_backup()
        self._add_marker()
        self.assertEqual(self._marker(),2)
        safety=self.manager.restore_offline(good)
        self.assertEqual(self._marker(),1)
        self.assertEqual(self.manager.verify(safety)['kind'],'before-restore')
        self.manager.restore_offline(safety)
        self.assertEqual(self._marker(),2)

    def test_failed_restore_does_not_modify_active_db(self):
        self._add_marker()
        archive=self.manager.create_backup()
        archive.write_bytes(archive.read_bytes()[:-23])
        self._add_marker()
        before=self.db.read_bytes()
        with self.assertRaises(BackupError):self.manager.restore_offline(archive)
        self.assertEqual(self.db.read_bytes(),before)
        self.assertEqual(self._marker(),2)

    def test_external_backup_and_recovery_from_portable_code(self):
        external=Path(self.temporary.name)/'usb';external.mkdir()
        archive=self.manager.create_backup(folder=external)
        self.assertEqual(archive.parent,external)
        self.assertEqual(len(self.manager.list_local_backups()),0)
        imported=Path(self.temporary.name)/'usb_copy.msbk'
        imported.write_bytes(archive.read_bytes())
        self.assertEqual(self.manager.verify(imported,self.recovery)['format'],1)

    def test_daily_once_and_next_day_if_changed(self):
        archive,msg=self.manager.daily_backup_if_due()
        self.assertTrue(archive.is_file())
        self.assertIn('daily backup',msg.lower())
        archive2,msg=self.manager.daily_backup_if_due()
        self.assertIsNone(archive2)
        self.assertIn('already verified',msg.lower())
        archive.write_bytes(archive.read_bytes()[:-16])
        archive3,msg=self.manager.daily_backup_if_due()
        self.assertTrue(archive3.is_file())
        self.assertNotEqual(archive3,archive)

    def test_second_copy_setting_and_daily_external_copy(self):
        other=Path(self.temporary.name)/'usb';other.mkdir()
        self.manager.set_secondary_directory(other)
        self.assertEqual(self.manager.secondary_directory().resolve(), other.resolve())
        archive,msg=self.manager.daily_backup_if_due()
        self.assertTrue((other/archive.name).is_file())
        self.manager.verify(other/archive.name)
        self.manager.set_secondary_directory(None)
        self.assertIsNone(self.manager.secondary_directory())
        with self.assertRaises(BackupError): self.manager.set_secondary_directory(self.manager.backup_dir)

    def test_invalid_schema_backup_not_created(self):
        with closing(sqlite3.connect(self.db)) as conn, conn: conn.execute('PRAGMA user_version=100')
        with self.assertRaisesRegex(BackupError, 'Wrong database version'):
            self.manager.create_backup()
        self.assertEqual(self.manager.list_local_backups(),[])

    def test_auto_backup_disabled_before_setup(self):
        manager=BackupManager(self.db,protector=FakeDPAPI())
        manager.key_file.unlink()
        self.assertEqual(manager.daily_backup_if_due()[0],None)
        with self.assertRaisesRegex(BackupError, 'Set up backup protection'):
            manager.create_backup()

    def test_exclusive_lock_guard_prevents_restore(self):
        archive=self.manager.create_backup()
        self._add_marker()
        with closing(sqlite3.connect(self.db,timeout=0.1)) as blocker, blocker:
            blocker.execute('BEGIN EXCLUSIVE')
            before=blocker.execute('SELECT count(*) FROM investors').fetchone()[0]
            with self.assertRaises(BackupError):
                self.manager.restore_offline(archive)
            self.assertEqual(blocker.execute('SELECT count(*) FROM investors').fetchone()[0],before)
        self.assertEqual(self._marker(),1)

    def test_wal_mode_live_backup_and_restoration(self):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute('PRAGMA journal_mode=WAL')
        self._add_marker()
        archive=self.manager.create_backup()
        self._add_marker()
        self.manager.restore_offline(archive)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM investors').fetchone()[0],1)
            self.assertEqual(conn.execute('PRAGMA integrity_check').fetchone()[0],'ok')

    def test_header_tampering_rejected(self):
        backup=self.manager.create_backup()
        raw=bytearray(backup.read_bytes())
        raw[35] ^= 1
        backup.write_bytes(raw)
        with self.assertRaises(BackupError):self.manager.verify(backup)

    def test_backups_are_encrypted_even_when_stored_local(self):
        archive=self.manager.create_backup()
        raw=archive.read_bytes()
        # A backup must not be usable as an unencrypted SQLite database.
        with closing(sqlite3.connect(':memory:')) as conn, conn:
            self.assertNotEqual(raw[:16],b'SQLite format 3\x00')
        self.assertIn(b'MSPBAK1',raw[:8])


if __name__=='__main__':unittest.main()
