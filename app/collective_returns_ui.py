"""Collective Edition physical returns, separate credit notes and cancellation UI."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import sqlite3
import tkinter as tk
import uuid
from tkinter import ttk
from . import shop_dialogs as messagebox

from scripts.money import format_pkr, line_total_paisa
from .collective_inventory import active_products
from .collective_returns import (
    find_collective_invoices,
    returnable_sources,
    creditable_items,
    return_history,
    credit_note_history,
    cancellation_history,
    post_collective_sales_return,
    issue_collective_credit_note,
    cancel_collective_unpaid_invoice,
)
from .page_scroll import ScrollPage
from .collective_invoice_ui import _columns, _field, _tip
from .date_picker import DatePickerField
from .inventory_workspace_ui import stock_table


class CollectiveReturnsTab(ScrollPage):
    """Scrollable collective return/credit workspace; never touches investor return tables."""

    MODES = (
        ("linked", "Return against invoice", "Put goods back into stock using the original sales invoice and purchase cost."),
        ("manual", "Return without invoice", "Put goods back into stock when the original invoice cannot be matched. Verify the customer and cost first."),
        ("credit", "Issue credit note", "Record a financial correction to a sale, such as a price allowance after dispatch."),
        ("cancel", "Cancel unpaid invoice", "Reverse an eligible unpaid sale and restore its items to stock."),
    )

    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self.content = ttk.Frame(self.body, padding=12)
        self.content.pack(fill="both", expand=True)

        self.invoice_rows: dict[str, dict] = {}
        self.selected_sale_id: str | None = None
        self.source_rows: dict[str, dict] = {}
        self.credit_item_rows: dict[str, dict] = {}
        self.return_link_rows: dict[str, dict] = {}
        self.staged_returns: list[dict] = []
        self.return_request_key = str(uuid.uuid4())
        self.manual_request_key = str(uuid.uuid4())
        self.mode = None
        self.mode_titles = {key: title for key, title, _ in self.MODES}

        header = ttk.Frame(self, padding=(12, 4))
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        self.canvas.grid_configure(row=1)
        self.scrollbar.grid_configure(row=1)
        self.hscrollbar.grid_configure(row=2)
        self.rowconfigure(0, weight=0)
        self.rowconfigure(1, weight=1)
        self.mode_title = tk.StringVar(self, "Stock Returns")
        ttk.Label(header, textvariable=self.mode_title, style="Page.TLabel").pack(side="left")
        self.back = ttk.Button(header, text="All return options", command=lambda: self.show_mode(None))
        self.back.pack(side="right")

        self.chooser = ttk.Frame(self.content)
        _tip(self.chooser, "Choose what you need to record.")
        cards = ttk.Frame(self.chooser)
        cards.pack(fill="x")
        _columns(cards, 2)
        for index, (key, title, description) in enumerate(self.MODES):
            card = ttk.Frame(cards, padding=(8, 6))
            row, col = divmod(index, 2)
            card.grid(row=row, column=col, sticky="nsew", padx=4, pady=4)
            ttk.Button(card, text=title, style="Workspace.TButton",
                       command=lambda selected=key: self.show_mode(selected)).pack(fill="x", pady=(0, 5))
            self._hint(card, description)

        self.panels = {key: ttk.Frame(self.content) for key in self.mode_titles}
        self._build_invoice_picker()
        self._build_physical_returns()
        self._build_manual_returns()
        self._build_credit_notes()
        self._build_cancellations()
        self._build_history()

        self.actions = ttk.Frame(self, padding=(12, 6))
        self.actions.grid(row=3, column=0, columnspan=2, sticky="ew")
        self.show_history = tk.BooleanVar(self)
        self.history_button = ttk.Checkbutton(self.actions, variable=self.show_history, command=self._toggle_history)
        self.history_button.pack(side="left")
        self.post_button = ttk.Button(self.actions, style="Accent.TButton")
        self.post_button.pack(side="right")
        self.post_actions = {
            "linked": ("Record physical return", self.post_linked_return),
            "manual": ("Record manual return", self.post_manual_return),
            "credit": ("Issue credit note", self.issue_credit),
            "cancel": ("Cancel invoice and restore stock", self.cancel_invoice),
        }

        self.show_mode(None)
        self.install_content(self.content)

    @staticmethod
    def _hint(parent, text):
        options = {"textvariable": text} if isinstance(text, tk.Variable) else {"text": text}
        label = ttk.Label(parent, width=1, wraplength=520, justify="left", style="DashboardMuted.TLabel", **options)
        label.pack(fill="x", pady=(0, 4))

        def wrap(event):
            width = max(60, event.width - 4)
            if int(label.cget("wraplength")) != width:
                label.configure(wraplength=width)

        label.bind("<Configure>", wrap)

    def show_mode(self, mode):
        self.mode = mode
        for panel in (self.chooser, self.invoice_panel, *self.panels.values(), *self.histories.values()):
            panel.pack_forget()
        self.show_history.set(False)
        if mode is None:
            self.mode_title.set("Stock Returns")
            self.back.pack_forget()
            self.actions.grid_remove()
            self.chooser.pack(fill="x")
        else:
            self.mode_title.set(self.mode_titles[mode])
            self.back.pack(side="right")
            self.actions.grid()
            self.history_button.configure(text="Show " + {
                "linked": "return history", "manual": "return history",
                "credit": "credit note history", "cancel": "cancellation history",
            }[mode])
            label, command = self.post_actions[mode]
            self.post_button.configure(text=label, command=command,
                                       style="Danger.TButton" if mode == "cancel" else "Accent.TButton")
            self.panels[mode].pack(fill="both", expand=True)
            if mode != "manual":
                self.invoice_panel.pack(fill="x", pady=(0, 7), before=self.panels[mode])
            self.refresh()
        self.refresh_geometry()
        self.canvas.yview_moveto(0)

    @staticmethod
    def _clear(tree):
        tree.delete(*tree.get_children())

    def _build_invoice_picker(self):
        box = self.invoice_panel = ttk.LabelFrame(self.content, text="Find the original sales invoice", padding=8)
        row = ttk.Frame(box)
        row.pack(fill="x")
        _columns(row, 2)
        find = ttk.Frame(row)
        self.invoice_search = tk.StringVar(self)
        self.invoice_search_entry = ttk.Entry(find, textvariable=self.invoice_search, width=13)
        self.invoice_search_entry.pack(side="left", fill="x", expand=True)
        self.invoice_search_entry.bind("<Return>", lambda _event: self.refresh_invoices())
        ttk.Button(find, text="Search", command=self.refresh_invoices).pack(side="left", padx=(5, 0))
        _field(row, "Search", find, "Use the invoice number, customer name or phone.", 0, 0)
        self.invoice_choice = ttk.Combobox(row, state="readonly", width=18)
        self.invoice_choice.bind("<<ComboboxSelected>>", self._on_invoice_selected)
        _field(row, "Invoice", self.invoice_choice, "Check the invoice and customer before continuing.", 0, 1)
        self.invoice_info = tk.StringVar(self, "Select a finalized invoice.")
        self._hint(box, self.invoice_info)

    def _date_field(self, parent, value):
        field = DatePickerField(parent, width=11, allow_clear=False)
        field.entry.configure(textvariable=value)
        return field

    def _build_physical_returns(self):
        parent = self.panels["linked"]
        _tip(parent, "Record goods received from a customer. Resalable parts return to available stock. Defective items are recorded separately. Use a credit note for a financial correction.")
        box = ttk.LabelFrame(parent, text="Products on this invoice", padding=8)
        box.pack(fill="x", pady=(0, 7))
        _tip(box, "Choose a product and its original stock batch. The table shows how many units can still be returned.")
        self.source_tree = stock_table(box, (
            ("product", "Product", 150), ("sku", "SKU / Product Code", 140),
            ("batch", "Original stock batch", 145), ("sold", "Sold", 75),
            ("returned", "Returned", 80), ("remaining", "Still returnable", 117),
            ("cost", "Purchase cost / unit", 130),
        ), rows=3)
        self.source_tree.bind("<<TreeviewSelect>>", self._on_source_selected)

        form = ttk.Frame(box)
        form.pack(fill="x", pady=(6, 0))
        _columns(form, 2)
        self.return_qty = tk.StringVar(self)
        self.return_condition = tk.StringVar(self, "Good / Resalable")
        _field(form, "Quantity to return", ttk.Entry(form, textvariable=self.return_qty, width=12),
               "Enter the number of units you received back.", 0, 0)
        _field(form, "Condition", ttk.Combobox(form, textvariable=self.return_condition, state="readonly",
               values=("Good / Resalable", "Defective"), width=15),
               "Choose whether the part can go back on sale.", 0, 1)
        ttk.Button(box, text="Add selected item", style="Accent.TButton", command=self.add_linked_return_line).pack(anchor="w")

        review = ttk.LabelFrame(parent, text="Items to return", padding=8)
        review.pack(fill="x", pady=(0, 7))
        self.staged_tree = stock_table(review, (
            ("product", "Product", 220), ("qty", "Quantity", 90),
            ("condition", "Condition", 130), ("cost", "Returned cost", 130),
        ), rows=2)
        actions = ttk.Frame(review)
        actions.pack(fill="x", pady=(5, 0))
        ttk.Button(actions, text="Remove selected item", command=self.remove_staged_return_line).pack(side="left")
        ttk.Button(actions, text="Clear items", command=self.clear_staged_returns).pack(side="left", padx=6)
        self.return_date, self.return_reason, self.return_remarks = self._return_details(parent)

    def _return_details(self, parent):
        details = ttk.LabelFrame(parent, text="Return details", padding=8)
        details.pack(fill="x")
        _columns(details, 2)
        day = tk.StringVar(self, date.today().isoformat())
        reason = tk.StringVar(self)
        notes = tk.StringVar(self)
        _field(details, "Return date", self._date_field(details, day), "Use the day the goods came back.", 0, 0)
        _field(details, "Reason", ttk.Entry(details, textvariable=reason, width=16),
               "Explain why the customer returned the goods.", 0, 1)
        _field(details, "Notes (optional)", ttk.Entry(details, textvariable=notes, width=16),
               "Add a reference or detail that will help you later.", 3, 0, span=2)
        return day, reason, notes

    def _build_manual_returns(self):
        parent = self.panels["manual"]
        _tip(parent, "Use this for goods you physically received back when you cannot match the original invoice. Verify who returned the item and what it cost your shop.")
        form = ttk.LabelFrame(parent, text="Returned product", padding=8)
        form.pack(fill="x", pady=(0, 7))
        _columns(form, 3)
        self.manual_customer = tk.StringVar(self)
        self.manual_product = tk.StringVar(self)
        self.manual_qty = tk.StringVar(self)
        self.manual_cost = tk.StringVar(self)
        self.manual_condition = tk.StringVar(self, "Good / Resalable")
        self.manual_confirm = tk.BooleanVar(self)
        self.manual_product_choice = ttk.Combobox(form, textvariable=self.manual_product, state="readonly", width=14)
        _field(form, "Customer name", ttk.Entry(form, textvariable=self.manual_customer, width=14),
               "Enter the name of the customer who returned the item.", 0, 0)
        _field(form, "Product", self.manual_product_choice, "Choose the product you received back.", 0, 1)
        _field(form, "Quantity", ttk.Entry(form, textvariable=self.manual_qty, width=12),
               "Enter the number returned, in its usual unit.", 0, 2)
        _field(form, "Verified unit cost (PKR)", ttk.Entry(form, textvariable=self.manual_cost, width=12),
               "Enter the verified purchase cost of one unit.", 3, 0)
        _field(form, "Condition", ttk.Combobox(form, textvariable=self.manual_condition, state="readonly",
               values=("Good / Resalable", "Defective"), width=14),
               "Choose whether the item is fit for sale.", 3, 1)
        self.manual_date, self.manual_reason, self.manual_remarks = self._return_details(parent)
        ttk.Checkbutton(parent, text="I have verified the customer, returned item and unit cost.",
                        variable=self.manual_confirm).pack(anchor="w", pady=(6, 0))

    def _build_credit_notes(self):
        parent = self.panels["credit"]
        _tip(parent, "Use a credit note for price corrections or allowances. It adjusts the sales and profit reports. Stock, payments and the amount due are handled separately.")
        form = ttk.LabelFrame(parent, text="Credit note details", padding=8)
        form.pack(fill="x")
        _columns(form, 2)
        self.credit_item = tk.StringVar(self)
        self.credit_amount = tk.StringVar(self)
        self.credit_date = tk.StringVar(self, date.today().isoformat())
        self.credit_reason = tk.StringVar(self)
        self.credit_return_link = tk.StringVar(self, "No physical-return link")
        self.credit_item_choice = ttk.Combobox(form, textvariable=self.credit_item, state="readonly", width=18)
        self.credit_return_choice = ttk.Combobox(form, textvariable=self.credit_return_link, state="readonly", width=16)
        _field(form, "Invoice product", self.credit_item_choice, "Choose the item the credit applies to.", 0, 0)
        _field(form, "Credit amount (PKR)", ttk.Entry(form, textvariable=self.credit_amount, width=12),
               "Enter the amount to credit up to the remaining credit limit.", 0, 1)
        _field(form, "Issue date", self._date_field(form, self.credit_date), "Use the day you issue the credit note.", 3, 0)
        _field(form, "Related return (optional)", self.credit_return_choice,
               "Link a previously recorded return, if applicable.", 3, 1)
        _field(form, "Reason", ttk.Entry(form, textvariable=self.credit_reason, width=16),
               "Explain the price correction or allowance.", 6, 0, span=2)
        self.credit_authorized = tk.BooleanVar(self)
        ttk.Checkbutton(parent, text="I authorize this financial correction.",
                        variable=self.credit_authorized).pack(anchor="w", pady=(6, 0))

    def _build_cancellations(self):
        parent = self.panels["cancel"]
        _tip(parent, "Cancel an invoice only if it has no payments, returns or credit notes. Cancelling reverses the sale and restores its products to stock.")
        form = ttk.LabelFrame(parent, text="Cancellation details", padding=8)
        form.pack(fill="x")
        _columns(form, 2)
        self.cancel_date = tk.StringVar(self, date.today().isoformat())
        self.cancel_reason = tk.StringVar(self)
        _field(form, "Cancellation date", self._date_field(form, self.cancel_date),
               "Use the day you cancel the sale.", 0, 0)
        _field(form, "Reason", ttk.Entry(form, textvariable=self.cancel_reason, width=16),
               "Explain why the whole invoice should be reversed.", 0, 1)

    def _build_history(self):
        returns = ttk.LabelFrame(self.content, text="Physical return history", padding=8)
        _tip(returns, "Review recorded product returns, including returns without an invoice.")
        self.return_history_tree = stock_table(returns, (
            ("ref", "Return reference", 125), ("date", "Date", 100), ("invoice", "Original invoice", 130),
            ("customer", "Customer", 145), ("lines", "Items", 75), ("qty", "Quantity", 80),
            ("cost", "Returned cost", 115), ("reason", "Reason", 150),
        ))
        credits = ttk.LabelFrame(self.content, text="Credit note history", padding=8)
        _tip(credits, "Review financial credits, their original invoices and any linked returns.")
        self.credit_history_tree = stock_table(credits, (
            ("number", "Credit note", 125), ("date", "Issue date", 100),
            ("invoice", "Original invoice", 130), ("amount", "Amount", 110),
            ("return", "Linked return", 125), ("reason", "Reason", 200),
        ))
        cancelled = ttk.LabelFrame(self.content, text="Invoice cancellation history", padding=8)
        _tip(cancelled, "Review cancelled invoices and why they were reversed.")
        self.cancel_history_tree = stock_table(cancelled, (
            ("invoice", "Invoice", 125), ("date", "Cancellation date", 140),
            ("customer", "Customer", 200), ("reason", "Reason", 245),
        ))
        self.histories = {"linked": returns, "manual": returns, "credit": credits, "cancel": cancelled}

    def _toggle_history(self):
        panel = self.histories[self.mode]
        if self.show_history.get():
            self.refresh_histories()
            panel.pack(fill="both", expand=True, pady=(8, 0))
            self.refresh_geometry()
            self.canvas.yview_moveto(1)
        else:
            panel.pack_forget()
            self.refresh_geometry()

    def refresh(self):
        if self.mode == "manual":
            self.refresh_products()
        elif self.mode:
            self.refresh_invoices()
        if self.show_history.get():
            self.refresh_histories()

    def refresh_products(self):
        try:
            rows = active_products(self.app.conn)
            labels = [f"{row['sku']} — {row['product_name']}" for row in rows]
            self.manual_product_choice["values"] = labels
            if self.manual_product.get() not in labels:
                self.manual_product.set(labels[0] if labels else "")
            self.manual_products = {label: row["id"] for label, row in zip(labels, rows)}
        except (sqlite3.Error, ValueError) as exc:
            self.app.status.set("Return product list warning: " + str(exc))

    def refresh_invoices(self):
        try:
            rows = find_collective_invoices(self.app.conn, self.invoice_search.get())
            previous = self.selected_sale_id
            self.invoice_rows = {}
            labels = []
            for row in rows:
                label = (
                    f"{row['invoice_number']} · {row['customer']} · "
                    f"Outstanding {format_pkr(int(row['outstanding_paisa']))}"
                )
                self.invoice_rows[label] = row
                labels.append(label)
            self.invoice_choice["values"] = labels
            selected = next((label for label, row in self.invoice_rows.items() if row["id"] == previous), None)
            if selected:
                self.invoice_choice.set(selected)
                self._load_selected_invoice()
            else:
                self.invoice_choice.set("")
                self.selected_sale_id = None
                self._clear_invoice_views()
        except (sqlite3.Error, ValueError) as exc:
            messagebox.showerror("Invoice search", str(exc), parent=self)

    def _on_invoice_selected(self, _event=None):
        self._load_selected_invoice()

    def _load_selected_invoice(self):
        row = self.invoice_rows.get(self.invoice_choice.get())
        previous_sale_id = self.selected_sale_id
        self.selected_sale_id = row["id"] if row else None
        if row is None:
            self._clear_invoice_views()
            return
        if previous_sale_id != self.selected_sale_id:
            self.clear_staged_returns()
            self.credit_amount.set("")
            self.credit_reason.set("")
            self.credit_authorized.set(False)
            self.cancel_reason.set("")
        self.invoice_info.set(
            f"{row['invoice_number']} · {row['customer']} · Sold By {row['distributor']} · "
            f"Total {format_pkr(int(row['grand_total_paisa']))} · "
            f"Paid {format_pkr(int(row['paid_paisa']))} · "
            f"Outstanding {format_pkr(int(row['outstanding_paisa']))}"
        )
        self._load_return_sources()
        self._load_credit_options()

    def _clear_invoice_views(self):
        self._clear(self.source_tree)
        self._clear(self.staged_tree)
        self.source_rows = {}
        self.credit_item_rows = {}
        self.return_link_rows = {}
        self.credit_item_choice["values"] = []
        self.credit_item_choice.set("")
        self.credit_return_choice["values"] = ["No physical-return link"]
        self.credit_return_link.set("No physical-return link")
        self.invoice_info.set("Choose a finalized invoice from the list." if self.invoice_rows else "No matching finalized invoices.")
        self.clear_staged_returns()

    def _load_return_sources(self):
        self._clear(self.source_tree)
        self.source_rows = {}
        if not self.selected_sale_id:
            return
        for index, row in enumerate(returnable_sources(self.app.conn, self.selected_sale_id)):
            key = f"source-{index}"
            self.source_rows[key] = row
            self.source_tree.insert(
                "", "end", iid=key,
                values=(
                    row["product_name_snapshot"], row["sku_snapshot"],
                    f"{str(row['received_at'])[:10]} · {str(row['source_batch_id'])[:6]}",
                    str(row["sold_from_batch"]), str(row["returned_from_batch"]),
                    str(row["returnable_quantity"]), format_pkr(int(row["unit_cost_paisa"])),
                ),
            )

    def _on_source_selected(self, _event=None):
        selected = self.source_tree.selection()
        if selected:
            row = self.source_rows.get(selected[0])
            if row:
                self.return_qty.set(str(row["returnable_quantity"]))

    def add_linked_return_line(self):
        if not self.selected_sale_id:
            messagebox.showwarning("Select invoice", "Select an assigned finalized invoice first.", parent=self)
            return
        selected = self.source_tree.selection()
        if not selected:
            messagebox.showwarning("Select product", "Select a sold product and its stock batch.", parent=self)
            return
        row = self.source_rows[selected[0]]
        try:
            qty = Decimal(self.return_qty.get().strip())
            if not qty.is_finite() or qty <= 0 or qty > Decimal(str(row["returnable_quantity"])):
                raise ValueError("Enter a positive quantity no greater than the returnable quantity.")
            if qty.as_tuple().exponent < -3:
                raise ValueError("Quantity supports no more than three decimal places.")
        except (ValueError, ArithmeticError) as exc:
            messagebox.showwarning("Invalid return quantity", str(exc), parent=self)
            return
        key = (row["sale_item_id"], row["source_batch_id"])
        if any((item["sale_item_id"], item["source_batch_id"]) == key for item in self.staged_returns):
            messagebox.showwarning("Duplicate line", "This invoice product and stock batch is already staged.", parent=self)
            return
        condition = {
            "Good / Resalable": "GOOD_RESELLABLE",
            "Defective": "DEFECTIVE",
        }.get(self.return_condition.get(), "")
        if not condition:
            messagebox.showwarning("Select condition", "Choose Good / Resalable or Defective.", parent=self)
            return
        staged = {
            "sale_item_id": row["sale_item_id"],
            "source_batch_id": row["source_batch_id"],
            "product_id": row["product_id"],
            "product_name": row["product_name_snapshot"],
            "quantity": format(qty, "f"),
            "condition": condition,
            "unit_cost_paisa": int(row["unit_cost_paisa"]),
        }
        self.staged_returns.append(staged)
        self._refresh_staged_tree()

    def _refresh_staged_tree(self):
        self._clear(self.staged_tree)
        for index, row in enumerate(self.staged_returns):
            self.staged_tree.insert(
                "", "end", iid=str(index),
                values=(
                    row["product_name"], row["quantity"],
                    "Good / Resalable" if row["condition"] == "GOOD_RESELLABLE" else "Defective",
                    format_pkr(line_total_paisa(Decimal(row["quantity"]), int(row["unit_cost_paisa"]))),
                ),
            )

    def remove_staged_return_line(self):
        selected = self.staged_tree.selection()
        if not selected:
            return
        index = int(selected[0])
        if 0 <= index < len(self.staged_returns):
            self.staged_returns.pop(index)
            self._refresh_staged_tree()

    def clear_staged_returns(self):
        self.staged_returns = []
        if hasattr(self, "staged_tree"):
            self._clear(self.staged_tree)

    def post_linked_return(self):
        if not self.selected_sale_id:
            messagebox.showwarning("Select invoice", "Select an assigned finalized invoice first.", parent=self)
            return
        if not self.staged_returns:
            messagebox.showwarning("No return lines", "Add at least one product line to the return.", parent=self)
            return
        if not self.return_reason.get().strip():
            messagebox.showwarning("Reason required", "Enter the reason for this physical return.", parent=self)
            return
        if not messagebox.askyesno(
            "Confirm physical return",
            "Post this permanent physical return?\n\n"
            "Good/resalable stock will return to available inventory. Defective stock will remain excluded. "
            "No credit note or refund will be created.",
            parent=self,
        ):
            return
        lines = [
            {
                "sale_item_id": row["sale_item_id"],
                "source_batch_id": row["source_batch_id"],
                "quantity": row["quantity"],
                "condition": row["condition"],
            }
            for row in self.staged_returns
        ]
        try:
            result = post_collective_sales_return(
                self.app.conn,
                sale_id=self.selected_sale_id,
                return_date=self.return_date.get(),
                lines=lines,
                reason=self.return_reason.get(),
                remarks=self.return_remarks.get(),
                idempotency_key=self.return_request_key,
            )
            self.return_request_key = str(uuid.uuid4())
            self.clear_staged_returns()
            self.return_reason.set("")
            self.return_remarks.set("")
            self.app.refresh_all()
            messagebox.showinfo(
                "Physical return posted",
                f"{result['return_reference']} recorded.\n"
                f"Lines: {result['line_count']}\n"
                f"Returned cost: {format_pkr(result['returned_cost_paisa'])}\n"
                "Customer receivable and payment history were not changed.",
                parent=self,
            )
        except (ValueError, sqlite3.Error) as exc:
            messagebox.showerror("Physical return not posted", str(exc), parent=self)

    def post_manual_return(self):
        product_id = getattr(self, "manual_products", {}).get(self.manual_product.get())
        if not product_id:
            messagebox.showwarning("Select product", "Select a product for this manual return.", parent=self)
            return
        if not self.manual_customer.get().strip():
            messagebox.showwarning("Customer required", "Enter the customer name.", parent=self)
            return
        if not self.manual_confirm.get():
            messagebox.showwarning(
                "Verification required",
                "Tick the verification box after checking the customer and manual unit cost.",
                parent=self,
            )
            return
        if not self.manual_reason.get().strip():
            messagebox.showwarning(
                "Reason required",
                "Enter the reason for this return.",
                parent=self,
            )
            return
        if not messagebox.askyesno(
            "Confirm manual return",
            "Post an unmatched manual return using the manually verified unit cost?\n"
            "This will not be attributed to an invoice or create a credit note.",
            parent=self,
        ):
            return
        try:
            result = post_collective_sales_return(
                self.app.conn,
                sale_id=None,
                return_date=self.manual_date.get(),
                lines=[{
                    "product_id": product_id,
                    "quantity": self.manual_qty.get(),
                    "condition": {
                        "Good / Resalable": "GOOD_RESELLABLE",
                        "Defective": "DEFECTIVE",
                    }.get(self.manual_condition.get(), ""),
                    "manual_unit_cost": self.manual_cost.get(),
                }],
                customer_name=self.manual_customer.get(),
                reason=self.manual_reason.get(),
                remarks=self.manual_remarks.get(),
                manual_confirmed=bool(self.manual_confirm.get()),
                idempotency_key=self.manual_request_key,
            )
            self.manual_request_key = str(uuid.uuid4())
            self.manual_customer.set("")
            self.manual_qty.set("")
            self.manual_cost.set("")
            self.manual_confirm.set(False)
            self.manual_reason.set("")
            self.manual_remarks.set("")
            self.app.refresh_all()
            messagebox.showinfo(
                "Manual return posted",
                f"{result['return_reference']} recorded.\n"
                "No invoice receivable, credit note or refund was created.",
                parent=self,
            )
        except (ValueError, sqlite3.Error) as exc:
            messagebox.showerror("Manual return not posted", str(exc), parent=self)

    def _load_credit_options(self):
        previous_item = self.credit_item.get()
        previous_return = self.credit_return_link.get()
        self.credit_item_rows = {}
        self.return_link_rows = {}
        labels = []
        links = ["No physical-return link"]
        if not self.selected_sale_id:
            self.credit_item_choice["values"] = []
            self.credit_item_choice.set("")
            self.credit_return_choice["values"] = links
            self.credit_return_link.set(links[0])
            return
        for row in creditable_items(self.app.conn, self.selected_sale_id):
            label = (
                f"{row['sku_snapshot']} — {row['product_name_snapshot']} · "
                f"Line {row['sale_item_id'][:8]} · "
                f"Remaining credit {format_pkr(int(row['remaining_credit_paisa']))}"
            )
            self.credit_item_rows[label] = row
            labels.append(label)
        self.credit_item_choice["values"] = labels
        self.credit_item_choice.set(previous_item if previous_item in labels else next(iter(labels), ""))

        rows = self.app.conn.execute(
            """SELECT r.id,r.quantity_returned,si.product_name_snapshot,
                      si.sku_snapshot,r.product_condition,h.return_reference,h.return_date
               FROM collective_sales_return_lines r
               JOIN sales_returns h ON h.id=r.sales_return_id
               JOIN sale_items si ON si.id=r.sale_item_id
               WHERE h.original_sale_id=? AND r.legacy_sales_return_line_id IS NULL
               ORDER BY h.return_date DESC,h.return_reference,r.id""",
            (self.selected_sale_id,),
        ).fetchall()
        for row in rows:
            if self.app.conn.execute(
                "SELECT 1 FROM collective_credit_note_lines WHERE sales_return_line_id=?",
                (row["id"],),
            ).fetchone():
                continue
            label = (
                f"{row['return_reference']} · {row['sku_snapshot']} · "
                f"Qty {row['quantity_returned']} · {row['product_condition']} · {row['id'][:8]}"
            )
            self.return_link_rows[label] = dict(row)
            links.append(label)
        self.credit_return_choice["values"] = links
        self.credit_return_link.set(previous_return if previous_return in links else links[0])

    def issue_credit(self):
        if not self.selected_sale_id:
            messagebox.showwarning("Select invoice", "Select an assigned finalized invoice first.", parent=self)
            return
        selected_item = self.credit_item_rows.get(self.credit_item.get())
        if not selected_item:
            messagebox.showwarning("Select product line", "Choose an original invoice product line.", parent=self)
            return
        if not self.credit_authorized.get():
            messagebox.showwarning(
                "Authorization required",
                "Confirm the separate financial credit authorization.",
                parent=self,
            )
            return
        if not self.credit_reason.get().strip():
            messagebox.showwarning("Reason required", "Enter the credit-note reason.", parent=self)
            return
        selected_return = self.return_link_rows.get(self.credit_return_link.get())
        return_line_id = selected_return["id"] if selected_return else None
        if not messagebox.askyesno(
            "Confirm separate credit note",
            "Issue an immutable financial credit note?\n\n"
            "This does not refund cash, change physical stock, or reduce the customer outstanding balance.",
            parent=self,
        ):
            return
        try:
            result = issue_collective_credit_note(
                self.app.conn,
                sale_id=self.selected_sale_id,
                issue_date=self.credit_date.get(),
                sale_item_id=selected_item["sale_item_id"],
                amount=self.credit_amount.get(),
                reason=self.credit_reason.get(),
                sales_return_line_id=return_line_id,
            )
            self.credit_authorized.set(False)
            self.credit_amount.set("")
            self.credit_reason.set("")
            self.app.refresh_all()
            messagebox.showinfo(
                "Credit note issued",
                f"{result['credit_note_number']} issued for {format_pkr(result['amount_paisa'])}.\n"
                "Payment allocation and outstanding balance remain separate.",
                parent=self,
            )
        except (ValueError, sqlite3.Error) as exc:
            messagebox.showerror("Credit note not issued", str(exc), parent=self)

    def cancel_invoice(self):
        if not self.selected_sale_id:
            messagebox.showwarning("Select invoice", "Select an assigned finalized invoice first.", parent=self)
            return
        reason = self.cancel_reason.get().strip()
        if not reason:
            messagebox.showwarning("Reason required", "Enter the cancellation reason.", parent=self)
            return
        selected = self.invoice_rows.get(self.invoice_choice.get(), {})
        if int(selected.get("paid_paisa", 0)) > 0:
            messagebox.showwarning(
                "Invoice has payment",
                "This invoice has received a payment. Full cancellation is blocked.",
                parent=self,
            )
            return
        if not messagebox.askyesno(
            "Confirm invoice cancellation",
            f"Cancel invoice {selected['invoice_number']} for {selected['customer']} and restore its stock?\n\n"
            "This is permanent. It is blocked if a payment, physical return or credit note exists.",
            parent=self,
        ):
            return
        try:
            result = cancel_collective_unpaid_invoice(
                self.app.conn,
                sale_id=self.selected_sale_id,
                cancellation_date=self.cancel_date.get(),
                reason=reason,
            )
            self.cancel_reason.set("")
            self.app.refresh_all()
            messagebox.showinfo(
                "Invoice cancelled",
                f"{result['invoice_number']} cancelled.\n"
                f"Restored stock batches: {result['restored_fifo_batches']}",
                parent=self,
            )
        except (ValueError, sqlite3.Error) as exc:
            messagebox.showerror("Invoice not cancelled", str(exc), parent=self)

    def refresh_histories(self):
        try:
            self._clear(self.return_history_tree)
            for row in return_history(self.app.conn):
                self.return_history_tree.insert(
                    "", "end", iid=row["id"],
                    values=(
                        row["return_reference"], row["return_date"], row["invoice_number"],
                        row["customer"], row["line_count"], str(row["quantity_returned"]),
                        format_pkr(int(row["returned_cost_paisa"])), row["reason"],
                    ),
                )
            self._clear(self.credit_history_tree)
            for row in credit_note_history(self.app.conn):
                self.credit_history_tree.insert(
                    "", "end", iid=row["id"],
                    values=(
                        row["credit_note_number"], row["issue_date"], row["invoice_number"],
                        format_pkr(int(row["total_amount_paisa"])),
                        row["return_reference"] or "—", row["reason"],
                    ),
                )
            self._clear(self.cancel_history_tree)
            for row in cancellation_history(self.app.conn):
                self.cancel_history_tree.insert(
                    "", "end", iid=row["id"],
                    values=(
                        row["invoice_number"], row["cancellation_date"],
                        row["customer"], row["reason"] or "",
                    ),
                )
        except (sqlite3.Error, ValueError) as exc:
            self.app.status.set("Return / credit history warning: " + str(exc))
