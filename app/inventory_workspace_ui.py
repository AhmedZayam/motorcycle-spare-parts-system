"""Navigation and table controls for the Inventory workspace."""
from tkinter import ttk

from .collective_products_ui import ProductTable


class InventoryWorkspace(ttk.Frame):
    """Lazily open each stock view and keep its inputs when switching views."""

    def __init__(self, master, app, views, *, stock_view, product_editor):
        super().__init__(master)
        self.app = app
        self.factories = {
            "products": lambda parent, owner: product_editor(parent, owner, lambda: self.select_workspace("stock")),
        }
        self.pages = {}
        self.buttons = {}
        self.dirty = set()
        self.current = None
        bar = ttk.Frame(self, padding=(12, 8))
        bar.pack(fill="x")
        self.container = ttk.Frame(self)
        self.container.pack(fill="both", expand=True)
        def create_stock(parent, owner):
            return stock_view(parent, owner, lambda: self.select_workspace("products"))

        for key, title, factory in (("stock", "Current Stock", create_stock), *views):
            self.factories[key] = factory
            button = ttk.Button(bar, text=title, command=lambda name=key: self.select_workspace(name))
            button.pack(side="left", padx=(0, 6))
            self.buttons[key] = button
        self.select_workspace("stock")

    def select_workspace(self, key):
        previous = self.pages.get(self.current)
        children = set(self.container.winfo_children())
        try:
            if key not in self.pages:
                self.pages[key] = self.factories[key](self.container, self.app)
            elif key in self.dirty:
                self.pages[key].refresh()
        except Exception as exc:
            for child in self.container.winfo_children():
                if child not in children:
                    child.destroy()
            if previous is None:
                raise
            title = self.buttons[key]["text"] if key in self.buttons else "Add product"
            self.app.status.set(f"Could not open {title}. {exc}")
            return
        if previous is not None and previous is not self.pages[key]:
            previous.pack_forget()
        self.current = key
        self.pages[key].pack(fill="both", expand=True)
        self.dirty.discard(key)
        active_view = "stock" if key == "products" else key
        for name, button in self.buttons.items():
            button.configure(style="WorkspaceActive.TButton" if name == active_view else "Workspace.TButton")

    def refresh(self):
        self.dirty.update(self.pages)
        self.select_workspace(self.current)


class CurrentStockTable(ProductTable):
    """Show quantities alongside wrapped motorcycle compatibility labels."""

    columns = (
        ("sku", "SKU / Product Code", 7), ("product", "Product", 21),
        ("models", "Compatible motorcycle models", 36), ("unit", "Unit", 4),
        ("available", "Available", 5), ("defective", "Defective", 5),
        ("cost", "Actual Purchase Cost", 15), ("status", "Stock status", 7),
    )
    _empty_message = "Add a product to see it here."
    _no_models_message = "No models linked"


def stock_table(parent, columns, *, rows=6):
    """Keep wide tables within the page using their own scrollbars."""
    row_height = int(ttk.Style(parent).lookup("Treeview", "rowheight") or 22)
    holder = ttk.Frame(parent, height=rows * row_height + 48)
    holder.pack(fill="both", expand=True, pady=(4, 2))
    holder.grid_propagate(False)
    holder.columnconfigure(0, weight=1)
    holder.rowconfigure(0, weight=1)
    tree = ttk.Treeview(holder, columns=[key for key, _, _ in columns], show="headings", selectmode="browse")
    for key, heading, width in columns:
        tree.heading(key, text=heading, anchor="w")
        tree.column(key, width=width, minwidth=min(width, max(75, 8 * len(heading))), anchor="w")
    vertical = ttk.Scrollbar(holder, orient="vertical", command=tree.yview)
    horizontal = ttk.Scrollbar(holder, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
    tree.grid(row=0, column=0, sticky="nsew")
    vertical.grid(row=0, column=1, sticky="ns")
    horizontal.grid(row=1, column=0, sticky="ew")
    return tree
