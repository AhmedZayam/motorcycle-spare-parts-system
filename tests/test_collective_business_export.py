import hashlib
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app import collective_business_export as export

PASSWORD = 'Round trip test only 123!'


class BusinessExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / 'fixture.db'
        self.folder = self.root / 'output'
        with closing(sqlite3.connect(self.db)) as c:
            c.execute('PRAGMA user_version=204')
            c.execute('CREATE TABLE shop_user(id TEXT PRIMARY KEY, username TEXT, password_hash TEXT)')
            c.execute("INSERT INTO shop_user VALUES('owner','owner','fixture hash only')")
            for table in sorted(export.REQUIRED_TABLES - {'shop_user'}):
                c.execute(f'CREATE TABLE {table}(id TEXT PRIMARY KEY, value TEXT)')
                c.execute(f'INSERT INTO {table} VALUES (?,?)', ('record', table))
            c.execute('CREATE TABLE extra_history(id TEXT PRIMARY KEY, amount_paisa INTEGER)')
            c.execute("INSERT INTO extra_history VALUES('history',3530000)")
            c.commit()

    def create(self):
        return export.export_business_data(self.db, PASSWORD, folder=self.folder)

    def test_complete_round_trip_and_source_unchanged(self):
        before = self.db.read_bytes()
        path, manifest = self.create()
        actual, data = export.read_verified_export(path, PASSWORD)
        self.assertEqual(actual, manifest)
        with closing(sqlite3.connect(':memory:')) as restored, closing(sqlite3.connect(self.db)) as source:
            restored.deserialize(data)
            self.assertEqual(list(restored.iterdump()), list(source.iterdump()))
            self.assertEqual(restored.execute('PRAGMA user_version').fetchone()[0],204)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertNotIn(b'fixture hash only', path.read_bytes())

    def test_wrong_password(self):
        path, _ = self.create()
        with self.assertRaises(export.BusinessExportError):
            export.read_verified_export(path,'wrong password 1234')

    def test_tamper(self):
        path, _ = self.create()
        data = bytearray(path.read_bytes()); data[-20] ^= 1; path.write_bytes(data)
        with self.assertRaises(export.BusinessExportError):
            export.read_verified_export(path,PASSWORD)

    def test_truncation(self):
        path, _ = self.create(); path.write_bytes(path.read_bytes()[:25])
        with self.assertRaises(export.BusinessExportError):
            export.read_verified_export(path,PASSWORD)

    def test_previous_export_archived(self):
        path, m1 = self.create(); original = path.read_bytes()
        with closing(sqlite3.connect(self.db)) as c:
            c.execute("INSERT INTO extra_history VALUES('new',500000)"); c.commit()
        path, m2 = self.create()
        self.assertNotEqual(m1['export_id'],m2['export_id'])
        archives = list((self.folder/'Archive').glob('*.mspsx'))
        self.assertEqual(len(archives),1)
        self.assertEqual(archives[0].read_bytes(),original)
        self.assertEqual(m2['table_counts']['extra_history'],2)

    def test_failed_publication_preserves_previous(self):
        path, _ = self.create(); old = path.read_bytes()
        real_replace = os.replace
        def fail_latest(a,b):
            if Path(b) == path: raise OSError('simulated publish failure')
            return real_replace(a,b)
        with patch.object(export.os,'replace',side_effect=fail_latest), self.assertRaises(OSError):
            self.create()
        self.assertEqual(path.read_bytes(),old)
        self.assertEqual(list(self.folder.glob('.mspsx_pending_*')),[])

    def test_wrong_schema_rejected(self):
        with closing(sqlite3.connect(self.db)) as c: c.execute('PRAGMA user_version=101')
        with self.assertRaises(export.BusinessExportError): self.create()
        self.assertFalse((self.folder/export.FILENAME).exists())

    def test_foreign_key_failure(self):
        with closing(sqlite3.connect(self.db)) as c:
            c.execute('CREATE TABLE broken(id TEXT REFERENCES shop_user(id))')
            c.execute("INSERT INTO broken VALUES('missing')"); c.commit()
        with self.assertRaises(export.BusinessExportError): self.create()
        self.assertFalse((self.folder/export.FILENAME).exists())

    def test_wal_snapshot_contains_committed_not_uncommitted_data(self):
        with closing(sqlite3.connect(self.db)) as c:
            c.execute('PRAGMA journal_mode=WAL')
            c.execute("INSERT INTO extra_history VALUES('committed',1)"); c.commit()
            c.execute("INSERT INTO extra_history VALUES('uncommitted',2)")
            path, m = self.create()
            self.assertEqual(m['table_counts']['extra_history'],2)
            _, data = export.read_verified_export(path,PASSWORD)
            with closing(sqlite3.connect(':memory:')) as restored:
                restored.deserialize(data)
                self.assertEqual(restored.execute('SELECT COUNT(*) FROM extra_history').fetchone()[0],2)
            c.rollback()

    def test_password_policy_and_default_location(self):
        with self.assertRaises(export.BusinessExportError):
            export.export_business_data(self.db,'short',folder=self.folder)
        with patch.dict(os.environ, {'LOCALAPPDATA':str(self.root)}):
            self.assertEqual(export.default_export_folder(),self.root/'MSPS'/'DataTransfer')


if __name__ == '__main__':
    unittest.main()
