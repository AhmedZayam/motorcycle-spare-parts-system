"""Combined distributor and customer workspace."""
from __future__ import annotations

import sqlite3
import tkinter as tk
from tkinter import ttk
from . import shop_dialogs as messagebox

from . import collective_theme as theme
from .collective_inventory import list_distributors, save_distributor
from .collective_master import list_customers, save_customer
from .page_scroll import ScrollPage


FIELDS = {
    "distributor": (
        ("name", "distributor_name", "Distributor name (required)", "E.g. City Parts Distribution"),
        ("mobile", "mobile_number", "Mobile number (required)", "E.g. 0300 1234567"),
        ("contact", "contact_person", "Contact person", "The person you deal with at the distributor."),
        ("address", "address", "Address", "E.g. Shop 8, Main Market"),
        ("notes", "notes", "Notes", "Any extra details, such as their delivery area."),
    ),
    "customer": (
        ("name", "customer_name", "Customer name (required)", "E.g. Ali Khan"),
        ("shop", "shop_name", "Shop / dealership", "E.g. Main Road Workshop"),
        ("phone", "phone_number", "Mobile number", "E.g. 0300 1234567"),
        ("address", "address", "Address", "E.g. Shop 12, Main Market"),
    ),
}

TABLES = {
    "distributor": (
        ("distributor_name", "Distributor", 210), ("mobile_number", "Mobile", 130),
        ("contact_person", "Contact person", 145), ("address", "Address", 190), ("status", "Status", 75),
    ),
    "customer": (
        ("customer_name", "Customer", 190), ("shop_name", "Shop / dealership", 165),
        ("phone_number", "Mobile", 130), ("address", "Address", 190), ("status", "Status", 75),
    ),
}


class CollectiveContactsTab(ScrollPage):
    def __init__(self, master, app):
        super().__init__(master, padding=14, background=theme.BG)
        self.app = app
        ttk.Label(self.body, text="Distributors / Customers", style="Page.TLabel").pack(anchor="w", pady=(0, 3))
        ttk.Label(self.body, text="Choose who to add or edit. Saved records are available when you create invoices.",
                  style="DashboardMuted.TLabel", wraplength=720).pack(anchor="w", pady=(0, 7))
        choices = ttk.Frame(self.body)
        choices.pack(fill="x", pady=(0, 8))
        self.buttons = {}
        self.forms = {}
        self.mode = None
        for kind in FIELDS:
            button = ttk.Button(choices, text=f"Add {kind}", command=lambda k=kind: self.show(k))
            button.pack(side="left", padx=(0, 6))
            self.buttons[kind] = button
        self.host = ttk.Frame(self.body)
        self.host.pack(fill="both", expand=True)
        self.stale_forms = set()

    def show(self, kind):
        if kind == self.mode:
            return
        form = self.forms.get(kind)
        if form is None:
            form = self.forms[kind] = ContactForm(self.host, self.app, kind)
            self.stale_forms.add(kind)
        if kind in self.stale_forms:
            try:
                form.refresh()
            except (ValueError, sqlite3.Error) as exc:
                messagebox.showerror("Could not load contacts", str(exc), parent=self)
                return
            self.stale_forms.discard(kind)
        if self.mode is not None:
            self.forms[self.mode].pack_forget()
        self.mode = kind
        form.pack(fill="both", expand=True)
        for key, button in self.buttons.items():
            button.configure(style="WorkspaceActive.TButton" if key == kind else "Workspace.TButton")
        self.canvas.yview_moveto(0)

    def refresh(self):
        self.stale_forms.update(self.forms)
        if self.mode is not None:
            self.forms[self.mode].refresh()
            self.stale_forms.discard(self.mode)


class ContactForm(ttk.Frame):
    def __init__(self, parent, app, kind):
        super().__init__(parent)
        self.app = app
        self.kind = kind
        self.entries = {}
        self.records = {}
        self.current_id = None
        self.active = tk.BooleanVar(self, True)

        fields = ttk.LabelFrame(self, text=f"{kind.title()} details", padding=(8, 5))
        fields.pack(fill="x", pady=(0, 8))
        for column in range(3):
            fields.columnconfigure(column, weight=1, uniform="field")
        for index, (key, _, title, hint) in enumerate(FIELDS[kind]):
            row, column = divmod(index, 3)
            row *= 3
            ttk.Label(fields, text=title, font=(theme.FONT, 10, "bold")).grid(
                row=row, column=column, sticky="w", padx=5, pady=(2, 0))
            span = 2 if kind == "customer" and key == "address" else 1
            entry = ttk.Entry(fields, width=12)
            entry.grid(row=row + 1, column=column, columnspan=span, sticky="ew", padx=5, pady=(2, 0))
            self.entries[key] = entry
            helper = ttk.Label(fields, text=hint, style="DashboardMuted.TLabel", width=1, wraplength=230)
            helper.grid(row=row + 2, column=column, columnspan=span, sticky="ew", padx=5, pady=(0, 5))

            def wrap(event, label=helper):
                width = max(60, event.width - 4)
                if int(label.cget("wraplength")) != width:
                    label.configure(wraplength=width)

            helper.bind("<Configure>", wrap)
        ttk.Checkbutton(fields, text=f"Active {kind}", variable=self.active).grid(
            row=4, column=2, sticky="w", padx=5)
        actions = ttk.Frame(fields)
        actions.grid(row=6, column=0, columnspan=3, sticky="ew", padx=5, pady=(2, 1))
        ttk.Button(actions, text=f"Save new {kind}", command=lambda: self.save(None),
                   style="Accent.TButton").pack(side="left", padx=(0, 6))
        self.update_button = ttk.Button(actions, text="Save changes",
                                        command=lambda: self.save(self.current_id), state="disabled")
        self.update_button.pack(side="left", padx=(0, 6))
        ttk.Button(actions, text="Clear form", command=self.clear).pack(side="left")

        search = ttk.Frame(self)
        search.pack(fill="x", pady=(0, 6))
        ttk.Label(search, text=f"Search {kind}s").pack(side="left")
        self.search = ttk.Entry(search)
        self.search.pack(side="left", fill="x", expand=True, padx=7)
        self.search.bind("<KeyRelease>", lambda _event: self.refresh())
        ttk.Button(search, text="Refresh", command=self.refresh).pack(side="left")
        holder = ttk.Frame(self)
        holder.pack(fill="both", expand=True)
        columns = TABLES[kind]
        self.tree = ttk.Treeview(holder, columns=[key for key, _, _ in columns], height=8,
                                 show="headings", selectmode="browse")
        for key, title, width in columns:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, minwidth=65, anchor="w")
        scroll = ttk.Scrollbar(holder, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self.select)

    def refresh(self):
        query = self.search.get().strip()
        if self.kind == "distributor":
            rows = list_distributors(self.app.conn, only_active=False, query=query)
        else:
            rows = list_customers(self.app.conn, query)
        self.records = {row["id"]: row for row in rows}
        self.tree.delete(*self.tree.get_children())
        for row in rows:
            values = [row[key] or "" for key, _, _ in TABLES[self.kind] if key != "status"]
            self.tree.insert("", "end", iid=row["id"],
                             values=[*values, "Active" if row["is_active"] else "Inactive"])
        self.update_button.configure(state="normal" if self.current_id in self.records else "disabled")

    def select(self, _event=None):
        selection = self.tree.selection()
        if not selection:
            return
        row = self.records.get(selection[0])
        if row is None:
            return
        self.current_id = row["id"]
        for key, column, _, _ in FIELDS[self.kind]:
            self.entries[key].delete(0, "end")
            self.entries[key].insert(0, row[column] or "")
        self.active.set(bool(row["is_active"]))
        self.update_button.configure(state="normal")

    def clear(self):
        self.current_id = None
        self.tree.selection_remove(self.tree.selection())
        for entry in self.entries.values():
            entry.delete(0, "end")
        self.active.set(True)
        self.update_button.configure(state="disabled")

    def save(self, row_id):
        values = {key: entry.get() for key, entry in self.entries.items()}
        label = self.kind.title()
        try:
            if self.kind == "distributor":
                save_distributor(self.app.conn, name=values["name"], mobile=values["mobile"],
                                 contact_person=values["contact"], address=values["address"],
                                 notes=values["notes"], active=self.active.get(), distributor_id=row_id)
            else:
                save_customer(self.app.conn, name=values["name"], shop=values["shop"],
                              phone=values["phone"], address=values["address"],
                              active=self.active.get(), row_id=row_id)
        except (ValueError, sqlite3.Error) as exc:
            messagebox.showerror(f"{label} not saved", str(exc), parent=self)
            return
        self.clear()
        self.search.delete(0, "end")
        self.app.refresh_all()
        self.app.status.set(f"{label} {'updated' if row_id else 'saved'}.")
