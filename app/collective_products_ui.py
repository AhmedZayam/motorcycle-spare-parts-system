"""Products-only controls for the Collective Edition desktop."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from functools import lru_cache
import sqlite3
import tkinter as tk
from tkinter import font, ttk
from . import shop_dialogs as messagebox
from . import shop_dialogs as simpledialog

from . import collective_theme as theme
from .collective_master import motorcycle_model_label, save_product


def _label(parent, text, *, heading=False):
    # A small requested width lets the shared scroll surface shrink again after a resize.
    style = {"font": (theme.FONT, 10, "bold")} if heading else {"style": "DashboardMuted.TLabel"}
    label = ttk.Label(parent, text=text, width=1, wraplength=600, justify="left", **style)
    def wrap(event):
        width = max(40, event.width - 4)
        if label.cget("wraplength") != width:
            label.configure(wraplength=width)
    label.bind("<Configure>", wrap)
    return label


def product_intro(parent):
    _label(parent, "Add each spare part once so you can find it when receiving stock or creating "
                   "an invoice. Select a product in the table below to edit it.").pack(
        fill="x", pady=(0, 10))


def product_fields(parent, active=None):
    """Keep units free-form so previously saved and custom units remain valid."""
    fields = ttk.Frame(parent)
    fields.grid(row=0, column=0, sticky="ew")
    parent.columnconfigure(0, weight=1)
    for column in range(3):
        fields.columnconfigure(column, weight=1, uniform="product")
    entries = {}
    for i, (key, title, hint) in enumerate((
        ("sku", "Product code (SKU)", "Use a unique code, e.g. CF-001."),
        ("name", "Product name", "For example, a carburetor filter."),
        ("unit", "Unit (piece, set, carton, etc.)", "Choose how you count and sell this part."),
        ("price", "Selling price per unit (PKR)", ""),
        ("minimum", "Minimum stock quantity", "Warn when stock falls below this level."),
    )):
        row, col = divmod(i, 3)
        row *= 3
        _label(fields, title, heading=True).grid(row=row, column=col, sticky="ew", padx=5, pady=(2, 0))
        if key == "unit":
            entry = ttk.Combobox(fields, state="normal", width=10, values=(
                "piece", "pair", "set", "box", "pack", "carton",
            ))
        else:
            entry = ttk.Entry(fields, width=10)
        entry.grid(row=row + 1, column=col, sticky="ew", padx=5, pady=(2, 2))
        entries[key] = entry
        if hint:
            _label(fields, hint).grid(row=row + 2, column=col, sticky="ew", padx=5, pady=(0, 5))
    if active is not None:
        ttk.Checkbutton(fields, text="Active product", variable=active).grid(
            row=4, column=2, sticky="w", padx=5)
    return entries


class QuickProductDialog(simpledialog.Dialog):
    """Add an active product without leaving an in-progress receipt."""

    def __init__(self, parent, conn):
        self.conn = conn
        super().__init__(parent, "Add product")

    def body(self, master):
        content = ttk.Frame(master, padding=12)
        content.pack(fill="both", expand=True)
        ttk.Label(content, text="Add product", style="Page.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(content, text="Add the part now, then enter its received quantity and cost.").grid(
            row=1, column=0, sticky="w", pady=(1, 8))
        form = ttk.LabelFrame(content, text="Product details", padding=8)
        form.grid(row=2, column=0, sticky="ew")
        self.entries = product_fields(form)
        self.entries["unit"].set("piece")
        return self.entries["sku"]

    def buttonbox(self):
        actions = ttk.Frame(self, padding=(12, 4, 12, 12))
        actions.pack(fill="x")
        ttk.Button(actions, text="Save product", style="Accent.TButton", command=self.ok).pack(side="right")
        ttk.Button(actions, text="Cancel", command=self.cancel).pack(side="right", padx=(0, 6))
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def validate(self):
        values = {key: entry.get() for key, entry in self.entries.items()}
        try:
            self.product_id = save_product(
                self.conn, sku=values["sku"], name=values["name"], unit=values["unit"],
                selling_price=values["price"], minimum_qty=values["minimum"] or "0",
            )
        except (ValueError, sqlite3.Error) as exc:
            messagebox.showerror("Product not saved", str(exc), parent=self)
            return False
        return True

    def apply(self):
        self.result = self.product_id


class ModelChecklist(ttk.LabelFrame):
    """Scrollable native checkboxes keyed by model ID, independent of the display order."""

    def __init__(self, parent, add_model):
        super().__init__(parent, text="Compatible motorcycle models", padding=(8, 4))
        self.columnconfigure(0, weight=1)
        self.variables = {}
        self.buttons = {}
        self._model_options = None
        self._layout_key = None
        self._font = font.nametofont("TkDefaultFont", root=self)
        self._line = self._font.metrics("linespace")
        bar = ttk.Frame(self)
        bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        ttk.Label(bar, text="Check every model this part fits.").pack(side="left")
        self.count = tk.StringVar(master=self)
        ttk.Label(bar, textvariable=self.count, foreground=theme.ACCENT).pack(side="left", padx=16)
        ttk.Button(bar, text="Add motorcycle model", command=add_model).pack(side="right")
        self.canvas = tk.Canvas(self, width=1, height=self._line + 12, bg=theme.BG,
                                borderwidth=0, highlightthickness=0)
        self.canvas.grid(row=1, column=0, sticky="ew")
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.scrollbar.grid(row=1, column=1, sticky="ns")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.inner = ttk.Frame(self.canvas)
        self._window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.canvas.bind("<Configure>", self._layout)
        self.inner.bind("<Configure>", self._resize)

    def selected_ids(self):
        return [ident for ident, var in self.variables.items() if var.get()]

    def _show_count(self):
        self.count.set(f"{len(self.selected_ids())} selected")

    def set_models(self, rows, selected=None, reveal=None):
        selected = set(self.selected_ids() if selected is None else selected)
        options = [(row["id"], motorcycle_model_label(row)) for row in rows]
        if options != self._model_options:
            self._model_options = options
            self._layout_key = None
            for child in self.inner.winfo_children():
                child.destroy()
            self.variables.clear()
            self.buttons.clear()
            if not options:
                ttk.Label(self.inner, text="No models yet. Add a motorcycle model to get started.",
                          style="DashboardMuted.TLabel").grid(row=0, column=0, sticky="w", pady=4)
            for ident, label in options:
                var = tk.BooleanVar(master=self, value=False)
                button = tk.Checkbutton(
                    self.inner, text=label, variable=var, command=self._show_count,
                    anchor="w", justify="left", font=self._font, borderwidth=0, padx=3, pady=4,
                    highlightthickness=1, highlightcolor=theme.ACCENT, highlightbackground=theme.BG,
                    bg=theme.BG, fg=theme.TEXT, activebackground=theme.SELECTED,
                    activeforeground=theme.NAVY, selectcolor=theme.WHITE,
                )
                button.bind("<FocusIn>", lambda event: self._see(event.widget))
                self.variables[ident] = var
                self.buttons[ident] = button
            self._layout()
        for ident, var in self.variables.items():
            var.set(ident in selected)
        self._show_count()
        target = reveal or next((key for key in self.buttons if key in selected), None)
        self.canvas.yview_moveto(0)
        if target in self.buttons:
            self._see(self.buttons[target])

    def clear(self):
        for var in self.variables.values():
            var.set(False)
        self._show_count()
        self.canvas.yview_moveto(0)

    def _layout(self, _event=None):
        width = self.canvas.winfo_width()
        if width < 2:
            return
        columns = max(1, min(4, len(self.buttons), width // self._font.measure("M" * 20)))
        key = (width, columns)
        if key == self._layout_key:
            return
        self._layout_key = key
        self.canvas.itemconfigure(self._window, width=width)
        for col in range(4):
            self.inner.columnconfigure(col, weight=int(col < columns),
                                       uniform="models" if col < columns else "")
        for i, button in enumerate(self.buttons.values()):
            button.configure(wraplength=max(60, width // columns - 3 * self._line))
            button.grid(row=i // columns, column=i % columns, sticky="nsew")
        self._resize()

    def _resize(self, _event=None):
        height = max(1, self.inner.winfo_reqheight())
        self.canvas.configure(height=min(height, 3 * (self._line + 12)),
                              scrollregion=(0, 0, self.canvas.winfo_width(), height))

    def _see(self, button):
        self.inner.update_idletasks()
        top = button.winfo_y()
        bottom = top + button.winfo_height()
        origin = self.canvas.canvasy(0)
        height = self.canvas.winfo_height()
        if top < origin or bottom > origin + height:
            self.canvas.yview_moveto(top / max(1, self.inner.winfo_reqheight()))


class ProductTable(ttk.Frame):
    """A fixed header and variable-height product rows using Tk's native text wrapping."""

    # Relative widths. Give the fitment column the most room, even on a small laptop.
    columns = (("sku", "Code (SKU)", 7), ("name", "Product", 21),
               ("models", "Compatible motorcycle models", 42), ("unit", "Unit", 6),
               ("price", "Selling price", 14), ("minimum", "Minimum", 5),
               ("status", "Status", 5))
    _pad = 7
    _empty_message = "Save a product above to see it here."
    _no_models_message = "None selected"

    def __init__(self, parent):
        super().__init__(parent)
        self.rowconfigure(1, weight=1)
        self.columnconfigure(0, weight=1)
        self._font = font.nametofont("TkDefaultFont", root=self)
        self._heading = font.Font(root=self, font=ttk.Style(self).lookup("Treeview.Heading", "font"))
        self._line = self._font.metrics("linespace")
        self.header = tk.Canvas(self, height=self._line + 16, width=1, bg=theme.NAVY,
                                highlightthickness=0, borderwidth=0)
        self.header.grid(row=0, column=0, sticky="ew")
        self.canvas = tk.Canvas(self, height=14 * self._line, width=740, takefocus=True,
                                bg=theme.WHITE, borderwidth=0, highlightthickness=1,
                                highlightcolor=theme.ACCENT, highlightbackground=theme.BORDER,
                                yscrollincrement=self._line)
        self.canvas.grid(row=1, column=0, sticky="nsew")
        self._scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self._scrollbar.grid(row=0, column=1, rowspan=2, sticky="ns")
        self.canvas.configure(yscrollcommand=self._scrolled)
        self._rows = []
        self._cells = []
        self._areas = []
        self._selected = None
        self._width = 0
        self._tops = [0]
        self._backgrounds = {}
        self._empty = ""
        self.canvas.bind("<Configure>", self._resize_table)
        self.canvas.bind("<Button-1>", self._click)
        for key in ("Up", "Down", "Home", "End", "Prior", "Next"):
            self.canvas.bind("<" + key + ">", self._navigate)
        self._minimums = [max(self._heading.measure(word) for word in title.split()) + 2*self._pad
                          for _, title, _ in self.columns]
        self._edges = []
        self._manual_widths = None
        self._drag = None
        self.header.bind("<Motion>", self._pointer)
        self.header.bind("<Button-1>", self._start_resize)
        self.header.bind("<B1-Motion>", self._drag_resize)
        self.header.bind("<ButtonRelease-1>", self._end_resize)

    def _divider(self, x):
        return next((i for i, edge in enumerate(self._edges[:-1]) if abs(edge - x) <= 5), None)

    def _pointer(self, event):
        self.header.configure(cursor="sb_h_double_arrow" if self._divider(event.x) is not None else "")

    def _start_resize(self, event):
        self._drag = self._divider(event.x)

    def _drag_resize(self, event):
        if self._drag is None:
            return
        i = self._drag
        left = self._edges[i-1] if i else 0
        low = left + self._minimums[i]
        high = self._edges[i+1] - self._minimums[i+1]
        if high < low:
            return
        self._edges[i] = max(low, min(event.x, high))
        self.header.delete("guide")
        self.header.create_line(self._edges[i], 0, self._edges[i], self.header.winfo_height(),
                                fill=theme.WHITE, width=2, tags="guide")

    def _end_resize(self, event):
        if self._drag is not None:
            self._drag = None
            # Reflow the catalogue once when the divider is released.
            self._manual_widths = (self._width, self._edges.copy())
            self._width = 0
            self._layout()
            self._pointer(event)

    def selection(self):
        return () if self._selected is None else (self._rows[self._selected][0],)

    def selection_remove(self, _selection):
        self._select(None)

    def set_rows(self, rows, *, searching=False, selected_id=None):
        empty = "No matching products." if searching else self._empty_message
        if self._rows == rows and self._empty == empty:
            return
        self._rows, self._empty = rows, empty
        self._selected = next((i for i, (key, _) in enumerate(rows) if key == selected_id), None)
        self._width = 0
        self._layout()
        self.canvas.yview_moveto(0)

    def _model_lines(self, labels, width):
        # Keep each model together when it fits. Tk wraps a single oversized name too.
        lines = []
        for label in labels:
            if lines and self._font.measure(lines[-1] + ", " + label) <= width:
                lines[-1] += ", " + label
            else:
                lines.append(label)
        return "\n".join(lines) or self._no_models_message

    def _color(self, index):
        if index == self._selected:
            return theme.SELECTED
        return theme.WHITE if index % 2 == 0 else theme.BG

    def _resize_table(self, _event):
        self._layout()
        self._paint_view()

    def _scrolled(self, first, last):
        self._scrollbar.set(first, last)
        self._paint_view()

    def _layout(self):
        width = self.canvas.winfo_width() - 2
        if width < 2 or width == self._width:
            return
        self._width = width
        self.canvas.delete("all")
        self.header.delete("all")
        self._backgrounds.clear()
        # Each heading can break between words. Give fitment and product
        # descriptions most of the space remaining after that.
        minimum = sum(self._minimums)
        extra = max(0, width - minimum)
        manual = self._manual_widths
        if manual and width != manual[0]:
            manual = self._manual_widths = None
        self._edges.clear()
        self._areas = []
        x = 0
        base = used = 0
        for (key, title, weight), required in zip(self.columns, self._minimums):
            base += required
            used += weight
            right = manual[1][len(self._areas)] if manual else round(
                base * min(1, width / minimum) + extra * used / 100
            )
            self._edges.append(right)
            usable = max(1, right - x - 2 * self._pad)
            self._areas.append((key, x + self._pad, usable))
            self.header.create_text(x + self._pad + 1, 8, text=title, fill=theme.WHITE,
                                    font=self._heading, width=usable, anchor="nw")
            x = right
        heading_height = self.header.bbox("all")[3] + 8
        self.header.configure(height=heading_height)
        for edge in self._edges[:-1]:
            self.header.create_line(edge, 0, edge, heading_height, fill="#40566B")

        self._measure_rows()
        if not self._rows:
            self.canvas.create_text(width // 2, 24, text=self._empty, fill=theme.MUTED, font=self._font)
        self.canvas.configure(scrollregion=(0, 0, width, self._tops[-1] + self._line - 1))
        self._paint_view()

    def _measure_rows(self):
        # Reuse a single Tk text item to measure exact wrapped heights. The
        # cached offsets let the scrollbar and keyboard reach every row.
        probe = self.canvas.create_text(-10000, 0, anchor="nw", font=self._font)
        wrap_models = lru_cache(maxsize=4096)(self._model_lines)

        @lru_cache(maxsize=8192)
        def height(text, width):
            if "\n" not in text and self._font.measure(text) <= width:
                return self._line
            self.canvas.itemconfigure(probe, text=text, width=width)
            return self.canvas.bbox(probe)[3]

        self._cells = []
        self._tops = [0]
        for _, values in self._rows:
            cells = tuple(
                wrap_models(tuple(value), usable) if key == "models" else str(value)
                for (key, _, usable), value in zip(self._areas, values)
            )
            content_height = max(height(text, usable) for (_, _, usable), text in zip(self._areas, cells))
            self._cells.append(cells)
            self._tops.append(self._tops[-1] + content_height + 2 * self._pad + 1)
        self.canvas.delete(probe)

    def _paint_view(self):
        if not self._cells or self.canvas.winfo_height() <= 1:
            return
        top = self.canvas.canvasy(0)
        bottom = top + self.canvas.winfo_height()
        start = max(0, bisect_right(self._tops, top) - 2)
        stop = min(len(self._cells), bisect_left(self._tops, bottom) + 1)
        for index in tuple(self._backgrounds):
            if not start <= index < stop:
                self.canvas.delete(f"row{index}")
                del self._backgrounds[index]
        for index in range(start, stop):
            if index in self._backgrounds:
                continue
            tag = f"row{index}"
            y, end = self._tops[index:index+2]
            self._backgrounds[index] = self.canvas.create_rectangle(
                0, y, self._width, end - 1, fill=self._color(index), outline="", tags=(tag,),
            )
            for (key, left, usable), text in zip(self._areas, self._cells[index]):
                self.canvas.create_text(left, y + self._pad, text=text, anchor="nw",
                                        font=self._font, width=usable, fill=theme.TEXT, tags=(key, tag))
            self.canvas.create_line(0, end - 1, self._width, end - 1, fill=theme.BORDER, tags=(tag,))

    def _select(self, index):
        previous = self._selected
        self._selected = index
        for row in (previous, index):
            if row in self._backgrounds:
                self.canvas.itemconfigure(self._backgrounds[row], fill=self._color(row))
        if index is not None:
            self.event_generate("<<TreeviewSelect>>")

    def _click(self, event):
        self.canvas.focus_set()
        index = bisect_right(self._tops, self.canvas.canvasy(event.y)) - 1
        if 0 <= index < len(self._rows):
            self._select(index)

    def _navigate(self, event):
        if not self._rows:
            return "break"
        index = self._selected
        height = self.canvas.winfo_height()
        if event.keysym in ("Prior", "Next"):
            self.canvas.yview_scroll(1 if event.keysym == "Next" else -1, "pages")
            return "break"
        if event.keysym == "End":
            index = len(self._rows) - 1
        elif event.keysym == "Home" or index is None:
            index = 0
        else:
            index += 1 if event.keysym == "Down" else -1
        index = max(0, min(len(self._rows) - 1, index))
        top, bottom = self._tops[index:index+2]
        origin = self.canvas.canvasy(0)
        if top < origin or bottom > origin + height:
            target = top if top < origin or bottom - top >= height else bottom - height + self._line // 2
            self.canvas.yview_moveto(target / (self._tops[-1] + self._line - 1))
        if index != self._selected:
            self._select(index)
        return "break"
