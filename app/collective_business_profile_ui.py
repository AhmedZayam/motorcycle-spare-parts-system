"""Business profile setup and editing for the Collective Edition desktop."""
from __future__ import annotations

import sqlite3
import tkinter as tk
from tkinter import filedialog, ttk
from . import shop_dialogs as messagebox
from . import shop_dialogs as simpledialog

from .business_profile import get_business_profile, save_business_profile
from .collective_invoice_ui import _columns, _field, _tip


class BusinessProfileDialog(simpledialog.Dialog):
    def __init__(self, parent, conn, *, first_run=False):
        self.conn = conn
        self.first_run = first_run
        self.profile = get_business_profile(conn)
        super().__init__(parent, "Set up your business" if first_run else "Business profile")

    def body(self, master):
        content = ttk.Frame(master, padding=(12, 6), width=530)
        content.pack(fill="both", expand=True)
        ttk.Label(content, text="Business profile", style="Page.TLabel").pack(anchor="w", pady=(0, 4))
        _tip(content, "Enter the shop details to show on your invoices and business reports.")
        fields = ttk.Frame(content, width=530)
        fields.pack(fill="x")
        _columns(fields, 2)
        self.values = {}
        for key, label, hint, row, col, span in (
            ("business_name", "Business name (required)", "Use the name your customers know.", 0, 0, 2),
            ("address", "Business address", "Street, market and city.", 3, 0, 2),
            ("contact_number", "Phone", "The number customers can call.", 6, 0, 1),
            ("email", "Email", "Your business email address.", 6, 1, 1),
            ("ntn_strn", "NTN / STRN", "Your tax registration number, if applicable.", 9, 0, 2),
        ):
            value = self.values[key] = tk.StringVar(self, self.profile.get(key) or "")
            entry = ttk.Entry(fields, width=24, textvariable=value)
            _field(fields, label, entry, hint, row, col, span=span)
            if key == "business_name":
                name_entry = entry

        logo = ttk.Frame(fields)
        self.values["logo_path"] = tk.StringVar(self, self.profile.get("logo_path") or "")
        ttk.Entry(logo, width=33, textvariable=self.values["logo_path"]).pack(side="left", fill="x", expand=True)
        ttk.Button(logo, text="Browse", command=self._browse_logo).pack(side="left", padx=(6, 0))
        _field(fields, "Invoice logo (optional)", logo, "Choose a PNG or JPEG stored on this computer.", 12, 0, span=2)
        return name_entry

    def buttonbox(self):
        actions = ttk.Frame(self, padding=(12, 4, 12, 12))
        actions.pack(fill="x")
        ttk.Button(actions, text="Save business profile", style="Accent.TButton",
                   command=self.ok).pack(side="right")
        ttk.Button(actions, text="Exit setup" if self.first_run else "Cancel", command=self.cancel).pack(
            side="right", padx=(0, 6))
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def _browse_logo(self):
        path = filedialog.askopenfilename(parent=self, title="Choose an invoice logo",
                                          filetypes=[("Logo image", "*.png *.jpg *.jpeg")])
        if path:
            self.values["logo_path"].set(path)

    def validate(self):
        try:
            save_business_profile(self.conn, **{key: value.get() for key, value in self.values.items()})
        except (sqlite3.Error, ValueError) as exc:
            messagebox.showerror("Could not save business profile", str(exc), parent=self)
            return False
        return True

    def apply(self):
        self.result = True


def ensure_business_profile(parent, conn) -> bool:
    profile = get_business_profile(conn)
    if str(profile.get("business_name") or "").strip():
        return True
    return bool(BusinessProfileDialog(parent, conn, first_run=True).result)
