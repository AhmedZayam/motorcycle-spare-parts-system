from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_V10 = ROOT / "database" / "schema_v1_0.sql"
SCHEMA_V11 = ROOT / "database" / "schema.sql"
MIGRATION_SCRIPT = ROOT / "scripts" / "migrate_v1_0_to_v1_1.py"
CHECK_SCRIPT = ROOT / "scripts" / "check_db.py"


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def make_v10_source(db_path):
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA_V10.read_text(encoding="utf-8"))
    stamp = "2026-11-20T18:00:00Z"

    conn.execute(
        "INSERT INTO investors VALUES('inv-a','OWN-001','Investor A',NULL,NULL,1,?,?)",
        (stamp, stamp),
    )
    conn.execute(
        "INSERT INTO suppliers VALUES('factory','Sample Factory',NULL,NULL,1,1,?,?)",
        (stamp, stamp),
    )
    conn.execute(
        "INSERT INTO products VALUES('product','SP-001','Shoepads','pair',350.00,5,1,?,?)",
        (stamp, stamp),
    )
    conn.execute(
        """INSERT INTO purchase_entries
           VALUES('purchase-a','factory','FACT-001','2026-11-19',?,'test',?)""",
        (stamp, stamp),
    )
    conn.execute(
        """INSERT INTO purchase_lines
           VALUES('line-a','purchase-a','product','inv-a',100,240.00,24000.00,?)""",
        (stamp,),
    )
    conn.execute(
        """INSERT INTO inventory_batches
           VALUES('batch-a','line-a','product','inv-a','PURCHASE',100,90,240.00,?,'FACT-001')""",
        (stamp,),
    )
    conn.execute(
        "INSERT INTO inventory_balances VALUES('product','inv-a',90,0,?)",
        (stamp,),
    )

    conn.execute(
        """INSERT INTO sales
           (id,invoice_number,sale_type,actual_sale_date,entry_timestamp,
            customer_name_snapshot,customer_shop_snapshot,subtotal,item_discount_total,
            invoice_discount_total,taxable_amount,tax_percentage,tax_amount,grand_total,status,created_at)
           VALUES('sale-a','INV-0001','PRE_ORDER','2026-11-20',?,'Customer','Shop Alpha',
                  3500,0,0,3500,0,0,3500,'FINALIZED',?)""",
        (stamp, stamp),
    )
    conn.execute(
        """INSERT INTO sale_items
           (id,sale_id,product_id,quantity,unit_name_snapshot,selling_price_per_unit,
            gross_amount,item_discount_amount,line_net_before_invoice_discount,created_at)
           VALUES('item-a','sale-a','product',10,'pair',350,3500,0,3500,?)""",
        (stamp,),
    )
    conn.execute(
        """INSERT INTO sale_allocations
           (id,sale_item_id,investor_id,quantity,allocated_invoice_discount,
            net_sales_revenue,fifo_cogs,investor_consent_confirmed,created_at)
           VALUES('alloc-a','item-a','inv-a',10,0,3500,2400,1,?)""",
        (stamp,),
    )
    conn.execute(
        """INSERT INTO fifo_consumptions
           VALUES('fifo-a','alloc-a','batch-a',10,240,2400)"""
    )
    conn.execute(
        """INSERT INTO invoice_investor_balances
           VALUES('bal-a','sale-a','inv-a',3500,1000,2500)"""
    )
    conn.execute(
        """INSERT INTO customer_payments
           VALUES('pay-a','2026-11-20',1000,'CASH',NULL,NULL,NULL,?)""",
        (stamp,),
    )
    conn.execute(
        "INSERT INTO payment_invoice_allocations VALUES('pia-a','pay-a','sale-a',1000)"
    )
    conn.execute(
        "INSERT INTO payment_investor_allocations VALUES('piva-a','pia-a','inv-a',1000)"
    )

    conn.execute(
        """INSERT INTO sales_returns
           VALUES('return-a','SR-001','sale-a','Customer',NULL,'2026-11-20',
                  'Good return',NULL,?)""",
        (stamp,),
    )
    conn.execute(
        """INSERT INTO sales_return_lines
           VALUES('return-line-a','return-a','item-a','product','inv-a',1,
                  'GOOD_RESELLABLE','batch-a',?)""",
        (stamp,),
    )
    conn.execute(
        """INSERT INTO credit_notes
           VALUES('cn-a','CN-001','sale-a','2026-11-20','Return credit',350,?)""",
        (stamp,),
    )
    conn.execute(
        """INSERT INTO credit_note_lines
           VALUES('cnl-a','cn-a','item-a','product',1,350,1)"""
    )

    conn.execute(
        """INSERT INTO stock_adjustments
           VALUES('adj-a','product','inv-a','DECREASE',1,240,'Damage',?,?)""",
        (stamp, stamp),
    )
    # Final remaining stock includes one unit returned after the stock adjustment.
    conn.execute("UPDATE inventory_batches SET remaining_quantity=90 WHERE id='batch-a'")
    conn.execute(
        "UPDATE inventory_balances SET available_qty=90 WHERE product_id='product' AND investor_id='inv-a'"
    )
    details = json.dumps({
        "fifo_batches": [{
            "batch_id": "batch-a",
            "quantity": "1",
            "unit_cost": "240.00",
            "total_cost": "240.00",
        }]
    })
    conn.execute(
        """INSERT INTO activity_logs
           VALUES('log-adj','STOCK_ADJUSTMENT_DECREASE','STOCK_ADJUSTMENT','adj-a',?,?)""",
        (stamp, details),
    )
    conn.execute(
        """INSERT INTO sync_outbox
           (id,entity_type,entity_id,operation,payload_json,created_at)
           VALUES('sync-a','SALE','sale-a','INSERT','{}',?)""",
        (stamp,),
    )
    conn.commit()
    conn.close()


class MigrationTests(unittest.TestCase):
    def test_populated_v10_database_migrates_to_valid_v11_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "database" / "backups").mkdir(parents=True)
            (root / "scripts").mkdir()
            shutil.copy2(SCHEMA_V10, root / "database" / "schema_v1_0.sql")
            shutil.copy2(SCHEMA_V11, root / "database" / "schema.sql")
            shutil.copy2(MIGRATION_SCRIPT, root / "scripts" / "migrate_v1_0_to_v1_1.py")
            shutil.copy2(CHECK_SCRIPT, root / "scripts" / "check_db.py")
            shutil.copy2(ROOT / "scripts" / "database_tools.py", root / "scripts" / "database_tools.py")

            source = root / "database" / "shop.db"
            candidate = root / "database" / "shop_v1_1_candidate.db"
            make_v10_source(source)
            source_hash_before = sha256(source)

            result = subprocess.run(
                [sys.executable, "scripts/migrate_v1_0_to_v1_1.py"],
                cwd=root, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
            self.assertTrue(candidate.exists())
            self.assertEqual(sha256(source), source_hash_before, "The original v1.0 database must remain unchanged.")

            conn = sqlite3.connect(candidate)
            try:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 101)
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(
                    conn.execute("SELECT default_selling_price_paisa FROM products WHERE id='product'").fetchone()[0],
                    35_000,
                )
                self.assertEqual(
                    conn.execute("SELECT purchase_price_per_unit_paisa,line_total_paisa FROM purchase_lines WHERE id='line-a'").fetchone(),
                    (24_000, 2_400_000),
                )
                self.assertEqual(
                    conn.execute("SELECT grand_total_paisa FROM sales WHERE id='sale-a'").fetchone()[0],
                    350_000,
                )
                self.assertEqual(
                    conn.execute("SELECT product_name_snapshot,sku_snapshot,snapshot_quality FROM sale_items WHERE id='item-a'").fetchone(),
                    ("Shoepads", "SP-001", "MIGRATED_CURRENT_CATALOG"),
                )
                self.assertEqual(
                    conn.execute("SELECT amount_paisa,allocation_status FROM customer_payments WHERE id='pay-a'").fetchone(),
                    (100_000, "ALLOCATED"),
                )
                self.assertEqual(
                    conn.execute("SELECT investor_id,sales_return_line_id,attribution_status FROM credit_note_lines WHERE id='cnl-a'").fetchone(),
                    ("inv-a", "return-line-a", "CONFIRMED"),
                )
                self.assertEqual(
                    conn.execute("SELECT sales_return_id FROM credit_notes WHERE id='cn-a'").fetchone()[0],
                    "return-a",
                )
                self.assertEqual(
                    conn.execute("SELECT cost_source_batch_id,unit_cost_paisa,returned_cost_paisa,cost_trace_status FROM sales_return_lines WHERE id='return-line-a'").fetchone(),
                    ("batch-a", 24_000, 24_000, "SOURCE_BATCH"),
                )
                self.assertEqual(
                    conn.execute("SELECT cost_trace_status FROM stock_adjustments WHERE id='adj-a'").fetchone()[0],
                    "COMPLETE",
                )
                self.assertEqual(
                    conn.execute("SELECT quantity_consumed,unit_cost_paisa,total_cost_paisa FROM stock_adjustment_batch_consumptions WHERE stock_adjustment_id='adj-a'").fetchone(),
                    (1, 24_000, 24_000),
                )
                self.assertEqual(
                    conn.execute("SELECT idempotency_key FROM sync_outbox WHERE id='sync-a'").fetchone()[0],
                    "sync-a",
                )
                self.assertEqual(
                    conn.execute("SELECT idempotency_key FROM sales_returns WHERE id='return-a'").fetchone()[0],
                    "return-a",
                )
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE version=101").fetchone()[0],
                    1,
                )
            finally:
                conn.close()

            # The candidate must match the full v1.1 schema, not merely table names.
            check = subprocess.run(
                [sys.executable, "scripts/check_db.py", "--db", str(candidate)],
                cwd=root, capture_output=True, text=True,
            )
            self.assertEqual(check.returncode, 0, msg=check.stdout + check.stderr)
            self.assertIn("Full structure comparison: PASS", check.stdout)
            backups = list((root / "database" / "backups").glob("shop_pre_v1_1_migration_*.db"))
            reports = list((root / "database" / "backups").glob("migration_v1_0_to_v1_1_*.json"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(len(reports), 1)
            report = json.loads(reports[0].read_text(encoding="utf-8"))
            self.assertTrue(report["legacy_row_counts_match"])
            self.assertFalse(report["original_database_replaced"])
            self.assertFalse(report["requires_manual_review"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
