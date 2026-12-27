"""Guided invoice draft controls used by the Collective Sales workspace."""
from __future__ import annotations

from datetime import date
import sqlite3
import tkinter as tk
from tkinter import ttk
from . import shop_dialogs as messagebox
from . import shop_dialogs as simpledialog

from . import collective_theme as theme
from .collective_inventory import save_distributor
from .collective_sales import CHECKOUT_STATUSES

SALE_TYPES = {"Pre-order": "PRE_ORDER", "Distribution run": "DISTRIBUTION_RUN"}
METHODS = {
    "Cash": "CASH", "Bank transfer": "BANK_TRANSFER", "Easypaisa": "EASYPAISA",
    "JazzCash": "JAZZCASH", "Cheque": "CHEQUE", "Other": "OTHER",
}


def _field(parent, title, widget, hint, row, column, *, span=1):
    label = ttk.Label(parent, text=title, font=(theme.FONT, 10, "bold"))
    label.grid(row=row, column=column, columnspan=span, sticky="w", padx=5)
    widget.grid(row=row + 1, column=column, columnspan=span, sticky="ew", padx=5, pady=(2, 0))
    help_text = {"textvariable": hint} if isinstance(hint, tk.Variable) else {"text": hint}
    help_label = ttk.Label(parent, style="DashboardMuted.TLabel", width=1, wraplength=200, **help_text)
    help_label.grid(row=row + 2, column=column, columnspan=span, sticky="ew", padx=5, pady=(0, 6))

    def wrap(event):
        width = max(30, event.width - 4)
        if int(help_label.cget("wraplength")) != width:
            help_label.configure(wraplength=width)

    help_label.bind("<Configure>", wrap)


def _columns(frame, count):
    for index in range(count):
        frame.columnconfigure(index, weight=1, uniform="fields")


def _tip(parent, text):
    ttk.Label(parent, text=text, style="DashboardMuted.TLabel", wraplength=670).pack(
        anchor="w", pady=(0, 7))


def _optional(parent, label):
    holder = ttk.Frame(parent)
    holder.pack(fill="x")
    panel = ttk.Frame(holder)
    enabled = tk.BooleanVar(parent, False)

    def toggle():
        if enabled.get():
            panel.pack(fill="x", pady=(3, 0))
        else:
            panel.pack_forget()

    ttk.Checkbutton(holder, text=label, variable=enabled, command=toggle).pack(anchor="w", pady=3)
    return panel


def build_draft(tab, parent):
    header = ttk.Frame(parent)
    header.pack(fill="x", pady=(0, 8))
    tab.step_title = tk.StringVar(tab)
    ttk.Label(header, textvariable=tab.step_title, style="Page.TLabel").pack(side="left", padx=(0, 10))
    bar = ttk.Frame(header)
    bar.pack(side="right")
    tab.steps = [ttk.Frame(parent) for _ in range(3)]
    tab.step_buttons = []
    for index, title in enumerate(("1. Customer", "2. Products", "3. Payment")):
        button = ttk.Button(bar, text=title, command=lambda i=index: tab.go_to_step(i))
        button.pack(side="left", padx=(0, 6))
        tab.step_buttons.append(button)
    _setup(tab, tab.steps[0])
    _products(tab, tab.steps[1])
    _review(tab, tab.steps[2])


def _setup(tab, parent):
    _tip(parent, "Choose who to invoice and who sold the parts. The sale date defaults to today.")
    fields = ttk.LabelFrame(parent, text="Customer and distributor", padding=(7, 5))
    fields.pack(fill="x", pady=(0, 6))
    _columns(fields, 2)
    tab.customer = ttk.Combobox(fields, state="readonly", width=18)
    tab.customer.bind("<<ComboboxSelected>>", tab.choose_customer)
    _field(fields, "Customer", tab.customer, "Select a saved customer or enter a new one below.", 0, 0)
    sold_by = ttk.Frame(fields)
    tab.distributor = ttk.Combobox(sold_by, state="readonly", width=12)
    tab.distributor.pack(side="left", fill="x", expand=True)
    ttk.Button(sold_by, text="+ Add distributor", command=tab.add_distributor).pack(side="left", padx=(5, 0))
    _field(fields, "Sold By (required)", sold_by, "The distributor responsible for this sale.", 0, 1)
    tab.customer_name = ttk.Entry(fields, width=18)
    tab.customer_shop = ttk.Entry(fields, width=18)
    _field(fields, "Customer name", tab.customer_name, "Name of the person being invoiced.", 3, 0)
    _field(fields, "Shop / dealership", tab.customer_shop, "Business name on the invoice. Enter a name or a shop.", 3, 1)
    tab.save_customer = tk.BooleanVar(tab, False)
    tab.save_customer_box = ttk.Checkbutton(fields, text="Save new customer for later",
                                            variable=tab.save_customer)
    tab.save_customer_box.grid(row=6, column=0, columnspan=2, sticky="w", padx=5)

    details = _optional(parent, "Sale details and customer contact information")
    _columns(details, 2)
    tab.sale_date = ttk.Entry(details, width=12)
    tab.sale_date.insert(0, date.today().isoformat())
    tab.sale_type = ttk.Combobox(details, state="readonly", values=tuple(SALE_TYPES), width=12)
    tab.sale_type.set("Pre-order")
    _field(details, "Actual sale date", tab.sale_date, "Date of the sale, in YYYY-MM-DD format.", 0, 0)
    _field(details, "Sale type", tab.sale_type, "Pre-order or sale made on a distribution run.", 0, 1)
    tab.customer_phone = ttk.Entry(details, width=18)
    tab.customer_address = ttk.Entry(details, width=18)
    _field(details, "Mobile number (optional)", tab.customer_phone, "Contact number printed on the invoice.", 3, 0)
    _field(details, "Address (optional)", tab.customer_address, "Billing address printed on the invoice.", 3, 1)
    ttk.Button(details, text="Business profile", command=tab.edit_company).grid(
        row=6, column=0, columnspan=2, sticky="w", padx=5, pady=(2, 0))


def _products(tab, parent):
    tab.stock_notice = ttk.Frame(parent, padding=12, style="DashboardPanel.TFrame")
    tab.notice_label = ttk.Label(tab.stock_notice, wraplength=500, foreground="#80410A")
    ttk.Button(tab.stock_notice, text="Open inventory", command=tab.open_inventory,
               style="Accent.TButton").pack(side="right", padx=5)
    tab.notice_label.pack(side="left", fill="x", expand=True)
    tab.product_tip = ttk.Label(parent, text="Choose a product, enter the quantity and select Add product.", style="DashboardMuted.TLabel")
    tab.product_tip.pack(fill="x", pady=(0,7))
    line = ttk.Frame(parent)
    line.pack(fill="x")
    _columns(line, 3)
    line.columnconfigure(0, weight=2)
    tab.product_line = line
    tab.product = ttk.Combobox(line, state="readonly", width=24)
    tab.product.bind("<<ComboboxSelected>>", tab.on_product)
    tab.quantity = ttk.Entry(line, width=6)
    tab.unit_price = ttk.Entry(line, width=10)
    _field(line, "Product", tab.product, "Choose an item from available stock.", 0, 0)
    _field(line, "Quantity", tab.quantity, "Number of pieces, sets or other units.", 0, 1)
    _field(line, "Unit price (PKR)", tab.unit_price, "Regular price per unit. The saved price fills in here.", 0, 2)
    optional = _optional(parent, "Motorcycle or unit discount (optional)")
    _columns(optional, 2)
    tab.model = ttk.Combobox(optional, state="readonly", width=16)
    tab.discounted_price = ttk.Entry(optional, width=10)
    _field(optional, "Motorcycle model", tab.model, "Choose a compatible model to print on the invoice.", 0, 0)
    _field(optional, "Price after discount (PKR)", tab.discounted_price,
           "Final price per unit. Leave it at the regular price for no discount.", 0, 1)
    tab.discount_preview = tk.StringVar(tab, "Select a product.")
    tab.quantity.bind("<KeyRelease>", lambda _e: tab.update_discount_preview())
    tab.unit_price.bind("<KeyRelease>", lambda _e: tab._unit_price_changed())
    tab.discounted_price.bind("<KeyRelease>", lambda _e: tab.update_discount_preview())
    row = ttk.Frame(parent)
    row.pack(fill="x", pady=(3, 7))
    tab.stage_button = ttk.Button(row, text="Add product", style="Accent.TButton", command=tab.stage_item)
    tab.stage_button.pack(side="left")
    ttk.Label(row, textvariable=tab.discount_preview, style="DashboardMuted.TLabel",
              wraplength=500).pack(side="left", padx=8)

    items = ttk.LabelFrame(parent, text="Invoice items", padding=(6, 5))
    items.pack(fill="both", expand=True)
    table = ttk.Frame(items)
    table.pack(fill="both", expand=True)
    columns = (
        ("product", "Product", 210), ("motorcycle", "Motorcycle", 135), ("quantity", "Qty", 63),
        ("unit_price", "Unit price", 95), ("discount", "Discount", 95), ("line_total", "Line total", 110),
    )
    tab.item_tree = ttk.Treeview(table, columns=[key for key, _, _ in columns], height=4,
                                 show="headings", selectmode="browse")
    for key, title, width in columns:
        tab.item_tree.heading(key, text=title)
        tab.item_tree.column(key, width=width, minwidth=45, anchor="w")
    scroll = ttk.Scrollbar(table, orient="vertical", command=tab.item_tree.yview)
    tab.item_tree.configure(yscrollcommand=scroll.set)
    tab.item_tree.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")
    buttons = ttk.Frame(items)
    buttons.pack(fill="x", pady=(5, 0))
    ttk.Button(buttons, text="Remove selected", command=tab.remove_item).pack(side="left")
    ttk.Button(buttons, text="Clear items", command=tab.clear_items).pack(side="left", padx=5)


def _review(tab, parent):
    _tip(parent, "Check the total and record any money received from the customer.")
    tab.review_parties = tk.StringVar(tab)
    tab.total_preview = tk.StringVar(tab)
    ttk.Label(parent, textvariable=tab.review_parties, wraplength=680).pack(anchor="w", pady=(0, 3))
    payment = ttk.LabelFrame(parent, text="Payment", padding=(7, 5))
    payment.pack(fill="x", pady=(6, 0))
    choice = ttk.Frame(payment)
    choice.pack(fill="x")
    choice.columnconfigure(0, weight=1)
    tab.payment_status = ttk.Combobox(choice, state="readonly", values=CHECKOUT_STATUSES, width=16)
    tab.payment_status.set("Pending")
    tab.payment_status.bind("<<ComboboxSelected>>", tab.payment_changed)
    _field(choice, "Payment status", tab.payment_status, "Pending records no payment. Choose Paid in full or Partially paid if you received money.", 0, 0)
    tab.receipt_fields = ttk.Frame(payment)
    _columns(tab.receipt_fields, 3)
    tab.payment_date = ttk.Entry(tab.receipt_fields, width=12)
    tab.payment_date.insert(0, date.today().isoformat())
    tab.payment_method = ttk.Combobox(tab.receipt_fields, state="readonly", values=tuple(METHODS), width=10)
    tab.payment_method.set("Cash")
    tab.payment_method.bind("<<ComboboxSelected>>", tab.payment_changed)
    _field(tab.receipt_fields, "Payment date", tab.payment_date, "Date the money was received, YYYY-MM-DD.", 0, 0)
    _field(tab.receipt_fields, "Payment method", tab.payment_method, "How the customer paid.", 0, 1)
    tab.amount_field = ttk.Frame(tab.receipt_fields)
    tab.amount_field.columnconfigure(0, weight=1)
    tab.amount_field.grid(row=0, column=2, rowspan=3, sticky="nsew")
    tab.amount_paid = ttk.Entry(tab.amount_field, width=10)
    _field(tab.amount_field, "Amount paid (PKR)", tab.amount_paid, "Enter the amount received now.", 0, 0)
    tab.amount_paid.bind("<KeyRelease>", lambda _e: tab.show_preview())
    tab.other_field = ttk.Frame(tab.receipt_fields)
    tab.other_field.columnconfigure(0, weight=1)
    tab.other_field.grid(row=3, column=0, columnspan=3, sticky="ew")
    tab.other_method = ttk.Entry(tab.other_field, width=15)
    _field(tab.other_field, "Other method name", tab.other_method, "Describe how you received the payment.", 0, 0)
    tab.payment_preview = tk.StringVar(tab)
    ttk.Label(payment, textvariable=tab.payment_preview, foreground=theme.ACCENT,
              wraplength=675).pack(side="bottom", anchor="w", pady=(3, 0))

    options = _optional(parent, "Invoice discount, tax or remarks (optional)")
    _columns(options, 3)
    tab.invoice_discount = ttk.Entry(options, width=12)
    tab.invoice_discount.insert(0, "0")
    tab.tax = ttk.Entry(options, width=12)
    tab.tax.insert(0, "0")
    tab.remarks = ttk.Entry(options, width=16)
    _field(options, "Invoice discount (PKR)", tab.invoice_discount, "Deducted once from the entire invoice.", 0, 0)
    _field(options, "Tax (%)", tab.tax, "Added after discounts. Use zero for no tax.", 0, 1)
    _field(options, "Remarks", tab.remarks, "Optional note printed on the invoice.", 0, 2)
    ttk.Label(options, textvariable=tab.total_preview, foreground=theme.ACCENT,
              wraplength=680).grid(row=3, column=0, columnspan=3, sticky="w", padx=5, pady=3)
    for entry in (tab.invoice_discount, tab.tax):
        entry.bind("<KeyRelease>", lambda _e: tab.show_preview())


class AddDistributorDialog(simpledialog.Dialog):
    """Save an active distributor using the same rules as the Contacts page."""

    def __init__(self, parent, conn):
        self.conn = conn
        super().__init__(parent, "Add distributor")

    def body(self, master):
        master.columnconfigure(0, weight=1)
        self.name = ttk.Entry(master, width=38)
        self.mobile = ttk.Entry(master, width=38)
        _field(master, "Distributor name (required)", self.name, "E.g. City Parts Distribution", 0, 0)
        _field(master, "Mobile number (required)", self.mobile, "E.g. 0300 1234567", 3, 0)
        return self.name

    def buttonbox(self):
        actions = ttk.Frame(self, padding=6)
        actions.pack()
        ttk.Button(actions, text="Save & use", command=self.ok, style="Accent.TButton").pack(side="left", padx=4)
        ttk.Button(actions, text="Cancel", command=self.cancel).pack(side="left")
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def validate(self):
        try:
            self.result = save_distributor(self.conn, name=self.name.get(), mobile=self.mobile.get())
        except (ValueError, sqlite3.Error) as exc:
            messagebox.showerror("Distributor not saved", str(exc), parent=self)
            return False
        return True
