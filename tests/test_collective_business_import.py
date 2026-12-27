from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app import collective_business_export as export
from app import collective_business_import as importer
from app.collective_data_management import KNOWN_TABLES

PASSWORD = 'Import round trip test password 204!'


def create_schema(path: Path, *, user: str, extra_schema: bool = False) -> None:
    with closing(sqlite3.connect(path)) as conn:
        conn.execute('PRAGMA user_version=204')
        for table in sorted(KNOWN_TABLES):
            if table == 'shop_user':
                conn.execute(
                    'CREATE TABLE shop_user(id TEXT PRIMARY KEY, username TEXT NOT NULL, password_hash TEXT NOT NULL)'
                )
                conn.execute('INSERT INTO shop_user VALUES(?,?,?)', ('owner', user, 'test-hash'))
            elif table == 'collective_migration_reconciliation':
                conn.execute(
                    'CREATE TABLE collective_migration_reconciliation(id TEXT PRIMARY KEY, passed INTEGER NOT NULL)'
                )
                conn.executemany(
                    'INSERT INTO collective_migration_reconciliation VALUES(?,1)',
                    [(f'check-{i}',) for i in range(28)],
                )
            elif table == 'backup_records':
                conn.execute('''CREATE TABLE backup_records(
                    id TEXT PRIMARY KEY, backup_type TEXT NOT NULL,
                    file_location TEXT NOT NULL, created_at TEXT NOT NULL,
                    integrity_verified INTEGER NOT NULL, file_checksum TEXT NOT NULL,
                    notes TEXT NOT NULL)''')
            elif table == 'activity_logs':
                conn.execute('''CREATE TABLE activity_logs(
                    id TEXT PRIMARY KEY, event_type TEXT NOT NULL,
                    transaction_type TEXT NOT NULL, transaction_id TEXT NOT NULL,
                    event_timestamp TEXT NOT NULL, details TEXT NOT NULL)''')
            elif table == 'collective_business_expenses':
                conn.execute(
                    'CREATE TABLE collective_business_expenses(id TEXT PRIMARY KEY, amount_paisa INTEGER NOT NULL)'
                )
                conn.execute('INSERT INTO collective_business_expenses VALUES(?,?)', ('expense-1', 500000))
            else:
                conn.execute(f'CREATE TABLE "{table}"(id TEXT PRIMARY KEY, value TEXT)')
        if extra_schema:
            conn.execute('CREATE TABLE unexpected_extra(id TEXT PRIMARY KEY)')
        conn.commit()


class FakeBackupManager:
    def __init__(self, db_path: Path, folder: Path, *, setup: bool = True):
        self.db_path = db_path
        self.folder = folder
        self.setup = setup
        self.created = []

    def is_setup(self):
        return self.setup

    def create_backup(self, *, kind):
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / f'{kind}.msbk'
        path.write_bytes(b'fake-encrypted-backup-for-unit-test')
        self.created.append(path)
        return path

    def verify(self, path):
        if not Path(path).is_file():
            raise RuntimeError('backup missing')
        return {'verified': True}


class BusinessImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.active = self.root / 'active.db'
        self.source = self.root / 'source.db'
        self.export_folder = self.root / 'exports'
        self.backup_folder = self.root / 'backups'
        create_schema(self.active, user='new-install-owner')
        create_schema(self.source, user='old-business-owner')
        self.export_path, self.manifest = export.export_business_data(
            self.source, PASSWORD, folder=self.export_folder
        )
        self.manager = FakeBackupManager(self.active, self.backup_folder)

    def _patch_reconciliation(self):
        return (
            patch.object(importer, 'inventory_snapshot', return_value={'ok': True}),
            patch.object(importer, 'reconcile_customer_payments', return_value={'passed': True, 'issues': []}),
            patch.object(importer, 'reconcile_collective_returns', return_value={'status': 'PASS', 'issues': []}),
        )

    def test_build_finalize_promote_round_trip(self):
        patches = self._patch_reconciliation()
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

        original_active = self.active.read_bytes()
        candidate = importer.build_import_candidate(self.export_path, PASSWORD, self.active)
        self.assertEqual(candidate.summary['schema_version'], 204)
        self.assertEqual(candidate.summary['expenses'], 1)
        self.assertEqual(self.active.read_bytes(), original_active)

        safety = importer.finalize_import_candidate(candidate, backup_manager=self.manager)
        self.assertTrue(safety.is_file())
        importer.promote_import_candidate(candidate.candidate_path, self.active)

        with closing(sqlite3.connect(self.source)) as source, closing(sqlite3.connect(self.active)) as conn:
            self.assertEqual(conn.execute('SELECT username FROM shop_user').fetchone()[0], 'old-business-owner')
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM collective_business_expenses').fetchone()[0], 1)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM backup_records').fetchone()[0], 1)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM activity_logs WHERE event_type='BUSINESS_DATA_IMPORT'").fetchone()[0],
                1,
            )
            # Every exported table except the two intentional import-audit tables
            # must be restored byte-for-byte at the row-value level.
            for table in sorted(KNOWN_TABLES - {'activity_logs', 'backup_records'}):
                safe = '"' + table.replace('"', '""') + '"'
                source_rows = sorted(tuple(row) for row in source.execute(f'SELECT * FROM {safe}'))
                imported_rows = sorted(tuple(row) for row in conn.execute(f'SELECT * FROM {safe}'))
                self.assertEqual(imported_rows, source_rows, table)
            self.assertEqual(conn.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_wrong_password_does_not_change_active_database(self):
        original = self.active.read_bytes()
        with self.assertRaises(export.BusinessExportError):
            importer.build_import_candidate(self.export_path, 'incorrect password 123!', self.active)
        self.assertEqual(self.active.read_bytes(), original)
        self.assertEqual(self.manager.created, [])


    def test_tampered_export_rejected_without_active_change(self):
        damaged = self.root / 'damaged.mspsx'
        raw = bytearray(self.export_path.read_bytes())
        raw[-20] ^= 0x01
        damaged.write_bytes(raw)
        original = self.active.read_bytes()
        with self.assertRaises(export.BusinessExportError):
            importer.build_import_candidate(damaged, PASSWORD, self.active)
        self.assertEqual(self.active.read_bytes(), original)
        self.assertEqual(self.manager.created, [])

    def test_backup_verification_failure_blocks_import(self):
        patches = self._patch_reconciliation()
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        candidate = importer.build_import_candidate(self.export_path, PASSWORD, self.active)
        manager = FakeBackupManager(self.active, self.backup_folder)
        manager.verify = lambda _path: (_ for _ in ()).throw(RuntimeError('simulated backup verification failure'))
        original = self.active.read_bytes()
        with self.assertRaises(RuntimeError):
            importer.finalize_import_candidate(candidate, backup_manager=manager)
        self.assertEqual(self.active.read_bytes(), original)
        importer.discard_import_candidate(candidate)

    def test_schema_mismatch_stops_before_backup(self):
        with closing(sqlite3.connect(self.active)) as conn:
            conn.execute('CREATE TABLE local_only_schema_change(id TEXT PRIMARY KEY)')
            conn.commit()
        original = self.active.read_bytes()
        patches = self._patch_reconciliation()
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        with self.assertRaises(importer.BusinessImportError):
            importer.build_import_candidate(self.export_path, PASSWORD, self.active)
        self.assertEqual(self.active.read_bytes(), original)
        self.assertEqual(self.manager.created, [])

    def test_backup_must_be_configured_before_finalization(self):
        patches = self._patch_reconciliation()
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        candidate = importer.build_import_candidate(self.export_path, PASSWORD, self.active)
        manager = FakeBackupManager(self.active, self.backup_folder, setup=False)
        with self.assertRaises(importer.BusinessImportError):
            importer.finalize_import_candidate(candidate, backup_manager=manager)
        self.assertTrue(self.active.is_file())
        self.assertEqual(manager.created, [])
        importer.discard_import_candidate(candidate)

    def test_promotion_validation_failure_rolls_back_original(self):
        patches = self._patch_reconciliation()
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        candidate = importer.build_import_candidate(self.export_path, PASSWORD, self.active)
        importer.finalize_import_candidate(candidate, backup_manager=self.manager)
        original_hash = importer._file_sha256(self.active)
        with patch.object(importer, '_validate_installed_database', side_effect=RuntimeError('simulated post-swap validation failure')):
            with self.assertRaises(importer.BusinessImportError):
                importer.promote_import_candidate(candidate.candidate_path, self.active)
        self.assertEqual(importer._file_sha256(self.active), original_hash)
        self.assertTrue(self.active.is_file())

    def test_candidate_cleanup(self):
        patches = self._patch_reconciliation()
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        candidate = importer.build_import_candidate(self.export_path, PASSWORD, self.active)
        candidate_path = candidate.candidate_path
        self.assertTrue(candidate_path.exists())
        importer.discard_import_candidate(candidate)
        self.assertFalse(candidate_path.exists())


if __name__ == '__main__':
    unittest.main()
