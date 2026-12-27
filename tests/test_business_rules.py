from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from decimal import Decimal
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from money import (
    allocate_proportionally_paisa,
    calculate_tax_paisa,
    format_pkr,
    from_paisa,
    line_total_paisa,
    to_paisa,
)
from business_rules import (
    apply_stock_decrease,
    apply_stock_increase,
    cancel_invoice,
    issue_credit_note,
    record_customer_payment,
    record_sales_return,
    record_purchase_return,
)

SCHEMA = ROOT / "database" / "schema.sql"
STAMP = "2026-11-20T18:00:00Z"


def connect_test():
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    conn.execute(
        "INSERT INTO schema_migrations(version,version_name,applied_at,checksum_sha256) VALUES(101,'1.1',?,?)",
        (STAMP, hashlib.sha256(SCHEMA.read_bytes()).hexdigest()),
    )
    seed_business(conn)
    return conn


def seed_business(conn):
    conn.executemany(
        """INSERT INTO investors(id,investor_code,full_name,is_active,created_at,updated_at)
           VALUES(?,?,?,1,?,?)""",
        [("inv-a", "OWN-001", "Investor A", STAMP, STAMP),
         ("inv-b", "OWN-002", "Investor B", STAMP, STAMP)],
    )
    conn.execute(
        """INSERT INTO suppliers(id,supplier_name,is_primary,is_active,created_at,updated_at)
           VALUES('factory','Sample Factory',1,1,?,?)""", (STAMP, STAMP)
    )
    conn.execute(
        """INSERT INTO products(id,sku,product_name,unit_name,default_selling_price_paisa,
                                minimum_stock_qty,is_active,created_at,updated_at)
           VALUES('product','SP-001','Shoepads','pair',35000,5,1,?,?)""",
        (STAMP, STAMP),
    )
    batches = [
        ("purchase-a1", "FACT-A-001", "line-a1", "batch-a1", "inv-a", 100, 24000),
        ("purchase-a2", "FACT-A-002", "line-a2", "batch-a2", "inv-a", 100, 26000),
        ("purchase-b1", "FACT-B-001", "line-b1", "batch-b1", "inv-b", 80, 25000),
    ]
    for entry_id, invoice, line_id, batch_id, investor_id, qty, unit_cost in batches:
        conn.execute(
            """INSERT INTO purchase_entries
               (id,supplier_id,supplier_invoice_number,supplier_invoice_date,
                entry_timestamp,remarks,created_at)
               VALUES(?,'factory',?,'2026-11-19',?,'Test purchase',?)""",
            (entry_id, invoice, STAMP, STAMP),
        )
        conn.execute(
            """INSERT INTO purchase_lines
               (id,purchase_entry_id,product_id,investor_id,quantity_received,
                purchase_price_per_unit_paisa,line_total_paisa,created_at)
               VALUES(?,?, 'product', ?, ?, ?, ?, ?)""",
            (line_id, entry_id, investor_id, qty, unit_cost, qty * unit_cost, STAMP),
        )
        conn.execute(
            """INSERT INTO inventory_batches
               (id,purchase_line_id,product_id,investor_id,batch_type,
                original_quantity,remaining_quantity,unit_cost_paisa,received_at,source_reference)
               VALUES(?,?, 'product', ?, 'PURCHASE', ?, ?, ?, ?, ?)""",
            (batch_id, line_id, investor_id, qty, qty, unit_cost, STAMP, invoice),
        )
    conn.executemany(
        """INSERT INTO inventory_balances(product_id,investor_id,available_qty,defective_qty,updated_at)
           VALUES('product',?,?,0,?)""",
        [("inv-a", 200, STAMP), ("inv-b", 80, STAMP)],
    )
    conn.commit()


def create_sale(conn, sale_id, invoice_number, allocations):
    total_qty = sum(allocations.values())
    price = 35000
    grand_total = total_qty * price
    conn.execute(
        """INSERT INTO sales
           (id,invoice_number,sale_type,actual_sale_date,entry_timestamp,
            customer_name_snapshot,customer_shop_snapshot,subtotal_paisa,
            taxable_amount_paisa,grand_total_paisa,status,created_at)
           VALUES(?,?,'PRE_ORDER','2026-11-20',?,'Customer Contact','Shop Alpha',
                  ?,?,?,'DRAFT',?)""",
        (sale_id, invoice_number, STAMP, grand_total, grand_total, grand_total, STAMP),
    )
    conn.execute(
        """INSERT INTO sale_items
           (id,sale_id,product_id,product_name_snapshot,sku_snapshot,
            quantity,unit_name_snapshot,selling_price_per_unit_paisa,
            gross_amount_paisa,item_discount_amount_paisa,
            line_net_before_invoice_discount_paisa,created_at)
           VALUES(?,?, 'product','Shoepads','SP-001',?,'pair',?,?,0,?,?)""",
        ("item-" + sale_id, sale_id, total_qty, price, grand_total, grand_total, STAMP),
    )

    investor_receivables = {}
    for investor_id, qty in allocations.items():
        remaining = Decimal(str(qty))
        revenue = qty * price
        cogs = 0
        conn.execute(
            """INSERT INTO sale_allocations
               (id,sale_item_id,investor_id,quantity,allocated_invoice_discount_paisa,
                net_sales_revenue_paisa,fifo_cogs_paisa,investor_consent_confirmed,created_at)
               VALUES(?,?,?, ?,0,?,0,1,?)""",
            ("allocation-" + sale_id + "-" + investor_id,
             "item-" + sale_id, investor_id, qty, revenue, STAMP),
        )
        batches = conn.execute(
            """SELECT id,remaining_quantity,unit_cost_paisa FROM inventory_batches
               WHERE product_id='product' AND investor_id=? AND remaining_quantity>0
               ORDER BY received_at,id""",
            (investor_id,),
        ).fetchall()
        for batch_id, batch_remaining, unit_cost in batches:
            if remaining <= 0:
                break
            take = min(remaining, Decimal(str(batch_remaining)))
            cost = line_total_paisa(take, int(unit_cost))
            conn.execute(
                """INSERT INTO fifo_consumptions
                   (id,sale_allocation_id,inventory_batch_id,quantity_consumed,unit_cost_paisa,total_cost_paisa)
                   VALUES(?,?,?,?,?,?)""",
                ("fifo-" + sale_id + "-" + batch_id, "allocation-" + sale_id + "-" + investor_id,
                 batch_id, str(take), unit_cost, cost),
            )
            remaining -= take
            cogs += cost
        if remaining:
            raise ValueError("Test fixture does not have enough stock.")
        conn.execute(
            """UPDATE sale_allocations SET fifo_cogs_paisa=?
               WHERE id=?""",
            (cogs, "allocation-" + sale_id + "-" + investor_id),
        )
        investor_receivables[investor_id] = revenue

    conn.execute("UPDATE sales SET status='FINALIZED' WHERE id=?", (sale_id,))
    for investor_id, amount in investor_receivables.items():
        conn.execute(
            """INSERT INTO invoice_investor_balances
               (id,sale_id,investor_id,net_receivable_paisa,amount_paid_paisa,outstanding_amount_paisa)
               VALUES(?,?,?,?,0,?)""",
            ("balance-" + sale_id + "-" + investor_id, sale_id, investor_id, amount, amount),
        )
    conn.commit()
    return "item-" + sale_id


class MoneyTests(unittest.TestCase):
    def test_rupees_convert_to_integer_paisa(self):
        self.assertEqual(to_paisa("125450.75"), 12_545_075)
        self.assertEqual(from_paisa(12_545_075), Decimal("125450.75"))
        self.assertEqual(format_pkr(2_534_975), "Rs. 25,349.75")

    def test_line_and_tax_rounding(self):
        self.assertEqual(line_total_paisa("2.5", 101), 253)
        self.assertEqual(calculate_tax_paisa(10_000, "18.00"), 1_800)

    def test_proportional_allocation_exactly_reconciles(self):
        shares = allocate_proportionally_paisa(250_000, [("A", 350_000), ("B", 175_000)])
        self.assertEqual(dict(shares), {"A": 166_667, "B": 83_333})
        self.assertEqual(sum(value for _, value in shares), 250_000)


class BusinessRuleTests(unittest.TestCase):
    def setUp(self):
        self.conn = connect_test()

    def tearDown(self):
        self.conn.close()

    def test_schema_version_and_integrity(self):
        self.assertEqual(self.conn.execute("PRAGMA user_version").fetchone()[0], 101)
        tables = self.conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchone()[0]
        self.assertEqual(tables, 38)
        self.assertEqual(self.conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_paid_invoice_cancellation_is_blocked_without_stock_change(self):
        create_sale(self.conn, "sale-paid", "INV-1001", {"inv-a": 10, "inv-b": 5})
        record_customer_payment(
            self.conn, payment_id="payment-1", payment_date="2026-11-20",
            amount_paisa=100_000, payment_method="CASH", timestamp=STAMP,
            invoice_allocations=[{"sale_id": "sale-paid", "amount_paisa": 100_000}],
        )
        before = self.conn.execute(
            "SELECT investor_id,available_qty FROM inventory_balances ORDER BY investor_id"
        ).fetchall()
        with self.assertRaisesRegex(ValueError, "payment has been allocated"):
            cancel_invoice(self.conn, "sale-paid", "Mistaken invoice", "2026-11-20", STAMP)
        after = self.conn.execute(
            "SELECT investor_id,available_qty FROM inventory_balances ORDER BY investor_id"
        ).fetchall()
        self.assertEqual(before, after)
        self.assertEqual(self.conn.execute("SELECT status FROM sales WHERE id='sale-paid'").fetchone()[0], "FINALIZED")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM invoice_cancellations").fetchone()[0], 0)

    def test_unpaid_invoice_cancellation_restores_fifo_once(self):
        create_sale(self.conn, "sale-cancel", "INV-1002", {"inv-a": 10, "inv-b": 5})
        cancel_invoice(self.conn, "sale-cancel", "Goods not dispatched", "2026-11-20", STAMP)
        self.assertEqual(
            self.conn.execute("SELECT status FROM sales WHERE id='sale-cancel'").fetchone()[0],
            "CANCELLED",
        )
        self.assertEqual(
            self.conn.execute("SELECT available_qty FROM inventory_balances WHERE investor_id='inv-a'").fetchone()[0],
            200,
        )
        self.assertEqual(
            self.conn.execute("SELECT available_qty FROM inventory_balances WHERE investor_id='inv-b'").fetchone()[0],
            80,
        )
        self.assertEqual(
            self.conn.execute("SELECT remaining_quantity FROM inventory_batches WHERE id='batch-a1'").fetchone()[0],
            100,
        )
        with self.assertRaises((ValueError, sqlite3.IntegrityError)):
            cancel_invoice(self.conn, "sale-cancel", "Duplicate attempt", "2026-11-20", STAMP)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM invoice_cancellations").fetchone()[0], 1)

    def test_physical_return_does_not_create_credit_note(self):
        item = create_sale(self.conn, "sale-return", "INV-1003", {"inv-a": 10, "inv-b": 5})
        record_sales_return(
            self.conn, return_id="return-1", return_reference="SR-1001",
            idempotency_key="return-request-1", original_sale_id="sale-return",
            return_date="2026-11-20", timestamp=STAMP,
            lines=[
                {"id":"return-line-a","sale_item_id":item,"product_id":"product",
                 "investor_id":"inv-a","quantity":2,"condition":"GOOD_RESELLABLE",
                 "restored_batch_id":"batch-a1"},
                {"id":"return-line-b","sale_item_id":item,"product_id":"product",
                 "investor_id":"inv-b","quantity":1,"condition":"DEFECTIVE",
                 "cost_source_batch_id":"batch-b1"},
            ],
        )
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM credit_notes").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT available_qty FROM inventory_balances WHERE investor_id='inv-a'").fetchone()[0], 192)
        self.assertEqual(self.conn.execute("SELECT available_qty,defective_qty FROM inventory_balances WHERE investor_id='inv-b'").fetchone(), (75,1))
        self.assertEqual(self.conn.execute("SELECT remaining_quantity FROM inventory_batches WHERE id='batch-a1'").fetchone()[0], 92)
        profit = self.conn.execute(
            "SELECT good_return_cost_paisa,adjusted_fifo_cogs_paisa FROM v_investor_sales_profit WHERE investor_id='inv-a'"
        ).fetchone()
        self.assertEqual(profit, (48_000, 192_000))

    def test_credit_note_is_separate_and_does_not_change_stock(self):
        item = create_sale(self.conn, "sale-credit", "INV-1004", {"inv-a": 10, "inv-b": 5})
        record_sales_return(
            self.conn, return_id="return-credit", return_reference="SR-1002",
            idempotency_key="return-request-2", original_sale_id="sale-credit",
            return_date="2026-11-20", timestamp=STAMP,
            lines=[{"id":"return-credit-line","sale_item_id":item,"product_id":"product",
                    "investor_id":"inv-a","quantity":2,"condition":"GOOD_RESELLABLE",
                    "restored_batch_id":"batch-a1"}],
        )
        before = self.conn.execute(
            "SELECT investor_id,available_qty,defective_qty FROM inventory_balances ORDER BY investor_id"
        ).fetchall()
        total = issue_credit_note(
            self.conn, credit_note_id="credit-1", credit_note_number="CN-1001",
            original_sale_id="sale-credit", sales_return_id="return-credit",
            issue_date="2026-11-20", timestamp=STAMP, reason="Approved financial credit",
            lines=[{"id":"credit-line-1","sale_item_id":item,"product_id":"product",
                    "investor_id":"inv-a","sales_return_line_id":"return-credit-line",
                    "quantity":2,"amount_paisa":70_000}],
        )
        after = self.conn.execute(
            "SELECT investor_id,available_qty,defective_qty FROM inventory_balances ORDER BY investor_id"
        ).fetchall()
        self.assertEqual(total, 70_000)
        self.assertEqual(before, after)
        self.assertEqual(self.conn.execute("SELECT total_amount_paisa FROM credit_notes WHERE id='credit-1'").fetchone()[0], 70_000)
        view = self.conn.execute(
            "SELECT adjusted_net_sales_revenue_paisa FROM v_investor_sales_profit WHERE investor_id='inv-a'"
        ).fetchone()[0]
        self.assertEqual(view, 280_000)
        adjusted_cogs = self.conn.execute(
            "SELECT adjusted_fifo_cogs_paisa FROM v_investor_sales_profit WHERE investor_id='inv-a'"
        ).fetchone()[0]
        self.assertEqual(adjusted_cogs, 192_000)

    def test_over_return_is_rejected(self):
        item = create_sale(self.conn, "sale-overreturn", "INV-1005", {"inv-a": 10, "inv-b": 5})
        with self.assertRaises(sqlite3.IntegrityError):
            record_sales_return(
                self.conn, return_id="return-over", return_reference="SR-1003",
                idempotency_key="return-request-over", original_sale_id="sale-overreturn",
                return_date="2026-11-20", timestamp=STAMP,
                lines=[{"id":"return-too-many","sale_item_id":item,"product_id":"product",
                        "investor_id":"inv-a","quantity":11,"condition":"GOOD_RESELLABLE",
                        "restored_batch_id":"batch-a1"}],
            )
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sales_returns").fetchone()[0], 0)

    def test_fifo_stock_decrease_has_permanent_batch_detail(self):
        value = apply_stock_increase(
            self.conn, adjustment_id="adj-in", product_id="product", investor_id="inv-a",
            quantity=10, manual_unit_cost_paisa=27_000, reason="Physical count increase",
            timestamp=STAMP,
        )
        self.assertEqual(value, 270_000)
        cost, weighted = apply_stock_decrease(
            self.conn, adjustment_id="adj-out", product_id="product", investor_id="inv-a",
            quantity=120, reason="Damaged/missing stock correction", timestamp=STAMP,
        )
        self.assertEqual(cost, 2_920_000)
        self.assertEqual(weighted, 24_333)
        self.assertEqual(
            self.conn.execute("SELECT available_qty FROM inventory_balances WHERE investor_id='inv-a'").fetchone()[0],
            90,
        )
        self.assertEqual(
            self.conn.execute("SELECT SUM(quantity_consumed) FROM stock_adjustment_batch_consumptions WHERE stock_adjustment_id='adj-out'").fetchone()[0],
            120,
        )
        self.assertEqual(
            self.conn.execute("SELECT SUM(remaining_quantity) FROM inventory_batches WHERE product_id='product' AND investor_id='inv-a'").fetchone()[0],
            90,
        )

    def test_stock_increase_requires_manual_cost(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                """INSERT INTO stock_adjustments
                   (id,product_id,investor_id,adjustment_type,quantity,unit_cost_paisa,
                    reason,adjustment_timestamp,created_at)
                   VALUES('bad-adj','product','inv-a','INCREASE',1,NULL,'Missing cost',?,?)""",
                (STAMP, STAMP),
            )

    def test_payment_allocates_across_invoices_and_investors_exactly(self):
        create_sale(self.conn, "sale-pay-1", "INV-1006", {"inv-a": 10, "inv-b": 5})
        create_sale(self.conn, "sale-pay-2", "INV-1007", {"inv-a": 3, "inv-b": 6})
        record_customer_payment(
            self.conn, payment_id="payment-2", payment_date="2026-11-20",
            amount_paisa=400_000, payment_method="BANK_TRANSFER", timestamp=STAMP,
            invoice_allocations=[
                {"sale_id":"sale-pay-1","amount_paisa":250_000},
                {"sale_id":"sale-pay-2","amount_paisa":150_000},
            ],
        )
        self.assertEqual(
            self.conn.execute("SELECT allocation_status FROM customer_payments WHERE id='payment-2'").fetchone()[0],
            "ALLOCATED",
        )
        self.assertEqual(
            self.conn.execute("SELECT SUM(amount_allocated_paisa) FROM payment_invoice_allocations WHERE payment_id='payment-2'").fetchone()[0],
            400_000,
        )
        self.assertEqual(
            self.conn.execute("SELECT SUM(amount_allocated_paisa) FROM payment_investor_allocations").fetchone()[0],
            400_000,
        )
        balances = self.conn.execute(
            """SELECT investor_id,SUM(amount_paid_paisa) FROM invoice_investor_balances
               WHERE sale_id IN ('sale-pay-1','sale-pay-2') GROUP BY investor_id ORDER BY investor_id"""
        ).fetchall()
        self.assertEqual(balances, [("inv-a",216_667),("inv-b",183_333)])

    def test_payment_cannot_exceed_invoice_outstanding(self):
        create_sale(self.conn, "sale-pay-over", "INV-1008", {"inv-a": 10, "inv-b": 5})
        with self.assertRaises(sqlite3.IntegrityError):
            record_customer_payment(
                self.conn, payment_id="payment-over", payment_date="2026-11-20",
                amount_paisa=600_000, payment_method="CASH", timestamp=STAMP,
                invoice_allocations=[{"sale_id":"sale-pay-over","amount_paisa":600_000}],
            )
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM customer_payments").fetchone()[0], 0)

    def test_invoice_snapshot_survives_product_rename(self):
        item = create_sale(self.conn, "sale-snapshot", "INV-1009", {"inv-a": 1})
        self.conn.execute("UPDATE products SET product_name='New Shoepads Name',sku='SP-NEW' WHERE id='product'")
        snapshot = self.conn.execute(
            "SELECT product_name_snapshot,sku_snapshot FROM sale_items WHERE id=?",(item,)
        ).fetchone()
        self.assertEqual(snapshot, ("Shoepads","SP-001"))

    def test_finalized_invoice_cannot_be_edited_or_deleted(self):
        create_sale(self.conn, "sale-immutable", "INV-1010", {"inv-a": 1})
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("UPDATE sales SET grand_total_paisa=1 WHERE id='sale-immutable'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("DELETE FROM sales WHERE id='sale-immutable'")

    def test_sync_outbox_allows_updates_but_prevents_duplicate_event_key(self):
        self.conn.execute(
            """INSERT INTO sync_outbox
               (id,idempotency_key,entity_type,entity_id,operation,payload_json,created_at)
               VALUES('event-1','event-key-1','SALE','sale-1','INSERT','{}',?)""",(STAMP,)
        )
        self.conn.execute(
            """INSERT INTO sync_outbox
               (id,idempotency_key,entity_type,entity_id,operation,payload_json,created_at)
               VALUES('event-2','event-key-2','SALE','sale-1','UPDATE','{}',?)""",(STAMP,)
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                """INSERT INTO sync_outbox
                   (id,idempotency_key,entity_type,entity_id,operation,payload_json,created_at)
                   VALUES('event-3','event-key-1','SALE','sale-1','UPDATE','{}',?)""",(STAMP,)
            )
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0], 2)

    def test_backup_restore_integrity(self):
        with tempfile.TemporaryDirectory() as folder:
            backup_path = Path(folder) / "backup.db"
            backup = sqlite3.connect(backup_path)
            self.conn.backup(backup)
            backup.close()
            restored = sqlite3.connect(backup_path)
            self.assertEqual(restored.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(restored.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(restored.execute("PRAGMA user_version").fetchone()[0], 101)
            restored.close()


    def test_good_return_without_original_batch_creates_a_return_fifo_batch(self):
        item = create_sale(self.conn, "sale-manual-return", "INV-1011", {"inv-a": 1})
        record_sales_return(
            self.conn, return_id="return-manual", return_reference="SR-1011",
            idempotency_key="return-request-manual", original_sale_id="sale-manual-return",
            return_date="2026-11-20", timestamp=STAMP,
            lines=[{"id":"return-manual-line","sale_item_id":item,"product_id":"product",
                    "investor_id":"inv-a","quantity":1,"condition":"GOOD_RESELLABLE",
                    "unit_cost_paisa":24_000}],
        )
        batch = self.conn.execute(
            """SELECT batch_type,original_quantity,remaining_quantity,unit_cost_paisa
               FROM inventory_batches WHERE sales_return_line_id='return-manual-line'"""
        ).fetchone()
        self.assertEqual(batch, ("RETURN", 1, 1, 24_000))
        self.assertEqual(
            self.conn.execute("SELECT available_qty FROM inventory_balances WHERE investor_id='inv-a'").fetchone()[0],
            200,
        )

    def test_invoice_cancellation_is_blocked_after_physical_return(self):
        item = create_sale(self.conn, "sale-return-cancel", "INV-1012", {"inv-a": 2})
        record_sales_return(
            self.conn, return_id="return-before-cancel", return_reference="SR-1012",
            idempotency_key="return-before-cancel-key", original_sale_id="sale-return-cancel",
            return_date="2026-11-20", timestamp=STAMP,
            lines=[{"id":"return-before-cancel-line","sale_item_id":item,"product_id":"product",
                    "investor_id":"inv-a","quantity":1,"condition":"GOOD_RESELLABLE",
                    "restored_batch_id":"batch-a1"}],
        )
        with self.assertRaisesRegex(ValueError, "physical product return"):
            cancel_invoice(self.conn, "sale-return-cancel", "Cancel after return", "2026-11-20", STAMP)

    def test_credit_note_cannot_exceed_investor_net_sales_revenue(self):
        item = create_sale(self.conn, "sale-credit-cap", "INV-1013", {"inv-a": 1})
        with self.assertRaises(sqlite3.IntegrityError):
            issue_credit_note(
                self.conn, credit_note_id="credit-too-large", credit_note_number="CN-1013",
                original_sale_id="sale-credit-cap", issue_date="2026-11-20",
                timestamp=STAMP, reason="Excessive credit",
                lines=[{"id":"credit-too-large-line","sale_item_id":item,
                        "product_id":"product","investor_id":"inv-a",
                        "quantity":1,"amount_paisa":35_001}],
            )
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM credit_notes").fetchone()[0], 0)

    def test_fifo_cannot_consume_another_investors_batch(self):
        self.conn.execute(
            """INSERT INTO sales
               (id,invoice_number,sale_type,actual_sale_date,entry_timestamp,
                subtotal_paisa,taxable_amount_paisa,grand_total_paisa,status,created_at)
               VALUES('sale-wrong-owner','INV-1014','PRE_ORDER','2026-11-20',?,35000,35000,35000,'DRAFT',?)""",
            (STAMP, STAMP),
        )
        self.conn.execute(
            """INSERT INTO sale_items
               (id,sale_id,product_id,product_name_snapshot,sku_snapshot,quantity,
                unit_name_snapshot,selling_price_per_unit_paisa,gross_amount_paisa,
                item_discount_amount_paisa,line_net_before_invoice_discount_paisa,created_at)
               VALUES('item-wrong-owner','sale-wrong-owner','product','Shoepads','SP-001',1,
                      'pair',35000,35000,0,35000,?)""",
            (STAMP,),
        )
        self.conn.execute(
            """INSERT INTO sale_allocations
               (id,sale_item_id,investor_id,quantity,allocated_invoice_discount_paisa,
                net_sales_revenue_paisa,fifo_cogs_paisa,investor_consent_confirmed,created_at)
               VALUES('alloc-wrong-owner','item-wrong-owner','inv-a',1,0,35000,25000,1,?)""",
            (STAMP,),
        )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "FIFO consumption must use an available batch owned"):
            self.conn.execute(
                """INSERT INTO fifo_consumptions
                   (id,sale_allocation_id,inventory_batch_id,quantity_consumed,
                    unit_cost_paisa,total_cost_paisa)
                   VALUES('fifo-wrong-owner','alloc-wrong-owner','batch-b1',1,25000,25000)"""
            )

    def test_invoice_number_cannot_be_reused_after_cancellation(self):
        create_sale(self.conn, "sale-number-lock", "INV-1015", {"inv-a": 1})
        cancel_invoice(self.conn, "sale-number-lock", "Not dispatched", "2026-11-20", STAMP)
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                """INSERT INTO sales
                   (id,invoice_number,sale_type,actual_sale_date,entry_timestamp,
                    subtotal_paisa,taxable_amount_paisa,grand_total_paisa,status,created_at)
                   VALUES('sale-number-reuse','INV-1015','PRE_ORDER','2026-11-20',?,
                          0,0,0,'DRAFT',?)""",
                (STAMP, STAMP),
            )

    def test_invoice_discount_allocation_reconciles_to_exact_paisa(self):
        shares = allocate_proportionally_paisa(101, [("inv-a", 1), ("inv-b", 2)])
        self.assertEqual(shares, [("inv-a", 34), ("inv-b", 67)])
        self.assertEqual(sum(amount for _, amount in shares), 101)


    def test_purchase_return_reduces_stock_and_updates_collective_factory_summary(self):
        before_payments = self.conn.execute("SELECT COUNT(*) FROM supplier_payments").fetchone()[0]
        return_value = record_purchase_return(
            self.conn, return_id="purchase-return-1", return_reference="PR-1001",
            purchase_entry_id="purchase-a1", supplier_id="factory",
            return_date="2026-11-20", timestamp=STAMP, reason="Excess stock returned",
            lines=[{"id":"purchase-return-line-1","inventory_batch_id":"batch-a1",
                    "product_id":"product","investor_id":"inv-a","quantity":10}],
        )
        self.assertEqual(return_value, 240_000)
        self.assertEqual(
            self.conn.execute("SELECT remaining_quantity FROM inventory_batches WHERE id='batch-a1'").fetchone()[0],
            90,
        )
        self.assertEqual(
            self.conn.execute("SELECT available_qty FROM inventory_balances WHERE investor_id='inv-a'").fetchone()[0],
            190,
        )
        summary = self.conn.execute(
            """SELECT gross_purchase_value_paisa,purchase_returns_paisa,
                      net_purchase_value_paisa,total_factory_payments_paisa,
                      remaining_to_pay_paisa,factory_credit_paisa
               FROM v_factory_payment_summary"""
        ).fetchone()
        self.assertEqual(summary, (7_000_000, 240_000, 6_760_000, 0, 6_760_000, 0))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM supplier_payments").fetchone()[0], before_payments)

    def test_purchase_return_cannot_exceed_available_batch_stock(self):
        with self.assertRaises(sqlite3.IntegrityError):
            record_purchase_return(
                self.conn, return_id="purchase-return-over", return_reference="PR-1002",
                purchase_entry_id="purchase-a1", supplier_id="factory",
                return_date="2026-11-20", timestamp=STAMP, reason="Excess return",
                lines=[{"id":"purchase-return-over-line","inventory_batch_id":"batch-a1",
                        "product_id":"product","investor_id":"inv-a","quantity":101}],
            )
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM purchase_returns").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
