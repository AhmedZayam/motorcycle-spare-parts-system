"""Portable, authenticated MSPS exchange format v1. No live restore operation."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import sqlite3
import struct
import tempfile
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .runtime_paths import data_transfer_directory

MAGIC = b"MSPSX\x00\x01\n"
FORMAT_VERSION = 1
SCHEMA_VERSION = 204
KDF_ROUNDS = 600_000
MAX_DATABASE = 256 * 1024 * 1024
MAX_MANIFEST = 1024 * 1024
MAX_HEADER = 4096
MAX_PACKAGE = MAX_DATABASE + MAX_MANIFEST + MAX_HEADER + 64
FILENAME = "MSPS_Business_Data.mspsx"
REQUIRED_TABLES = frozenset({"shop_user", "company_settings", "products", "sales", "customers", "distributors", "collective_inventory_batches", "collective_business_expenses", "collective_sync_outbox", "collective_invoice_balances", "collective_customer_payments"})


class BusinessExportError(RuntimeError):
    pass


def default_export_folder() -> Path:
    """Return the shared per-user folder for authenticated business exports."""
    return data_transfer_directory()


def _json(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _password(password: str) -> bytes:
    if not isinstance(password, str) or not 12 <= len(password) <= 1024 or not password.strip():
        raise BusinessExportError("Use a separate export password of 12 to 1024 characters.")
    return password.encode("utf-8")


def _key(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", _password(password), salt, KDF_ROUNDS, dklen=32)


def _crypto():
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.exceptions import InvalidTag
    return AESGCM, InvalidTag


def check_runtime() -> None:
    _crypto()
    if not hasattr(sqlite3.Connection, "serialize") or not hasattr(sqlite3.Connection, "deserialize"):
        raise BusinessExportError("This Python SQLite build lacks snapshot serialization support.")
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE runtime_probe(id INTEGER)")
        data = db.serialize()
        db.deserialize(data)
        if db.execute("SELECT COUNT(*) FROM runtime_probe").fetchone()[0] != 0:
            raise BusinessExportError("SQLite serialization self-test failed.")


def _inspect(conn: sqlite3.Connection) -> dict:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version != SCHEMA_VERSION:
        raise BusinessExportError(f"Expected database schema {SCHEMA_VERSION}; found {version}.")
    if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise BusinessExportError("SQLite integrity check failed.")
    if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise BusinessExportError("SQLite foreign-key check failed.")
    names = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    if not REQUIRED_TABLES.issubset(names):
        raise BusinessExportError("Business database is missing required tables.")
    counts = {}
    for name in names:
        quoted = '"' + name.replace('"', '""') + '"'
        counts[name] = conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
    if counts["shop_user"] != 1:
        raise BusinessExportError("Expected exactly one application login account.")
    return counts


def _snapshot(path: Path) -> tuple[bytes, dict]:
    path = Path(path).resolve(strict=True)
    if not path.is_file():
        raise BusinessExportError("Active database file not found.")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=15)) as source, closing(sqlite3.connect(":memory:")) as snapshot:
        source.execute("PRAGMA query_only=ON")
        source.execute("BEGIN")
        if source.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            raise BusinessExportError("Only the active schema-204 business database can be exported.")
        size = source.execute("PRAGMA page_count").fetchone()[0] * source.execute("PRAGMA page_size").fetchone()[0]
        if not 0 < size <= MAX_DATABASE:
            raise BusinessExportError("Database exceeds the current 256 MiB migration limit.")
        source.backup(snapshot)
        source.rollback()
        counts = _inspect(snapshot)
        data = snapshot.serialize()
        # sqlite3_deserialize cannot open WAL-mode images. The backup has
        # already incorporated all committed pages; normalize only the two
        # SQLite file-header journal format bytes, not any records.
        if data[18:20] == b"\x02\x02":
            data = data[:18] + b"\x01\x01" + data[20:]
        if data[18:20] != b"\x01\x01":
            raise BusinessExportError("Unexpected SQLite journal format.")
        if len(data) > MAX_DATABASE:
            raise BusinessExportError("Snapshot exceeds the current migration size limit.")
    manifest = {
        "format": "MSPS Business Data Exchange",
        "format_version": FORMAT_VERSION,
        "edition": "collective",
        "export_id": str(uuid.uuid4()),
        "exported_at_utc": _now(),
        "producer_build": "collective-schema204-phase5a",
        "database_schema": SCHEMA_VERSION,
        "database_bytes": len(data),
        "database_sha256": _sha(data),
        "table_counts": counts,
        "external_files_included": False,
    }
    return data, manifest


def _seal(data: bytes, manifest: dict, password: str) -> bytes:
    AESGCM, _ = _crypto()
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    header = _json({"format_version": 1, "cipher": "AES-256-GCM", "kdf": "PBKDF2-HMAC-SHA256", "iterations": KDF_ROUNDS, "salt": base64.b64encode(salt).decode("ascii"), "nonce": base64.b64encode(nonce).decode("ascii")})
    manifest_bytes = _json(manifest)
    if len(manifest_bytes) > MAX_MANIFEST:
        raise BusinessExportError("Export metadata too large.")
    prefix = MAGIC + struct.pack(">I", len(header)) + header
    plaintext = struct.pack(">I", len(manifest_bytes)) + manifest_bytes + data
    return prefix + AESGCM(_key(password, salt)).encrypt(nonce, plaintext, prefix)


def read_verified_export(path: Path, password: str) -> tuple[dict, bytes]:
    """Decode and validate, without modifying or replacing any live database."""
    AESGCM, InvalidTag = _crypto()
    with Path(path).open("rb") as f:
        package = f.read(MAX_PACKAGE + 1)
    if len(package) > MAX_PACKAGE or not package.startswith(MAGIC) or len(package) < len(MAGIC) + 4:
        raise BusinessExportError("Invalid or oversized MSPSX package.")
    offset = len(MAGIC)
    header_size = struct.unpack_from(">I", package, offset)[0]
    start = offset + 4
    end = start + header_size
    if not 0 < header_size <= MAX_HEADER or end + 16 >= len(package):
        raise BusinessExportError("Invalid MSPSX header.")
    try:
        header = json.loads(package[start:end].decode("utf-8"))
        if not isinstance(header, dict) or set(header) != {"format_version", "cipher", "kdf", "iterations", "salt", "nonce"}:
            raise ValueError("Header fields")
        if (header["format_version"], header["cipher"], header["kdf"], header["iterations"]) != (1, "AES-256-GCM", "PBKDF2-HMAC-SHA256", KDF_ROUNDS):
            raise ValueError("Unsupported format")
        salt = base64.b64decode(header["salt"], validate=True)
        nonce = base64.b64decode(header["nonce"], validate=True)
        if len(salt) != 16 or len(nonce) != 12:
            raise ValueError("Invalid salt or nonce")
        plaintext = AESGCM(_key(password, salt)).decrypt(nonce, package[end:], package[:end])
    except InvalidTag as exc:
        raise BusinessExportError("Incorrect export password or damaged export package.") from exc
    except (ValueError, TypeError, KeyError) as exc:
        raise BusinessExportError("Invalid or unsupported MSPSX header.") from exc
    if len(plaintext) < 4:
        raise BusinessExportError("Missing manifest.")
    n = struct.unpack_from(">I", plaintext)[0]
    if not 0 < n <= MAX_MANIFEST or 4 + n >= len(plaintext):
        raise BusinessExportError("Invalid manifest size.")
    try:
        manifest = json.loads(plaintext[4:4+n].decode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise BusinessExportError("Invalid manifest.") from exc
    data = plaintext[4+n:]
    if not isinstance(manifest, dict) or manifest.get("format") != "MSPS Business Data Exchange" or manifest.get("format_version") != 1 or manifest.get("edition") != "collective" or manifest.get("database_schema") != SCHEMA_VERSION:
        raise BusinessExportError("Incompatible manifest.")
    if not 0 < len(data) <= MAX_DATABASE or manifest.get("database_bytes") != len(data) or manifest.get("database_sha256") != _sha(data):
        raise BusinessExportError("Database checksum or size does not match the manifest.")
    try:
        with closing(sqlite3.connect(":memory:")) as db:
            db.deserialize(data)
            db.execute("PRAGMA trusted_schema=OFF")
            counts = _inspect(db)
    except sqlite3.Error as exc:
        raise BusinessExportError("Export contains an invalid SQLite snapshot.") from exc
    if counts != manifest.get("table_counts"):
        raise BusinessExportError("Record counts do not match the export manifest.")
    return manifest, data


def _write_temp(folder: Path, data: bytes) -> Path:
    fd, name = tempfile.mkstemp(prefix=".mspsx_pending_", dir=folder)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    return Path(name)


def export_business_data(database_path: Path, password: str, *, folder: Path | None = None) -> tuple[Path, dict]:
    """Publish verified encrypted snapshot; retain the preceding export in Archive."""
    _password(password)
    check_runtime()
    destination = Path(folder) if folder is not None else default_export_folder()
    destination.mkdir(parents=True, exist_ok=True)
    latest = destination / FILENAME
    if latest.resolve() == Path(database_path).resolve():
        raise BusinessExportError("Export destination cannot be the live database.")
    data, manifest = _snapshot(Path(database_path))
    package = _seal(data, manifest, password)
    pending = _write_temp(destination, package)
    try:
        verified, restored = read_verified_export(pending, password)
        if verified != manifest or restored != data:
            raise BusinessExportError("Export round-trip verification failed.")
        if latest.exists():
            archive = destination / "Archive"
            archive.mkdir(exist_ok=True)
            archive_path = archive / ("MSPS_Business_Data_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex + ".mspsx")
            with latest.open("rb") as f:
                previous = f.read(MAX_PACKAGE + 1)
            if len(previous) > MAX_PACKAGE:
                raise BusinessExportError("Previous export is oversized; retained without replacement.")
            old_pending = _write_temp(archive, previous)
            try:
                if _sha(old_pending.read_bytes()) != _sha(previous):
                    raise BusinessExportError("Previous export archive verification failed.")
                os.replace(old_pending, archive_path)
            finally:
                old_pending.unlink(missing_ok=True)
        os.replace(pending, latest)
    finally:
        pending.unlink(missing_ok=True)
    return latest, manifest
