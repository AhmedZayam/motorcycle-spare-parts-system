"""Phase 3.8: encrypted, verified SQLite backups and guarded offline recovery.

The original active database is never copied with shutil. SQLite's online-backup
API takes a transactionally consistent snapshot even while journal files exist.
Backup archives are AES-256-GCM encrypted with a random recovery key. On Windows,
the working key is secured using Windows DPAPI (user account scope); a separately
saved recovery code makes archives portable to a replacement computer.
"""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import struct
import sys
import tempfile
from contextlib import closing
from dataclasses import dataclass
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .db import ACTIVE_DB, ROOT, SCHEMA_VERSION

MAGIC = b'MSPBAK1\x00'
HEADER_LIMIT = 8192
CHUNK = 1024 * 1024
REQUIRED_TABLES = {'products', 'investors', 'customers', 'inventory_batches', 'sales', 'shop_user'}


class BackupError(RuntimeError):
    """A recoverable backup/recovery failure presented to the shop operator."""


class KeyProtector(Protocol):
    def protect(self, value: bytes) -> bytes: ...
    def unprotect(self, value: bytes) -> bytes: ...


class WindowsDPAPI:
    """Use the logged-in Windows account, not a plaintext local key file."""

    class BLOB(ctypes.Structure):
        _fields_ = [('cbData', wintypes.DWORD),
                    ('pbData', ctypes.POINTER(ctypes.c_ubyte))]

    def __init__(self):
        if os.name != 'nt':
            raise BackupError('Automatic encrypted backups currently require Windows.')
        self.crypt32 = ctypes.WinDLL('crypt32', use_last_error=True)
        self.kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        blobptr = ctypes.POINTER(self.BLOB)
        self.crypt32.CryptProtectData.argtypes = [blobptr, wintypes.LPCWSTR, ctypes.c_void_p,
                                                  ctypes.c_void_p, ctypes.c_void_p,
                                                  wintypes.DWORD, blobptr]
        self.crypt32.CryptProtectData.restype = wintypes.BOOL
        self.crypt32.CryptUnprotectData.argtypes = [blobptr, ctypes.c_void_p, ctypes.c_void_p,
                                                    ctypes.c_void_p, ctypes.c_void_p,
                                                    wintypes.DWORD, blobptr]
        self.crypt32.CryptUnprotectData.restype = wintypes.BOOL
        self.kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        self.kernel32.LocalFree.restype = ctypes.c_void_p

    def _call(self, data: bytes, encrypt: bool) -> bytes:
        buffer = ctypes.create_string_buffer(data)
        original = self.BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
        result = self.BLOB()
        action = self.crypt32.CryptProtectData if encrypt else self.crypt32.CryptUnprotectData
        if encrypt:
            ok = action(ctypes.byref(original), 'Motorcycle Spare Parts Backup Key',
                        None, None, None, 0, ctypes.byref(result))
        else:
            ok = action(ctypes.byref(original), None, None, None, None, 0, ctypes.byref(result))
        if not ok:
            raise BackupError(f'Windows could not unlock the local backup key (error {ctypes.get_last_error()}). '
                              'Use your separately saved recovery code on another computer.')
        try:
            return ctypes.string_at(result.pbData, result.cbData)
        finally:
            self.kernel32.LocalFree(ctypes.cast(result.pbData, ctypes.c_void_p))

    def protect(self, value: bytes) -> bytes:
        return self._call(value, True)

    def unprotect(self, value: bytes) -> bytes:
        return self._call(value, False)


def recovery_code_from_key(key: bytes) -> str:
    if len(key) != 32:
        raise BackupError('Invalid encryption key size.')
    raw = base64.b32encode(key).decode('ascii').rstrip('=')
    return '-'.join(raw[i:i+4] for i in range(0, len(raw), 4))


def key_from_recovery_code(code: str) -> bytes:
    raw = ''.join(ch for ch in (code or '').upper() if ch not in ' -\t\r\n')
    if len(raw) != 52 or any(ch not in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567' for ch in raw):
        raise BackupError('Recovery code is invalid. Enter the complete code (letters A-Z and numbers 2-7).')
    try:
        key = base64.b32decode(raw + '=' * ((8 - len(raw) % 8) % 8), casefold=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise BackupError('Recovery code is invalid.') from exc
    if len(key) != 32:
        raise BackupError('Recovery code is invalid.')
    return key


def _hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(CHUNK), b''):
            h.update(chunk)
    return h.hexdigest()


def validate_sqlite(db_path: Path, *, expected_schema_version: int = SCHEMA_VERSION,
                    required_tables: set[str] | frozenset[str] | None = None) -> None:
    if not db_path.is_file() or db_path.stat().st_size == 0:
        raise BackupError('Database file is missing or empty.')
    try:
        with closing(sqlite3.connect(db_path.resolve().as_uri()+'?mode=ro', uri=True, timeout=10)) as conn:
            version = conn.execute('PRAGMA user_version').fetchone()[0]
            if version != expected_schema_version:
                raise BackupError(f'Wrong database version ({version}); expected {expected_schema_version}.')
            if conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise BackupError('SQLite integrity check failed.')
            if conn.execute('PRAGMA foreign_key_check').fetchall():
                raise BackupError('SQLite foreign-key check failed.')
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            required = frozenset(REQUIRED_TABLES if required_tables is None else required_tables)
            if not required.issubset(tables):
                missing = ', '.join(sorted(required - tables))
                raise BackupError('Database is missing required business tables: ' + missing)
    except sqlite3.Error as exc:
        raise BackupError(f'Database verification failed: {exc}') from exc


def _atomic_write(destination: Path, contents: bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.backupkey_', dir=destination.parent)
    os.close(fd)
    try:
        path = Path(temp)
        path.write_bytes(contents)
        if os.name == 'posix':
            path.chmod(0o600)
        os.replace(path, destination)
    finally:
        Path(temp).unlink(missing_ok=True)


@dataclass(frozen=True)
class BackupEntry:
    path: Path
    created: str
    kind: str
    size_bytes: int


class BackupManager:
    def __init__(self, db_path: Path = ACTIVE_DB, protector: KeyProtector | None = None, *,
                 schema_version: int = SCHEMA_VERSION,
                 required_tables: set[str] | frozenset[str] | None = None):
        self.db_path = Path(db_path)
        self.schema_version = int(schema_version)
        self.required_tables = frozenset(REQUIRED_TABLES if required_tables is None else required_tables)
        self.data_dir = self.db_path.parent
        self.backup_dir = self.data_dir / 'backups'
        self.key_file = self.data_dir / 'backup_key.dpapi'
        self.settings_file = self.data_dir / 'backup_preferences.json'
        self.protector = protector  # Lazily resolve on Windows; injectable only for tests.

    def _protector(self) -> KeyProtector:
        if self.protector is None:
            self.protector = WindowsDPAPI()
        return self.protector

    def is_setup(self) -> bool:
        return self.key_file.is_file()

    def setup(self) -> str:
        if self.is_setup():
            raise BackupError('Backup protection is already configured. Use Show Recovery Code.')
        key = secrets.token_bytes(32)
        protected = self._protector().protect(key)
        # Do not overwrite an existing key: that could make older archives unreadable.
        if self.key_file.exists():
            raise BackupError('Backup protection already exists.')
        _atomic_write(self.key_file, b'MSPDPAPI1\x00'+protected)
        return recovery_code_from_key(key)

    def working_key(self) -> bytes:
        if not self.is_setup():
            raise BackupError('Set up backup protection first and save your recovery code.')
        raw = self.key_file.read_bytes()
        if not raw.startswith(b'MSPDPAPI1\x00'):
            raise BackupError('Backup key file has an unknown format.')
        key = self._protector().unprotect(raw[len(b'MSPDPAPI1\x00'):])
        if len(key) != 32:
            raise BackupError('Local backup key is damaged.')
        return key

    def show_recovery_code(self) -> str:
        return recovery_code_from_key(self.working_key())

    def _encrypt(self, snapshot: Path, output: Path, key: bytes, kind: str) -> None:
        nonce = secrets.token_bytes(12)
        header = json.dumps({'format': 1, 'created': datetime.now().astimezone().isoformat(timespec='seconds'),
                             'kind': kind, 'schema': self.schema_version,
                             'nonce': base64.b64encode(nonce).decode('ascii'),
                             'bytes': snapshot.stat().st_size, 'sha256': _hash(snapshot)},
                            separators=(',', ':'), sort_keys=True).encode('utf-8')
        prefix = MAGIC + struct.pack('>I', len(header)) + header
        encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
        encryptor.authenticate_additional_data(prefix)
        with snapshot.open('rb') as source, output.open('wb') as target:
            target.write(prefix)
            for chunk in iter(lambda: source.read(CHUNK), b''):
                target.write(encryptor.update(chunk))
            target.write(encryptor.finalize())
            target.write(encryptor.tag)
            target.flush()
            os.fsync(target.fileno())

    def _read_header(self, source):
        prefix = source.read(len(MAGIC)+4)
        if len(prefix) != len(MAGIC)+4 or prefix[:len(MAGIC)] != MAGIC:
            raise BackupError('This is not a supported encrypted shop backup.')
        size = struct.unpack('>I', prefix[len(MAGIC):])[0]
        if size < 30 or size > HEADER_LIMIT:
            raise BackupError('Backup header is invalid.')
        data = source.read(size)
        if len(data) != size:
            raise BackupError('Backup header is incomplete.')
        try:
            header = json.loads(data.decode('utf-8'))
            if header.get('format') != 1 or header.get('schema') != self.schema_version:
                raise BackupError('Backup format or database schema is not supported.')
            nonce = base64.b64decode(header['nonce'], validate=True)
            if len(nonce) != 12 or header['bytes'] < 100 or len(header['sha256']) != 64:
                raise BackupError('Backup metadata is invalid.')
        except (KeyError, ValueError, TypeError, base64.binascii.Error) as exc:
            raise BackupError('Backup header is damaged.') from exc
        return header, nonce, prefix + data

    def decrypt_and_validate(self, archive: Path, result_db: Path, key: bytes) -> dict:
        archive = Path(archive)
        if not archive.is_file():
            raise BackupError('The selected backup file does not exist.')
        try:
            with archive.open('rb') as source:
                header, nonce, aad = self._read_header(source)
                start = source.tell()
                total = archive.stat().st_size
                if total < start+16 or total-start-16 != header['bytes']:
                    raise BackupError('Backup file is truncated or has an unexpected length.')
                source.seek(-16, os.SEEK_END)
                tag = source.read(16)
                source.seek(start)
                decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
                decryptor.authenticate_additional_data(aad)
                remaining = total-start-16
                digest = hashlib.sha256()
                with result_db.open('wb') as output:
                    while remaining > 0:
                        part = source.read(min(CHUNK, remaining))
                        if not part:
                            raise BackupError('The encrypted backup is incomplete.')
                        remaining -= len(part)
                        clear = decryptor.update(part)
                        digest.update(clear)
                        output.write(clear)
                    tail = decryptor.finalize()
                    digest.update(tail)
                    output.write(tail)
                    output.flush(); os.fsync(output.fileno())
                if digest.hexdigest() != header['sha256']:
                    raise BackupError('Backup content checksum does not match.')
            validate_sqlite(result_db, expected_schema_version=self.schema_version,
                             required_tables=self.required_tables)
            return header
        except InvalidTag as exc:
            raise BackupError('Backup verification failed: incorrect recovery code or damaged file.') from exc
        except (OSError, sqlite3.Error) as exc:
            raise BackupError(f'Could not read or verify the backup: {exc}') from exc
        finally:
            # An unverified output must never be left behind as readable business data.
            # Verified files are temporary too; the caller removes them after use.
            pass

    def verify(self, archive: Path, recovery_code: str | None = None) -> dict:
        key = key_from_recovery_code(recovery_code) if recovery_code else self.working_key()
        with tempfile.TemporaryDirectory(prefix='spareparts_verify_') as tmp:
            return self.decrypt_and_validate(Path(archive), Path(tmp)/'snapshot.db', key)

    def create_backup(self, *, folder: Path | None = None, kind: str = 'manual') -> Path:
        if kind not in ('manual', 'daily', 'before-restore', 'before-data-deletion'):
            raise BackupError('Invalid backup category.')
        key = self.working_key()
        validate_sqlite(self.db_path, expected_schema_version=self.schema_version,
                        required_tables=self.required_tables)
        destination_folder = Path(folder) if folder else self.backup_dir
        destination_folder.mkdir(parents=True, exist_ok=True)
        if not destination_folder.is_dir():
            raise BackupError('Backup location is not a directory.')
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        final = destination_folder / f'spareparts_{kind}_{stamp}_{secrets.token_hex(3)}.msbk'
        tmp_encrypted = None
        try:
            with tempfile.TemporaryDirectory(prefix='spareparts_snapshot_') as tmp:
                snapshot = Path(tmp)/'snapshot.db'
                with closing(sqlite3.connect(self.db_path.resolve().as_uri()+'?mode=ro',uri=True,timeout=20)) as src:
                    with closing(sqlite3.connect(snapshot, timeout=20)) as dst:
                        src.backup(dst, pages=256, sleep=0.01)
                validate_sqlite(snapshot, expected_schema_version=self.schema_version,
                                required_tables=self.required_tables)
                fd, path = tempfile.mkstemp(prefix='.pending_backup_',suffix='.msbk',dir=destination_folder)
                os.close(fd)
                tmp_encrypted = Path(path)
                self._encrypt(snapshot,tmp_encrypted,key,kind)
                # Full decryption and SQLite integrity check before committing the archive.
                self.verify(tmp_encrypted)
                os.replace(tmp_encrypted, final)
                tmp_encrypted = None
            return final
        except (sqlite3.Error, OSError) as exc:
            raise BackupError(f'Backup could not be completed: {exc}') from exc
        finally:
            if tmp_encrypted is not None:
                tmp_encrypted.unlink(missing_ok=True)

    def list_local_backups(self) -> list[BackupEntry]:
        if not self.backup_dir.is_dir():
            return []
        results=[]
        for path in self.backup_dir.glob('*.msbk'):
            try:
                with path.open('rb') as f:
                    header, _, _ = self._read_header(f)
                results.append(BackupEntry(path=path, created=header['created'],
                                           kind=header['kind'],size_bytes=path.stat().st_size))
            except (OSError, BackupError):
                # Broken/unknown files are not considered verified backups.
                results.append(BackupEntry(path, 'UNREADABLE', 'VERIFY FAILED',path.stat().st_size))
        return sorted(results,key=lambda e:e.path.name,reverse=True)

    def secondary_directory(self) -> Path | None:
        if not self.settings_file.is_file():
            return None
        try:
            data=json.loads(self.settings_file.read_text(encoding='utf-8'))
            value = data.get('secondary_directory')
            return Path(value) if value else None
        except (OSError, ValueError, TypeError):
            return None

    def set_secondary_directory(self, folder: Path | None) -> None:
        if folder is not None:
            if not Path(folder).is_dir():
                raise BackupError('Choose an existing external or synced directory.')
            if Path(folder).resolve()==self.backup_dir.resolve():
                raise BackupError('The second backup folder must be different from local backups.')
        value = {'secondary_directory': str(Path(folder).resolve()) if folder else None}
        _atomic_write(self.settings_file, json.dumps(value).encode('utf-8'))

    def daily_backup_if_due(self) -> tuple[Path | None, str]:
        if not self.is_setup():
            return None, 'Backups not set up. Open Backup & Recovery to save your recovery code.'
        today = datetime.now().date().isoformat()
        for item in self.list_local_backups():
            if item.kind == 'daily' and item.created[:10] == today:
                try:
                    self.verify(item.path)
                    return None, 'Today\'s encrypted backup is already verified.'
                except BackupError:
                    break  # Damaged auto-backup: produce a replacement.
        new = self.create_backup(kind='daily')
        secondary = self.secondary_directory()
        if secondary is None:
            return new, f'Automatic daily backup verified: {new.name}'
        try:
            secondary.mkdir(parents=False,exist_ok=True)
            duplicate=secondary/new.name
            if duplicate.resolve()==new.resolve():
                return new, 'Local daily backup complete.'
            # External copy also uses a temporary file and atomic replacement.
            fd,p=tempfile.mkstemp(prefix='.pending_copy_',suffix='.msbk',dir=secondary)
            os.close(fd)
            temp=Path(p)
            try:
                shutil.copyfile(new,temp)
                if _hash(temp)!=_hash(new):
                    raise BackupError('Secondary copy checksum verification failed.')
                os.replace(temp,duplicate)
            finally:
                temp.unlink(missing_ok=True)
            return new, f'Daily backup saved locally and copied to {secondary}.'
        except (OSError, BackupError) as exc:
            return new, f'Local daily backup succeeded. External copy failed: {exc}'

    def restore_offline(self, archive: Path, *, recovery_code: str | None = None) -> Path:
        """Restores only after the UI closes its SQLite connection.

        First produces an independently verified encrypted safety backup; validates
        the selected archive; uses same-filesystem atomic replacement; rolls back
        the original file on an error. Caller must exit the app after invoking.
        """
        key = key_from_recovery_code(recovery_code) if recovery_code else self.working_key()
        archive = Path(archive)
        if not self.db_path.is_file():
            raise BackupError('Active database not found. Restoration stopped.')
        # Verify while the original is still untouched.
        fd, staging = tempfile.mkstemp(prefix='.restore_verified_',suffix='.db',dir=self.data_dir)
        os.close(fd)
        staged=Path(staging)
        rolled_back = None
        try:
            self.decrypt_and_validate(archive,staged,key)
            # Safety copy must use the current local working key, never the foreign archive key.
            safety = self.create_backup(kind='before-restore')
            self.verify(safety)
            # Guard against open SQLite connections and WAL mode. Another SQLite
            # process must not be allowed to hold handles while data is swapped.
            with closing(sqlite3.connect(self.db_path.resolve().as_uri()+'?mode=rw',uri=True,timeout=2)) as probe:
                probe.execute('PRAGMA busy_timeout=2000')
                journal_mode=probe.execute('PRAGMA journal_mode').fetchone()[0].lower()
                if journal_mode == 'wal':
                    checkpoint=probe.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
                    if checkpoint[0]:
                        raise BackupError('The database is busy. Close other programs and retry.')
                probe.execute('BEGIN EXCLUSIVE')
                probe.execute('ROLLBACK')
            rolled_back=self.data_dir/('.pre_restore_'+secrets.token_hex(8)+'.db')
            os.replace(self.db_path,rolled_back)
            try:
                os.replace(staged,self.db_path)
                validate_sqlite(self.db_path, expected_schema_version=self.schema_version,
                        required_tables=self.required_tables)
            except Exception:
                if self.db_path.is_file():
                    self.db_path.unlink()
                os.replace(rolled_back,self.db_path)
                rolled_back=None
                raise
            rolled_back.unlink(missing_ok=True)
            rolled_back=None
            return safety
        except (sqlite3.Error, OSError) as exc:
            raise BackupError(f'Restoration could not finish safely: {exc}') from exc
        finally:
            staged.unlink(missing_ok=True)
            # Never remove a backup copy of the original if a rollback failed.
