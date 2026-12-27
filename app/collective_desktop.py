"""Collective Edition desktop workspace — Phase 2.5A-1 payment foundation.

This is a separate development launcher for validated Collective Edition candidate databases.
It deliberately does not load v1.1 investor-based transaction screens.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import os
from pathlib import Path
import sqlite3
import tkinter as tk
from tkinter import ttk, filedialog, font
from . import shop_dialogs as messagebox
from . import shop_dialogs as simpledialog

from scripts.money import format_pkr, line_total_paisa
from .auth import has_shop_account, create_initial_account, authenticate
from .activity_retention import record_shop_session_event
from .business_profile import business_name, get_business_profile
from .collective_business_profile_ui import BusinessProfileDialog, ensure_business_profile
from .collective_inventory import (
    connect_collective, CollectiveDatabaseNotReady, CollectiveInventoryError,
    active_products, list_suppliers, add_supplier,
    receive_stock, recent_receipts, receipt_lines,
    inventory_snapshot, stock_position, post_stock_adjustment,
    adjustment_history, adjustment_totals,
)
from .collective_master import (
    list_products, save_product, list_motorcycle_models,
    product_model_labels, product_model_ids, save_motorcycle_model,
)
from .collective_contacts_ui import CollectiveContactsTab
from .collective_page_loader import PageSlot
from .collective_products_ui import ModelChecklist, ProductTable, QuickProductDialog, product_fields, product_intro
from .inventory_workspace_ui import CurrentStockTable, InventoryWorkspace, stock_table
from .date_picker import DatePickerField
from .collective_sales import (
    sale_products, sale_customers, sale_distributors, models_for_sale,
    checkout_paid_paisa, sale_date, preview_collective_sale, post_collective_sale, invoice_list,
    invoice_detail_summary,
)
from .collective_invoice_ui import AddDistributorDialog, METHODS, SALE_TYPES, build_draft, _columns, _field, _tip
from .collective_payments import CollectivePaymentError
from .invoice_pdf import render_collective_invoice
from .collective_payments_ui import CollectivePaymentsTab
from .collective_returns_ui import CollectiveReturnsTab
from .collective_expenses_ui import CollectiveExpensesTab
from .collective_dashboard import financial_snapshot as collective_financial_snapshot
from .collective_dashboard_ui import CUSTOM, DashboardFigures, PeriodBar
from .collective_data_management_ui import CollectiveDataManagementTab
from .collective_reports_ui import CollectiveReportsTab, CollectiveDashboardDetailsTab
from .collective_theme import BG, ACCENT, apply_collective_theme, CompactNotebook
from .page_scroll import ScrollPage
from .workspace_ui import Display, catalogue_notice, EMPTY, empty_table
from .runtime_paths import (
    ensure_collective_database,
    invoices_directory,
    RuntimePathError,
)


def _qty(value) -> str:
    return f"{Decimal(str(value)):,.3f}".rstrip("0").rstrip(".")




def _install_scrollable_page(page, padding=14):
    """Attach the shared universal scrolling surface to a desktop tab."""
    scroll_host = ScrollPage(page, padding=padding, background=BG)
    scroll_host.pack(fill="both", expand=True)
    # Keep the established page attributes available to existing navigation,
    # drill-down and smoke-test code while all scrolling is routed centrally.
    page.scroll_host = scroll_host
    page.canvas = scroll_host.canvas
    page.scrollbar = scroll_host.scrollbar
    page.hscrollbar = scroll_host.hscrollbar
    page.body = scroll_host.body
    page._body_window = scroll_host.window_id
    return scroll_host.body

def verify_candidate_foundation(conn: sqlite3.Connection) -> None:
    """Refuse to open a candidate unless its migration audit remains clean."""
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    if integrity != "ok":
        raise CollectiveDatabaseNotReady(f"Candidate integrity check failed: {integrity}")
    fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk_errors:
        raise CollectiveDatabaseNotReady(f"Candidate has {len(fk_errors)} foreign-key violation(s).")
    row = conn.execute(
        "SELECT COUNT(*) AS total, COALESCE(SUM(CASE WHEN passed=0 THEN 1 ELSE 0 END),0) AS failed FROM collective_migration_reconciliation"
    ).fetchone()
    if row is None or row["total"] != 28 or row["failed"] != 0:
        total = row["total"] if row else 0
        failed = row["failed"] if row else total
        raise CollectiveDatabaseNotReady(
            f"Migration reconciliation is not clean (checks={total}, failed={failed}); do not open this candidate."
        )


class CollectiveDashboard(ttk.Frame):
    """Period-based activity and current balances in one read-only view."""

    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self.current_period = {"date_from": None, "date_to": None}
        self.current_period_label = "This Month"
        self._active_period = "This Month"
        self._layout_job = None
        self._viewport_width = None
        body = _install_scrollable_page(self, padding=14)
        self.filters = PeriodBar(body, on_period=self._period_changed,
                                 on_custom=self.apply_custom_period, refresh=self.refresh)
        self.filters.pack(fill="x", pady=(0, 12))
        self.figures = DashboardFigures(body, self._open_detail)
        self.figures.pack(fill="x")
        self.metrics = self.figures.metrics
        self.canvas.bind("<Configure>", self._queue_layout, add="+")
        self.bind("<Destroy>", self._cancel_layout, add="+")
        self.refresh()

    def _queue_layout(self, event):
        if event.width != self._viewport_width:
            self._viewport_width = event.width
            self._cancel_layout()
            self._layout_job = self.after(60, self._layout)

    def _cancel_layout(self, event=None):
        if (event is None or event.widget is self) and self._layout_job is not None:
            self.after_cancel(self._layout_job)
            self._layout_job = None

    def _layout(self):
        self._layout_job = None
        width = self.canvas.winfo_width()
        if width <= 1:
            width = 1220  # Initial geometry before the application window maps.
        width = max(120, width - 28)
        self.filters.layout(width)
        self.figures.layout(width)

    @staticmethod
    def _preset_dates(period: str, today: date | None = None):
        today = today or date.today()
        if period == "All Time":
            return None, None
        if period == "This Month":
            return today.replace(day=1), today
        if period == "This Year":
            return today.replace(month=1, day=1), today
        if period == "This Week":
            return today - timedelta(days=today.weekday()), today
        if period == "Today":
            return today, today
        raise ValueError("Select a supported reporting period.")

    def _open_detail(self, key):
        self.app.open_dashboard_detail(key, period=self.current_period,
                                       period_label=self.current_period_label)

    def _period_changed(self, period):
        if period == CUSTOM:
            self.filters.show_dates()
            return
        if self.refresh(period=period):
            self.filters.close()

    def apply_custom_period(self):
        start_text = self.filters.start.get().strip()
        end_text = self.filters.end.get().strip()
        try:
            if not start_text or not end_text:
                raise ValueError("Enter both From and To dates.")
            start = date.fromisoformat(start_text)
            end = date.fromisoformat(end_text)
            if start.isoformat() != start_text or end.isoformat() != end_text:
                raise ValueError("Dates must use YYYY-MM-DD format.")
            if start > end:
                raise ValueError("The From date must be on or before the To date.")
        except ValueError as exc:
            messagebox.showwarning("Invalid reporting period", str(exc), parent=self)
            return
        if self.refresh(period=CUSTOM, dates=(start.isoformat(), end.isoformat())):
            self.filters.close()

    def refresh(self, *, period=None, dates=None):
        period = period or self._active_period
        if period == CUSTOM:
            start, end = dates or (self.current_period["date_from"], self.current_period["date_to"])
            bounds = {"date_from": start, "date_to": end}
        else:
            start, end = self._preset_dates(period)
            bounds = {"date_from": start.isoformat() if start else None,
                      "date_to": end.isoformat() if end else None}
        try:
            stock = inventory_snapshot(self.app.conn, include_details=False)
            financial = collective_financial_snapshot(self.app.conn, **bounds)
            values = {
                "total_invoiced": format_pkr(financial["total_invoiced_paisa"]),
                "gross_profit": format_pkr(financial["gross_profit_paisa"]),
                "expenses": format_pkr(financial["total_expenses_paisa"]),
                "net_profit": format_pkr(financial["net_business_profit_paisa"]),
                "stock_value": format_pkr(stock["collective_value_paisa"]),
                "purchase_received": format_pkr(financial["purchase_received_paisa"]),
                "purchase_returns": format_pkr(financial["purchase_returns_paisa"]),
                "sales_returns": (
                    format_pkr(financial["physical_returns_cost_paisa"]),
                    format_pkr(financial["credit_notes_issued_paisa"]),
                ),
                "outstanding": format_pkr(financial["customer_outstanding_paisa"]),
                "payments_received": format_pkr(financial["customer_payments_received_paisa"]),
                "available": _qty(stock["total_available_qty"]),
                "defective": _qty(stock["total_defective_qty"]),
                "products": str(stock["active_stock_product_count"]),
                "low": str(stock["low_stock_count"]),
                "invoices": str(financial["finalized_invoice_count"]),
                "customers": str(financial["customer_count"]),
                "distributors": str(financial["distributor_count"]),
            }
        except (sqlite3.Error, ValueError, CollectiveInventoryError) as exc:
            messagebox.showerror("Dashboard unavailable", str(exc), parent=self)
            return False
        start, end = bounds["date_from"], bounds["date_to"]
        self.current_period = bounds
        self._active_period = period
        self.current_period_label = f"{CUSTOM} ({start} to {end})" if period == CUSTOM else period
        self.filters.set_applied(period, start, end)
        self.figures.show(values, period, financial["net_business_profit_paisa"] < 0)
        self._cancel_layout()
        self._layout()
        return True


class CollectiveMasterTab(ttk.Frame):
    def __init__(self, master, app, kind: str, *, back_to_stock=None):
        super().__init__(master)
        if kind != "products":
            raise ValueError("Use the Distributors / Customers workspace for contact records.")
        self.app = app
        body = _install_scrollable_page(self, padding=14)
        self.current_id = None
        self.records = {}
        self.entries = {}
        heading = ttk.Frame(body)
        heading.pack(fill="x", pady=(0, 7))
        ttk.Label(heading, text="Products", style="Page.TLabel").pack(side="left")
        if back_to_stock is not None:
            ttk.Button(heading, text="Back to Current Stock", command=back_to_stock).pack(side="right")
        product_intro(body)
        form = ttk.LabelFrame(body, text="Product details", padding=10)
        form.pack(fill="x", pady=(0, 10))
        self.active = tk.BooleanVar(master=self, value=True)
        self.entries = product_fields(form, self.active)
        self.models = ModelChecklist(form, self.add_model)
        self.models.grid(row=1, column=0, sticky="ew", padx=5, pady=4)
        actions = ttk.Frame(form)
        actions.grid(row=2, column=0, sticky="ew", padx=5, pady=(5, 0))
        ttk.Button(actions, text="Save new product", style="Accent.TButton", command=self.save_new).pack(side="left", padx=(0, 7))
        ttk.Button(actions, text="Update selected", command=self.update).pack(side="left", padx=(0, 7))
        ttk.Button(actions, text="Clear form", command=self.clear).pack(side="left")
        searchrow = ttk.Frame(body)
        searchrow.pack(fill="x", pady=(0, 6))
        ttk.Label(searchrow, text="Find by code, product, unit or model").pack(side="left")
        self.search = ttk.Entry(searchrow)
        self.search.pack(side="left", fill="x", expand=True, padx=7)
        self.search.bind("<KeyRelease>", lambda _e: self.refresh())
        ttk.Button(searchrow, text="Refresh", command=self.refresh).pack(side="left")
        self.tree = ProductTable(body)
        self.columns = self.tree.columns
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.select)
        self.refresh()

    def refresh_models(self, selected=None, reveal=None):
        self.models.set_models(list_motorcycle_models(self.app.conn), selected, reveal)

    def add_model(self):
        make = simpledialog.askstring("Motorcycle type", "Manufacturer / make:", parent=self)
        if make is None:
            return
        model = simpledialog.askstring("Motorcycle type", "Model / type:", parent=self)
        if model is None:
            return
        year = simpledialog.askstring("Motorcycle type", "Year / variant (optional):", parent=self)
        if year is None:
            return
        try:
            selected = set(self.models.selected_ids())
            ident = save_motorcycle_model(self.app.conn, make=make, model=model, year=year)
            selected.add(ident)
            self.refresh_models(selected, reveal=ident)
        except (ValueError, sqlite3.Error) as exc:
            messagebox.showerror("Motorcycle type not saved", str(exc), parent=self)

    def refresh(self):
        query = self.search.get().strip()
        self.refresh_models()
        rows = list_products(self.app.conn, query)
        self.records = {r["id"]: dict(r) for r in rows}
        models = product_model_labels(self.app.conn, self.records)
        self.tree.set_rows([
            (ident, (row["sku"], row["product_name"], models[ident], row["unit_name"],
                     format_pkr(row["default_selling_price_paisa"]), _qty(row["minimum_stock_qty"]),
                     "Active" if row["is_active"] else "Inactive"))
            for ident, row in self.records.items()
        ], searching=bool(query), selected_id=self.current_id)

    def select(self, _event=None):
        selected = self.tree.selection()
        if not selected:
            return
        ident = selected[0]
        row = self.records.get(ident)
        if not row:
            return
        self.current_id = ident
        values = {
            "sku": row["sku"], "name": row["product_name"], "unit": row["unit_name"],
            "price": f"{row['default_selling_price_paisa']/100:.2f}", "minimum": str(row["minimum_stock_qty"]),
        }
        self.refresh_models(set(product_model_ids(self.app.conn, ident)))
        for key, entry in self.entries.items():
            entry.delete(0, tk.END)
            entry.insert(0, values.get(key, ""))
        self.active.set(bool(row["is_active"]))

    def clear(self):
        self.current_id = None
        for entry in self.entries.values():
            entry.delete(0, tk.END)
        self.active.set(True)
        self.models.clear()
        self.tree.selection_remove(self.tree.selection())

    def save_new(self):
        self._save(None)

    def update(self):
        if not self.current_id:
            messagebox.showinfo("Select a record", "Select a record before updating.", parent=self)
            return
        if self.current_id not in self.records:
            messagebox.showinfo("Product hidden by search",
                                "Clear the search to see the product you are editing.", parent=self)
            return
        self._save(self.current_id)

    def _save(self, row_id):
        values = {key: entry.get() for key, entry in self.entries.items()}
        try:
            save_product(self.app.conn, sku=values["sku"], name=values["name"], unit=values["unit"],
                         selling_price=values["price"], minimum_qty=values["minimum"] or "0",
                         active=self.active.get(), model_ids=self.models.selected_ids(), row_id=row_id)
        except (ValueError, sqlite3.Error) as exc:
            messagebox.showerror("Record not saved", str(exc), parent=self)
            return
        self.clear()
        self.refresh()
        self.app.refresh_all(already_refreshed=self)
        self.app.status.set("Product saved.")


class CollectiveIncomingTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        body = _install_scrollable_page(self, padding=14)
        self.lines = []
        self.product_map = {}
        self.supplier_map = {}
        ttk.Label(body, text="Receive Delivery", style="Page.TLabel").pack(anchor="w", pady=(0, 4))
        _tip(body, "Record a supplier delivery to add its quantities and purchase costs to stock.")
        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(0, 5))
        self.show_history = tk.BooleanVar(self, False)
        ttk.Checkbutton(bar, text="Show previously received invoices", variable=self.show_history,
                        command=self._toggle_history).pack(side="left")
        self.entry_panel = ttk.Frame(body)
        self.entry_panel.pack(fill="both", expand=True)
        head = ttk.LabelFrame(self.entry_panel, text="Purchase invoice details", padding=8)
        head.pack(fill="x", pady=(0, 8))
        _columns(head, 2)
        self.invoice = ttk.Entry(head, width=16)
        self.invoice_date = DatePickerField(head, initial=date.today().isoformat(), allow_clear=False)
        _field(head, "Factory invoice number", self.invoice,
               "Use the reference on the supplier's invoice to find this delivery later.", 0, 0)
        _field(head, "Invoice date", self.invoice_date,
               "Use the date printed on the supplier's invoice.", 0, 1)
        supplier_row = ttk.Frame(head)
        self.supplier = ttk.Combobox(supplier_row, state="readonly", width=16)
        self.supplier.pack(side="left", fill="x", expand=True)
        ttk.Button(supplier_row, text="Add supplier", command=self.add_supplier_dialog).pack(side="left", padx=(6, 0))
        _field(head, "Supplier (optional)", supplier_row, "Choose the factory or shop that sent the stock.", 3, 0)
        self.remarks = ttk.Entry(head, width=16)
        _field(head, "Notes (optional)", self.remarks, "Record anything useful about this delivery.", 3, 1)

        lines = ttk.LabelFrame(self.entry_panel, text="Stock items received", padding=8)
        lines.pack(fill="x", pady=(0, 8))
        _tip(lines, "Add each product from the delivery. Review the list before saving it to inventory.")
        fields = ttk.Frame(lines)
        fields.pack(fill="x")
        _columns(fields, 3)
        product_row = ttk.Frame(fields)
        self.product = ttk.Combobox(product_row, state="readonly", width=11)
        self.product.pack(side="left", fill="x", expand=True)
        ttk.Button(product_row, text="Add product", command=self.add_product_dialog).pack(side="left", padx=(6, 0))
        self.quantity = ttk.Entry(fields, width=10)
        self.unit_cost = ttk.Entry(fields, width=10)
        self.unit_cost.bind("<Return>", lambda _event: self.stage_line())
        _field(fields, "Product", product_row, "Choose a product by code or add a new one.", 0, 0)
        _field(fields, "Quantity received", self.quantity, "Use the product's unit, such as pieces or sets.", 0, 1)
        _field(fields, "Purchase cost per unit (PKR)", self.unit_cost, "Enter the amount paid for one unit.", 0, 2)
        actions = ttk.Frame(lines)
        actions.pack(fill="x")
        ttk.Button(actions, text="Add item to invoice", style="Accent.TButton", command=self.stage_line).pack(side="left", padx=(0, 6))
        ttk.Button(actions, text="Remove selected", command=self.remove_line).pack(side="left", padx=(0, 6))
        ttk.Button(actions, text="Clear items", command=self.clear_lines).pack(side="left")
        self.line_tree = stock_table(lines, (
            ("product", "Product", 310), ("qty", "Quantity", 90),
            ("cost", "Unit cost", 115), ("total", "Line total", 125),
        ), rows=3)

        self.history_panel = ttk.LabelFrame(body, text="Previously received invoices", padding=8)
        _tip(self.history_panel, "Select an invoice and open it to see its recorded products and purchase costs.")
        ttk.Button(self.history_panel, text="View selected invoice", command=self.show_receipt).pack(anchor="w")
        self.history = stock_table(self.history_panel, (
            ("invoice", "Invoice", 145), ("date", "Date", 105), ("supplier", "Supplier", 190),
            ("lines", "Items", 75), ("total", "Total cost", 120),
        ))
        self.history.bind("<Double-1>", self.show_receipt)

        footer = self.receipt_actions = ttk.Frame(self, padding=(12, 6))
        footer.pack(side="bottom", fill="x", before=self.scroll_host)
        self.total_var = tk.StringVar(self, "Invoice total: Rs. 0.00")
        ttk.Label(footer, textvariable=self.total_var, style="Section.TLabel").pack(side="left")
        ttk.Button(footer, text="Record delivery", style="Accent.TButton", command=self.post).pack(side="right")
        self.refresh()

    def add_product_dialog(self):
        ident = QuickProductDialog(self.winfo_toplevel(), self.app.conn).result
        if ident:
            self.refresh()
            self.product.set(next(label for label, key in self.product_map.items() if key == ident))
            self.app.refresh_all(already_refreshed=self)
            self.quantity.focus_set()
            self.app.status.set("Product added. Enter the quantity and cost for this delivery.")

    def _toggle_history(self):
        if self.show_history.get():
            self._refresh_history()
            self.entry_panel.pack_forget()
            self.receipt_actions.pack_forget()
            self.history_panel.pack(fill="both", expand=True)
        else:
            self.history_panel.pack_forget()
            self.entry_panel.pack(fill="both", expand=True)
            self.receipt_actions.pack(side="bottom", fill="x", before=self.scroll_host)
        self.scroll_host.refresh_geometry()
        self.canvas.yview_moveto(0)

    def add_supplier_dialog(self):
        name = simpledialog.askstring("Add factory / supplier", "Factory / supplier name:", parent=self)
        if name is None: return
        phone = simpledialog.askstring("Supplier mobile", "Phone (optional):", parent=self)
        if phone is None: return
        try:
            ident = add_supplier(self.app.conn, name=name, phone=phone)
            self.refresh()
            for label, value in self.supplier_map.items():
                if value == ident: self.supplier.set(label); break
        except (ValueError, sqlite3.Error) as exc:
            messagebox.showerror("Supplier not saved", str(exc), parent=self)

    def refresh(self):
        products = active_products(self.app.conn)
        old_product = self.product_map.get(self.product.get())
        self.product_map = {f"{r['sku']} — {r['product_name']} ({r['unit_name']})": r["id"] for r in products}
        self.product["values"] = list(self.product_map)
        self.product.set(next((label for label, ident in self.product_map.items() if ident == old_product),
                              next(iter(self.product_map), "")))
        old_supplier = self.supplier.get()
        suppliers = list_suppliers(self.app.conn)
        self.supplier_map = {"Unspecified supplier": None}
        self.supplier_map.update({f"{r['supplier_name']} [{r['id'][:8]}]": r["id"] for r in suppliers})
        self.supplier["values"] = list(self.supplier_map)
        self.supplier.set(old_supplier if old_supplier in self.supplier_map else "Unspecified supplier")
        if self.show_history.get():
            self._refresh_history()

    def _refresh_history(self):
        self.history.delete(*self.history.get_children())
        for row in recent_receipts(self.app.conn):
            self.history.insert("", "end", iid=row["id"], values=(row["supplier_invoice_number"], row["supplier_invoice_date"], row["supplier_name"], row["line_count"], format_pkr(row["total_paisa"])))

    def stage_line(self):
        try:
            product_id = self.product_map.get(self.product.get())
            if not product_id: raise ValueError("Select an active product.")
            qty = Decimal(self.quantity.get().strip())
            if not qty.is_finite() or qty <= 0 or qty.as_tuple().exponent < -3: raise ValueError("Quantity must be positive with up to 3 decimal places.")
            from .collective_inventory import _price
            cost = _price(self.unit_cost.get())
            total = line_total_paisa(qty, cost)
            self.lines.append({"product_id": product_id, "quantity": str(qty), "unit_cost": self.unit_cost.get().strip(), "unit_cost_paisa": cost, "line_total_paisa": total, "label": self.product.get()})
            self.quantity.delete(0, tk.END); self.unit_cost.delete(0, tk.END)
            self.render_lines()
        except (ValueError, ArithmeticError) as exc:
            messagebox.showwarning("Invalid stock line", str(exc), parent=self)

    def render_lines(self):
        for item in self.line_tree.get_children(): self.line_tree.delete(item)
        for i, line in enumerate(self.lines):
            self.line_tree.insert("", "end", iid=str(i), values=(line["label"], line["quantity"], format_pkr(line["unit_cost_paisa"]), format_pkr(line["line_total_paisa"])))
        self.total_var.set("Invoice total: " + format_pkr(sum(x["line_total_paisa"] for x in self.lines)))

    def remove_line(self):
        selected = self.line_tree.selection()
        if selected:
            del self.lines[int(selected[0])]
            self.render_lines()

    def clear_lines(self):
        self.lines = []
        self.render_lines()

    def post(self):
        if not self.lines:
            messagebox.showwarning("No stock lines", "Add at least one product line.", parent=self); return
        if not messagebox.askyesno("Confirm delivery", "Add these items and their purchase costs to inventory?", parent=self): return
        try:
            result = receive_stock(self.app.conn, invoice_number=self.invoice.get(), invoice_date=self.invoice_date.get(), supplier_id=self.supplier_map.get(self.supplier.get()), lines=self.lines, remarks=self.remarks.get())
        except (ValueError, sqlite3.Error) as exc:
            messagebox.showerror("Delivery not recorded", str(exc), parent=self); return
        messagebox.showinfo("Stock received", f"Factory invoice {result['invoice_number']} posted.\nLines: {result['line_count']}\nTotal: {format_pkr(result['total_paisa'])}", parent=self)
        self.invoice.delete(0, tk.END); self.invoice_date.delete(0, tk.END); self.invoice_date.insert(0, date.today().isoformat()); self.remarks.delete(0, tk.END); self.clear_lines()
        self.app.refresh_all()
        self.app.status.set("Delivery recorded: " + result["invoice_number"])

    def show_receipt(self, _event=None):
        selected = self.history.selection()
        if not selected: return
        rows = receipt_lines(self.app.conn, selected[0])
        body = "\n".join(f"{r['sku']} — {r['product_name']} | {_qty(r['quantity_received'])} × {format_pkr(r['purchase_price_per_unit_paisa'])} = {format_pkr(r['line_total_paisa'])}" for r in rows)
        messagebox.showinfo("Delivery details", body or "No lines.", parent=self)


class CollectiveInventoryTab(ttk.Frame):
    def __init__(self, master, app, open_product_editor):
        super().__init__(master)
        self.app = app
        body = _install_scrollable_page(self, padding=14)
        self.rows = {}
        ttk.Label(body, text="Current Stock", style="Page.TLabel").pack(anchor="w", pady=(0, 4))
        _tip(body, "Review what is available to sell, defective stock and what the available stock cost to buy.")
        search = ttk.Frame(body)
        search.pack(fill="x", pady=(0, 6))
        ttk.Label(search, text="Search by code or product").pack(side="left")
        self.add_product = ttk.Button(search, text="Add product", style="Accent.TButton", command=open_product_editor)
        self.add_product.pack(side="right", padx=(6, 0))
        ttk.Button(search, text="View selected stock batches", command=self.details).pack(side="right", padx=(6, 0))
        ttk.Button(search, text="Refresh", command=self.refresh).pack(side="right")
        self.query = ttk.Entry(search, width=12)
        self.query.pack(side="left", fill="x", expand=True, padx=7)
        self.query.bind("<KeyRelease>", lambda _e: self.refresh())
        self.tree = CurrentStockTable(body)
        self.tree.pack(fill="both", expand=True)
        self.tree.canvas.bind("<Double-1>", self.details)
        self.refresh()

    def refresh(self):
        try:
            term = self.query.get().strip().casefold()
            data = inventory_snapshot(self.app.conn)
            rows = {row["id"]: row for row in data["products"]
                    if not term or term in row["sku"].casefold() or term in row["product_name"].casefold()}
            models = product_model_labels(self.app.conn, rows)
        except (sqlite3.Error, ValueError, CollectiveInventoryError) as exc:
            messagebox.showerror("Inventory reconciliation failed", str(exc), parent=self)
            return
        selected = self.tree.selection()
        self.rows = rows
        records = []
        for ident, row in rows.items():
            status = "Low stock" if row["low_stock"] else ("Out of stock" if row["available_qty"] <= 0 else "In stock")
            records.append((ident, (
                row["sku"], row["product_name"], models[ident], row["unit_name"],
                _qty(row["available_qty"]), _qty(row["defective_qty"]), format_pkr(row["actual_purchase_cost_paisa"]), status,
            )))
        self.tree.set_rows(records, searching=bool(term), selected_id=selected[0] if selected else None)

    def details(self, _event=None):
        selected = self.tree.selection()
        if not selected: return
        row = self.rows.get(selected[0])
        if not row: return
        win = tk.Toplevel(self); win.title(f"Stock batch details — {row['sku']}"); win.geometry("850x430")
        ttk.Label(win, text=f"{row['sku']} — {row['product_name']}", font=("Segoe UI", 14, "bold")).pack(anchor="w", padx=12, pady=10)
        ttk.Label(win, text=f"Available: {_qty(row['available_qty'])} {row['unit_name']}   |   Defective: {_qty(row['defective_qty'])}   |   Actual Purchase Cost: {format_pkr(row['actual_purchase_cost_paisa'])}").pack(anchor="w", padx=12, pady=(0, 8))
        tree = ttk.Treeview(win, columns=("date", "type", "reference", "remaining", "cost", "value"), show="headings", height=12)
        for c, label, width in (("date", "Received", 190), ("type", "Batch type", 110), ("reference", "Source reference", 180), ("remaining", "Remaining quantity", 130), ("cost", "Unit cost", 130), ("value", "Remaining value", 140)):
            tree.heading(c, text=label); tree.column(c, width=width, anchor="w")
        tree.pack(fill="both", expand=True, padx=12, pady=8)
        for layer in row["layers"]:
            tree.insert("", "end", values=(layer["received_at"], layer["batch_type"], layer["source_reference"], _qty(layer["quantity"]), format_pkr(layer["unit_cost_paisa"]), format_pkr(layer["value_paisa"])))


class CollectiveAdjustmentsTab(ttk.Frame):
    REASONS = ("Physical stock count correction", "Missing / lost stock", "Damaged stock removed from sale", "Other (explain below)")

    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        body = _install_scrollable_page(self, padding=14)
        self.product_map = {}
        ttk.Label(body, text="Stock Adjustments", style="Page.TLabel").pack(anchor="w", pady=(0, 4))
        _tip(body, "Correct your stock count after an inventory check, loss or damage.")
        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(0, 7))
        self.history_open = tk.BooleanVar(self, False)
        ttk.Checkbutton(bar, text="Show adjustment history", variable=self.history_open,
                        command=self._toggle_history).pack(side="right")
        form = self.form = ttk.LabelFrame(body, text="Record a stock correction", padding=8)
        form.pack(fill="x", pady=(0, 8))
        _tip(form, "Record how much stock to add or remove and why. Removals use the cost of the oldest available stock.")
        fields = ttk.Frame(form)
        fields.pack(fill="x")
        _columns(fields, 2)
        self.product = ttk.Combobox(fields, state="readonly", width=18)
        self.movement = ttk.Combobox(fields, state="readonly", width=14,
                                     values=("Remove stock", "Add stock"))
        self.movement.set("Remove stock")
        self.quantity = ttk.Entry(fields, width=12)
        self.reason = ttk.Combobox(fields, state="readonly", values=self.REASONS, width=20)
        self.reason.set(self.REASONS[0])
        self.explanation = ttk.Entry(fields, width=18)
        _field(fields, "Product", self.product, "Choose the part whose stock count you want to correct.", 0, 0)
        _field(fields, "Adjustment", self.movement, "Add stock to increase the count. Remove stock to decrease it.", 0, 1)
        _field(fields, "Quantity to change", self.quantity, "Enter the difference, in the product's usual unit.", 3, 0)
        _field(fields, "Reason", self.reason, "Choose why the recorded count needs to change.", 3, 1)
        _field(fields, "Additional explanation", self.explanation, "Add detail if needed. Required for Other.", 6, 0, span=2)
        self.cost_row = ttk.Frame(fields)
        self.cost_row.columnconfigure(0, weight=1)
        self.cost = ttk.Entry(self.cost_row, width=12)
        _field(self.cost_row, "Actual Purchase Cost per unit (PKR)", self.cost,
               "Enter the verified cost per unit of stock you are adding.", 0, 0)
        self.position = tk.StringVar(self, "Select a product to see its current stock.")
        ttk.Label(form, textvariable=self.position, foreground=ACCENT, wraplength=670).pack(anchor="w", pady=6)
        self.product.bind("<<ComboboxSelected>>", lambda _e: self.refresh_position())
        self.movement.bind("<<ComboboxSelected>>", self._show_cost)
        self._show_cost()

        self.history_panel = ttk.LabelFrame(body, text="Adjustment history", padding=8)
        _tip(self.history_panel, "Find earlier stock corrections by product, reference or reason.")
        search_bar = ttk.Frame(self.history_panel)
        search_bar.pack(fill="x")
        search_bar.columnconfigure(0, weight=1)
        self.search = ttk.Entry(search_bar, width=20)
        _field(search_bar, "Search adjustments", self.search, "Leave blank to show recent adjustments.", 0, 0)
        self.search.bind("<Return>", lambda _e: self.refresh_history())
        ttk.Button(search_bar, text="Search", command=self.refresh_history).grid(row=1, column=1, padx=6)
        self.summary = tk.StringVar(self)
        ttk.Label(self.history_panel, textvariable=self.summary).pack(anchor="w", pady=(0, 5))
        self.tree = stock_table(self.history_panel, (
            ("date", "Date and time", 155), ("type", "Change", 100), ("sku", "SKU / Product Code", 150),
            ("product", "Product", 150), ("qty", "Quantity", 85), ("value", "Stock value change", 145),
            ("reason", "Reason", 170), ("ref", "Reference", 150),
        ))
        self.actions = ttk.Frame(self, padding=(12, 6))
        ttk.Button(self.actions, text="Record adjustment", style="Accent.TButton", command=self.post).pack(side="right")
        self.actions.pack(side="bottom", fill="x", before=self.scroll_host)
        self.refresh()

    def _show_cost(self, _event=None):
        if self.movement.get() == "Add stock":
            self.cost_row.grid(row=9, column=0, columnspan=2, sticky="ew")
        else:
            self.cost_row.grid_remove()

    def _toggle_history(self):
        if self.history_open.get():
            self.form.pack_forget()
            self.actions.pack_forget()
            self.history_panel.pack(fill="both", expand=True)
            self.refresh_history()
        else:
            self.history_panel.pack_forget()
            self.form.pack(fill="x", pady=(0, 8))
            self.actions.pack(side="bottom", fill="x", before=self.scroll_host)
        self.scroll_host.refresh_geometry()
        self.canvas.yview_moveto(0)

    def refresh(self):
        old = self.product_map.get(self.product.get()) if hasattr(self, "product") else None
        rows = active_products(self.app.conn)
        self.product_map = {f"{r['sku']} — {r['product_name']} ({r['unit_name']})": r["id"] for r in rows}
        self.product["values"] = list(self.product_map)
        label = next((k for k, v in self.product_map.items() if v == old), next(iter(self.product_map), ""))
        self.product.set(label)
        self.refresh_position()
        if self.history_open.get():
            self.refresh_history()

    def refresh_position(self):
        ident = self.product_map.get(self.product.get())
        if not ident: self.position.set("Select an active product."); return
        try:
            row = stock_position(self.app.conn, ident)
            self.position.set(f"Available: {_qty(row['available_qty'])} {row['unit_name']}  |  Defective: {_qty(row['defective_qty'])}  |  Actual Purchase Cost: {format_pkr(row['actual_purchase_cost_paisa'])}")
        except (ValueError, sqlite3.Error, CollectiveInventoryError) as exc:
            self.position.set("Stock verification failed: " + str(exc))

    def post(self):
        product_id = self.product_map.get(self.product.get())
        if not product_id:
            messagebox.showwarning("Select product", "Select an active product.", parent=self); return
        reason = self.reason.get()
        detail = self.explanation.get().strip()
        if reason not in self.REASONS or (reason.startswith("Other") and not detail):
            messagebox.showwarning("Reason required", "Select a valid reason and explain Other adjustments.", parent=self); return
        reason_text = ("Other" if reason.startswith("Other") else reason) + ((": " + detail) if detail else "")
        movement = {"Add stock": "INCREASE", "Remove stock": "DECREASE"}[self.movement.get()]
        cost = self.cost.get().strip() if movement == "INCREASE" else None
        if not messagebox.askyesno("Confirm permanent stock adjustment", f"{self.movement.get()}: {self.quantity.get().strip()} unit(s) of {self.product.get()}?\nReason: {reason_text}\n\nThis transaction is permanent.", parent=self): return
        try:
            result = post_stock_adjustment(self.app.conn, product_id=product_id, adjustment_type=movement, quantity=self.quantity.get(), reason=reason_text, unit_cost=cost)
        except (ValueError, sqlite3.Error, CollectiveInventoryError) as exc:
            messagebox.showerror("Stock adjustment not posted", str(exc), parent=self); return
        for entry in (self.quantity, self.cost, self.explanation):
            entry.delete(0, tk.END)
        self.app.refresh_all()
        messagebox.showinfo("Stock adjustment recorded", f"{movement}: {result['quantity']}\nAvailable: {result['before_qty']} → {result['after_qty']}\nStock value change: {format_pkr(result['signed_stock_value_paisa'])}", parent=self)

    def refresh_history(self):
        try:
            results = adjustment_history(self.app.conn, search=self.search.get())
            counts = adjustment_totals(self.app.conn)
            self.summary.set(f"All-time adjustments: {counts['adjustment_count']}  |  Increased: {_qty(counts['increased_qty'])}  |  Decreased: {_qty(counts['decreased_qty'])}")
            for item in self.tree.get_children(): self.tree.delete(item)
            for row in results:
                qty = Decimal(str(row["quantity"]))
                value = line_total_paisa(qty, int(row["unit_cost_paisa"])) if row["adjustment_type"] == "INCREASE" else -int(row["consumed_cost_paisa"])
                self.tree.insert("", "end", values=(row["adjustment_timestamp"], "Stock added" if row["adjustment_type"] == "INCREASE" else "Stock removed", row["sku"], row["product_name"], _qty(qty), format_pkr(value), row["reason"], row["id"]))
        except (ValueError, sqlite3.Error) as exc:
            self.summary.set("Adjustment history unavailable: " + str(exc))


class CollectiveSalesTab(ttk.Frame):
    """Single-workspace collective sales and invoice finalization screen."""
    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self.items = []
        self.customer_map = {}
        self.distributor_map = {}
        self.product_map = {}
        self.model_map = {}
        self.records = {}

        toolbar = ttk.Frame(self, padding=(12, 8))
        toolbar.pack(side="top", fill="x")
        self.workspace_buttons = {}
        for key, title in (("create", "New invoice"), ("history", "Invoice history"),
                           ("payments", "Customer Payment"), ("expenses", "Expenses")):
            button = ttk.Button(toolbar, text=title,
                                command=lambda choice=key: self.select_workspace(choice))
            button.pack(side="left", padx=(0, 6))
            self.workspace_buttons[key] = button

        self.actions = ttk.Frame(self, padding=(12, 6))
        self.draft_total = tk.StringVar(self, "Draft: Rs. 0.00")
        ttk.Label(self.actions, textvariable=self.draft_total, foreground=ACCENT,
                  style="Section.TLabel").pack(side="left")
        self.next_button = ttk.Button(self.actions, style="Accent.TButton", command=self.advance)
        self.next_button.pack(side="right")
        self.back_button = ttk.Button(self.actions, text="Back", command=lambda: self.go_to_step(self.step - 1))
        self.back_button.pack(side="right", padx=(0, 6))

        self.scroll_host = ScrollPage(self, padding=12, background=BG)
        self.canvas = self.scroll_host.canvas
        self.scrollbar = self.scroll_host.scrollbar
        self.hscrollbar = self.scroll_host.hscrollbar
        self.body = self.scroll_host.body
        self.window_id = self.scroll_host.window_id

        self.workspaces = {key: ttk.Frame(self.body) for key in ("create", "history")}
        self.workspaces.update(payments=None, expenses=None)
        self._pending_refresh = {"payments", "expenses"}
        self.step = 0
        self._finalizing = False
        build_draft(self, self.workspaces["create"])
        self.go_to_step(0, validate=False)
        history_panel = self.workspaces["history"]
        ttk.Label(history_panel, text="Invoice history", style="Page.TLabel").pack(anchor="w", pady=(0, 4))

        financial_box = ttk.LabelFrame(history_panel, text="Invoice Financial Position", padding=9)
        financial_box.pack(fill="x", pady=(0, 9))
        self.collective_financial_summary = tk.StringVar(
            value="Invoices: 0 · Invoice total: Rs. 0.00 · Paid: Rs. 0.00 · Outstanding: Rs. 0.00"
        )
        ttk.Label(financial_box, textvariable=self.collective_financial_summary,
                  font=("Segoe UI", 10, "bold"), foreground=ACCENT, wraplength=760).pack(anchor="w", pady=2)

        history_box = ttk.LabelFrame(history_panel, text="Recorded invoices", padding=8)
        history_box.pack(fill="x", expand=False, pady=(0, 8))
        history_columns = ("invoice", "date", "customer", "distributor", "total", "paid", "outstanding", "status")
        history_wrap = ttk.Frame(history_box)
        history_wrap.pack(fill="both", expand=True)
        # The Treeview must be created with its actual geometry parent. Creating
        # it under history_box and later packing it "in" history_wrap can leave
        # the wrapper frame stacked over the table on Windows.
        self.history = ttk.Treeview(history_wrap, columns=history_columns, show="headings", height=6, selectmode="browse")
        history_labels = ("Invoice", "Actual sale date", "Customer", "Sold By", "Invoice total (PKR)", "Paid (PKR)", "Outstanding (PKR)", "Status")
        history_widths = (125, 115, 185, 185, 125, 115, 125, 95)
        for key, label, width in zip(history_columns, history_labels, history_widths):
            self.history.heading(key, text=label)
            self.history.column(key, width=width, minwidth=75, anchor="w")
        self.history.pack(side="left", fill="both", expand=True)
        vscroll = ttk.Scrollbar(history_wrap, orient="vertical", command=self.history.yview)
        hscroll = ttk.Scrollbar(history_box, orient="horizontal", command=self.history.xview)
        self.history.configure(yscrollcommand=vscroll.set, xscrollcommand=hscroll.set)
        vscroll.pack(side="right", fill="y")
        hscroll.pack(fill="x")
        history_actions = ttk.Frame(history_box)
        history_actions.pack(fill="x", pady=(7, 0))
        ttk.Button(history_actions, text="Invoice details", command=self.show_selected).pack(side="left")
        ttk.Button(history_actions, text="Print selected A4 PDF", command=lambda: self.print_selected("A4")).pack(side="left", padx=6)
        ttk.Button(history_actions, text="Print selected 80mm PDF", command=lambda: self.print_selected("THERMAL_80MM")).pack(side="left")
        ttk.Button(history_actions, text="Refresh", command=self.refresh).pack(side="right")

        self.history.bind("<Double-1>", lambda _e: self.show_selected())
        self.select_workspace("create")
        self.refresh()

    def select_workspace(self, key):
        """Switch views while retaining invoice, receipt and expense drafts."""
        if key not in self.workspaces:
            raise ValueError("Unknown sales workspace")
        for panel in self.workspaces.values():
            if panel is not None:
                panel.pack_forget()
        self.actions.pack_forget()
        self.scroll_host.pack_forget()
        self.active_workspace = key
        for name, button in self.workspace_buttons.items():
            button.configure(style="WorkspaceActive.TButton" if name == key else "Workspace.TButton")
        if key in ("payments", "expenses"):
            panel = self.workspaces[key]
            if panel is None:
                if key == "payments":
                    panel = CollectivePaymentsTab(self, self.app)
                else:
                    panel = CollectiveExpensesTab(self, self.app)
                self.workspaces[key] = panel
            elif key in self._pending_refresh:
                panel.refresh()
            self._pending_refresh.discard(key)
            panel.pack(fill="both", expand=True)
            return
        if key == "create":
            self.actions.pack(side="bottom", fill="x")
        self.scroll_host.pack(fill="both", expand=True)
        self.workspaces[key].pack(fill="both", expand=True)
        self.scroll_host.refresh_geometry()
        self.canvas.yview_moveto(0)

    def parties(self):
        distributor_id = self.distributor_map.get(self.distributor.get())
        if not distributor_id:
            raise ValueError("Select or add a distributor in Sold By.")
        if not (self.customer_name.get().strip() or self.customer_shop.get().strip()):
            raise ValueError("Enter a customer name or shop, or select a saved customer.")
        try:
            sale_date(self.sale_date.get())
        except ValueError as exc:
            raise ValueError("Enter a valid actual sale date in YYYY-MM-DD format.") from exc
        return distributor_id, self.customer_map.get(self.customer.get())

    def go_to_step(self, index, *, validate=True):
        if validate and index > self.step:
            try:
                self.parties()
                if index == 2 and not self.items:
                    raise ValueError("Add at least one product before reviewing the invoice.")
            except ValueError as exc:
                messagebox.showwarning("Complete the invoice details", str(exc), parent=self)
                return
        self.step = index
        self.step_title.set(("Create invoice", "Add products", "Review & payment")[index])
        for i, (panel, button) in enumerate(zip(self.steps, self.step_buttons)):
            panel.pack_forget()
            button.configure(style="WorkspaceActive.TButton" if i == index else "Workspace.TButton")
        self.steps[index].pack(fill="both", expand=True)
        self.back_button.configure(state="normal" if index else "disabled")
        self.next_button.configure(text=("Next: Products", "Review & payment", "Finalize invoice")[index])
        ui = getattr(self.app, "display_ui", None)
        if ui and ui.urdu:
            ui.walk(self.next_button.master)
            ui.walk(self.steps[0].master)
        self.show_preview()
        self.scroll_host.refresh_geometry()
        self.canvas.yview_moveto(0)

    def advance(self):
        if self.step == 2:
            self.finalize()
        else:
            self.go_to_step(self.step + 1)

    def open_inventory(self):
        inventory = self.app.inventory
        inventory.when_open(lambda view: view.select_workspace("products" if self.catalogue_empty else "stock"))
        self.app.tabs.select(inventory)

    def refresh_distributors(self, preferred=None):
        previous = self.distributor.get()
        self.distributor_map = {}
        for row in sale_distributors(self.app.conn):
            label = f"{row['distributor_name']} — {row['mobile_number']}"
            choice = label
            duplicate = 1
            while choice in self.distributor_map:
                duplicate += 1
                choice = f"{label} ({duplicate})"
            self.distributor_map[choice] = row["id"]
        self.distributor["values"] = list(self.distributor_map)
        selected = next((label for label, ident in self.distributor_map.items() if ident == preferred), "")
        # Sold By is an explicit choice on each draft.
        self.distributor.set(selected or (previous if previous in self.distributor_map else ""))

    def add_distributor(self):
        dialog = AddDistributorDialog(self, self.app.conn)
        if dialog.result:
            self.refresh_distributors(preferred=dialog.result)
            self.app.refresh_all(already_refreshed=self)
            self.app.status.set("Distributor saved and selected in Sold By.")

    def payment_changed(self, _event=None):
        if self.payment_status.get() == "Pending":
            self.receipt_fields.pack_forget()
        else:
            self.receipt_fields.pack(fill="x")
        if self.payment_status.get() == "Partially paid":
            self.amount_field.grid()
        else:
            self.amount_field.grid_remove()
        if self.payment_method.get() == "Other":
            self.other_field.grid()
        else:
            self.other_field.grid_remove()
        self.show_preview()

    def _set_combo(self, widget, mapping, rows, label_key):
        previous = widget.get()
        mapping.clear()
        mapping.update(rows)
        widget["values"] = list(mapping)
        widget.set(previous if previous in mapping else (next(iter(mapping), "")))

    def refresh(self):
        try:
            customer_rows = sale_customers(self.app.conn)
            self._set_combo(self.customer, self.customer_map,
                [("Quick / new customer", None)] + [
                    (f"{r['shop_name'] or r['customer_name']} — {r['customer_name']}", r["id"])
                    for r in customer_rows
                ], "")
            self.refresh_distributors()
            previous_product = self.product_map.get(self.product.get())
            prices = (self.unit_price.get(), self.discounted_price.get())
            product_rows = sale_products(self.app.conn)
            self.products = {r["id"]: dict(r) for r in product_rows}
            notice = catalogue_notice(self.app.conn, product_rows)
            self.catalogue_empty = notice == EMPTY
            if notice:
                self.notice_label.configure(text=notice)
                if hasattr(self.app,"display_ui"): self.app.display_ui.update(self.notice_label)
                self.stock_notice.pack(fill="x", before=self.product_line, pady=(0, 8))
                self.product_tip.pack_forget()
            else:
                self.stock_notice.pack_forget()
                self.product_tip.pack(fill="x", before=self.product_line, pady=(0, 7))
            self.stage_button.configure(state="normal" if product_rows else "disabled")
            self.product.configure(state="readonly" if product_rows else "disabled")
            self._set_combo(self.product, self.product_map, [
                (f"{r['sku']} — {r['product_name']} (available {_qty(r['available_qty'])})", r["id"])
                for r in product_rows
            ], "")
            current_label = next((label for label, ident in self.product_map.items()
                                  if ident == previous_product), None)
            if current_label is not None:
                self.product.set(current_label)
            self.on_product()
            if current_label is not None and prices[0]:
                for field, value in zip((self.unit_price, self.discounted_price), prices):
                    field.delete(0, tk.END)
                    field.insert(0, value)
                self.update_discount_preview()
            self._pending_refresh.update(("payments", "expenses"))
            if self.active_workspace in self._pending_refresh:
                self.workspaces[self.active_workspace].refresh()
                self._pending_refresh.discard(self.active_workspace)
            for item in self.history.get_children():
                self.history.delete(item)
            rows = invoice_list(self.app.conn, limit=1000)
            collective_rows = [
                row for row in rows
                if row["distributor_attribution_status"] == "ASSIGNED"
                and row["distributor_id"] is not None
            ]
            unclassified_rows = [
                row for row in rows
                if not (
                    row["distributor_attribution_status"] == "ASSIGNED"
                    and row["distributor_id"] is not None
                )
                and not (
                    row["distributor_attribution_status"] == "LEGACY_UNASSIGNED"
                    and row["distributor_id"] is None
                )
            ]
            for row in collective_rows:
                self.history.insert("", "end", iid=row["id"], values=(
                    row["invoice_number"], row["actual_sale_date"], row["customer"], row["distributor"],
                    format_pkr(row["grand_total_paisa"]), format_pkr(row["paid_paisa"]),
                    format_pkr(row["outstanding_paisa"]), row["status"],
                ))

            empty_table(self.history, not collective_rows, "No invoices recorded yet.")
            def _financial_line(title, records):
                invoice_total = sum(int(row["grand_total_paisa"] or 0) for row in records)
                paid_total = sum(int(row["paid_paisa"] or 0) for row in records)
                outstanding_total = sum(int(row["outstanding_paisa"] or 0) for row in records)
                return (
                    f"{title}: {len(records)} invoice(s)  |  "
                    f"Invoice total: {format_pkr(invoice_total)}  |  "
                    f"Paid: {format_pkr(paid_total)}  |  "
                    f"Outstanding: {format_pkr(outstanding_total)}"
                )

            self.collective_financial_summary.set(
                _financial_line("Invoices", collective_rows)
            )
            if unclassified_rows:
                self.app.status.set(
                    f"Warning: {len(unclassified_rows)} finalized invoice(s) have "
                    "inconsistent distributor attribution."
                )

            elif not self.distributor_map:
                self.app.status.set("Register at least one active distributor before creating a new invoice.")
        except (
            sqlite3.Error, ValueError, CollectiveInventoryError,
            CollectiveDatabaseNotReady,
        ) as exc:
            self.app.status.set(f"Sales screen refresh warning: {exc}")

    def choose_customer(self, _event=None):
        ident = self.customer_map.get(self.customer.get())
        self.save_customer_box.configure(state="normal" if ident is None else "disabled")
        if ident is None:
            for entry in (self.customer_name, self.customer_shop, self.customer_phone, self.customer_address):
                entry.delete(0, tk.END)
            self.save_customer.set(False)
            return
        row = next((r for r in sale_customers(self.app.conn) if r["id"] == ident), None)
        if row is None:
            return
        for entry, value in zip(
            (self.customer_name, self.customer_shop, self.customer_phone, self.customer_address),
            (row["customer_name"], row["shop_name"], row["phone_number"], row["address"]),
        ):
            entry.delete(0, tk.END)
            entry.insert(0, value or "")
        self.save_customer.set(False)

    def on_product(self, _event=None):
        product_id = self.product_map.get(self.product.get())
        self.model_map.clear()
        if not product_id:
            self.model["values"] = []
            self.model.set("")
            self.unit_price.delete(0, tk.END)
            self.discounted_price.delete(0, tk.END)
            return
        values = [("Not specified", None)]
        for row in models_for_sale(self.app.conn, product_id):
            label = " ".join(x for x in (row["make_name"], row["model_name"]) if x)
            if row["model_year"]:
                label += f" ({row['model_year']})"
            values.append((label, row["id"]))
        self._set_combo(self.model, self.model_map, values, "")
        price = format(Decimal(int(self.products[product_id]["default_selling_price_paisa"])) / Decimal("100"), ".2f")
        self.unit_price.delete(0, tk.END)
        self.unit_price.insert(0, price)
        self.discounted_price.delete(0, tk.END)
        self.discounted_price.insert(0, price)
        self.update_discount_preview()

    def _unit_price_changed(self):
        self.discounted_price.delete(0, tk.END)
        self.discounted_price.insert(0, self.unit_price.get())
        self.update_discount_preview()

    def update_discount_preview(self):
        product_id = self.product_map.get(self.product.get())
        if not product_id:
            self.discount_preview.set("Select a product.")
            return
        if not self.quantity.get().strip():
            self.discount_preview.set("Enter the quantity to see the line total.")
            return
        try:
            one = [{"product_id": product_id, "quantity": self.quantity.get(),
                    "unit_price": self.unit_price.get(), "discounted_price": self.discounted_price.get()}]
            preview = preview_collective_sale(one)
            discount = preview["item_discount_total_paisa"]
            self.discount_preview.set(
                f"Total line discount: {format_pkr(discount)}  |  "
                f"Discounted line total: {format_pkr(preview['taxable_amount_paisa'])}"
            )
        except ValueError:
            self.discount_preview.set("Enter a valid quantity, regular price and final discounted unit price.")

    def stage_item(self):
        try:
            product_id = self.product_map.get(self.product.get())
            if not product_id:
                raise ValueError("Select a registered product with available stock.")
            model_id = self.model_map.get(self.model.get())
            line = {
                "product_id": product_id,
                "model_id": model_id,
                "quantity": self.quantity.get().strip(),
                "unit_price": self.unit_price.get().strip(),
                "discounted_price": self.discounted_price.get().strip() or self.unit_price.get().strip(),
            }
            preview_collective_sale([*self.items, line])
            product = self.products[product_id]
            staged = sum(Decimal(item["quantity"]) for item in self.items if item["product_id"] == product_id)
            if staged + Decimal(line["quantity"]) > Decimal(str(product["available_qty"])):
                raise ValueError(f"Only {_qty(product['available_qty'])} units are available, including items already added.")
            model_label = self.model.get() or "Not specified"
            self.items.append({**line,
                "label": f"{product['sku']} — {product['product_name']}",
                "bike": model_label,
            })
            self.quantity.delete(0, tk.END)
            self.render_items()
            self.show_preview()
        except (ValueError, InvalidOperation) as exc:
            messagebox.showwarning("Invalid product line", str(exc), parent=self)

    def render_items(self):
        self.item_tree.delete(*self.item_tree.get_children())
        for index, line in enumerate(self.items):
            preview = preview_collective_sale([line])
            self.item_tree.insert("", "end", iid=str(index), values=(
                line["label"], line["bike"], line["quantity"],
                format_pkr(int(Decimal(line["unit_price"]) * 100)),
                format_pkr(preview["item_discount_total_paisa"]),
                format_pkr(preview["taxable_amount_paisa"]),
            ))

    def remove_item(self):
        selected = self.item_tree.selection()
        if not selected:
            return
        del self.items[int(selected[0])]
        self.render_items()
        self.show_preview()

    def clear_items(self):
        self.items.clear()
        self.render_items()
        self.show_preview()

    def show_preview(self):
        bill_to = self.customer_shop.get().strip() or self.customer_name.get().strip()
        self.review_parties.set(f"Bill to: {bill_to or '—'}   ·   Sold By: {self.distributor.get() or '—'}")
        if not self.items:
            self.draft_total.set("Draft: Rs. 0.00")
            self.total_preview.set("Add at least one product to calculate invoice totals.")
            self.payment_preview.set("")
            return
        try:
            totals = preview_collective_sale(self.items, self.invoice_discount.get(), self.tax.get())
        except ValueError as exc:
            self.draft_total.set("Draft: check totals")
            self.total_preview.set(str(exc))
            self.payment_preview.set("")
            return
        total = totals["grand_total_paisa"]
        self.draft_total.set(f"Draft: {format_pkr(total)}")
        self.total_preview.set(
            f"{len(self.items)} product line(s)   ·   Subtotal {format_pkr(totals['subtotal_paisa'])}   ·   "
            f"Product discounts {format_pkr(totals['item_discount_total_paisa'])}   ·   "
            f"Invoice discount {format_pkr(totals['invoice_discount_total_paisa'])}   ·   "
            f"Tax {format_pkr(totals['tax_amount_paisa'])}"
        )
        try:
            paid = checkout_paid_paisa(total, self.payment_status.get(), self.amount_paid.get())
        except ValueError as exc:
            self.payment_preview.set(str(exc))
            return
        self.payment_preview.set(
            f"Invoice total: {format_pkr(total)}   ·   Amount paid: {format_pkr(paid)}   ·   "
            f"Amount pending: {format_pkr(total - paid)}"
        )

    def finalize(self):
        if self._finalizing:
            return
        self._finalizing = True
        try:
            self._confirm_invoice()
        finally:
            self._finalizing = False

    def _confirm_invoice(self):
        status = self.payment_status.get()
        try:
            distributor_id, customer_id = self.parties()
            totals = preview_collective_sale(self.items, self.invoice_discount.get(), self.tax.get())
            total = totals["grand_total_paisa"]
            paid = checkout_paid_paisa(total, status, self.amount_paid.get())
            method = METHODS[self.payment_method.get()]
            day = self.payment_date.get().strip()
            if paid:
                try:
                    if date.fromisoformat(day).isoformat() != day:
                        raise ValueError
                except ValueError as exc:
                    raise ValueError("Enter a valid payment date in YYYY-MM-DD format.") from exc
                if method == "OTHER" and not self.other_method.get().strip():
                    raise ValueError("Enter a name for the Other payment method.")
        except (ValueError, KeyError) as exc:
            messagebox.showwarning("Check invoice details", str(exc), parent=self)
            return
        bill_to = self.customer_shop.get().strip() or self.customer_name.get().strip()
        confirmed = messagebox.askyesno(
            "Finalize invoice",
            f"Customer: {bill_to}\nSold By: {self.distributor.get()}\n"
            f"Product lines: {len(self.items)}\nInvoice total: {format_pkr(total)}\n"
            f"Amount paid: {format_pkr(paid)}\nAmount pending: {format_pkr(total - paid)}\n\n"
            "Finalize the invoice and deduct the sold stock?",
            parent=self,
        )
        if not confirmed:
            return
        try:
            result = post_collective_sale(
                self.app.conn,
                sale_type=SALE_TYPES[self.sale_type.get()],
                actual_sale_date=self.sale_date.get(),
                lines=self.items,
                distributor_id=distributor_id,
                customer_id=customer_id,
                customer_name=self.customer_name.get(),
                customer_shop=self.customer_shop.get(),
                customer_phone=self.customer_phone.get(),
                customer_address=self.customer_address.get(),
                save_customer=self.save_customer.get(),
                invoice_discount=self.invoice_discount.get(),
                tax_percentage=self.tax.get(),
                remarks=self.remarks.get(),
                payment_status=status,
                amount_paid=self.amount_paid.get(),
                payment_date=day,
                payment_method=method,
                other_method_name=self.other_method.get(),
            )
        except (ValueError, sqlite3.Error, CollectiveInventoryError, CollectiveDatabaseNotReady,
                CollectivePaymentError, KeyError) as exc:
            messagebox.showerror("Invoice not finalized", str(exc), parent=self)
            return

        self.items.clear()
        self.render_items()
        self.invoice_discount.delete(0, tk.END)
        self.invoice_discount.insert(0, "0")
        self.remarks.delete(0, tk.END)
        self.save_customer.set(False)
        self.distributor.set("")
        self.payment_status.set("Pending")
        self.amount_paid.delete(0, tk.END)
        self.other_method.delete(0, tk.END)
        self.payment_method.set("Cash")
        self.payment_date.delete(0, tk.END)
        self.payment_date.insert(0, date.today().isoformat())
        self.payment_changed()
        self.go_to_step(0, validate=False)
        self.app.refresh_all()
        self.app.status.set(f"Invoice {result['invoice_number']} finalized")
        if messagebox.askyesno(
            "Invoice finalized",
            f"{result['invoice_number']} saved.\n"
            f"Invoice total: {format_pkr(result['grand_total_paisa'])}\n"
            f"Amount paid: {format_pkr(result['paid_paisa'])}\n"
            f"Amount pending: {format_pkr(result['outstanding_paisa'])}\n\n"
            "Create an A4 invoice PDF now?",
            parent=self,
        ):
            self._print_pdf(result["sale_id"], "A4")

    def show_selected(self):
        selected = self.history.selection()
        if not selected:
            messagebox.showinfo("Select invoice", "Select an invoice from history.", parent=self)
            return
        try:
            data = invoice_detail_summary(self.app.conn, selected[0])
            sale = data["sale"]
            item_text = "\n".join(
                f"{r['sku_snapshot']} — {r['product_name_snapshot']}: {r['quantity']} {r['unit_name_snapshot']}"
                for r in data["items"]
            )
            messagebox.showinfo(
                "Invoice " + sale["invoice_number"],
                f"Actual sale date: {sale['actual_sale_date']}\n"
                f"Customer: {sale.get('customer_shop_snapshot') or sale.get('customer_name_snapshot') or '—'}\n"
                f"Sold By: {sale.get('distributor_name_snapshot') or 'Legacy / Unassigned'}\n"
                f"Distributor mobile: {sale.get('distributor_mobile_snapshot') or '—'}\n\n"
                f"{item_text}\n\nGrand total: {format_pkr(sale['grand_total_paisa'])}\n"
                f"Paid: {format_pkr(data['paid_paisa'])}\nOutstanding: {format_pkr(data['outstanding_paisa'])}\n"
                f"Actual Purchase Cost: {format_pkr(data['total_fifo_cogs_paisa'])}\n"
                f"Gross profit before expenses: {format_pkr(data['total_gross_profit_paisa'])}",
                parent=self,
            )
        except (ValueError, sqlite3.Error, CollectiveInventoryError) as exc:
            messagebox.showerror("Invoice details unavailable", str(exc), parent=self)

    def print_selected(self, paper):
        selected = self.history.selection()
        if not selected:
            messagebox.showinfo("Select invoice", "Select an invoice from history.", parent=self)
            return
        self._print_pdf(selected[0], paper)

    def _print_pdf(self, sale_id, paper):
        try:
            sale = self.app.conn.execute("SELECT invoice_number FROM sales WHERE id=?", (sale_id,)).fetchone()
            if sale is None:
                raise ValueError("Invoice not found.")
            suffix = "_A4" if paper == "A4" else "_80mm"
            name = f"{sale['invoice_number']}{suffix}.pdf"
            directory = invoices_directory()
            directory.mkdir(parents=True, exist_ok=True)
            destination = filedialog.asksaveasfilename(
                parent=self, title="Save customer invoice PDF", defaultextension=".pdf",
                initialdir=str(directory), initialfile=name,
                filetypes=[("PDF documents", "*.pdf")],
            )
            if not destination:
                return
            path = render_collective_invoice(self.app.conn, sale_id, destination, paper=paper)
        except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
            messagebox.showerror("Cannot generate invoice", str(exc), parent=self)
            return
        if messagebox.askyesno("Invoice PDF created", f"Created:\n{path}\n\nOpen it now?", parent=self):
            try:
                if os.name == "nt":
                    os.startfile(path)
            except OSError as exc:
                messagebox.showwarning("Could not open PDF", str(exc), parent=self)

    def edit_company(self):
        self.app.edit_business_profile()


class CollectiveDesktop(tk.Tk):
    def __init__(self, conn, username=None, connect_factory=None):
        super().__init__()
        self.withdraw()  # Avoid mapping a partially constructed main window.
        self.configure(bg=BG)
        self.conn = conn
        account_row = conn.execute("SELECT username FROM shop_user ORDER BY created_at LIMIT 1").fetchone()
        self.username = username or (str(account_row[0]) if account_row else "")
        self._connect_factory = connect_factory or connect_collective
        self.business_title = tk.StringVar(self)
        self._refresh_business_title()
        self.geometry("1250x820")
        self.minsize(900, 620)
        self.configure(bg=BG)
        Display(self).shell()
        info_bar = ttk.Frame(self)
        info_bar.pack(fill="x", padx=10, pady=(0, 3))
        info = tk.Label(
            info_bar,
            text="Your business records are stored on this Windows user account. Configure encrypted backups in Data Management to protect your data.",
            bg="#EAF2F8",
            fg="#24445C",
            padx=10,
            pady=7,
            anchor="w",
        )
        info.configure(justify="left")
        def wrap_info(event):
            wrap = max(200, event.width - 24)
            if int(info.cget("wraplength")) != wrap:
                info.configure(wraplength=wrap)
        info.bind("<Configure>", wrap_info)
        info.pack(side="left", fill="both", expand=True)
        # Create the status variable before constructing tabs. Tab constructors
        # call refresh() immediately and may report status during initialization.
        active_database_row = conn.execute("PRAGMA database_list").fetchone()
        active_database_name = (
            Path(active_database_row[2]).name
            if active_database_row and active_database_row[2]
            else "unknown database"
        )
        active_schema_version = int(
            conn.execute("PRAGMA user_version").fetchone()[0]
        )
        self.status = tk.StringVar(
            value=(
                f"Connected to {active_database_name} (schema {active_schema_version}). "
                ""
            )
        )
        self.tabs = CompactNotebook(self, style="Shell.TNotebook"); self.tabs.pack(fill="both", expand=True, padx=12, pady=5)
        self.page_choices = {}
        self._view_date = date.today()
        self.page_choice = ttk.Combobox(self, state="readonly", width=25)
        self.page_choice.bind("<<ComboboxSelected>>", self._navigate_page)
        self.tabs.bind("<<NotebookTabChanged>>", self._sync_page_choice, add="+")
        self.dashboard_details = None
        self.dashboard = self._add(CollectiveDashboard, "Dashboard")
        self.contacts = self._add(CollectiveContactsTab, "Distributors / Customers")
        self.sales = self._add(CollectiveSalesTab, "Sales & Payments")
        self.reports = self._add(CollectiveReportsTab, "Reports")
        self.inventory = self._add(lambda host, app: InventoryWorkspace(
            host, app, (
                ("incoming", "Receive Delivery", CollectiveIncomingTab),
                ("returns", "Stock Returns", CollectiveReturnsTab),
                ("adjustments", "Stock Adjustments", CollectiveAdjustmentsTab),
            ),
            stock_view=CollectiveInventoryTab,
            product_editor=lambda parent, owner, back: CollectiveMasterTab(
                parent, owner, "products", back_to_stock=back
            ),
        ), "Inventory")
        self.data_management = self._add(CollectiveDataManagementTab, "Data Management (Locked)")
        ttk.Label(self, textvariable=self.status, padding=(12, 7), style="Footer.TLabel").pack(fill="x", side="bottom")
        self.protocol("WM_DELETE_WINDOW", self.shutdown)
        self.deiconify()
        self._sync_page_choice()

    def _add(self, factory, label):
        page = PageSlot(self.tabs, self, factory, label)
        self.tabs.add(page, text=label)
        nav_label = "Data Management" if label == "Data Management (Locked)" else label
        self.page_choices[nav_label] = page
        self.display_ui.add(page)
        self.page_choice.configure(values=tuple(self.page_choices))
        return page

    def _navigate_page(self, _event=None):
        page = self.page_choices.get(self.page_choice.get())
        if page is not None:
            self.tabs.select(page)

    def _sync_page_choice(self, _event=None):
        today = date.today()
        if today != self._view_date:
            self._view_date = today
            self.dashboard.dirty = True
        self.display_ui.sync()
        selected = self.tabs.select()
        for label, page in self.page_choices.items():
            if str(page) == selected:
                self.page_choice.set(label)
                page.activate()
                break

    def open_dashboard_detail(
        self, metric_key: str, *, period: dict | None = None,
        period_label: str = "All Time",
    ):
        if self.dashboard_details is None:
            self.dashboard_details = self._add(CollectiveDashboardDetailsTab, "Dashboard Details")
        page = self.dashboard_details
        bounds = dict(period or {})
        page.when_open(lambda content: content.load_metric(metric_key, period=bounds,
                                                          period_label=period_label))
        self.tabs.select(page)

    def _refresh_business_title(self):
        name = business_name(get_business_profile(self.conn))
        if self.business_title.get() != name:
            self.business_title.set(name)
            self.title(f"{name} — Business workspace")

    def edit_business_profile(self):
        if BusinessProfileDialog(self, self.conn).result:
            self.refresh_all()
            self.status.set("Business profile saved.")

    def refresh_all(self, *, already_refreshed=None):
        """Mark views stale after a write. Reload only the selected view."""
        self._refresh_business_title()
        for page in self.page_choices.values():
            if page.content is not already_refreshed:
                page.dirty = True
        self._sync_page_choice()

    def shutdown(self):
        try:
            record_shop_session_event(self.conn, "LOGOUT")
        except sqlite3.Error:
            pass
        try:
            self.conn.close()
        finally:
            self.destroy()


def main():
    root = tk.Tk(); root.withdraw()
    Display(root)
    conn = None
    try:
        # In a frozen installation, initialize the live database once from the
        # clean bundled template. Existing customer data is never overwritten.
        ensure_collective_database()
        conn = connect_collective()
        verify_candidate_foundation(conn)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version != 204:
            raise CollectiveDatabaseNotReady(
                f"The application requires schema 204; found {version}. "
                "Run scripts/migrate_collective_203_to_204.py first."
            )
        if not has_shop_account(conn):
            messagebox.showinfo("First-time setup", "Create the shared business-owner login for this local application.", parent=root)
            username = simpledialog.askstring("Create shop account", "Username (3–60 characters):", parent=root)
            password = simpledialog.askstring("Create shop account", "Password (at least 10 characters):", show="*", parent=root) if username is not None else None
            confirm = simpledialog.askstring("Confirm password", "Enter the same password again:", show="*", parent=root) if password is not None else None
            if username is None or password is None or confirm is None: return
            if password != confirm:
                messagebox.showerror("Password mismatch", "The passwords do not match.", parent=root); return
            create_initial_account(conn, username, password)
        authenticated_username = None
        for remaining in (3, 2, 1):
            username = simpledialog.askstring("Business login", "Username:", parent=root)
            if username is None: return
            password = simpledialog.askstring("Business login", "Password:", show="*", parent=root)
            if password is None: return
            if authenticate(conn, username, password):
                authenticated_username = username
                break
            if remaining == 1:
                messagebox.showerror("Login failed", "Too many failed attempts. Close and retry.", parent=root); return
            messagebox.showwarning("Login failed", f"Invalid credentials. {remaining-1} attempt(s) remaining.", parent=root)
        if not ensure_business_profile(root, conn):
            return
        root.destroy()
        app = CollectiveDesktop(conn, username=authenticated_username, connect_factory=connect_collective)
        try: record_shop_session_event(conn, "LOGIN")
        except sqlite3.Error as exc: app.status.set("Login log warning: " + str(exc))
        app.mainloop()
        conn = None
    except CollectiveDatabaseNotReady as exc:
        messagebox.showerror("Database not ready", str(exc), parent=root)
    except (sqlite3.Error, ValueError, OSError, RuntimePathError) as exc:
        messagebox.showerror("Application startup failed", str(exc), parent=root)
    finally:
        if conn is not None:
            conn.close()
        try:
            if root.winfo_exists(): root.destroy()
        except tk.TclError:
            pass
