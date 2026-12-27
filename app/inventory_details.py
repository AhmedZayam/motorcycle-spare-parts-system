"""Read-only collective product stock details with searchable compatible bikes.

Stock quantities and purchase costs come only from the existing valuation snapshot.
Motorcycle compatibility comes *only* from product_compatibility for this one
product. Neither the detail window nor searching can edit the database.
"""
from decimal import Decimal
import sqlite3
import tkinter as tk
from tkinter import ttk, messagebox

from scripts.money import format_pkr
from .valuation import snapshot, quantity_text, StockValuationError


def compatible_models(conn, product_id):
    """Fetch the exact motorcycle models linked to this product, no others.

    Compatibility is product metadata, not investor-owned physical stock. A
    product may have any number of linked motorcycles (including zero).
    """
    rows = conn.execute("""
        SELECT m.id, m.make_name, m.model_name, m.model_year
        FROM product_compatibility AS pc
        JOIN motorcycle_models AS m ON m.id = pc.motorcycle_model_id
        WHERE pc.product_id = ?
        ORDER BY COALESCE(m.make_name, '') COLLATE NOCASE,
                 m.model_name COLLATE NOCASE,
                 COALESCE(m.model_year, '') COLLATE NOCASE,
                 m.id
    """, (product_id,)).fetchall()
    result = []
    for row in rows:
        make = str(row[1] or "").strip()
        name = str(row[2] or "").strip()
        year = str(row[3] or "").strip()
        title = " ".join(part for part in (make, name) if part)
        if year:
            title += f" ({year})"
        result.append({
            "id": row[0], "make": make, "model": name, "year": year,
            "label": title,
        })
    return result


def filter_compatible_models(models, query=""):
    """Case-insensitive make/model/year search *within* linked models only."""
    term = str(query or "").strip().casefold()
    if not term:
        return list(models)
    return [m for m in models if term in " ".join(
        (m["make"], m["model"], m["year"], m["label"])
    ).casefold()]


def product_breakdown(conn, product_id):
    """Return one product, its linked motorcycles and stock by investor."""
    row = conn.execute(
        "SELECT id, sku, product_name, unit_name FROM products WHERE id=?", (product_id,)
    ).fetchone()
    if row is None:
        raise ValueError("Selected product is no longer in the catalogue. Refresh inventory.")
    stock = snapshot(conn)  # validates every available balance against recorded purchase-cost batches
    owners = []
    total_value = 0
    total_available = Decimal("0")
    total_defective = Decimal("0")
    for investor in stock["investors"]:
        for product in stock["products_by_investor"].get(investor["id"], ()):
            if product["id"] != product_id:
                continue
            owners.append({
                "investor_id": investor["id"],
                "investor_code": investor["code"],
                "investor_name": investor["name"],
                "available": product["available"],
                "defective": product["defective"],
                "value_paisa": product["value_paisa"],
            })
            total_available += product["available"]
            total_defective += product["defective"]
            total_value += product["value_paisa"]
    models = compatible_models(conn, product_id)
    return {
        "id": row["id"], "sku": row["sku"], "name": row["product_name"],
        "unit": row["unit_name"], "owners": owners,
        "total_available": total_available, "total_defective": total_defective,
        "total_value_paisa": total_value,
        "compatible_motorcycles": ", ".join(m["label"] for m in models) or "—",
        "compatible_motorcycle_rows": models,
    }


class ProductStockWindow(tk.Toplevel):
    """Opened from collective stock; shows linked bikes and investor breakdown."""

    def __init__(self, app, product_id):
        super().__init__(app)
        self.app = app
        self.product_id = product_id
        self._compatible_rows = []
        self.title("Product Inventory Details — Motorcycle Spare Parts")
        self.geometry(f"{min(1100,max(480,app.winfo_width()-25))}x{min(780,max(380,app.winfo_height()-30))}")
        self.minsize(480, 380)
        self.transient(app)

        from .page_scroll import ScrollPage
        scroll=ScrollPage(self);scroll.pack(fill='both',expand=True)
        frame = ttk.Frame(scroll.body, padding=14)
        frame.pack(fill="both", expand=True)
        scroll.install_content(frame)
        self.scroll_host=scroll
        heading = ttk.Frame(frame)
        heading.pack(fill="x", pady=(0, 8))
        self.heading = tk.StringVar()
        ttk.Label(heading, textvariable=self.heading, style="Page.TLabel").pack(side="left")
        ttk.Button(heading, text="Close details", command=self.destroy).pack(side="right")
        ttk.Label(frame, text="Stock quantities and purchase-cost valuations are separated by actual investor ownership.").pack(anchor="w", pady=(0, 9))

        cards = ttk.Frame(frame)
        cards.pack(fill="x", pady=(0, 10))
        self.available = tk.StringVar()
        self.defective = tk.StringVar()
        self.value = tk.StringVar()
        for idx, (label, var) in enumerate((("AVAILABLE QUANTITY", self.available),
                                             ("DEFECTIVE QUANTITY", self.defective),
                                             ("AVAILABLE STOCK VALUE (AT PURCHASE COST)", self.value))):
            card = ttk.LabelFrame(cards, text=label, padding=(12, 9))
            card.grid(row=0, column=idx, sticky="ew", padx=4)
            cards.columnconfigure(idx, weight=1, uniform="product_cards")
            ttk.Label(card, textvariable=var, font=("Segoe UI", 15, "bold")).pack(anchor="w")

        # Distinct, searchable list of this part's linked models. No unlinked
        # motorcycle can appear here, even if it exists in the global catalogue.
        compatibility = ttk.LabelFrame(frame, text="Compatible motorcycles — this product only", padding=8)
        compatibility.pack(fill="x", pady=(0, 11))
        search_row = ttk.Frame(compatibility)
        search_row.pack(fill="x", pady=(0, 5))
        ttk.Label(search_row, text="Search make, motorcycle model or year:").pack(side="left", padx=(0, 9))
        self.model_search_var = tk.StringVar()
        self.model_search_entry = ttk.Entry(search_row, textvariable=self.model_search_var)
        self.model_search_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(search_row, text="Clear search", command=lambda: self.model_search_var.set("")).pack(side="right")

        model_table = ttk.Frame(compatibility)
        model_table.pack(fill="x")
        self.model_tree = ttk.Treeview(model_table, columns=("make", "model", "year"),
                                       show="headings", selectmode="browse", height=4)
        for key, title, width in (("make", "Make", 195), ("model", "Motorcycle type / model", 350),
                                  ("year", "Year", 125)):
            self.model_tree.heading(key, text=title)
            self.model_tree.column(key, width=width, anchor="w", minwidth=70)
        mscroll = ttk.Scrollbar(model_table, orient="vertical", command=self.model_tree.yview)
        mh=ttk.Scrollbar(model_table,orient='horizontal',command=self.model_tree.xview)
        self.model_tree.configure(yscrollcommand=mscroll.set,xscrollcommand=mh.set)
        self.model_tree.grid(row=0,column=0,sticky='nsew')
        mscroll.grid(row=0,column=1,sticky='ns')
        mh.grid(row=1,column=0,sticky='ew')
        model_table.columnconfigure(0,weight=1);model_table.rowconfigure(0,weight=1)
        self.models_status = tk.StringVar()
        ttk.Label(compatibility, textvariable=self.models_status).pack(anchor="w", pady=(4, 0))
        self.model_search_var.trace_add("write", self._render_models)

        ttk.Label(frame, text="Investor-wise quantities and stock values").pack(anchor="w", pady=(0, 6))
        table = ttk.Frame(frame)
        table.pack(fill="both", expand=True)
        columns = ("code", "investor", "available", "defective", "value")
        self.tree = ttk.Treeview(table, columns=columns, show="headings", selectmode="browse")
        defs = (("code", "Investor code", 130, "w"), ("investor", "Investor", 270, "w"),
                ("available", "Available", 160, "e"), ("defective", "Defective", 160, "e"),
                ("value", "Actual purchase cost (Rs.)", 205, "e"))
        for key, title, width, anchor in defs:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor=anchor, minwidth=85)
        vs = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        hs=ttk.Scrollbar(table,orient='horizontal',command=self.tree.xview)
        self.tree.configure(yscrollcommand=vs.set,xscrollcommand=hs.set)
        self.tree.grid(row=0,column=0,sticky='nsew')
        vs.grid(row=0,column=1,sticky='ns')
        hs.grid(row=1,column=0,sticky='ew')
        table.columnconfigure(0,weight=1);table.rowconfigure(0,weight=1)
        self.tree.bind("<Double-1>", lambda _: self.open_investor())
        bottom = ttk.Frame(frame)
        bottom.pack(fill="x", pady=(8, 0))
        ttk.Button(bottom, text="Open selected investor's full inventory", command=self.open_investor).pack(side="left")
        ttk.Button(bottom, text="Refresh", command=self.refresh).pack(side="right")
        self.refresh()

    def _render_models(self, *_):
        matching = filter_compatible_models(self._compatible_rows, self.model_search_var.get())
        self.model_tree.delete(*self.model_tree.get_children())
        for item in matching:
            self.model_tree.insert("", "end", iid=item["id"],
                                   values=(item["make"], item["model"], item["year"]))
        total = len(self._compatible_rows)
        if total == 0:
            status = "No motorcycle types are linked to this product. Edit compatibility in Products."
        elif not matching:
            status = "No matching motorcycle types linked to this product."
        elif self.model_search_var.get().strip():
            status = f"Showing {len(matching)} of {total} compatible motorcycle types."
        else:
            status = f"{total} compatible motorcycle type{'s' if total != 1 else ''} linked to this product."
        self.models_status.set(status)

    def refresh(self):
        try:
            p = product_breakdown(self.app.conn, self.product_id)
        except (StockValuationError, sqlite3.Error, ValueError) as exc:
            messagebox.showerror("Product stock unavailable", str(exc), parent=self)
            return
        self.heading.set(f"{p['name']}  ·  {p['sku']}")
        self.available.set(quantity_text(p["total_available"]) + " " + p["unit"])
        self.defective.set(quantity_text(p["total_defective"]) + " " + p["unit"])
        self.value.set(format_pkr(p["total_value_paisa"]))
        self._compatible_rows = p["compatible_motorcycle_rows"]
        self._render_models()  # keeps search term on Refresh, reloads links
        self.tree.delete(*self.tree.get_children())
        for item in p["owners"]:
            self.tree.insert("", "end", iid=item["investor_id"], values=(
                item["investor_code"], item["investor_name"],
                quantity_text(item["available"]), quantity_text(item["defective"]),
                format_pkr(item["value_paisa"])))

    def open_investor(self):
        chosen = self.tree.selection()
        if not chosen:
            messagebox.showinfo("Select investor", "Select an investor row first.", parent=self)
            return
        self.app.dashboard.open_investor(chosen[0])
