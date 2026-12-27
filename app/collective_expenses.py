"""Collective-only business expense ledger for Collective Edition schema 204.

This module reads migrated expense mirrors from collective_business_expenses and
writes new expense entries only to that table. It never writes legacy
business_expenses or investor ownership fields. All amounts are integer paisa.
"""
from __future__ import annotations

from datetime import date
import sqlite3
import uuid

from .collective_inventory import _emit, _stamp
from .store import _price, _text

PAYMENT_METHODS = ("CASH", "BANK_TRANSFER", "EASYPAISA", "JAZZCASH", "CHEQUE", "OTHER")
REQUIRED_TABLES = {"collective_business_expenses", "expense_categories", "collective_sync_outbox"}


class CollectiveExpenseError(ValueError):
    """An expense operation cannot safely be completed on this database."""


def _require_schema(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version != 204:
        raise CollectiveExpenseError(f"Business expenses require database schema 204; found schema {version}.")
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    missing = sorted(REQUIRED_TABLES - tables)
    if missing:
        raise CollectiveExpenseError("Expense schema is incomplete: " + ", ".join(missing))


def _day(value: str, label: str) -> str:
    value = _text(value, label, True, 10)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be a valid date.") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"{label} must use YYYY-MM-DD format.")
    return value


def list_expense_categories(conn: sqlite3.Connection, *, active_only: bool = False) -> list[dict]:
    _require_schema(conn)
    where = "WHERE is_active=1" if active_only else ""
    return [dict(r) for r in conn.execute(
        f"SELECT id,category_name,is_active FROM expense_categories {where} "
        "ORDER BY category_name COLLATE NOCASE,id"
    )]


def add_collective_expense_category(conn: sqlite3.Connection, name: str) -> str:
    _require_schema(conn)
    name = _text(name, "Expense category", True, 80)
    ident, now = str(uuid.uuid4()), _stamp()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute(
            "SELECT 1 FROM expense_categories WHERE category_name=? COLLATE NOCASE", (name,)
        ).fetchone():
            raise ValueError("This expense category already exists. Select it from the list.")
        conn.execute(
            "INSERT INTO expense_categories(id,category_name,is_active) VALUES(?,?,1)",
            (ident, name),
        )
        _emit(conn, "expense_categories", ident, "INSERT",
              {"id": ident, "category_name": name, "is_active": 1}, now)
    return ident


def add_collective_expense(
    conn: sqlite3.Connection, *, expense_date: str, category_id: str,
    description: str, amount, payment_method: str = "CASH", remarks: str = "",
    expense_id: str | None = None,
) -> dict:
    _require_schema(conn)
    day = _day(expense_date, "Expense date")
    category_id = _text(category_id, "Expense category", True, 80)
    description = _text(description, "Description", True, 400)
    remarks = _text(remarks, "Remarks", False, 1000)
    method = _text(payment_method, "Payment method", True, 30).upper()
    if method not in PAYMENT_METHODS:
        raise ValueError("Select a valid expense payment method.")
    amount_paisa = _price(amount)
    if amount_paisa <= 0:
        raise ValueError("Expense amount must be greater than zero.")
    ident, now = _text(expense_id or str(uuid.uuid4()), "Expense ID", True, 128), _stamp()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        category = conn.execute(
            "SELECT id,category_name FROM expense_categories WHERE id=? AND is_active=1",
            (category_id,),
        ).fetchone()
        if category is None:
            raise ValueError("Selected expense category is not active or no longer exists.")
        if conn.execute("SELECT 1 FROM collective_business_expenses WHERE id=?", (ident,)).fetchone():
            raise ValueError("This expense identifier already exists.")
        conn.execute(
            """INSERT INTO collective_business_expenses
               (id,expense_date,category_id,description,amount_paisa,payment_method,
                remarks,created_at,legacy_business_expense_id)
               VALUES(?,?,?,?,?,?,?,?,NULL)""",
            (ident, day, category_id, description, amount_paisa, method, remarks or None, now),
        )
        payload = {
            "id": ident, "expense_date": day, "category_id": category_id,
            "category_name": category["category_name"], "description": description,
            "amount_paisa": amount_paisa, "payment_method": method,
            "remarks": remarks, "created_at": now,
            "legacy_business_expense_id": None,
        }
        _emit(conn, "collective_business_expenses", ident, "INSERT", payload, now)
    return {"id": ident, "amount_paisa": amount_paisa, "expense_date": day}


def _where(date_from="", date_to="", category_id=None, search=""):
    clauses, args = ["1=1"], []
    if date_from:
        start = _day(date_from, "From date")
        clauses.append("e.expense_date>=?")
        args.append(start)
    if date_to:
        end = _day(date_to, "To date")
        clauses.append("e.expense_date<=?")
        args.append(end)
    if date_from and date_to and date_from > date_to:
        raise ValueError("From date cannot be after To date.")
    if category_id:
        clauses.append("e.category_id=?")
        args.append(_text(category_id, "Expense category", True, 80))
    term = _text(search, "Search", False, 120)
    if term:
        clauses.append("(e.description LIKE ? OR COALESCE(c.category_name,'') LIKE ? OR COALESCE(e.remarks,'') LIKE ?)")
        args.extend([f"%{term}%"] * 3)
    return clauses, args


def expense_summary(conn: sqlite3.Connection, *, date_from="", date_to="", category_id=None, search="") -> dict:
    _require_schema(conn)
    clauses, args = _where(date_from, date_to, category_id, search)
    row = conn.execute(
        """SELECT COUNT(*) AS count,COALESCE(SUM(e.amount_paisa),0) AS total_paisa
           FROM collective_business_expenses e
           LEFT JOIN expense_categories c ON c.id=e.category_id
           WHERE """ + " AND ".join(clauses), args,
    ).fetchone()
    return {"count": int(row["count"]), "total_paisa": int(row["total_paisa"])}


def expense_history(conn: sqlite3.Connection, *, date_from="", date_to="", category_id=None,
                    search="", limit: int = 2000) -> list[dict]:
    _require_schema(conn)
    clauses, args = _where(date_from, date_to, category_id, search)
    limit = max(1, min(int(limit), 5000))
    return [dict(r) for r in conn.execute(
        """SELECT e.id,e.expense_date,e.description,e.amount_paisa,
                  COALESCE(e.payment_method,'') AS payment_method,
                  COALESCE(e.remarks,'') AS remarks,
                  COALESCE(c.category_name,'Uncategorized') AS category_name,
                  e.created_at,e.legacy_business_expense_id
           FROM collective_business_expenses e
           LEFT JOIN expense_categories c ON c.id=e.category_id
           WHERE """ + " AND ".join(clauses) +
        " ORDER BY e.expense_date DESC,e.created_at DESC,e.id DESC LIMIT ?",
        (*args, limit),
    )]


def category_totals(conn: sqlite3.Connection, *, date_from="", date_to="", search="") -> list[dict]:
    _require_schema(conn)
    clauses, args = _where(date_from, date_to, None, search)
    return [dict(r) for r in conn.execute(
        """SELECT COALESCE(c.category_name,'Uncategorized') AS category_name,
                  COUNT(*) AS count,COALESCE(SUM(e.amount_paisa),0) AS total_paisa
           FROM collective_business_expenses e
           LEFT JOIN expense_categories c ON c.id=e.category_id
           WHERE """ + " AND ".join(clauses) +
        " GROUP BY e.category_id ORDER BY total_paisa DESC,category_name COLLATE NOCASE",
        args,
    )]


def collective_expense_total(
    conn: sqlite3.Connection, *, date_from: str | None = None,
    date_to: str | None = None,
) -> int:
    """Return collective expenses, optionally limited by expense date.

    Omitting both bounds preserves the original all-time behaviour. The date
    arguments are read-only filters; this function never changes stored data.
    """
    _require_schema(conn)
    start = _day(date_from, "From date") if date_from else ""
    end = _day(date_to, "To date") if date_to else ""
    if start and end and start > end:
        raise ValueError("From date must not be after To date.")
    clauses, params = [], []
    if start:
        clauses.append("expense_date>=?")
        params.append(start)
    if end:
        clauses.append("expense_date<=?")
        params.append(end)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    return int(conn.execute(
        "SELECT COALESCE(SUM(amount_paisa),0) FROM collective_business_expenses" + where,
        params,
    ).fetchone()[0])
