from __future__ import annotations

import sqlite3
from pathlib import Path
import re


def open_read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=20)


def _normalize_sql(sql: str | None) -> str | None:
    if sql is None:
        return None
    return re.sub(r"\s+", " ", sql.strip()).rstrip(";")


def schema_signature(conn: sqlite3.Connection) -> dict:
    signature = {"tables": {}, "views": {}, "triggers": {}}
    tables = [
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    for table in tables:
        q = '"' + table.replace('"', '""') + '"'
        columns = tuple(
            (r[1], (r[2] or "").upper(), int(r[3]), r[4], int(r[5]))
            for r in conn.execute(f"PRAGMA table_info({q})").fetchall()
        )
        foreign_keys = tuple(sorted(
            (r[2], r[3], r[4], r[5], r[6], r[7])
            for r in conn.execute(f"PRAGMA foreign_key_list({q})").fetchall()
        ))
        indexes = []
        for index in conn.execute(f"PRAGMA index_list({q})").fetchall():
            index_name = index[1]
            index_columns = tuple(
                r[2] for r in conn.execute(
                    f'PRAGMA index_info("{index_name.replace(chr(34), chr(34)*2)}")'
                ).fetchall()
            )
            indexes.append((index_name, int(index[2]), index[3], int(index[4]), index_columns))
        signature["tables"][table] = {
            "columns": columns,
            "foreign_keys": foreign_keys,
            "indexes": tuple(sorted(indexes)),
        }

    for name, sql in conn.execute(
        "SELECT name,sql FROM sqlite_master WHERE type='view' ORDER BY name"
    ).fetchall():
        signature["views"][name] = _normalize_sql(sql)

    for name, table, sql in conn.execute(
        "SELECT name,tbl_name,sql FROM sqlite_master WHERE type='trigger' ORDER BY name"
    ).fetchall():
        signature["triggers"][name] = (table, _normalize_sql(sql))
    return signature


def compare_signatures(expected: dict, actual: dict) -> list[str]:
    differences = []
    for group in ("tables", "views", "triggers"):
        expected_names = set(expected[group])
        actual_names = set(actual[group])
        for name in sorted(expected_names - actual_names):
            differences.append(f"Missing {group[:-1]}: {name}")
        for name in sorted(actual_names - expected_names):
            differences.append(f"Unexpected {group[:-1]}: {name}")
        for name in sorted(expected_names & actual_names):
            if expected[group][name] != actual[group][name]:
                differences.append(f"Definition mismatch: {group[:-1]} {name}")
    return differences


def expected_signature(schema_path: Path) -> dict:
    expected = sqlite3.connect(":memory:")
    expected.execute("PRAGMA foreign_keys=ON")
    expected.executescript(schema_path.read_text(encoding="utf-8"))
    signature = schema_signature(expected)
    expected.close()
    return signature
