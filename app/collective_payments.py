"""Collective Edition customer receipts and invoice settlement (schemas 203-204).

This module is deliberately separate from the historical investor payment
ledger. New Collective Edition receipts update collective_invoice_balances and
write protocol-v2 collective outbox events. Legacy investor payment tables are
read-only historical records and are never modified here.

Rules retained from the previous business workflow:
- no customer advances or unallocated payment remainder;
- one receipt may be allocated across multiple invoices for one customer;
- one invoice may not appear twice in the same receipt;
- partial and full settlement are supported;
- payment allocations are immutable after posting;
- invoice cancellation is blocked after any collective payment allocation;
- all persisted money is integer paisa.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date
from hashlib import sha256
import json
import sqlite3
import uuid

from scripts.money import format_pkr
from .collective_inventory import _emit, _stamp, _text
from .collective_sales import price_paisa

PAYMENT_SCHEMA_VERSIONS = {203, 204}
PAYMENT_METHODS = ("CASH", "BANK_TRANSFER", "EASYPAISA", "JAZZCASH", "CHEQUE", "OTHER")
MAX_PAYMENT_PAISE = 99_999_999_999_999


class CollectivePaymentError(RuntimeError):
    """A collective receipt or invoice settlement cannot safely be posted."""


def _require_schema(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version not in PAYMENT_SCHEMA_VERSIONS:
        expected = ", ".join(str(value) for value in sorted(PAYMENT_SCHEMA_VERSIONS))
        raise CollectivePaymentError(
            f"Payments require database schema {expected}; current schema is {version}. "
            "Run the applicable payment migration first."
        )
    required = {"collective_customer_payments", "collective_payment_invoice_allocations"}
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    missing = sorted(required - tables)
    if missing:
        raise CollectivePaymentError("Payment schema is incomplete: " + ", ".join(missing))


def _payment_date(value: str) -> str:
    value = _text(value, "Payment date", True, 10)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("Payment date must use YYYY-MM-DD.") from exc
    if parsed.isoformat() != value:
        raise ValueError("Payment date must use YYYY-MM-DD.")
    return value


def _positive_paisa(value, label: str) -> int:
    amount = price_paisa(value, label)
    if not 0 < amount <= MAX_PAYMENT_PAISE:
        raise ValueError(f"{label} must be greater than zero and within the allowed PKR range.")
    return amount


def _customer_key(value: str) -> str:
    value = _text(value, "Customer selection", True, 100)
    if not (value.startswith("S:") or value.startswith("Q:")) or not value[2:]:
        raise ValueError("Select a saved customer or an individual quick invoice.")
    return value


def _identity(sale) -> str:
    return "S:" + str(sale["customer_id"]) if sale["customer_id"] else "Q:" + str(sale["id"])


def _sale_info(conn: sqlite3.Connection, sale_id: str):
    return conn.execute(
        """SELECT s.id,s.customer_id,s.invoice_number,s.actual_sale_date,
                  s.customer_shop_snapshot,s.customer_name_snapshot,
                  s.customer_phone_snapshot,s.status,s.distributor_attribution_status,
                  s.distributor_name_snapshot,s.grand_total_paisa,
                  b.net_receivable_paisa,b.amount_paid_paisa,b.outstanding_amount_paisa
           FROM sales s
           LEFT JOIN collective_invoice_balances b ON b.sale_id=s.id
           WHERE s.id=?""",
        (sale_id,),
    ).fetchone()


def customer_groups(conn: sqlite3.Connection, include_fully_paid: bool = False) -> list[dict]:
    """Return active saved customers plus customers with eligible invoices.

    The customer selector is a master-data selector, not an invoice-only
    selector. A saved customer remains selectable even before their first
    Collective Edition invoice exists. In that case invoice_count and the
    outstanding balance are zero and the UI must explain that there are no
    payable collective invoices yet. Historical investor-linked invoices are
    deliberately excluded from the payable invoice list.

    Unsaved/quick invoices remain individually identified so two customers
    with similar names are never accidentally combined. Inactive customers are
    included only when they still have an eligible collective invoice.
    """
    _require_schema(conn)
    grouped: dict[str, dict] = {}

    # Seed the selector from active customer master records so existing saved
    # customers are not hidden merely because all their old invoices are legacy.
    for customer in conn.execute(
        """SELECT id,customer_name,shop_name,phone_number
           FROM customers WHERE is_active=1
           ORDER BY COALESCE(shop_name,customer_name) COLLATE NOCASE,
                    customer_name COLLATE NOCASE,id"""
    ).fetchall():
        key = "S:" + str(customer["id"])
        grouped[key] = {
            "key": key,
            "customer": customer["shop_name"] or customer["customer_name"],
            "contact": customer["customer_name"] or "",
            "phone": customer["phone_number"] or "",
            "saved": True,
            "outstanding_paisa": 0,
            "invoice_count": 0,
        }

    rows = conn.execute(
        """SELECT s.id,s.customer_id,s.customer_shop_snapshot,
                  s.customer_name_snapshot,s.customer_phone_snapshot,
                  s.invoice_number,b.outstanding_amount_paisa
           FROM sales s
           LEFT JOIN collective_invoice_balances b ON b.sale_id=s.id
           WHERE s.status='FINALIZED'
             AND s.distributor_attribution_status='ASSIGNED'
           ORDER BY COALESCE(s.customer_shop_snapshot,s.customer_name_snapshot,s.invoice_number) COLLATE NOCASE,
                    s.invoice_number"""
    ).fetchall()
    for row in rows:
        if row["outstanding_amount_paisa"] is None:
            raise CollectivePaymentError(
                f"Invoice {row['invoice_number']} has no recorded balance. Stop and reconcile before recording payments."
            )
        outstanding = int(row["outstanding_amount_paisa"])
        if not include_fully_paid and outstanding <= 0:
            continue
        key = "S:" + str(row["customer_id"]) if row["customer_id"] else "Q:" + str(row["id"])
        entry = grouped.setdefault(key, {
            "key": key,
            "customer": row["customer_shop_snapshot"] or row["customer_name_snapshot"] or row["invoice_number"],
            "contact": row["customer_name_snapshot"] or "",
            "phone": row["customer_phone_snapshot"] or "",
            "saved": row["customer_id"] is not None,
            "outstanding_paisa": 0,
            "invoice_count": 0,
        })
        # Keep master contact data for saved customers, but prefer the shop
        # snapshot on the invoice if the master record no longer has a shop.
        if row["customer_id"] and not entry["customer"]:
            entry["customer"] = row["customer_shop_snapshot"] or row["customer_name_snapshot"] or row["invoice_number"]
        entry["outstanding_paisa"] += outstanding
        entry["invoice_count"] += 1
    return sorted(grouped.values(), key=lambda r: (r["customer"].casefold(), r["key"]))


def customer_invoices(conn: sqlite3.Connection, customer_key: str, *, include_paid: bool = True) -> list[dict]:
    _require_schema(conn)
    customer_key = _customer_key(customer_key)
    if customer_key.startswith("S:"):
        rows = conn.execute(
            """SELECT id FROM sales WHERE customer_id=? AND status='FINALIZED'
                 AND distributor_attribution_status='ASSIGNED'
               ORDER BY actual_sale_date,invoice_number""",
            (customer_key[2:],),
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT id FROM sales WHERE id=? AND customer_id IS NULL
                 AND status='FINALIZED' AND distributor_attribution_status='ASSIGNED'""",
            (customer_key[2:],),
        ).fetchall()
    result = []
    for row in rows:
        sale = _sale_info(conn, row["id"])
        if sale is None or sale["outstanding_amount_paisa"] is None:
            raise CollectivePaymentError(
                f"Invoice {row['id']} has no recorded balance. Stop and reconcile before recording payment."
            )
        if include_paid or int(sale["outstanding_amount_paisa"]) > 0:
            result.append(dict(sale))
    return result


def _normalise_allocations(invoice_allocations) -> list[dict]:
    if not isinstance(invoice_allocations, (list, tuple)) or not invoice_allocations:
        raise ValueError("Allocate the payment to at least one outstanding invoice.")
    if len(invoice_allocations) > 100:
        raise ValueError("One payment can be assigned to at most 100 invoices.")
    seen: set[str] = set()
    allocations = []
    for index, allocation in enumerate(invoice_allocations, 1):
        if not isinstance(allocation, dict):
            raise ValueError(f"Invoice allocation #{index} is invalid.")
        sale_id = _text(allocation.get("sale_id"), "Invoice", True, 80)
        if sale_id in seen:
            raise ValueError("The same invoice cannot appear twice in one payment.")
        seen.add(sale_id)
        amount_paisa = _positive_paisa(allocation.get("amount"), "Invoice payment amount")
        allocations.append({"sale_id": sale_id, "amount_paisa": amount_paisa})
    return sorted(allocations, key=lambda row: row["sale_id"])


def _validated_plan(conn: sqlite3.Connection, *, customer_key: str, total_paisa: int,
                    allocations: list[dict]) -> dict:
    checked = []
    assigned_total = 0
    for allocation in allocations:
        sale = _sale_info(conn, allocation["sale_id"])
        if sale is None or sale["status"] != "FINALIZED":
            raise ValueError("Selected invoice is no longer finalized.")
        if sale["distributor_attribution_status"] != "ASSIGNED":
            raise ValueError("Historical legacy invoices are read-only and cannot receive new payments.")
        if sale["outstanding_amount_paisa"] is None:
            raise CollectivePaymentError("Selected invoice has no recorded balance. Reconcile it before payment.")
        if _identity(sale) != customer_key:
            raise ValueError("All invoices on one receipt must belong to the same customer.")
        amount = int(allocation["amount_paisa"])
        outstanding = int(sale["outstanding_amount_paisa"])
        if amount > outstanding:
            raise ValueError(
                f"Payment for invoice {sale['invoice_number']} exceeds its outstanding amount "
                f"({format_pkr(outstanding)})."
            )
        checked.append({
            "sale_id": sale["id"],
            "invoice_number": sale["invoice_number"],
            "amount_paisa": amount,
            "outstanding_before_paisa": outstanding,
        })
        assigned_total += amount
    if assigned_total != total_paisa:
        raise ValueError(
            "Payment amount must equal the sum allocated to invoices; customer advances and unallocated balances are not supported."
        )
    return {"customer_key": customer_key, "total_paisa": total_paisa, "allocations": checked}


def preview_receipt(conn: sqlite3.Connection, *, customer_key: str, amount,
                    invoice_allocations) -> dict:
    """Validate a proposed receipt without modifying any database records."""
    _require_schema(conn)
    customer_key = _customer_key(customer_key)
    total = _positive_paisa(amount, "Payment amount")
    allocations = _normalise_allocations(invoice_allocations)
    return _validated_plan(conn, customer_key=customer_key, total_paisa=total, allocations=allocations)


def _request_fingerprint(*, customer_key: str, payment_date: str, amount_paisa: int,
                         payment_method: str, other_method_name: str, reference_number: str,
                         remarks: str, allocations: list[dict]) -> str:
    payload = {
        "customer_key": customer_key,
        "payment_date": payment_date,
        "amount_paisa": amount_paisa,
        "payment_method": payment_method,
        "other_method_name": other_method_name,
        "reference_number": reference_number,
        "remarks": remarks,
        "allocations": allocations,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(encoded.encode("utf-8")).hexdigest()


def _payment_result(conn: sqlite3.Connection, payment_id: str, *, already_recorded: bool = False) -> dict:
    payment = conn.execute(
        """SELECT id,payment_date,amount_paisa,payment_method,other_method_name,
                  reference_number,remarks,allocation_status,created_at
           FROM collective_customer_payments WHERE id=?""",
        (payment_id,),
    ).fetchone()
    if payment is None:
        raise CollectivePaymentError("The previously recorded payment could not be found.")
    allocations = [dict(row) for row in conn.execute(
        """SELECT a.sale_id,a.amount_allocated_paisa,s.invoice_number
           FROM collective_payment_invoice_allocations a
           JOIN sales s ON s.id=a.sale_id
           WHERE a.payment_id=? ORDER BY s.invoice_number""",
        (payment_id,),
    ).fetchall()]
    return {
        "payment_id": payment["id"],
        "payment_date": payment["payment_date"],
        "amount_paisa": int(payment["amount_paisa"]),
        "payment_method": payment["payment_method"],
        "allocation_status": payment["allocation_status"],
        "invoice_count": len(allocations),
        "allocations": allocations,
        "already_recorded": already_recorded,
    }


@contextmanager
def _receipt_transaction(conn: sqlite3.Connection, *, within_sale: bool):
    if within_sale:
        if not conn.in_transaction:
            raise RuntimeError("The opening receipt requires an active sale transaction.")
        yield
    else:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            yield


def post_payment(conn: sqlite3.Connection, *, customer_key: str, payment_date: str,
                 amount, payment_method: str, invoice_allocations,
                 reference_number: str = "", remarks: str = "",
                 other_method_name: str = "", idempotency_key: str | None = None,
                 _within_sale: bool = False) -> dict:
    """Atomically post a customer receipt and update collective invoice balances.

    Pass the same idempotency_key when retrying the same user submission. A
    repeated key with identical content returns the original receipt; reusing a
    key for different content is rejected. Invoice finalization can join the
    receipt to its own transaction so stock, sale and payment commit together.
    """
    _require_schema(conn)
    customer_key = _customer_key(customer_key)
    day = _payment_date(payment_date)
    total = _positive_paisa(amount, "Payment amount")
    method = _text(payment_method, "Payment method", True, 30).upper()
    if method not in PAYMENT_METHODS:
        raise ValueError("Choose a supported payment method.")
    other = _text(other_method_name, "Other payment method", size=100)
    if method == "OTHER" and not other:
        raise ValueError("Enter a name for the Other payment method.")
    if method != "OTHER":
        other = ""
    reference = _text(reference_number, "Payment reference", size=180)
    notes = _text(remarks, "Remarks", size=1000)
    allocations = _normalise_allocations(invoice_allocations)
    if sum(row["amount_paisa"] for row in allocations) != total:
        raise ValueError("Payment amount must equal the sum allocated to invoices; advances are not supported.")
    request_key = _text(idempotency_key or str(uuid.uuid4()), "Payment request ID", True, 128)
    fingerprint = _request_fingerprint(
        customer_key=customer_key, payment_date=day, amount_paisa=total,
        payment_method=method, other_method_name=other, reference_number=reference,
        remarks=notes, allocations=allocations,
    )
    now = _stamp()
    payment_id = str(uuid.uuid4())

    try:
        with _receipt_transaction(conn, within_sale=_within_sale):
            previous = conn.execute(
                "SELECT id,request_fingerprint,allocation_status FROM collective_customer_payments WHERE idempotency_key=?",
                (request_key,),
            ).fetchone()
            if previous:
                if previous["request_fingerprint"] != fingerprint:
                    raise ValueError("This payment request ID was already used for different payment details.")
                if previous["allocation_status"] != "ALLOCATED":
                    raise CollectivePaymentError("A prior payment request is incomplete. Do not retry automatically; inspect the ledger.")
                return _payment_result(conn, previous["id"], already_recorded=True)

            plan = _validated_plan(
                conn, customer_key=customer_key, total_paisa=total, allocations=allocations
            )
            conn.execute(
                """INSERT INTO collective_customer_payments
                   (id,idempotency_key,payment_date,amount_paisa,allocation_status,
                    payment_method,other_method_name,reference_number,remarks,
                    request_fingerprint,created_at)
                   VALUES(?,?,?,?, 'DRAFT', ?,?,?,?,?,?)""",
                (payment_id, request_key, day, total, method, other or None,
                 reference or None, notes or None, fingerprint, now),
            )
            for allocation in plan["allocations"]:
                conn.execute(
                    """INSERT INTO collective_payment_invoice_allocations
                       (id,payment_id,sale_id,amount_allocated_paisa,created_at)
                       VALUES(?,?,?,?,?)""",
                    (str(uuid.uuid4()), payment_id, allocation["sale_id"],
                     allocation["amount_paisa"], now),
                )
            conn.execute(
                "UPDATE collective_customer_payments SET allocation_status='ALLOCATED' WHERE id=?",
                (payment_id,),
            )
            payment = dict(conn.execute(
                "SELECT * FROM collective_customer_payments WHERE id=?", (payment_id,)
            ).fetchone())
            posted_allocations = [dict(row) for row in conn.execute(
                """SELECT a.sale_id,a.amount_allocated_paisa,s.invoice_number
                   FROM collective_payment_invoice_allocations a
                   JOIN sales s ON s.id=a.sale_id WHERE a.payment_id=? ORDER BY s.invoice_number""",
                (payment_id,),
            ).fetchall()]
            event = {"payment": payment, "allocations": posted_allocations}
            _emit(conn, "collective_customer_payments", payment_id, "INSERT", event, now)
            for allocation in posted_allocations:
                balance = dict(conn.execute(
                    """SELECT sale_id,net_receivable_paisa,amount_paid_paisa,
                              outstanding_amount_paisa,updated_at
                       FROM collective_invoice_balances WHERE sale_id=?""",
                    (allocation["sale_id"],),
                ).fetchone())
                _emit(conn, "collective_invoice_balances", allocation["sale_id"], "UPDATE", balance, now)
            conn.execute(
                """INSERT INTO activity_logs
                   (id,event_type,transaction_type,transaction_id,event_timestamp,details)
                   VALUES(?,?,?,?,?,?)""",
                (str(uuid.uuid4()), "COLLECTIVE_CUSTOMER_PAYMENT_RECORDED",
                 "COLLECTIVE_CUSTOMER_PAYMENT", payment_id, now,
                 json.dumps({"amount_paisa": total, "invoice_count": len(posted_allocations)}, sort_keys=True)),
            )
    except sqlite3.IntegrityError as exc:
        raise ValueError("Could not record customer payment: " + str(exc)) from exc

    return _payment_result(conn, payment_id)


def customer_payment_history(conn: sqlite3.Connection, customer_key: str, limit: int = 100) -> list[dict]:
    _require_schema(conn)
    invoices = customer_invoices(conn, customer_key, include_paid=True)
    invoice_ids = [row["id"] for row in invoices]
    if not invoice_ids:
        return []
    rows = []
    for start in range(0, len(invoice_ids), 300):
        chunk = invoice_ids[start:start + 300]
        marks = ",".join("?" for _ in chunk)
        rows.extend(conn.execute(
            f"""SELECT cp.id payment_id,cp.payment_date,cp.amount_paisa,
                       cp.payment_method,cp.reference_number,cp.allocation_status,
                       cp.created_at,a.sale_id,a.amount_allocated_paisa,s.invoice_number
                FROM collective_payment_invoice_allocations a
                JOIN collective_customer_payments cp ON cp.id=a.payment_id
                JOIN sales s ON s.id=a.sale_id
                WHERE a.sale_id IN ({marks}) AND cp.allocation_status='ALLOCATED'
                ORDER BY cp.created_at DESC,cp.id DESC,s.invoice_number""",
            [*chunk],
        ).fetchall())
    return [dict(row) for row in rows[:max(1, min(int(limit), 1000))]]


def payment_summary(conn: sqlite3.Connection, *, date_from: str = "", date_to: str = "") -> dict:
    _require_schema(conn)
    clauses = ["allocation_status='ALLOCATED'"]
    args: list[str] = []
    if date_from:
        clauses.append("payment_date>=?")
        args.append(_payment_date(date_from))
    if date_to:
        clauses.append("payment_date<=?")
        args.append(_payment_date(date_to))
    if date_from and date_to and date_from > date_to:
        raise ValueError("From date cannot be after To date.")
    row = conn.execute(
        "SELECT COUNT(*) receipt_count,COALESCE(SUM(amount_paisa),0) collected_paisa "
        "FROM collective_customer_payments WHERE " + " AND ".join(clauses), args
    ).fetchone()
    return {"receipt_count": int(row["receipt_count"]), "collected_paisa": int(row["collected_paisa"])}


def reconcile_customer_payments(conn: sqlite3.Connection) -> dict:
    """Read-only reconciliation of new collective receipts and assigned invoices."""
    _require_schema(conn)
    issues = []
    bad_payments = conn.execute(
        """SELECT cp.id,cp.amount_paisa,cp.allocation_status,
                  COALESCE(SUM(a.amount_allocated_paisa),0) allocated_paisa
           FROM collective_customer_payments cp
           LEFT JOIN collective_payment_invoice_allocations a ON a.payment_id=cp.id
           GROUP BY cp.id
           HAVING cp.allocation_status<>'ALLOCATED'
               OR COALESCE(SUM(a.amount_allocated_paisa),0)<>cp.amount_paisa"""
    ).fetchall()
    for row in bad_payments:
        issues.append({"type": "PAYMENT_TOTAL_MISMATCH", **dict(row)})

    bad_balances = conn.execute(
        """SELECT b.sale_id,b.amount_paid_paisa,b.outstanding_amount_paisa,
                  b.net_receivable_paisa,
                  COALESCE((SELECT SUM(a.amount_allocated_paisa)
                            FROM collective_payment_invoice_allocations a
                            JOIN collective_customer_payments cp ON cp.id=a.payment_id
                            WHERE a.sale_id=b.sale_id AND cp.allocation_status='ALLOCATED'),0) allocated_paisa
           FROM collective_invoice_balances b
           JOIN sales s ON s.id=b.sale_id
           WHERE s.distributor_attribution_status='ASSIGNED'
             AND (b.amount_paid_paisa<>
                    COALESCE((SELECT SUM(a.amount_allocated_paisa)
                              FROM collective_payment_invoice_allocations a
                              JOIN collective_customer_payments cp ON cp.id=a.payment_id
                              WHERE a.sale_id=b.sale_id AND cp.allocation_status='ALLOCATED'),0)
                  OR b.amount_paid_paisa+b.outstanding_amount_paisa<>b.net_receivable_paisa)"""
    ).fetchall()
    for row in bad_balances:
        issues.append({"type": "INVOICE_BALANCE_MISMATCH", **dict(row)})

    missing_balances = conn.execute(
        """SELECT s.id sale_id,s.invoice_number
           FROM sales s
           LEFT JOIN collective_invoice_balances b ON b.sale_id=s.id
           WHERE s.status='FINALIZED' AND s.distributor_attribution_status='ASSIGNED'
             AND b.sale_id IS NULL"""
    ).fetchall()
    for row in missing_balances:
        issues.append({"type": "MISSING_INVOICE_BALANCE", **dict(row)})

    invalid_targets = conn.execute(
        """SELECT a.id allocation_id,a.sale_id,s.status,s.distributor_attribution_status
           FROM collective_payment_invoice_allocations a
           JOIN sales s ON s.id=a.sale_id
           WHERE s.status<>'FINALIZED' OR s.distributor_attribution_status<>'ASSIGNED'"""
    ).fetchall()
    for row in invalid_targets:
        issues.append({"type": "INVALID_PAYMENT_TARGET", **dict(row)})

    return {
        "passed": not issues,
        "receipt_count": int(conn.execute("SELECT COUNT(*) FROM collective_customer_payments WHERE allocation_status='ALLOCATED'").fetchone()[0]),
        "allocation_count": int(conn.execute("SELECT COUNT(*) FROM collective_payment_invoice_allocations").fetchone()[0]),
        "issues": issues,
    }


def invoice_payment_balance(conn: sqlite3.Connection, sale_id: str) -> dict:
    """Return one assigned invoice's paid and outstanding values."""
    _require_schema(conn)
    sale = _sale_info(conn, _text(sale_id, "Invoice", True, 80))
    if sale is None or sale["status"] != "FINALIZED" or sale["distributor_attribution_status"] != "ASSIGNED":
        raise ValueError("Payment balance is available only for finalized assigned invoices.")
    if sale["outstanding_amount_paisa"] is None:
        raise CollectivePaymentError("Invoice balance is missing; reconcile before proceeding.")
    return {
        "sale_id": sale["id"],
        "invoice_number": sale["invoice_number"],
        "net_receivable_paisa": int(sale["net_receivable_paisa"]),
        "amount_paid_paisa": int(sale["amount_paid_paisa"]),
        "outstanding_amount_paisa": int(sale["outstanding_amount_paisa"]),
    }
