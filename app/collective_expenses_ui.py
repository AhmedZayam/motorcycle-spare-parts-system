"""Record and review business expenses in the Collective Sales workspace."""
from __future__ import annotations

from datetime import date
import sqlite3
import tkinter as tk
from tkinter import ttk
from . import shop_dialogs as messagebox
from . import shop_dialogs as simpledialog

from scripts.money import format_pkr
from . import collective_theme as theme
from .collective_invoice_ui import METHODS, _columns, _field, _optional, _tip
from .date_picker import DatePickerField, preset_bounds
from .page_scroll import ScrollPage
from .store import _price
from .collective_expenses import (
    add_collective_expense, add_collective_expense_category, list_expense_categories,
    expense_summary, expense_history, category_totals,
)


METHOD_LABELS = {code: name for name, code in METHODS.items()}
ALL_CATEGORIES = "All categories"
CUSTOM_DATES = "Custom dates"


class CollectiveExpensesTab(ScrollPage):
    """Keep expense entry and ledger review in separate views on one page."""

    def __init__(self, master, app):
        super().__init__(master, padding=(12, 8), background=theme.BG)
        self.app = app
        self.category_ids: dict[str, str] = {}
        self.filter_category_ids: dict[str, str | None] = {}
        self._posting = False
        self._applied_filters = {"date_from": "", "date_to": "", "category_id": None, "search": ""}
        self.all_time_var = tk.StringVar(self, "Rs. 0.00")
        self.filtered_var = tk.StringVar(self, "Rs. 0.00")
        self.ledger_status = tk.StringVar(self)
        self.category_totals_var = tk.StringVar(self)

        self.canvas.grid_configure(row=1)
        self.scrollbar.grid_configure(row=1)
        self.hscrollbar.grid_configure(row=2)
        self.rowconfigure(0, weight=0)
        self.rowconfigure(1, weight=1)

        header = ttk.Frame(self, padding=(14, 4))
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        toolbar = ttk.Frame(header)
        toolbar.pack(fill="x")
        ttk.Label(toolbar, text="Business Expenses", style="Page.TLabel").pack(side="left")
        views = ttk.Frame(toolbar)
        views.pack(side="right")
        self.view_buttons = {}
        for key, title in (("record", "Record expense"), ("ledger", "Ledger & filters")):
            button = ttk.Button(views, text=title, command=lambda view=key: self.select_view(view))
            button.pack(side="left", padx=(5, 0))
            self.view_buttons[key] = button
        self._build_totals(header)

        self.panels = {key: ttk.Frame(self.body) for key in self.view_buttons}
        self._build_record(self.panels["record"])
        self._build_ledger(self.panels["ledger"])

        self.actions = ttk.Frame(self, padding=(12, 6))
        self.save_button = ttk.Button(self.actions, text="Record expense", style="Accent.TButton",
                                      command=self.record_expense)
        self.save_button.pack(side="right")
        self.select_view("record")
        self.refresh()

    def select_view(self, view):
        for key, panel in self.panels.items():
            button = self.view_buttons[key]
            if key == view:
                panel.pack(fill="both", expand=True)
                button.configure(style="WorkspaceActive.TButton")
            else:
                panel.pack_forget()
                button.configure(style="Workspace.TButton")
        if view == "record":
            self.actions.grid(row=3, column=0, columnspan=2, sticky="ew")
        else:
            self.actions.grid_remove()
        self.refresh_geometry()
        self.canvas.yview_moveto(0)

    def _build_record(self, parent):
        form = ttk.LabelFrame(parent, text="Record a business expense", padding=(6, 5))
        form.pack(fill="x")
        _tip(form, "Record operating costs such as rent, electricity or delivery. "
                   "These costs reduce net business profit.")
        fields = ttk.Frame(form)
        fields.pack(fill="x")
        _columns(fields, 2)

        self.expense_date = DatePickerField(fields, width=12, initial=date.today().isoformat(),
                                            allow_clear=False)
        _field(fields, "Expense date", self.expense_date, "When the expense occurred. Defaults to today.", 0, 0)

        category_row = ttk.Frame(fields)
        self.category = ttk.Combobox(category_row, state="readonly", width=12)
        self.category.pack(side="left", fill="x", expand=True)
        ttk.Button(category_row, text="Add category", command=self.add_category).pack(side="left", padx=(6, 0))
        _field(fields, "Category", category_row, "Group similar costs under a name such as Rent or Transport.", 0, 1)
        self.description = ttk.Entry(fields, width=16)
        _field(fields, "Description", self.description, "Say what the expense was for, e.g. December shop rent.", 3, 0)
        self.amount = ttk.Entry(fields, width=12)
        _field(fields, "Amount paid (PKR)", self.amount, "Enter the cost in rupees, e.g. 1250.50.", 3, 1)

        extras = _optional(form, "Payment method and remarks (optional)")
        _columns(extras, 2)
        self.method = ttk.Combobox(extras, state="readonly", values=tuple(METHODS), width=12)
        self.method.set("Cash")
        _field(extras, "Payment method", self.method, "How you paid. Defaults to Cash.", 0, 0)
        self.remarks = ttk.Entry(extras, width=16)
        _field(extras, "Remarks", self.remarks, "Add a receipt number or any detail you want to keep.", 0, 1)

    def _build_totals(self, parent):
        cards = self.totals_cards = ttk.Frame(parent)
        cards.pack(fill="x", pady=(6, 2))
        _columns(cards, 2)
        for column, (title, variable, color) in enumerate((
            ("All-time expenses", self.all_time_var, "#215BA4"),
            ("Expenses matching filters", self.filtered_var, "#087550"),
        )):
            card = tk.Frame(cards, background=theme.WHITE, highlightthickness=1,
                            highlightbackground=theme.BORDER)
            card.grid(row=0, column=column, sticky="nsew", padx=(0, 4) if column == 0 else (4, 0))
            tk.Frame(card, height=3, background=color).pack(fill="x")
            tk.Label(card, text=title, bg=theme.WHITE, fg=theme.NAVY, font=(theme.FONT, 9, "bold"),
                     padx=9).pack(anchor="w", pady=(3, 0))
            tk.Label(card, textvariable=variable, bg=theme.WHITE, fg=color, font=(theme.FONT, 17, "bold"),
                     padx=9).pack(anchor="w", pady=(0, 3))

    def _build_ledger(self, parent):
        ttk.Label(parent, text="Expense ledger and filters", style="Section.TLabel").pack(anchor="w", pady=(0, 2))
        _tip(parent, "Review recorded expenses and narrow the list by date, category or a search term.")

        filters = ttk.Frame(parent)
        filters.pack(fill="x", pady=(0, 7))
        _columns(filters, 3)
        self.date_preset = ttk.Combobox(
            filters, state="readonly", width=12,
            values=("All dates", "Today", "This Week", "This Month", CUSTOM_DATES),
        )
        self.date_preset.set("All dates")
        self.date_preset.bind("<<ComboboxSelected>>", self._apply_preset)
        _field(filters, "Date range", self.date_preset,
               "Pick a period or choose Custom dates.", 0, 0)
        self.category_filter = ttk.Combobox(filters, state="readonly", width=12)
        _field(filters, "Category", self.category_filter,
               "Show expenses from one category or all categories.", 0, 1)
        self.search = ttk.Entry(filters, width=14)
        _field(filters, "Search", self.search, "Find text in categories, descriptions or remarks.", 0, 2)
        self.search.bind("<Return>", lambda _event: self.apply_filters())

        self.custom_dates = ttk.Frame(filters)
        self.custom_dates.grid(row=3, column=0, columnspan=3, sticky="ew")
        _columns(self.custom_dates, 2)
        self.from_date = DatePickerField(self.custom_dates, width=12)
        self.to_date = DatePickerField(self.custom_dates, width=12)
        _field(self.custom_dates, "From date", self.from_date, "First date to include. Leave blank for any earlier date.", 0, 0)
        _field(self.custom_dates, "To date", self.to_date, "Last date to include. Leave blank for any later date.", 0, 1)
        self.custom_dates.grid_remove()

        controls = ttk.Frame(filters)
        controls.grid(row=4, column=0, columnspan=3, sticky="ew", padx=5)
        ttk.Button(controls, text="Apply filters", command=self.apply_filters,
                   style="Accent.TButton").pack(side="left", padx=(0, 6))
        ttk.Button(controls, text="Clear filters", command=self.clear_filters).pack(side="left")
        ttk.Label(controls, textvariable=self.ledger_status, style="DashboardMuted.TLabel",
                  wraplength=310).pack(side="left", padx=(8, 0))

        table_box = ttk.LabelFrame(parent, text="Recorded expenses", padding=4)
        table_box.pack(fill="both", expand=True, pady=(0, 8))
        definitions = (
            ("date", "Date", 92, 82), ("category", "Category", 115, 77),
            ("description", "Description", 175, 95), ("amount", "Amount (PKR)", 112, 100),
            ("method", "Payment method", 126, 112), ("remarks", "Remarks", 116, 75),
        )
        self.table = ttk.Treeview(table_box, columns=[key for key, *_ in definitions],
                                  show="headings", height=8)
        for key, title, width, minimum in definitions:
            self.table.heading(key, text=title, anchor="e" if key == "amount" else "w")
            self.table.column(key, width=width, minwidth=minimum,
                              anchor="e" if key == "amount" else "w", stretch=True)
        vertical = ttk.Scrollbar(table_box, orient="vertical", command=self.table.yview)
        horizontal = ttk.Scrollbar(table_box, orient="horizontal", command=self.table.xview)
        self.table.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.table.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        table_box.rowconfigure(0, weight=1)
        table_box.columnconfigure(0, weight=1)

        ttk.Label(parent, text="Expense totals by category", style="Section.TLabel").pack(anchor="w")
        _tip(parent, "Compare all categories for the selected dates and search term.")
        ttk.Label(parent, textvariable=self.category_totals_var, wraplength=660,
                  justify="left").pack(anchor="w")

    def _refresh_categories(self):
        previous = self.category_ids.get(self.category.get())
        previous_filter = self.filter_category_ids.get(self.category_filter.get())
        rows = list_expense_categories(self.app.conn)
        self.category_ids = {row["category_name"]: row["id"] for row in rows if row["is_active"]}
        self.category["values"] = list(self.category_ids)
        self.category.set(next((name for name, ident in self.category_ids.items() if ident == previous),
                               next(iter(self.category_ids), "")))
        categories = {row["category_name"]: row["id"] for row in rows}
        all_categories = ALL_CATEGORIES
        while all_categories in categories:
            all_categories += " (filter)"
        self.filter_category_ids = {all_categories: None, **categories}
        self.category_filter["values"] = list(self.filter_category_ids)
        self.category_filter.set(next((name for name, ident in self.filter_category_ids.items()
                                       if ident == previous_filter), all_categories))

    def add_category(self):
        name = simpledialog.askstring(
            "Add expense category", "Enter a category name, e.g. Rent, Electricity or Salaries.",
            parent=self,
        )
        if name is None:
            return
        try:
            new_id = add_collective_expense_category(self.app.conn, name)
            self._refresh_categories()
            self.category.set(next(label for label, ident in self.category_ids.items() if ident == new_id))
            self.app.status.set("Expense category added.")
        except (sqlite3.Error, ValueError) as exc:
            messagebox.showerror("Category not added", str(exc), parent=self)

    def record_expense(self):
        if self._posting:
            return
        self._posting = True
        self.save_button.state(["disabled"])
        try:
            category_id = self.category_ids.get(self.category.get())
            if not category_id:
                raise ValueError("Add or select an expense category first.")
            expense_date = self.expense_date.get().strip()
            try:
                parsed_date = date.fromisoformat(expense_date)
            except ValueError as exc:
                raise ValueError("Enter a valid expense date in YYYY-MM-DD format.") from exc
            if parsed_date.isoformat() != expense_date:
                raise ValueError("Enter the expense date in YYYY-MM-DD format.")
            description = self.description.get().strip()
            if not description:
                raise ValueError("Enter a description of what this expense paid for.")
            amount_text = self.amount.get().strip()
            try:
                amount_paisa = _price(amount_text)
            except ValueError as exc:
                raise ValueError("Enter a valid amount in PKR with up to two decimal places.") from exc
            if amount_paisa <= 0:
                raise ValueError("Expense amount must be greater than zero.")
            payment_method = METHODS[self.method.get()]
            remarks = self.remarks.get()
            if not messagebox.askyesno(
                "Confirm business expense",
                f"Record {format_pkr(amount_paisa)} for {description}?\n\n"
                f"Date: {expense_date}\nCategory: {self.category.get()}\n"
                f"Payment method: {self.method.get()}",
                parent=self,
            ):
                return
            result = add_collective_expense(
                self.app.conn,
                expense_date=expense_date, category_id=category_id, description=description,
                amount=amount_text, payment_method=payment_method, remarks=remarks,
            )
        except (sqlite3.Error, ValueError) as exc:
            messagebox.showerror("Expense not recorded", str(exc), parent=self)
            return
        finally:
            self._posting = False
            self.save_button.state(["!disabled"])

        for field in (self.description, self.amount, self.remarks, self.expense_date):
            field.delete(0, "end")
        self.expense_date.insert(0, date.today().isoformat())
        self.method.set("Cash")
        self.app.refresh_all()
        self.app.status.set(f"Business expense recorded: {format_pkr(result['amount_paisa'])}")
        self.description.focus_set()

    def _current_params(self):
        start, end = self.from_date.get().strip(), self.to_date.get().strip()
        if self.date_preset.get() != CUSTOM_DATES:
            first, last = preset_bounds(self.date_preset.get())
            start, end = (first.isoformat() if first else ""), (last.isoformat() if last else "")
        return {
            "date_from": start, "date_to": end,
            "category_id": self.filter_category_ids.get(self.category_filter.get()),
            "search": self.search.get().strip(),
        }

    def _apply_preset(self, _event=None):
        if self.date_preset.get() == CUSTOM_DATES:
            self.custom_dates.grid()
        else:
            self.custom_dates.grid_remove()
            self.apply_filters()

    def clear_filters(self):
        for widget in (self.from_date, self.to_date, self.search):
            widget.delete(0, "end")
        if self.filter_category_ids:
            self.category_filter.current(0)
        self.date_preset.set("All dates")
        self._apply_preset()

    def apply_filters(self):
        self.refresh(apply_filters=True)

    def refresh(self, *, apply_filters=False):
        try:
            self._refresh_categories()
            params = self._current_params() if apply_filters else self._applied_filters
            all_time = expense_summary(self.app.conn)
            self.all_time_var.set(f"{format_pkr(all_time['total_paisa'])} ({all_time['count']:,} recorded)")
            filtered = expense_summary(self.app.conn, **params)
            rows = expense_history(self.app.conn, **params)
            category_rows = category_totals(self.app.conn, date_from=params["date_from"],
                                            date_to=params["date_to"], search=params["search"])
        except (sqlite3.Error, ValueError) as exc:
            self.ledger_status.set(str(exc))
            return

        self._applied_filters = params
        self.filtered_var.set(format_pkr(filtered["total_paisa"]))
        count = filtered["count"]
        self.ledger_status.set(f"{count:,} expense" if count == 1 else f"{count:,} expenses")
        self.table.delete(*self.table.get_children())
        for row in rows:
            self.table.insert("", "end", iid=row["id"], values=(
                row["expense_date"], row["category_name"], row["description"],
                format_pkr(row["amount_paisa"]), METHOD_LABELS.get(row["payment_method"], row["payment_method"]),
                row["remarks"],
            ))
        self.category_totals_var.set("    |    ".join(
            f"{row['category_name']}: {format_pkr(row['total_paisa'])} ({row['count']})"
            for row in category_rows
        ) or "No expenses match these dates and search term.")
