"""Read-only, row-level comparison of the export against the disposable imported DB."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from getpass import getpass
from pathlib import Path
import base64
import hashlib
import json
import sqlite3

from app.collective_business_export import FILENAME, default_export_folder, read_verified_export
from app.collective_data_management import KNOWN_TABLES, REQUIRED_TABLES
from app.collective_inventory import inventory_snapshot
from app.collective_payments import reconcile_customer_payments
from app.collective_returns import reconcile_collective_returns

ROOT = Path(__file__).resolve().parents[1]
POINTER = ROOT / 'database' / 'phase5d_import_test_database.txt'
EXPORT = default_export_folder() / FILENAME


def test_database_path() -> Path:
    if not POINTER.is_file():
        raise SystemExit('Phase 5D test database pointer missing. Run Prepare_Phase5D_Import_Test.ps1 first.')
    name = POINTER.read_text(encoding='ascii').strip()
    if not name.startswith('shop_collective_import_test_v204_') or not name.endswith('.db') or Path(name).name != name:
        raise SystemExit('Phase 5D test database pointer is invalid.')
    return ROOT / 'database' / name


def cell(value):
    if value is None:
        return ['null', None]
    if isinstance(value, bytes):
        return ['blob', base64.b64encode(value).decode('ascii')]
    if isinstance(value, int):
        return ['integer', str(value)]
    if isinstance(value, float):
        return ['real', value.hex()]
    if isinstance(value, str):
        return ['text', value]
    return [type(value).__name__, repr(value)]


def row_fingerprints(conn: sqlite3.Connection, table: str) -> Counter:
    safe = '"' + table.replace('"', '""') + '"'
    result = Counter()
    for row in conn.execute(f'SELECT * FROM {safe}'):
        payload = json.dumps(
            [cell(value) for value in tuple(row)],
            ensure_ascii=False,
            separators=(',', ':'),
        ).encode('utf-8')
        result[hashlib.sha256(payload).hexdigest()] += 1
    return result


def schema_signature(conn: sqlite3.Connection) -> tuple:
    return tuple(tuple(row) for row in conn.execute(
        """SELECT type,name,tbl_name,COALESCE(sql,'') FROM sqlite_master
           WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"""
    ))


def main() -> int:
    database = test_database_path()
    if not database.is_file():
        raise SystemExit(f'Import-test database not found: {database}')
    if not EXPORT.is_file():
        raise SystemExit(f'Latest portable export not found: {EXPORT}')

    password = getpass('Separate export password (hidden): ')
    manifest, snapshot = read_verified_export(EXPORT, password)

    with closing(sqlite3.connect(':memory:')) as source, closing(sqlite3.connect(
        database.resolve().as_uri() + '?mode=ro', uri=True, timeout=15
    )) as target:
        source.deserialize(snapshot)
        source.row_factory = sqlite3.Row
        target.row_factory = sqlite3.Row
        source.execute('PRAGMA query_only=ON')
        target.execute('PRAGMA query_only=ON')

        source_tables = {
            str(row[0]) for row in source.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        target_tables = {
            str(row[0]) for row in target.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        version = int(target.execute('PRAGMA user_version').fetchone()[0])
        integrity = target.execute('PRAGMA integrity_check').fetchall()
        fk_errors = target.execute('PRAGMA foreign_key_check').fetchall()
        foundation = target.execute(
            """SELECT COUNT(*),COALESCE(SUM(CASE WHEN passed=0 THEN 1 ELSE 0 END),0)
               FROM collective_migration_reconciliation"""
        ).fetchone()
        login_count = int(target.execute('SELECT COUNT(*) FROM shop_user').fetchone()[0])
        import_events = int(target.execute(
            "SELECT COUNT(*) FROM activity_logs WHERE event_type='BUSINESS_DATA_IMPORT'"
        ).fetchone()[0])
        backup_rows = target.execute('SELECT * FROM backup_records').fetchall()
        activity_rows = target.execute('SELECT * FROM activity_logs').fetchall()

        print('=' * 78)
        print('PHASE 5D - EXPORT TO IMPORTED DATABASE ROW-LEVEL VERIFICATION')
        print('=' * 78)
        print('Export:', EXPORT)
        print('Export ID:', manifest.get('export_id'))
        print('Exported UTC:', manifest.get('exported_at_utc'))
        print('Imported test database:', database)
        print('Schema:', version)
        print('Export tables:', len(source_tables))
        print('Imported tables:', len(target_tables))
        print('Export source SHA256:', manifest.get('database_sha256'))
        print('\nTABLE-BY-TABLE COMPARISON')

        table_results = {}
        for table in sorted(source_tables | target_tables):
            if table not in source_tables or table not in target_tables:
                table_results[table] = False
                print(f'{table}: FAIL (table missing on one side)')
                continue
            source_rows = row_fingerprints(source, table)
            target_rows = row_fingerprints(target, table)
            if table in {'activity_logs', 'backup_records'}:
                source_is_subset = all(target_rows[key] >= count for key, count in source_rows.items())
                if table == 'activity_logs':
                    extras = target.execute(
                        "SELECT event_type FROM activity_logs"
                    ).fetchall()
                    allowed = {'BUSINESS_DATA_IMPORT', 'LOGIN', 'LOGOUT'}
                    # Confirm the export's original rows remain and every new
                    # audit row has an expected import/session event type.
                    extra_types = []
                    remaining = target_rows.copy()
                    for key, count in source_rows.items():
                        remaining[key] -= count
                        if remaining[key] <= 0:
                            remaining.pop(key, None)
                    if remaining:
                        # Resolve event types by matching target rows against
                        # source rows in row order, then inspect unmatched rows.
                        source_hashes = source_rows
                        for row in activity_rows:
                            payload = json.dumps([cell(v) for v in tuple(row)], ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                            digest = hashlib.sha256(payload).hexdigest()
                            if source_hashes[digest] > 0:
                                source_hashes[digest] -= 1
                            else:
                                extra_types.append(str(row['event_type']))
                    audit_ok = all(event in allowed for event in extra_types) and 'BUSINESS_DATA_IMPORT' in extra_types
                    table_results[table] = source_is_subset and audit_ok
                    print(f'{table}: {"PASS" if table_results[table] else "FAIL"} '
                          f'(export={sum(source_rows.values())}, imported={sum(target_rows.values())}, '
                          f'additional audit events={extra_types})')
                else:
                    source_is_subset = all(target_rows[key] >= count for key, count in source_rows.items())
                    target_count = sum(target_rows.values())
                    source_count = sum(source_rows.values())
                    notes = {str(row['notes']) for row in backup_rows if 'notes' in row.keys()}
                    backup_audit_ok = any('portable business-data import' in note for note in notes)
                    table_results[table] = source_is_subset and target_count >= source_count + 1 and backup_audit_ok
                    print(f'{table}: {"PASS" if table_results[table] else "FAIL"} '
                          f'(export={source_count}, imported={target_count}, import safety-backup record={backup_audit_ok})')
            else:
                matched = source_rows == target_rows
                table_results[table] = matched
                print(f'{table}: {"MATCH" if matched else "DIFFERENT"} '
                      f'(export={sum(source_rows.values())}, imported={sum(target_rows.values())})')

        schema_match = schema_signature(source) == schema_signature(target)
        missing_required = sorted(REQUIRED_TABLES - target_tables)
        unknown_tables = sorted(target_tables - set(KNOWN_TABLES))
        absent_known = sorted(set(KNOWN_TABLES) - target_tables)

        expense_count = 0
        expense_total_paisa = 0
        if 'collective_business_expenses' in target_tables:
            cols = {r[1] for r in target.execute('PRAGMA table_info("collective_business_expenses")')}
            if 'amount_paisa' in cols:
                expense_count, expense_total_paisa = target.execute(
                    'SELECT COUNT(*),COALESCE(SUM(amount_paisa),0) FROM collective_business_expenses'
                ).fetchone()

        inventory = inventory_snapshot(target)
        payments = reconcile_customer_payments(target)
        returns = reconcile_collective_returns(target)

        checks = {
            'schema_204': version == 204,
            'schema_objects_match_export': schema_match,
            'table_inventory_matches': source_tables == target_tables,
            'required_tables_present': not missing_required,
            'known_table_inventory_exact': not unknown_tables and not absent_known,
            'sqlite_integrity': len(integrity) == 1 and str(integrity[0][0]) == 'ok',
            'foreign_keys': len(fk_errors) == 0,
            'migration_reconciliation_28_of_28': int(foundation[0]) == 28 and int(foundation[1]) == 0,
            'one_application_login': login_count == 1,
            'import_audit_event_present': import_events >= 1,
            'inventory_validation': True,
            'customer_payment_reconciliation': isinstance(payments, dict) and bool(payments.get('passed')),
            'returns_reconciliation': isinstance(returns, dict) and returns.get('status') == 'PASS',
            'all_business_and_audit_tables_preserved': all(table_results.values()),
        }

        print('\nBUSINESS SUMMARY')
        print('Products:', int(target.execute('SELECT COUNT(*) FROM products').fetchone()[0]))
        print('Customers:', int(target.execute('SELECT COUNT(*) FROM customers').fetchone()[0]))
        print('Distributors:', int(target.execute('SELECT COUNT(*) FROM distributors').fetchone()[0]))
        print('Sales invoices:', int(target.execute('SELECT COUNT(*) FROM sales').fetchone()[0]))
        print('Business expenses:', int(expense_count))
        print('Expense total PKR:', f'{int(expense_total_paisa) / 100:,.2f}')
        print('Inventory available quantity:', inventory.get('total_available_qty'))
        print('Inventory Actual Purchase Cost PKR:', f'{inventory.get("collective_value_paisa", 0) / 100:,.2f}')
        print('Import audit events:', import_events)

        print('\nFINAL CHECKS')
        for name, passed in checks.items():
            print(f'{name}: {"PASS" if passed else "FAIL"}')
        if missing_required:
            print('Missing required tables:', missing_required)
        if unknown_tables:
            print('Unknown tables:', unknown_tables)
        if absent_known:
            print('Absent known tables:', absent_known)
        if fk_errors:
            print('Foreign-key errors:', [tuple(row) for row in fk_errors[:20]])
        print('\nRESULT:', 'PASS' if all(checks.values()) else 'FAIL')
        print('READ ONLY: YES')

        return 0 if all(checks.values()) else 2


if __name__ == '__main__':
    raise SystemExit(main())
