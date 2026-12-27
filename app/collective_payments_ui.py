"""Collective Edition customer payment workspace (schemas 203-204)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import sqlite3
import uuid
import tkinter as tk
from tkinter import ttk
from . import shop_dialogs as messagebox

from scripts.money import format_pkr
from . import collective_theme as theme
from .collective_invoice_ui import METHODS, _columns, _field, _optional
from .collective_sales import price_paisa
from .page_scroll import ScrollPage
from .collective_payments import (
    CollectivePaymentError,
    customer_groups,
    customer_invoices,
    customer_payment_history,
    payment_summary,
    preview_receipt,
    post_payment,
)


METHOD_LABELS = {code: name for name, code in METHODS.items()}


class CollectivePaymentsTab(ScrollPage):
    """Customer receipts and invoice allocations for Collective Edition only."""

    def __init__(self, master, app):
        super().__init__(master, padding=(12, 8), background=theme.BG)
        self.app = app
        self.groups: dict[str, str] = {}
        self.customer_key: str | None = None
        self.invoices: dict[str, dict] = {}
        self.invoice_ids_by_label: dict[str, str] = {}
        self.staged: list[dict] = []
        self._posting = False
        self.step = "receipt"
        self.last_receipt_step = "receipt"
        self.payment_date = tk.StringVar(self, date.today().isoformat())
        self.payment_amount = tk.StringVar(self)
        self.payment_method = tk.StringVar(self, "Cash")
        self.other_method = tk.StringVar(self)
        self.reference = tk.StringVar(self)
        self.remarks = tk.StringVar(self)
        self.receipt_count_var = tk.StringVar(self, "0")
        self.collected_var = tk.StringVar(self, "Rs. 0.00")
        self.customer_info = tk.StringVar(self)
        self.allocation_status = tk.StringVar(self)

        # Keep the steps, totals and primary action outside the scrolling form.
        self.canvas.grid_configure(row=1)
        self.scrollbar.grid_configure(row=1)
        self.hscrollbar.grid_configure(row=2)
        self.rowconfigure(0, weight=0)
        self.rowconfigure(1, weight=1)
        self._build_header()

        choose = self.customer_section = ttk.Frame(self.body)
        choose.columnconfigure(0, weight=1)
        customer_row = ttk.Frame(choose)
        self.customer_choice = ttk.Combobox(customer_row, state="readonly", width=24)
        self.customer_choice.pack(side="left", fill="x", expand=True)
        self.customer_choice.bind("<<ComboboxSelected>>", self._on_customer_selected)
        ttk.Button(customer_row, text="Refresh", command=self.refresh).pack(side="left", padx=(6, 0))
        _field(choose, "Customer / quick invoice", customer_row,
               "Choose who paid. A quick invoice is a sale without a saved customer.", 0, 0)

        self.panels = {key: ttk.Frame(self.body) for key in ("receipt", "allocate", "history")}
        self._build_receipt(self.panels["receipt"])
        self._build_allocation(self.panels["allocate"])
        self._build_history(self.panels["history"])

        actions = ttk.Frame(self, padding=(12, 6))
        actions.grid(row=3, column=0, columnspan=2, sticky="ew")
        actions.columnconfigure(0, weight=1)
        summary = ttk.Label(actions, textvariable=self.allocation_status, style="DashboardMuted.TLabel",
                            width=1, wraplength=480, justify="left")
        summary.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        def wrap_summary(event):
            width = max(60, event.width - 4)
            if int(summary.cget("wraplength")) != width:
                summary.configure(wraplength=width)

        summary.bind("<Configure>", wrap_summary)
        self.back_button = ttk.Button(actions, text="Back", command=lambda: self.show_step("receipt"))
        self.back_button.grid(row=0, column=1, padx=(0, 6))
        self.primary_button = ttk.Button(actions, style="Accent.TButton")
        self.primary_button.grid(row=0, column=2)
        self.payment_amount.trace_add("write", lambda *_: self._update_allocation_status())
        self.payment_method.trace_add("write", lambda *_: self._toggle_other_method())
        self._toggle_other_method()
        self.show_step("receipt")
        self.refresh()

    def _build_header(self):
        header = ttk.Frame(self, padding=(14, 4))
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        bar = ttk.Frame(header)
        bar.pack(fill="x", pady=(0, 5))
        ttk.Label(bar, text="Customer Payment", style="Page.TLabel").pack(side="left")
        steps = ttk.Frame(bar)
        steps.pack(side="right")
        self.step_buttons = {}
        for key, title in (("receipt", "1. Receipt"), ("allocate", "2. Apply to invoices"),
                           ("history", "History & balances")):
            button = ttk.Button(steps, text=title, command=lambda k=key: self.show_step(k))
            button.pack(side="left", padx=(5, 0))
            self.step_buttons[key] = button

        cards = ttk.Frame(header)
        cards.pack(fill="x")
        _columns(cards, 2)
        for column, (title, variable, color) in enumerate((
            ("Total receipts", self.receipt_count_var, "#215BA4"),
            ("Total amount collected", self.collected_var, "#087550"),
        )):
            card = tk.Frame(cards, background=theme.WHITE, highlightthickness=1,
                            highlightbackground=theme.BORDER)
            card.grid(row=0, column=column, sticky="nsew", padx=(0, 4) if column == 0 else (4, 0))
            tk.Frame(card, height=3, background=color).pack(fill="x")
            tk.Label(card, text=title, bg=theme.WHITE, fg=theme.NAVY, font=(theme.FONT, 9, "bold"),
                     padx=9).pack(anchor="w", pady=(3, 0))
            tk.Label(card, textvariable=variable, bg=theme.WHITE, fg=color, font=(theme.FONT, 17, "bold"),
                     padx=9).pack(anchor="w", pady=(0, 3))

    def _build_receipt(self, parent):
        form = ttk.LabelFrame(parent, text="Receipt details", padding=(6, 4))
        form.pack(fill="x")
        _columns(form, 3)
        _field(form, "Payment date", ttk.Entry(form, textvariable=self.payment_date, width=12),
               "When the customer paid, in YYYY-MM-DD format.", 0, 0)
        _field(form, "Amount received (PKR)", ttk.Entry(form, textvariable=self.payment_amount, width=11),
               "Total money received before splitting it across invoices.", 0, 1)
        _field(form, "Payment method", ttk.Combobox(form, textvariable=self.payment_method,
               values=tuple(METHODS), state="readonly", width=12), "How the customer paid.", 0, 2)
        self.other_row = ttk.Frame(form)
        self.other_row.grid(row=3, column=0, columnspan=3, sticky="ew")
        self.other_row.columnconfigure(0, weight=1)
        _field(self.other_row, "Other method name", ttk.Entry(self.other_row, textvariable=self.other_method),
               "Describe the payment method when you select Other.", 0, 0)
        extras = _optional(parent, "Reference and remarks (optional)")
        _columns(extras, 2)
        _field(extras, "Reference", ttk.Entry(extras, textvariable=self.reference, width=16),
               "E.g. a bank transfer reference or cheque number.", 0, 0)
        _field(extras, "Remarks", ttk.Entry(extras, textvariable=self.remarks, width=16),
               "A short note to help you identify the receipt later.", 0, 1)

    def _build_allocation(self, parent):
        self.allocation_customer = tk.StringVar(self)
        ttk.Label(parent, textvariable=self.allocation_customer, style="DashboardMuted.TLabel",
                  wraplength=680).pack(anchor="w", padx=5, pady=(0, 5))
        fields = ttk.Frame(parent)
        fields.pack(fill="x")
        fields.columnconfigure(0, weight=2)
        fields.columnconfigure(1, weight=1)
        self.invoice_choice = ttk.Combobox(fields, state="readonly", width=24)
        self.invoice_choice.bind("<<ComboboxSelected>>",
                                 lambda _event: self.invoice_allocation_amount.delete(0, "end"))
        _field(fields, "Outstanding invoice", self.invoice_choice,
               "Choose which invoice to pay. Its unpaid balance is shown in the list.", 0, 0)
        self.invoice_allocation_amount = ttk.Entry(fields, width=12)
        _field(fields, "Amount to apply (PKR)", self.invoice_allocation_amount,
               "How much of this receipt goes to the selected invoice.", 0, 1)
        actions = ttk.Frame(parent)
        actions.pack(fill="x", pady=(0, 6))
        self.add_button = ttk.Button(actions, text="Add allocation", style="Accent.TButton",
                                     command=self.add_allocation)
        self.add_button.pack(side="left")
        ttk.Button(actions, text="Fill available amount",
                   command=self.fill_remaining_amount).pack(side="left", padx=6)
        ttk.Button(actions, text="Remove selected", command=self.remove_allocation).pack(side="right")
        ttk.Button(actions, text="Clear allocations", command=self.clear_allocations).pack(side="right", padx=6)

        items = ttk.LabelFrame(parent, text="Invoice allocations", padding=(6, 3))
        items.pack(fill="both", expand=True)
        self.allocation_tree = self._make_tree(
            items, (("invoice", "Invoice", 170), ("amount", "Amount applied", 150),
                    ("due", "Balance after payment", 175)), height=3,
        )

    def _build_history(self, parent):
        ttk.Label(parent, textvariable=self.customer_info, style="DashboardMuted.TLabel",
                  wraplength=680).pack(anchor="w", pady=(0, 5))
        ttk.Label(parent, text="Invoice balances", style="Section.TLabel").pack(anchor="w", pady=(0, 4))
        self.invoice_tree = self._make_tree(
            parent,
            (("invoice", "Invoice", 125), ("date", "Actual sale date", 115),
             ("total", "Invoice total", 125), ("paid", "Paid", 120), ("due", "Outstanding", 130)),
            height=4,
        )
        ttk.Button(parent, text="Use selected outstanding invoice",
                   command=self.use_selected_invoice).pack(anchor="w", pady=(3, 8))
        self.invoice_tree.bind("<Double-1>", lambda _event: self.use_selected_invoice())

        ttk.Label(parent, text="Payment history", style="Section.TLabel").pack(anchor="w", pady=(0, 4))
        self.history_tree = self._make_tree(
            parent,
            (("date", "Payment date", 100), ("invoice", "Invoice", 115),
             ("amount", "Applied amount", 125), ("method", "Method", 105),
             ("reference", "Reference", 135), ("receipt", "Receipt ID", 125)),
            height=5,
        )

    def show_step(self, key, *, validate=True):
        if key == "allocate" and validate:
            try:
                self._validate_receipt_fields()
                if not self.invoice_ids_by_label:
                    raise ValueError("This customer has no outstanding invoices.")
            except ValueError as exc:
                messagebox.showwarning("Check receipt details", str(exc), parent=self)
                return
        if key != "history":
            self.last_receipt_step = key
        self.step = key
        for name, panel in self.panels.items():
            panel.pack_forget()
            self.step_buttons[name].configure(style="WorkspaceActive.TButton" if name == key else "Workspace.TButton")
        self.customer_section.pack_forget()
        if key != "allocate":
            self.customer_section.pack(fill="x", pady=(0, 4))
        self.panels[key].pack(fill="both", expand=True)
        if key == "receipt":
            self.back_button.grid_remove()
            self.primary_button.configure(text="Next: Apply to invoices",
                                          command=lambda: self.show_step("allocate"))
        elif key == "allocate":
            self.back_button.grid()
            self.primary_button.configure(text="Record payment", command=self.record_payment)
        else:
            self.back_button.grid_remove()
            self.primary_button.configure(text="Back to receipt",
                                          command=lambda: self.show_step(self.last_receipt_step, validate=False))
        self.refresh_geometry()
        self.canvas.yview_moveto(0)

    def _validate_receipt_fields(self):
        if not self.customer_key:
            raise ValueError("Select the customer who paid.")
        amount = price_paisa(self.payment_amount.get(), "Amount received")
        if amount <= 0:
            raise ValueError("Amount received must be greater than zero.")
        day = self.payment_date.get().strip()
        try:
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError
        except ValueError as exc:
            raise ValueError("Enter the payment date in YYYY-MM-DD format.") from exc
        method = METHODS.get(self.payment_method.get())
        if not method:
            raise ValueError("Choose a payment method.")
        if method == "OTHER" and not self.other_method.get().strip():
            raise ValueError("Enter a name for the Other payment method.")
        return day, method

    @staticmethod
    def _make_tree(parent, columns, height=5):
        holder = ttk.Frame(parent)
        holder.pack(fill="both", expand=True, pady=(0, 2))
        keys = [item[0] for item in columns]
        tree = ttk.Treeview(holder, columns=keys, show="headings", height=height,
                            selectmode="browse")
        for key, heading, width in columns:
            tree.heading(key, text=heading)
            tree.column(key, width=width, minwidth=75,
                        anchor="e" if key in {"total", "paid", "due", "amount"} else "w")
        tree.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(holder, orient="vertical", command=tree.yview)
        horizontal = ttk.Scrollbar(holder, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        return tree

    @staticmethod
    def _clear_tree(tree):
        for item in tree.get_children():
            tree.delete(item)

    def _toggle_other_method(self):
        if self.payment_method.get() == "Other":
            self.other_row.grid()
        else:
            self.other_row.grid_remove()

    def refresh(self):
        try:
            groups = customer_groups(self.app.conn, include_fully_paid=True)
            self.groups = {}
            for group in groups:
                if group["invoice_count"]:
                    label = (f"{group['customer']} · {group['invoice_count']} eligible invoice(s) · "
                             f"Due {format_pkr(group['outstanding_paisa'])}")
                else:
                    label = f"{group['customer']} · No eligible invoices"
                if group.get("phone"):
                    label += f" · {group['phone']}"
                if not group["saved"]:
                    label += " · Quick invoice"
                choice = label
                position = 1
                while choice in self.groups:
                    position += 1
                    choice = f"{label} ({position})"
                self.groups[choice] = group["key"]
            previous = self.customer_key
            self.customer_choice["values"] = tuple(self.groups)
            selected = next((label for label, key in self.groups.items() if key == previous),
                            next(iter(self.groups), ""))
            self.customer_choice.set(selected)
            if selected:
                self._on_customer_selected()
            else:
                self.customer_key = None
                self._clear_customer_view()
            summary = payment_summary(self.app.conn)
            self.receipt_count_var.set(str(summary["receipt_count"]))
            self.collected_var.set(format_pkr(summary["collected_paisa"]))
        except (sqlite3.Error, ValueError, CollectivePaymentError) as exc:
            messagebox.showerror("Customer payments", str(exc), parent=self)

    def _clear_customer_view(self):
        self.invoices = {}
        self.invoice_ids_by_label = {}
        self.invoice_choice["values"] = []
        self.invoice_choice.set("")
        self._clear_tree(self.invoice_tree)
        self._clear_tree(self.history_tree)
        self.customer_info.set("No finalized assigned invoices are available.")
        self.allocation_customer.set(self.customer_info.get())
        self.clear_allocations()

    def _on_customer_selected(self, _event=None):
        new_key = self.groups.get(self.customer_choice.get())
        if new_key != self.customer_key:
            self.clear_allocations()
            self.invoice_allocation_amount.delete(0, "end")
        self.customer_key = new_key
        self._load_customer()

    def _load_customer(self):
        previous_invoice = self.invoice_ids_by_label.get(self.invoice_choice.get())
        self._clear_tree(self.invoice_tree)
        self._clear_tree(self.history_tree)
        self.invoices = {}
        self.invoice_ids_by_label = {}
        self.invoice_choice["values"] = []
        self.invoice_choice.set("")
        if not self.customer_key:
            self.customer_info.set("Select a customer to view invoices.")
            self.allocation_customer.set(self.customer_info.get())
            self._update_allocation_status()
            return
        rows = customer_invoices(self.app.conn, self.customer_key, include_paid=True)
        choices = []
        outstanding_total = 0
        for row in rows:
            sale_id = row["id"]
            self.invoices[sale_id] = row
            due = int(row["outstanding_amount_paisa"])
            outstanding_total += due
            self.invoice_tree.insert(
                "", "end", iid=sale_id,
                values=(row["invoice_number"], row["actual_sale_date"],
                        format_pkr(int(row["grand_total_paisa"])),
                        format_pkr(int(row["amount_paid_paisa"])), format_pkr(due)),
            )
            if due > 0:
                label = f"{row['invoice_number']} — Due {format_pkr(due)}"
                choices.append(label)
                self.invoice_ids_by_label[label] = sale_id
        self.invoice_choice["values"] = choices
        previous_label = next((label for label, ident in self.invoice_ids_by_label.items()
                               if ident == previous_invoice), None)
        if choices:
            self.invoice_choice.set(previous_label or choices[0])
        if not previous_label:
            self.invoice_allocation_amount.delete(0, "end")
        if rows:
            summary = f"{len(choices)} unpaid invoice(s)  ·  Outstanding {format_pkr(outstanding_total)}"
            self.customer_info.set(summary)
        else:
            self.customer_info.set("No eligible invoices for this customer. Historical investor-linked invoices are ineligible for new receipts.")
        name = self.customer_choice.get().split(" · ", 1)[0]
        self.allocation_customer.set(f"{name}  ·  {self.customer_info.get()}")
        for index, row in enumerate(customer_payment_history(self.app.conn, self.customer_key)):
            self.history_tree.insert(
                "", "end", iid=f"{row['payment_id']}:{row['sale_id']}:{index}",
                values=(row["payment_date"], row["invoice_number"],
                        format_pkr(int(row["amount_allocated_paisa"])),
                        METHOD_LABELS.get(row["payment_method"], row["payment_method"]),
                        row["reference_number"] or "",
                        row["payment_id"][:12]),
            )
        self._render_allocations()

    def _staged_for_invoice(self, sale_id):
        return sum(item["amount_paisa"] for item in self.staged if item["sale_id"] == sale_id)

    def _update_allocation_status(self):
        try:
            total_paisa = price_paisa(self.payment_amount.get(), "Payment amount")
        except ValueError:
            total_paisa = 0
        assigned = sum(item["amount_paisa"] for item in self.staged)
        remaining = total_paisa - assigned
        label = "Remaining to allocate" if remaining >= 0 else "Over-allocated"
        self.allocation_status.set(
            f"Received: {format_pkr(total_paisa)}  |  Allocated: {format_pkr(assigned)}  |  "
            f"{label}: {format_pkr(abs(remaining))}"
        )

    def use_selected_invoice(self):
        selected = self.invoice_tree.selection()
        if not selected:
            messagebox.showinfo("Select invoice", "Select an outstanding invoice first.", parent=self)
            return
        label = next((name for name, ident in self.invoice_ids_by_label.items()
                      if ident == selected[0]), None)
        if label is None:
            messagebox.showinfo("Invoice paid", "This invoice has no outstanding balance.", parent=self)
            return
        if self.invoice_choice.get() != label:
            self.invoice_allocation_amount.delete(0, "end")
        self.invoice_choice.set(label)
        try:
            self._validate_receipt_fields()
        except ValueError:
            self.show_step("receipt")
        else:
            self.show_step("allocate", validate=False)
            self.invoice_allocation_amount.focus_set()

    def fill_remaining_amount(self):
        """Suggest an amount only; allocation and posting still require explicit actions."""
        try:
            sale_id = self.invoice_ids_by_label.get(self.invoice_choice.get())
            if not sale_id or sale_id not in self.invoices:
                raise ValueError("Select an outstanding invoice first.")
            if any(item["sale_id"] == sale_id for item in self.staged):
                raise ValueError("This invoice is already in the allocation list.")
            total = price_paisa(self.payment_amount.get(), "Payment amount")
            remaining = total - sum(item["amount_paisa"] for item in self.staged)
            due = int(self.invoices[sale_id]["outstanding_amount_paisa"])
            amount = min(remaining, due)
            if amount <= 0:
                raise ValueError("Enter a receipt amount with an unallocated balance first.")
            self.invoice_allocation_amount.delete(0, "end")
            self.invoice_allocation_amount.insert(0, f"{Decimal(amount) / Decimal('100'):.2f}")
        except (ValueError, CollectivePaymentError) as exc:
            messagebox.showwarning("Payment allocation", str(exc), parent=self)

    def add_allocation(self):
        try:
            if not self.customer_key:
                raise ValueError("Select a customer first.")
            label = self.invoice_choice.get()
            sale_id = self.invoice_ids_by_label.get(label)
            if not sale_id:
                raise ValueError("Select an outstanding invoice.")
            amount_paisa = price_paisa(self.invoice_allocation_amount.get(), "Allocated amount")
            if amount_paisa <= 0:
                raise ValueError("Allocated amount must be greater than zero.")
            total = price_paisa(self.payment_amount.get(), "Amount received")
            remaining = total - sum(item["amount_paisa"] for item in self.staged)
            if amount_paisa > remaining:
                raise ValueError(f"Only {format_pkr(max(0, remaining))} remains to be allocated.")
            invoice = self.invoices[sale_id]
            remaining_due = int(invoice["outstanding_amount_paisa"]) - self._staged_for_invoice(sale_id)
            if amount_paisa > remaining_due:
                raise ValueError(f"Allocation exceeds the remaining invoice balance ({format_pkr(remaining_due)}).")
            if any(item["sale_id"] == sale_id for item in self.staged):
                raise ValueError("This invoice is already in the allocation list.")
            self.staged.append({"sale_id": sale_id, "invoice_number": invoice["invoice_number"],
                                "amount_paisa": amount_paisa})
            self._render_allocations()
            self.invoice_allocation_amount.delete(0, "end")
        except (ValueError, CollectivePaymentError) as exc:
            messagebox.showwarning("Payment allocation", str(exc), parent=self)

    def _render_allocations(self):
        self._clear_tree(self.allocation_tree)
        for item in self.staged:
            invoice = self.invoices.get(item["sale_id"])
            balance = "Unavailable"
            if invoice is not None:
                pending = int(invoice["outstanding_amount_paisa"]) - item["amount_paisa"]
                balance = format_pkr(pending) if pending >= 0 else "Check amount"
            self.allocation_tree.insert(
                "", "end", iid=item["sale_id"],
                values=(item["invoice_number"], format_pkr(item["amount_paisa"]), balance),
            )
        self._update_allocation_status()

    def remove_allocation(self):
        selected = self.allocation_tree.selection()
        if not selected:
            return
        sale_id = selected[0]
        self.staged = [item for item in self.staged if item["sale_id"] != sale_id]
        self._render_allocations()

    def clear_allocations(self):
        self.staged = []
        if hasattr(self, "allocation_tree"):
            self._clear_tree(self.allocation_tree)
        if hasattr(self, "allocation_status"):
            self._update_allocation_status()

    def record_payment(self):
        if self._posting:
            return
        self._posting = True
        try:
            self._confirm_payment()
        finally:
            self._posting = False

    def _confirm_payment(self):
        try:
            day, method = self._validate_receipt_fields()
            if not self.staged:
                raise ValueError("Allocate the receipt to at least one invoice.")
            allocations = [
                {"sale_id": item["sale_id"],
                 "amount": f"{Decimal(item['amount_paisa']) / Decimal('100'):.2f}"}
                for item in self.staged
            ]
            preview = preview_receipt(
                self.app.conn, customer_key=self.customer_key,
                amount=self.payment_amount.get(), invoice_allocations=allocations,
            )
            summary = "\n".join(
                f"{item['invoice_number']}: {format_pkr(item['amount_paisa'])}"
                for item in self.staged
            )
            confirmed = messagebox.askyesno(
                "Confirm customer receipt",
                f"Record {format_pkr(preview['total_paisa'])}?\n\n{summary}\n\n"
                "This will permanently post the receipt and update invoice balances.",
                parent=self,
            )
            if not confirmed:
                return
            result = post_payment(
                self.app.conn,
                customer_key=self.customer_key,
                payment_date=day,
                amount=self.payment_amount.get().strip(),
                payment_method=method,
                other_method_name=self.other_method.get().strip(),
                reference_number=self.reference.get().strip(),
                remarks=self.remarks.get().strip(),
                invoice_allocations=allocations,
                idempotency_key=str(uuid.uuid4()),
            )
            messagebox.showinfo(
                "Payment recorded",
                f"Receipt recorded successfully.\nReceipt ID: {result['payment_id']}\n"
                f"Amount: {format_pkr(result['amount_paisa'])}",
                parent=self,
            )
            self.staged = []
            self.payment_amount.set("")
            self.reference.set("")
            self.remarks.set("")
            self.invoice_allocation_amount.delete(0, "end")
            self._render_allocations()
            self.show_step("receipt")
            self.app.refresh_all()
            self.app.status.set("Customer receipt recorded and invoice balances updated.")
        except (sqlite3.Error, ValueError, CollectivePaymentError) as exc:
            messagebox.showerror("Cannot record customer payment", str(exc), parent=self)
