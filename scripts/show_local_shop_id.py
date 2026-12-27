"""Print the stable cloud shop identifier without modifying shop.db."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sqlite3
import sys


ROOT = Path(__file__).resolve().parents[1]
DATABASE = ROOT / "database" / "shop.db"


def main() -> int:
    if not DATABASE.is_file():
        print(f"ERROR: Shop database not found: {DATABASE}")
        return 2
    uri = DATABASE.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=10)
    try:
        row = connection.execute(
            "SELECT id FROM shop_user ORDER BY created_at, id LIMIT 1"
        ).fetchone()
        if row is None:
            print("ERROR: Create the shop login before provisioning cloud synchronization.")
            return 2
        shop_id = hashlib.sha256(("MSPS-V1-" + str(row[0])).encode("utf-8")).hexdigest()
        print("LOCAL SHOP ID (safe identifier; not a password):")
        print(shop_id)
        print("Source database opened read-only. No data was changed.")
        return 0
    finally:
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
