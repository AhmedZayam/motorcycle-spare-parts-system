"""Additive, backward-compatible investor ownership field for business expenses.

Existing expense rows stay unassigned (NULL), which means Collective. The v1.1
SQLite user_version remains unchanged because this is an additive optional column
and older business logic continues to treat NULL as a shop-wide expense.
"""
from __future__ import annotations

import sqlite3

EXPENSE_SCOPE_ALL = "__ALL_EXPENSE_OWNERS__"
EXPENSE_SCOPE_COLLECTIVE = "__COLLECTIVE__"


def ensure_expense_ownership_schema(conn: sqlite3.Connection) -> bool:
    """Ensure business_expenses.investor_id exists; return True if added now.

    The migration is transactional, idempotent, and never rewrites existing rows.
    If the caller already owns a transaction, the caller retains commit/rollback
    responsibility; otherwise this function commits its own short transaction.
    """
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    if 'business_expenses' not in tables or 'investors' not in tables:
        raise sqlite3.OperationalError(
            'Expense ownership migration requires business_expenses and investors tables.')
    columns = {row[1] for row in conn.execute('PRAGMA table_info(business_expenses)')}
    added = 'investor_id' not in columns
    index_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_business_expenses_investor_date'").fetchone() is not None
    if not added and index_exists:
        return False
    own_transaction = not conn.in_transaction
    try:
        if own_transaction:
            conn.execute('BEGIN IMMEDIATE')
        if added:
            conn.execute('''ALTER TABLE business_expenses
                ADD COLUMN investor_id TEXT REFERENCES investors(id) ON DELETE RESTRICT''')
        conn.execute('''CREATE INDEX IF NOT EXISTS idx_business_expenses_investor_date
            ON business_expenses(investor_id,expense_date,created_at)''')
        if own_transaction:
            conn.commit()
    except Exception:
        if own_transaction:
            conn.rollback()
        raise
    return added
