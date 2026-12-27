"""Safe importer for authenticated Collective Edition .mspsx business exports.

The importer stages and validates the incoming SQLite snapshot, creates an
independently verified encrypted safety backup, records the import in the
incoming database, and only then atomically replaces the active database.
The caller must close the application's active SQLite connection before
promotion. This module supports schema 204 only; unsupported schemas are
rejected rather than guessed or silently upgraded.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import uuid
from contextlib import closing

from .collective_business_export import (
    BusinessExportError,
    SCHEMA_VERSION as EXPORT_SCHEMA_VERSION,
    read_verified_export,
)
from .collective_data_management import (
    KNOWN_TABLES,
    REQUIRED_TABLES as DATA_REQUIRED_TABLES,
    SCHEMA_VERSION,
    database_path,
)
from .collective_inventory import inventory_snapshot
from .collective_payments import reconcile_customer_payments
from .collective_returns import reconcile_collective_returns


class BusinessImportError(RuntimeError):
    """An import could not be completed safely."""


@dataclass(frozen=True)
class ImportCandidate:
    candidate_path: Path
    active_database: Path
    manifest: dict
    summary: dict
    candidate_sha256: str


def _q(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _schema_signature(conn: sqlite3.Connection) -> tuple:
    rows = conn.execute(
        """SELECT type,name,tbl_name,COALESCE(sql,'') FROM sqlite_master
           WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"""
    ).fetchall()
    return tuple(tuple(row) for row in rows)


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {
        str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f'PRAGMA table_info({_q(table)})')}


def _validate_connection(
    conn: sqlite3.Connection,
    *,
    reference_conn: sqlite3.Connection | None = None,
) -> dict:
    """Run schema, database, inventory and financial checks on a candidate."""
    version = int(conn.execute('PRAGMA user_version').fetchone()[0])
    if version != SCHEMA_VERSION or version != EXPORT_SCHEMA_VERSION:
        raise BusinessImportError(
            f'Unsupported imported schema {version}; this importer supports schema {SCHEMA_VERSION} only.'
        )

    tables = _table_names(conn)
    missing = sorted(DATA_REQUIRED_TABLES - tables)
    if missing:
        raise BusinessImportError('Imported database is missing required tables: ' + ', '.join(missing))

    unknown = sorted(tables - set(KNOWN_TABLES))
    absent = sorted(set(KNOWN_TABLES) - tables)
    if unknown or absent:
        details = []
        if unknown:
            details.append('unreviewed tables: ' + ', '.join(unknown))
        if absent:
            details.append('missing expected tables: ' + ', '.join(absent))
        raise BusinessImportError(
            'Imported schema-204 table inventory differs from the reviewed application ('
            + '; '.join(details) + '). Import stopped.'
        )

    integrity_rows = conn.execute('PRAGMA integrity_check').fetchall()
    if len(integrity_rows) != 1 or str(integrity_rows[0][0]) != 'ok':
        raise BusinessImportError('Imported database failed SQLite integrity_check.')

    fk_errors = conn.execute('PRAGMA foreign_key_check').fetchall()
    if fk_errors:
        sample = '; '.join(str(tuple(row)) for row in fk_errors[:5])
        raise BusinessImportError(
            f'Imported database has {len(fk_errors)} foreign-key violation(s): {sample}'
        )

    user_count = int(conn.execute('SELECT COUNT(*) FROM shop_user').fetchone()[0])
    if user_count != 1:
        raise BusinessImportError(
            f'Expected exactly one exported application login account; found {user_count}.'
        )

    foundation = conn.execute(
        """SELECT COUNT(*) AS total,
                  COALESCE(SUM(CASE WHEN passed=0 THEN 1 ELSE 0 END),0) AS failed
           FROM collective_migration_reconciliation"""
    ).fetchone()
    if foundation is None or int(foundation[0]) != 28 or int(foundation[1]) != 0:
        raise BusinessImportError(
            'Imported database does not have a clean 28/28 migration reconciliation.'
        )

    if reference_conn is not None and _schema_signature(conn) != _schema_signature(reference_conn):
        raise BusinessImportError(
            'The export schema objects do not exactly match this installed application build. '
            'A reviewed schema migration is required before importing.'
        )

    try:
        inventory_snapshot(conn)
    except Exception as exc:
        raise BusinessImportError(f'Stock reconciliation failed: {exc}') from exc

    payment_result = reconcile_customer_payments(conn)
    if not isinstance(payment_result, dict) or not payment_result.get('passed'):
        issues = payment_result.get('issues', []) if isinstance(payment_result, dict) else payment_result
        raise BusinessImportError(f'Customer payment reconciliation failed: {issues!r}')

    return_result = reconcile_collective_returns(conn)
    if not isinstance(return_result, dict) or return_result.get('status') != 'PASS':
        issues = return_result.get('issues', []) if isinstance(return_result, dict) else return_result
        raise BusinessImportError(f'Returns/credit-note reconciliation failed: {issues!r}')

    counts = {}
    for table in sorted(tables):
        counts[table] = int(conn.execute(f'SELECT COUNT(*) FROM {_q(table)}').fetchone()[0])

    expense_count = 0
    expense_total_paisa = 0
    if 'collective_business_expenses' in tables:
        columns = _table_columns(conn, 'collective_business_expenses')
        if 'amount_paisa' in columns:
            expense_count, expense_total_paisa = conn.execute(
                'SELECT COUNT(*),COALESCE(SUM(amount_paisa),0) FROM collective_business_expenses'
            ).fetchone()
            expense_count = int(expense_count)
            expense_total_paisa = int(expense_total_paisa)

    return {
        'schema_version': version,
        'table_count': len(tables),
        'total_rows': sum(counts.values()),
        'table_counts': counts,
        'products': counts.get('products', 0),
        'customers': counts.get('customers', 0),
        'distributors': counts.get('distributors', 0),
        'sales': counts.get('sales', 0),
        'expenses': expense_count,
        'expense_total_paisa': expense_total_paisa,
        'integrity': 'ok',
        'foreign_key_errors': 0,
        'inventory_validation': 'PASS',
        'payment_reconciliation': 'PASS',
        'returns_reconciliation': 'PASS',
    }


def _write_candidate(folder: Path, data: bytes) -> Path:
    fd, name = tempfile.mkstemp(
        prefix='.mspsx_import_candidate_', suffix='.db', dir=str(folder)
    )
    candidate = Path(name)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        candidate.unlink(missing_ok=True)
        raise
    return candidate


def build_import_candidate(
    export_path: Path,
    password: str,
    active_database: Path,
) -> ImportCandidate:
    """Decrypt, stage and fully validate an export without changing live data."""
    active = Path(active_database).resolve()
    export_path = Path(export_path).resolve()
    if not active.is_file() or active.stat().st_size == 0:
        raise BusinessImportError('The current application database is missing or empty.')
    if not export_path.is_file():
        raise BusinessImportError('The selected .mspsx export file does not exist.')

    try:
        manifest, data = read_verified_export(export_path, password)
    except BusinessExportError:
        raise
    except Exception as exc:
        raise BusinessImportError(f'Could not verify the selected business export: {exc}') from exc

    candidate = _write_candidate(active.parent, data)
    try:
        with closing(sqlite3.connect(candidate, timeout=15)) as incoming, closing(sqlite3.connect(
            active.resolve().as_uri() + '?mode=ro', uri=True, timeout=15
        )) as current:
            incoming.row_factory = sqlite3.Row
            current.row_factory = sqlite3.Row
            incoming.execute('PRAGMA foreign_keys=ON')
            current.execute('PRAGMA query_only=ON')

            # Require the destination application itself to be healthy before
            # using its schema as the compatibility baseline.
            if int(current.execute('PRAGMA user_version').fetchone()[0]) != SCHEMA_VERSION:
                raise BusinessImportError(
                    f'The installed application database must be schema {SCHEMA_VERSION} before import.'
                )
            current_integrity = current.execute('PRAGMA integrity_check').fetchall()
            if len(current_integrity) != 1 or str(current_integrity[0][0]) != 'ok':
                raise BusinessImportError('The current application database failed integrity_check.')
            if current.execute('PRAGMA foreign_key_check').fetchall():
                raise BusinessImportError('The current application database has foreign-key errors.')

            summary = _validate_connection(incoming, reference_conn=current)

        expected_counts = manifest.get('table_counts', {})
        if summary['table_counts'] != expected_counts:
            raise BusinessImportError('Imported table counts do not match the authenticated export manifest.')
        if manifest.get('external_files_included') is not False:
            raise BusinessImportError('Unexpected export external-file policy. Import stopped.')

        return ImportCandidate(
            candidate_path=candidate,
            active_database=active,
            manifest=dict(manifest),
            summary=summary,
            candidate_sha256=_file_sha256(candidate),
        )
    except BaseException:
        candidate.unlink(missing_ok=True)
        raise


def _record_import(candidate: Path, manifest: dict, backup_path: Path) -> None:
    with closing(sqlite3.connect(candidate, timeout=15)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        now = _now()
        import_id = str(uuid.uuid4())
        backup_columns = _table_columns(conn, 'backup_records')
        required_backup = {
            'id', 'backup_type', 'file_location', 'created_at',
            'integrity_verified', 'file_checksum', 'notes',
        }
        if not required_backup.issubset(backup_columns):
            raise BusinessImportError('The imported backup history table has an unsupported structure.')
        conn.execute(
            """INSERT INTO backup_records
               (id,backup_type,file_location,created_at,integrity_verified,file_checksum,notes)
               VALUES(?,'MANUAL_LOCAL',?,?,1,?,?)""",
            (
                str(uuid.uuid4()), str(backup_path.resolve()), now,
                _file_sha256(backup_path),
                'Verified encrypted safety backup created immediately before portable business-data import.',
            ),
        )

        activity_columns = _table_columns(conn, 'activity_logs')
        required_activity = {
            'id', 'event_type', 'transaction_type', 'transaction_id', 'event_timestamp', 'details'
        }
        if not required_activity.issubset(activity_columns):
            raise BusinessImportError('The imported activity log table has an unsupported structure.')
        details = {
            'import_id': import_id,
            'export_id': manifest.get('export_id'),
            'exported_at_utc': manifest.get('exported_at_utc'),
            'producer_build': manifest.get('producer_build'),
            'schema_version': manifest.get('database_schema'),
            'safety_backup': str(backup_path.resolve()),
        }
        conn.execute(
            """INSERT INTO activity_logs
               (id,event_type,transaction_type,transaction_id,event_timestamp,details)
               VALUES(?,?,?,?,?,?)""",
            (
                str(uuid.uuid4()), 'BUSINESS_DATA_IMPORT', 'DATA_MANAGEMENT',
                import_id, now, json.dumps(details, sort_keys=True),
            ),
        )
        conn.commit()


def finalize_import_candidate(
    candidate: ImportCandidate,
    *,
    backup_manager,
) -> Path:
    """Create and verify an encrypted safety backup, then audit the staged import."""
    path = candidate.candidate_path
    if not path.is_file() or path.stat().st_size == 0:
        raise BusinessImportError('The staged import candidate is missing or empty.')
    if _file_sha256(path) != candidate.candidate_sha256:
        raise BusinessImportError('The staged import candidate changed after validation.')
    if Path(backup_manager.db_path).resolve() != candidate.active_database:
        raise BusinessImportError('The safety-backup service points to a different active database.')
    if not backup_manager.is_setup():
        raise BusinessImportError(
            'Encrypted backup protection is not configured. Configure it before importing business data.'
        )

    try:
        safety_backup = backup_manager.create_backup(kind='before-restore')
        backup_manager.verify(safety_backup)
        _record_import(path, candidate.manifest, safety_backup)

        with closing(sqlite3.connect(path, timeout=15)) as incoming, closing(sqlite3.connect(
            candidate.active_database.as_uri() + '?mode=ro', uri=True, timeout=15
        )) as current:
            incoming.row_factory = sqlite3.Row
            current.row_factory = sqlite3.Row
            incoming.execute('PRAGMA foreign_keys=ON')
            current.execute('PRAGMA query_only=ON')
            summary = _validate_connection(incoming, reference_conn=current)

        if summary['table_count'] != candidate.summary['table_count']:
            raise BusinessImportError('The staged import table inventory changed unexpectedly.')
        return Path(safety_backup)
    except Exception:
        raise


def _validate_installed_database(database_file: Path, reference_file: Path) -> None:
    with closing(sqlite3.connect(
        Path(database_file).resolve().as_uri() + '?mode=ro', uri=True, timeout=15
    )) as incoming, closing(sqlite3.connect(
        Path(reference_file).resolve().as_uri() + '?mode=ro', uri=True, timeout=15
    )) as reference:
        incoming.row_factory = sqlite3.Row
        reference.row_factory = sqlite3.Row
        incoming.execute('PRAGMA query_only=ON')
        reference.execute('PRAGMA query_only=ON')
        _validate_connection(incoming, reference_conn=reference)


def _prepare_active_file_for_swap(database_file: Path) -> None:
    """Checkpoint WAL and prove that no other process holds the live DB."""
    uri = database_file.resolve().as_uri() + '?mode=rw'
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as conn:
            conn.execute('PRAGMA busy_timeout=5000')
            mode = str(conn.execute('PRAGMA journal_mode').fetchone()[0]).lower()
            if mode == 'wal':
                checkpoint = conn.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
                if checkpoint and int(checkpoint[0]) != 0:
                    raise BusinessImportError(
                        'The database is busy and its WAL could not be checkpointed. Close other application instances and retry.'
                    )
            mode = str(conn.execute('PRAGMA journal_mode=DELETE').fetchone()[0]).lower()
            if mode != 'delete':
                raise BusinessImportError('Could not safely switch the active database to rollback-journal mode.')
            conn.execute('BEGIN EXCLUSIVE')
            conn.execute('ROLLBACK')
    except sqlite3.Error as exc:
        raise BusinessImportError(
            f'Could not obtain exclusive access to the active database. Close all application instances and retry: {exc}'
        ) from exc

    for suffix in ('-wal', '-shm'):
        sidecar = Path(str(database_file) + suffix)
        if sidecar.exists():
            if sidecar.stat().st_size:
                raise BusinessImportError(
                    f'An SQLite sidecar file remains ({sidecar.name}). Import stopped to avoid applying stale WAL data.'
                )
            sidecar.unlink(missing_ok=True)


def promote_import_candidate(candidate_path: Path, database_file: Path) -> None:
    """Atomically replace the active DB, validating the result and rolling back on failure."""
    candidate_path = Path(candidate_path).resolve()
    database_file = Path(database_file).resolve()
    if not candidate_path.is_file() or candidate_path.stat().st_size == 0:
        raise BusinessImportError('The verified import candidate is missing or empty.')
    if not database_file.is_file() or database_file.stat().st_size == 0:
        raise BusinessImportError('The active database is missing. Import stopped.')
    if candidate_path.parent != database_file.parent:
        raise BusinessImportError('The import candidate must be on the same volume and folder as the active database.')
    if candidate_path == database_file:
        raise BusinessImportError('The import candidate cannot be the active database.')

    _prepare_active_file_for_swap(database_file)
    rollback = database_file.with_name(
        f'.{database_file.name}.pre_mspsx_import_{uuid.uuid4().hex}.db'
    )

    # Keep an original-file rollback copy. A hard link is preferred; a verified
    # byte-for-byte copy is the fallback on filesystems without hard-link support.
    try:
        os.link(database_file, rollback)
    except OSError:
        try:
            shutil.copy2(database_file, rollback)
            if _file_sha256(rollback) != _file_sha256(database_file):
                raise BusinessImportError('Could not verify the pre-import rollback copy.')
        except Exception:
            rollback.unlink(missing_ok=True)
            raise

    preserve_rollback = False
    try:
        os.replace(candidate_path, database_file)
        _validate_installed_database(database_file, rollback)
    except Exception as exc:
        try:
            if database_file.exists():
                database_file.unlink()
            os.replace(rollback, database_file)
            rollback = None
        except Exception as rollback_exc:
            preserve_rollback = True
            raise BusinessImportError(
                'Import failed and automatic rollback also failed. Do not reopen the application. '
                f'Original recovery copy: {rollback}. Import error: {exc}. Rollback error: {rollback_exc}'
            ) from rollback_exc
        raise BusinessImportError(
            f'Imported database failed post-replacement validation. The original database was restored: {exc}'
        ) from exc
    finally:
        if rollback is not None and not preserve_rollback:
            rollback.unlink(missing_ok=True)


def discard_import_candidate(candidate: ImportCandidate | Path | None) -> None:
    if candidate is None:
        return
    path = candidate.candidate_path if isinstance(candidate, ImportCandidate) else Path(candidate)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
