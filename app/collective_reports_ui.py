"""Collective Edition reports and read-only dashboard KPI drill-down tabs."""
from __future__ import annotations

from collections import Counter
from datetime import date
from decimal import Decimal
import os
import sqlite3
import tkinter as tk
from tkinter import ttk, filedialog, font
from . import shop_dialogs as messagebox

from scripts.money import format_pkr
from .collective_reports import (
    REPORTS, FILTERS, build_report, build_dashboard_detail, selector_lists,
)
from .business_report_exports import export_pdf, export_xlsx, _display
from .collective_invoice_ui import _columns, _field, _tip
from .date_picker import DatePickerField, preset_bounds
from .page_scroll import ScrollPage
from .report_export_preferences import (
    last_export_directory, remember_export_directory, business_report_filename,
)


FILTER_FIELDS = (
    ("distributor_id", "Distributor / Sold By", "Choose the distributor recorded under Sold By."),
    ("customer_id", "Customer", "Choose the customer or shop named on the invoice."),
    ("product_id", "Product", "Choose a product by its SKU / product code or name."),
    ("supplier_id", "Supplier", "Choose the factory or supplier that provided the stock."),
    ("category_id", "Expense category", "Choose the type of expense, such as rent or delivery."),
)
DEFAULT_PERIOD = "This Month"
CUSTOM_DATES = "Custom dates"

REPORT_GUIDANCE = {
    "collective_stock": ("Check today's stock quantities and what the available stock cost to buy.", ""),
    "collective_incoming_stock": ("See what came into stock, who supplied it, and how much it cost.", "purchase invoice"),
    "collective_sales_invoice": ("See each completed invoice with quantities sold, payments and the balance due.", "sale"),
    "collective_sales_product": ("See the products on each sales invoice with quantities, costs and gross profit.", "sale"),
    "collective_sales_distributor": ("Compare invoice totals, gross profit and current balances by distributor.", "sale"),
    "collective_gross_profit": ("See how sales, credit notes and stock returns affect gross profit.", "activity"),
    "collective_customer_ledger": ("Follow each customer's invoices, applied payments and running balance.", "invoice or payment"),
    "collective_factory": ("Review stock purchases, stock returned and payments recorded for each supplier.", "purchase invoice, return or payment"),
    "collective_sales_returns": ("Review goods customers returned and any credit notes issued.", "return or credit note"),
    "collective_purchase_returns": ("See what stock went back to suppliers and the value of the returns.", "purchase return"),
    "collective_adjustments": ("Review manual stock increases and decreases, their reasons and their cost.", "stock adjustment"),
    "collective_expenses": ("Review recorded business expenses by date or category.", "expense"),
    "collective_net_profit": ("See gross profit less business expenses. Product, customer and distributor filters narrow sales activity. Business expenses still cover the whole shop.", "activity"),
    "collective_outstanding": ("See how much has been paid and what is currently due on each completed invoice.", ""),
    "collective_payments": ("Review posted customer receipts. Customer and distributor filters show only amounts applied to matching invoices.", "payment"),
    "collective_low_stock": ("Find active products whose available quantity is below their minimum stock level.", ""),
    "collective_active_customers": ("View contact details for currently active saved customers.", ""),
    "collective_active_distributors": ("View contact details for currently active distributors.", ""),
}



def _column_width(column):
    key = column.key
    if column.kind == "money":
        return 145
    if column.kind in ("qty", "count"):
        return 110
    if key == "sku":
        return 155
    if key in ("description", "remarks", "compatible_models", "quantity_sold"):
        return 240
    if key in ("customer", "distributor", "supplier", "product"):
        return 190
    return 135


class CollectiveReportsTab(ScrollPage):
    """Read-only Collective Edition report selector, preview and PDF/Excel export."""

    def __init__(self, master, app):
        super().__init__(master)
        content = ttk.Frame(self.body, padding=12)
        content.pack(fill="both", expand=True)
        self.app = app
        self.current_report = None
        self._key_by_label = {label: key for key, label in REPORTS.items()}
        self._choices = {}

        ttk.Label(content, text="Business Reports", style="Page.TLabel").pack(anchor="w", pady=(0, 4))
        _tip(content, "Choose a report, generate the preview, or export the matching records to PDF or Excel.")

        filters = ttk.LabelFrame(content, text="Report selection and filters", padding=(7, 5))
        filters.pack(fill="x", pady=(0, 8))
        selection = ttk.Frame(filters)
        selection.pack(fill="x")
        selection.columnconfigure(0, weight=2)
        selection.columnconfigure(1, weight=1)
        self.report_field = ttk.Frame(selection)
        self.report_field.grid(row=0, column=0, sticky="new")
        self.report_field.columnconfigure(0, weight=1)
        self.report_hint = tk.StringVar(self)
        self.report_choice = ttk.Combobox(self.report_field, state="readonly", values=tuple(REPORTS.values()), width=28)
        _field(self.report_field, "Report type", self.report_choice, self.report_hint, 0, 0)
        self.report_choice.set(REPORTS["collective_sales_invoice"])
        self.report_choice.bind("<<ComboboxSelected>>", self._report_changed)

        self.quick_fields = ttk.Frame(selection)
        self.quick_fields.grid(row=0, column=1, sticky="new")
        self.quick_fields.columnconfigure(0, weight=1)
        self.period_hint = tk.StringVar(self)
        self.quick = ttk.Combobox(
            self.quick_fields, state="readonly", width=14,
            values=("All dates", "Today", "This Week", DEFAULT_PERIOD, CUSTOM_DATES),
        )
        self.quick.set(DEFAULT_PERIOD)
        self.quick.bind("<<ComboboxSelected>>", self._quick_changed)
        _field(self.quick_fields, "Quick dates", self.quick, self.period_hint, 0, 0)

        self.custom_dates = ttk.Frame(filters)
        _columns(self.custom_dates, 2)
        self.start = DatePickerField(self.custom_dates, width=12)
        self.end = DatePickerField(self.custom_dates, width=12)
        _field(self.custom_dates, "From date", self.start, "First date to include. Leave blank to include earlier records.", 0, 0)
        _field(self.custom_dates, "To date", self.end, "Last date to include. Leave blank to include later records.", 0, 1)

        self.record_filters = ttk.Frame(filters)
        self.fields = {}
        self.field_groups = {}
        for key, label, hint in FILTER_FIELDS:
            group = ttk.Frame(self.record_filters)
            group.columnconfigure(0, weight=1)
            combo = ttk.Combobox(group, state="readonly", width=14)
            _field(group, label, combo, hint, 0, 0)
            self.fields[key] = combo
            self.field_groups[key] = group

        controls = self.controls = ttk.Frame(filters)
        controls.pack(fill="x", pady=(3, 0))
        ttk.Button(controls, text="Generate report", style="Accent.TButton",
                   command=self.refresh).pack(side="left", padx=(0, 6))
        ttk.Button(controls, text="Reset filters", command=self.clear_filters).pack(side="left", padx=(0, 6))
        ttk.Button(controls, text="Export PDF", command=self.export_pdf).pack(side="left", padx=(0, 6))
        ttk.Button(controls, text="Export Excel", command=self.export_excel).pack(side="left")

        self.status_var = tk.StringVar(self)
        self.note_var = tk.StringVar(self)
        self.totals_var = tk.StringVar(self)
        self._wrapped_label(content, self.status_var, "Section.TLabel", pady=(0, 4))
        self._wrapped_label(content, self.totals_var, "DashboardMuted.TLabel", pady=(0, 6))

        style = ttk.Style(self)
        row_height = int(style.lookup("Treeview", "rowheight") or 22)
        view = ttk.Frame(content, height=7 * row_height + 48)
        view.pack(fill="both", expand=True)
        self._wrapped_label(content, self.note_var, "DashboardMuted.TLabel", pady=(6, 0))
        # Keep wide reports inside the preview's own horizontal scrollbar.
        view.grid_propagate(False)
        self.tree = ttk.Treeview(view, show="headings", selectmode="browse")
        self.table_font = font.Font(root=self, font=style.lookup("Treeview", "font") or "TkDefaultFont")
        self.heading_font = font.Font(root=self, font=style.lookup("Treeview.Heading", "font") or "TkHeadingFont")
        y = ttk.Scrollbar(view, orient="vertical", command=self.tree.yview)
        x = ttk.Scrollbar(view, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=y.set, xscrollcommand=x.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        y.grid(row=0, column=1, sticky="ns")
        x.grid(row=1, column=0, sticky="ew")
        view.rowconfigure(0, weight=1)
        view.columnconfigure(0, weight=1)

        self._report_changed()
        self.install_content(content)

    @staticmethod
    def _wrapped_label(parent, variable, style, *, pady):
        label = ttk.Label(parent, textvariable=variable, style=style, justify="left", width=1, wraplength=600)
        label.pack(fill="x", pady=pady)

        def wrap(event):
            width = max(40, event.width - 4)
            if int(label.cget("wraplength")) != width:
                label.configure(wraplength=width)

        label.bind("<Configure>", wrap)

    def _load_selectors(self):
        data = selector_lists(self.app.conn)
        for key, combo in self.fields.items():
            selected = self._choices.get(key, {}).get(combo.get())
            choices = {"All": None}
            repeated = Counter(row["label"] for row in data[key])
            for row in data[key]:
                label, ident = row["label"], row["id"]
                if label == "All" or repeated[label] > 1:
                    label = f"{label} [{ident}]"
                choices[label] = ident
            self._choices[key] = choices
            combo["values"] = list(choices)
            combo.set(next((label for label, ident in choices.items() if ident == selected), "All"))

    def _report_changed(self, _event=None):
        key = self._key_by_label[self.report_choice.get()]
        active = FILTERS[key]
        hint, date_type = REPORT_GUIDANCE[key]
        self.report_hint.set(hint)
        if "date" in active:
            self.period_hint.set(f"Uses the {date_type} date. This Month runs from the 1st through today.")
            self.report_field.grid_configure(columnspan=1)
            self.quick_fields.grid()
        else:
            self.report_field.grid_configure(columnspan=2)
            self.quick_fields.grid_remove()

        for field, group in self.field_groups.items():
            group.grid_remove()
            if field not in active:
                self.fields[field].set("All")
        visible = [field for field in self.fields if field in active]
        for col in range(len(self.fields)):
            self.record_filters.columnconfigure(col, weight=0, uniform="")
        for col, field in enumerate(visible):
            self.record_filters.columnconfigure(col, weight=1, uniform="report_filters")
            self.field_groups[field].grid(row=0, column=col, sticky="new")
        # Show custom dates above the other filters when requested.
        self._show_date_controls()
        self.refresh()

    def _show_date_controls(self):
        self.custom_dates.pack_forget()
        self.record_filters.pack_forget()
        key = self._key_by_label[self.report_choice.get()]
        active = FILTERS[key]
        if "date" in active and self.quick.get() == CUSTOM_DATES:
            self.custom_dates.pack(fill="x", before=self.controls)
        if any(field in active for field in self.fields):
            self.record_filters.pack(fill="x", before=self.controls)

    def _quick_changed(self, _event=None):
        self._show_date_controls()
        if self.quick.get() != CUSTOM_DATES:
            self.refresh()

    def clear_filters(self):
        for field in (self.start, self.end):
            field.delete(0, "end")
        for combo in self.fields.values():
            combo.set("All")
        self.quick.set(DEFAULT_PERIOD)
        self._quick_changed()

    def _params(self):
        key = self._key_by_label[self.report_choice.get()]
        active = FILTERS[key]
        start, end = "", ""
        if "date" in active:
            period = self.quick.get()
            if period == CUSTOM_DATES:
                start, end = self.start.get().strip(), self.end.get().strip()
            else:
                today = date.today()
                first, last = preset_bounds(period, today)
                if period == DEFAULT_PERIOD:
                    last = today
                start = first.isoformat() if first else ""
                end = last.isoformat() if last else ""
        args = {"date_from": start, "date_to": end}
        for name, combo in self.fields.items():
            if name in active:
                args[name] = self._choices[name].get(combo.get())
        return key, args

    def _build(self):
        key, args = self._params()
        return build_report(self.app.conn, key, **args)

    def refresh(self):
        try:
            self._load_selectors()
            report = self._build()
            self.current_report = report
            self.tree.configure(columns=[col.key for col in report.columns])
            preview = report.rows[:500]
            for col in report.columns:
                self.tree.heading(col.key, text=col.title, anchor="w")
                minimum = max(90, self.heading_font.measure(col.title) + 24)
                if col.kind == "unit_qty":
                    quantity_width = max((self.table_font.measure(_display(row[col.key], col.kind))
                                          for row in preview), default=0)
                    minimum = max(minimum, quantity_width + 16)
                self.tree.column(col.key, width=max(_column_width(col), minimum), minwidth=minimum, stretch=True,
                                 anchor="w")
            self.tree.delete(*self.tree.get_children())
            for index, row in enumerate(preview):
                self.tree.insert("", "end", iid=str(index), values=[_display(row.get(col.key), col.kind) for col in report.columns])
            from .workspace_ui import empty_table
            empty_table(self.tree, not preview, "No matching records.")
            self.tree.xview_moveto(0)
            totals = [f"{col.title}: {_display(report.totals[col.key], col.kind)}"
                      for col in report.columns if col.key in report.totals]
            self.status_var.set(
                f"{report.title} | {len(report.rows):,} matching rows" +
                (" | Preview first 500; exports include all matching rows" if len(report.rows) > 500 else "")
            )
            self.totals_var.set("Totals  |  " + "  ·  ".join(totals) if totals else "")
            self.note_var.set(report.note)
        except (ValueError, sqlite3.Error) as exc:
            self.current_report = None
            self.tree.delete(*self.tree.get_children())
            self.totals_var.set("")
            self.note_var.set("")
            self.status_var.set("Report could not be generated: " + str(exc))
            messagebox.showerror("Report error", str(exc), parent=self)

    def _report_for_export(self):
        self._load_selectors()
        return self._build()

    def export_pdf(self):
        try:
            report = self._report_for_export()
            path = filedialog.asksaveasfilename(
                parent=self, title="Save business report", defaultextension=".pdf",
                filetypes=[("PDF document", "*.pdf")], initialdir=last_export_directory(),
                initialfile=business_report_filename(report, ".pdf"),
            )
            if not path:
                return
            created = export_pdf(report, path)
            remember_export_directory(created)
            if hasattr(os, "startfile"):
                try: os.startfile(str(created))
                except OSError: pass
            messagebox.showinfo("PDF report saved", f"{len(report.rows):,} records exported.\n\n{created}", parent=self)
        except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
            messagebox.showerror("PDF export failed", str(exc), parent=self)

    def export_excel(self):
        try:
            report = self._report_for_export()
            path = filedialog.asksaveasfilename(
                parent=self, title="Export business report to Excel", defaultextension=".xlsx",
                filetypes=[("Excel workbook", "*.xlsx")], initialdir=last_export_directory(),
                initialfile=business_report_filename(report, ".xlsx"),
            )
            if not path:
                return
            created = export_xlsx(report, path)
            remember_export_directory(created)
            messagebox.showinfo("Excel report saved", f"{len(report.rows):,} records exported.\n\n{created}", parent=self)
        except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
            messagebox.showerror("Excel export failed", str(exc), parent=self)


class CollectiveDashboardDetailsTab(ScrollPage):
    """One reusable read-only tab that displays only the selected KPI's records."""

    def __init__(self, master, app):
        super().__init__(master)
        content = ttk.Frame(self.body, padding=12)
        content.pack(fill="both", expand=True)
        self.app = app
        self.report = None
        self.metric_key = None
        self.period = {"date_from": None, "date_to": None}
        self.period_label = "All Time"
        self._visible_rows = []

        header = ttk.Frame(content)
        header.pack(fill="x", pady=(0, 8))
        self.title_var = tk.StringVar(value="Dashboard Details")
        ttk.Label(header, textvariable=self.title_var, style="Page.TLabel").pack(side="left")
        ttk.Button(header, text="← Back to Dashboard", command=self.back_to_dashboard).pack(side="right")

        self.summary_var = tk.StringVar(value="Select a dashboard figure to inspect its records.")
        ttk.Label(content, textvariable=self.summary_var, font=("Segoe UI", 11, "bold"), wraplength=1100).pack(anchor="w", pady=(0, 8))

        search_row = ttk.Frame(content)
        search_row.pack(fill="x", pady=(0, 8))
        ttk.Label(search_row, text="Search these records:").pack(side="left")
        self.search_var = tk.StringVar()
        self.search = ttk.Entry(search_row, textvariable=self.search_var, width=42)
        self.search.pack(side="left", padx=8, fill="x", expand=True)
        self.search.bind("<KeyRelease>", lambda _event: self._render())
        ttk.Button(search_row, text="Clear", command=lambda: self.search_var.set("")).pack(side="left")
        ttk.Button(search_row, text="Refresh", command=self.refresh).pack(side="left", padx=(8, 0))

        view = ttk.Frame(content)
        view.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(view, show="headings", height=18, selectmode="browse")
        y = ttk.Scrollbar(view, orient="vertical", command=self.tree.yview)
        x = ttk.Scrollbar(view, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=y.set, xscrollcommand=x.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        y.grid(row=0, column=1, sticky="ns")
        x.grid(row=1, column=0, sticky="ew")
        view.rowconfigure(0, weight=1)
        view.columnconfigure(0, weight=1)
        self.install_content(content)

    def load_metric(
        self, metric_key: str, *, period: dict | None = None,
        period_label: str = "All Time",
    ):
        self.metric_key = metric_key
        self.period = dict(period or {"date_from": None, "date_to": None})
        self.period_label = period_label
        self.search_var.set("")
        self.refresh()

    def refresh(self):
        if not self.metric_key:
            return
        try:
            self.report = build_dashboard_detail(
                self.app.conn, self.metric_key, **self.period,
                period_label=self.period_label,
            )
            self.title_var.set(self.report.title)
            self.tree.configure(columns=[col.key for col in self.report.columns])
            for col in self.report.columns:
                self.tree.heading(col.key, text=col.title, anchor="w")
                self.tree.column(col.key, width=_column_width(col), minwidth=90, stretch=False,
                                 anchor="w")
            self._render()
        except (ValueError, sqlite3.Error) as exc:
            messagebox.showerror("Dashboard details unavailable", str(exc), parent=self)

    def _render(self):
        if not self.report:
            return
        term = self.search_var.get().strip().casefold()
        rows = self.report.rows
        if term:
            rows = [row for row in rows if term in " ".join(str(value or "") for value in row.values()).casefold()]
        self._visible_rows = rows
        for item in self.tree.get_children():
            self.tree.delete(item)
        for index, row in enumerate(rows[:5000]):
            self.tree.insert("", "end", iid=str(index), values=[_display(row.get(col.key), col.kind) for col in self.report.columns])
        kind = self.report.metric_kind
        value = self.report.metric_total
        if kind == "split_money":
            formatted = (
                "Physical returns at Actual Purchase Cost: "
                f"{format_pkr(int(value['physical_returns_cost_paisa']))}\n"
                f"Credit notes issued: {format_pkr(int(value['credit_notes_issued_paisa']))}"
            )
        elif kind == "money":
            formatted = format_pkr(int(value))
        elif kind == "qty":
            number = Decimal(str(value))
            formatted = format(number, "f")
            if "." in formatted:
                formatted = formatted.rstrip("0").rstrip(".")
        else:
            formatted = f"{int(value):,}"
        scope = self.report.period_label
        self.summary_var.set(
            f"Dashboard KPI ({scope}): {formatted}\n"
            f"Records displayed: {len(rows):,}" +
            (f" | Showing first 5,000 rows" if len(rows) > 5000 else "")
        )

    def back_to_dashboard(self):
        self.app.tabs.select(self.app.dashboard)
