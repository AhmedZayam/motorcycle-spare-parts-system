"""Connection policy for the activated v1.1 SQLite database only."""
from pathlib import Path
import sqlite3

ROOT = Path(__file__).resolve().parents[1]
ACTIVE_DB = ROOT / "database" / "shop.db"
SCHEMA_VERSION = 101


class DatabaseNotReady(RuntimeError):
    pass


def connect(path=None) -> sqlite3.Connection:
    """Never create an empty DB silently; reject old or unknown schema versions."""
    db = Path(path) if path is not None else ACTIVE_DB
    if not db.is_file():
        raise DatabaseNotReady(f"Database not found: {db}. Activate Schema v1.1 first.")
    try:
        conn = sqlite3.connect(db.resolve().as_uri() + "?mode=rw", uri=True, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION:
            conn.close()
            raise DatabaseNotReady(f"Wrong database version {version}; required {SCHEMA_VERSION} (v1.1).")
        required = ("products", "investors", "customers", "inventory_balances", "sync_outbox", "shop_user", "business_expenses")
        existing = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if any(t not in existing for t in required):
            conn.close()
            raise DatabaseNotReady("Activated database is missing required v1.1 tables.")
        # Additive Phase 4.3.2 migration: legacy NULL ownership means Collective.
        # The helper is idempotent and does not alter the v1.1 user_version.
        from .expense_ownership_schema import ensure_expense_ownership_schema
        ensure_expense_ownership_schema(conn)
        return conn
    except sqlite3.Error as exc:
        try:
            conn.close()
        except (UnboundLocalError, sqlite3.Error):
            pass
        raise DatabaseNotReady(f"Could not open the shop database: {exc}") from exc
