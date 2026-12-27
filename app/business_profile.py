"""Read and update the business identity stored alongside the shop's data."""
from __future__ import annotations

import sqlite3

from .collective_inventory import _emit, _stamp
from .store import _text


DEFAULT_BUSINESS_NAME = "Motorcycle Spare Parts"


def get_business_profile(conn: sqlite3.Connection) -> dict:
    cursor = conn.execute("SELECT * FROM company_settings WHERE id=1")
    row = cursor.fetchone()
    return dict(zip((column[0] for column in cursor.description), row)) if row else {}


def business_name(profile: dict) -> str:
    return str(profile.get("business_name") or "").strip() or DEFAULT_BUSINESS_NAME


def contact_lines(profile: dict) -> tuple[str, ...]:
    return tuple(
        prefix + value
        for key, prefix in (("address", ""), ("contact_number", "Phone: "),
                            ("email", "Email: "), ("ntn_strn", "NTN/STRN: "))
        if (value := str(profile.get(key) or "").strip())
    )


def save_business_profile(conn: sqlite3.Connection, *, business_name: str,
                          address="", contact_number="", email="", ntn_strn="", logo_path="") -> None:
    profile = {
        "business_name": _text(business_name, "Business name", required=True, size=160),
        "address": _text(address, "Address", size=350),
        "contact_number": _text(contact_number, "Phone", size=80),
        "email": _text(email, "Email", size=254),
        "ntn_strn": _text(ntn_strn, "NTN / STRN", size=80),
        "logo_path": _text(logo_path, "Logo path", size=4096),
    }
    now = _stamp()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """INSERT INTO company_settings
                   (id,business_name,address,contact_number,email,ntn_strn,logo_path,updated_at)
               VALUES (1,:business_name,:address,:contact_number,:email,:ntn_strn,:logo_path,:updated_at)
               ON CONFLICT(id) DO UPDATE SET business_name=excluded.business_name,
                   address=excluded.address,contact_number=excluded.contact_number,
                   email=excluded.email,ntn_strn=excluded.ntn_strn,logo_path=excluded.logo_path,
                   updated_at=excluded.updated_at""",
            {**profile, "updated_at": now},
        )
        _emit(conn, "company_settings", "1", "UPDATE", profile, now)
