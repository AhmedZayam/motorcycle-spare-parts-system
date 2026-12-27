"""Presentation controls for the Collective dashboard. No database access."""
from __future__ import annotations

from datetime import date
import tkinter as tk
from tkinter import font, ttk

from . import collective_theme as theme
from .collective_reports import PERIOD_DASHBOARD_METRICS
from .date_picker import DatePickerField

PERIODS = ("Today", "This Week", "This Month", "This Year", "All Time", "Custom Date Range")
CUSTOM = PERIODS[-1]
LOSS = "#B4232D"
HIGHLIGHTS = (
    ("total_invoiced", "Total Sales", "Includes tax", "#215BA4"),
    ("net_profit", "Net Business Profit", "After expenses", "#087550"),
    ("outstanding", "Customer Outstanding", "Unpaid invoices", "#A8540E"),
    ("stock_value", "Current Stock Value", "Actual Purchase Cost", "#7045A0"),
)
# One report covers both kinds of returns. The two monetary amounts must never be added.
SECTIONS = (
    ("Financial Summary", (
        ("gross_profit", "Gross profit"),
        ("expenses", "Total business expenses"),
        ("payments_received", "Customer payments received"),
        ("sales_returns", "Sales returns at cost"),
        ("sales_returns", "Credit notes issued"),
    )),
    ("Inventory Summary", (
        ("purchase_received", "Incoming stock purchases"),
        ("purchase_returns", "Purchase returns"),
        ("available", "Available stock quantity"),
        ("defective", "Defective stock quantity"),
        ("products", "Products with stock"),
        ("low", "Low-stock products"),
    )),
    ("Business Overview", (
        ("invoices", "Finalized invoices"),
        ("customers", "Active customers"),
        ("distributors", "Active distributors"),
    )),
)


def _wrapping(label):
    """Allow the viewport to shrink. Requested text width must not set the page width."""
    label.configure(width=1, anchor="w", justify="left", wraplength=440)
    def wrap(event):
        pixels = max(20, event.width - 4)
        if int(label.cget("wraplength")) != pixels:
            label.configure(wraplength=pixels)
    label.bind("<Configure>", wrap, add="+")
    return label


def _funnel(master):
    # Use a small, DPI-aware bitmap so the icon works without a symbol font or extra files.
    size = max(15, int(master.winfo_fpixels("12p")))
    image = tk.PhotoImage(master=master, width=size + 5, height=size)
    for y in range(size):
        half = max(size // 10, (size - 1) // 2 - max(0, y - 1))
        image.put(theme.WHITE, to=(size // 2 - half, y, size // 2 + half + 1, y + 1))
        if y >= size * 0.82:
            break
    return image


def _date_text(start, end):
    if not start:
        return "Full history"
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first == last:
        return f"{first.day} {first:%b %Y}"
    left = str(first.day)
    if (first.year, first.month) != (last.year, last.month):
        left += f" {first:%b}"
    if first.year != last.year:
        left += f" {first.year}"
    return f"{left} – {last.day} {last:%b %Y}"


class PeriodBar(ttk.Frame):
    """Compact heading and inline period menu. Draft custom dates are local to the menu."""

    def __init__(self, parent, *, on_period, on_custom, refresh):
        super().__init__(parent)
        self.on_period = on_period
        self._active = "This Month"
        self._dates = (None, None)
        self._layout = None
        self.columnconfigure(0, weight=1)
        self.heading = _wrapping(ttk.Label(
            self, text="Business Dashboard", style="Page.TLabel"))
        self.heading.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.subtitle = _wrapping(ttk.Label(
            self, text="Sales, profit, inventory and customer balances. Select a figure to see its details.",
            style="DashboardMuted.TLabel"))
        self.subtitle.grid(row=1, column=0, sticky="ew", padx=(0, 8), pady=(2, 0))

        self.tools = ttk.Frame(self)
        self.date_label = ttk.Label(self.tools, style="DashboardMuted.TLabel")
        self.date_label.pack(side="left", padx=(0, 12))
        self.icon = _funnel(self)
        self.button = ttk.Button(self.tools, text="This Month", image=self.icon,
                                 compound="left", style="Accent.TButton", command=self.toggle)
        self.button.pack(side="left")
        self.refresh_button = ttk.Button(self.tools, text="Refresh", command=refresh)
        self.refresh_button.pack(side="left", padx=(7, 0))

        controls = "DashboardControls.TFrame"
        ttk.Style(self).configure(controls, background=theme.WHITE)
        self.panel = ttk.Frame(self, style="DashboardPanel.TFrame", padding=(9, 6))
        self.options = {}
        for name in PERIODS:
            button = ttk.Button(self.panel, text=name, command=lambda n=name: self.choose(n))
            self.options[name] = button
        self.custom = ttk.Frame(self.panel, style=controls)
        self.fields = []
        for title in ("From", "To"):
            field = ttk.Frame(self.custom, style=controls)
            ttk.Label(field, text=title, style="DashboardPanel.TLabel").pack(side="left", padx=(0, 6))
            picker = DatePickerField(field, width=12, allow_clear=False)
            picker.pack(side="left", fill="x", expand=True)
            self.fields.append((field, picker))
        self.start, self.end = [item[1] for item in self.fields]
        self.actions = ttk.Frame(self.custom, style=controls)
        self.apply_button = ttk.Button(self.actions, text="Apply", style="Accent.TButton", command=on_custom)
        self.apply_button.pack(side="left")
        ttk.Button(self.actions, text="Cancel", command=self.close).pack(side="left", padx=(6, 0))
        self._bind_escape(self)
        self.bind("<Unmap>", self._unmapped, add="+")
        self.layout(1150)

    def _bind_escape(self, widget):
        widget.bind("<Escape>", lambda _e: self.close(), add="+")
        for child in widget.winfo_children():
            self._bind_escape(child)

    def _unmapped(self, event):
        if event.widget is self and self.panel.winfo_manager():
            self.close(focus=False)

    def layout(self, width):
        # Use actual control widths for Windows text scaling and large fonts.
        stacked = width < self.tools.winfo_reqwidth() + self.winfo_pixels("290p")
        option_width = sum(b.winfo_reqwidth() + 6 for b in self.options.values()) + 24
        columns = 6 if width >= option_width else 3 if width >= option_width * .60 else 2
        field_width = sum(f.winfo_reqwidth() + 12 for f, _ in self.fields) + self.actions.winfo_reqwidth() + 32
        inline = width >= field_width
        if self._layout == (stacked, columns, inline):
            return
        self._layout = (stacked, columns, inline)
        if stacked:
            self.tools.grid(row=2, column=0, columnspan=2, rowspan=1, sticky="w", pady=(6, 0))
        else:
            self.tools.grid(row=0, column=1, columnspan=1, rowspan=2, sticky="e", pady=0)
        for i in range(6):
            self.panel.columnconfigure(i, weight=int(i < columns))
        for i, button in enumerate(self.options.values()):
            button.grid(row=i // columns, column=i % columns, sticky="ew", padx=3, pady=3)
        for i, widget in enumerate([f for f, _ in self.fields] + [self.actions]):
            widget.grid(row=0 if inline else i, column=i if inline else 0,
                        sticky="ew" if i < 2 else "e", padx=4, pady=3)
        if self.custom.winfo_manager():
            self.custom.grid_configure(columnspan=columns)

    def set_applied(self, period, start, end):
        self._active, self._dates = period, (start, end)
        self.button.configure(text="Custom dates" if period == CUSTOM else period)
        self.date_label.configure(text=_date_text(start, end))

    def toggle(self):
        if self.panel.winfo_manager():
            self.close()
        else:
            self.open()

    def open(self):
        self.panel.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self._highlight(self._active)
        if self._active == CUSTOM:
            self.show_dates()
        self.options[self._active].focus_set()

    def _highlight(self, selected):
        for name, button in self.options.items():
            button.configure(style="WorkspaceActive.TButton" if name == selected else "TButton")

    def choose(self, period):
        self.on_period(period)

    def show_dates(self):
        self._highlight(CUSTOM)
        if self.custom.winfo_manager():
            return
        today = date.today()
        start, end = self._dates
        for picker, value in ((self.start, start or today.replace(day=1).isoformat()),
                              (self.end, end or today.isoformat())):
            picker.delete(0, "end")
            picker.insert(0, value)
        self.custom.grid(row=4, column=0, columnspan=self._layout[1], sticky="w", pady=(5, 0))
        self.start.entry.focus_set()

    def close(self, focus=True):
        for _, picker in self.fields:
            picker._close()
        self.custom.grid_remove()
        self.panel.grid_remove()
        if focus:
            self.button.focus_set()


class _DetailLink(tk.Frame):
    """One tab stop with a shared mouse and keyboard action across the entire surface."""

    def __init__(self, parent, title, amount, command, *, accent=None):
        super().__init__(parent, bg=theme.WHITE, takefocus=True, cursor="hand2",
                         highlightthickness=1, highlightbackground=theme.BORDER if accent else theme.WHITE,
                         highlightcolor=theme.ACCENT)
        self.columnconfigure(0, weight=1)
        self.title = _wrapping(tk.Label(self, text=title, bg=theme.WHITE, fg=theme.NAVY,
                                        font=(theme.FONT, 11, "bold") if accent else (theme.FONT, 10),
                                        bd=0, padx=0, pady=0))
        self.value = tk.Label(self, textvariable=amount, bg=theme.WHITE, fg=accent or theme.NAVY,
                              font=(theme.FONT, 10, "bold"), bd=0, padx=0, pady=0, anchor="e")
        if accent:
            self.stripe = tk.Frame(self, bg=accent, height=3)
            self.stripe.grid(row=0, column=0, sticky="ew")
            self.title.grid(row=1, column=0, sticky="ew", padx=13, pady=(10, 0))
            self.value.configure(anchor="w", justify="left", width=1)
            self.value.grid(row=2, column=0, sticky="ew", padx=13, pady=(4, 3))
            self.caption = _wrapping(tk.Label(self, bg=theme.WHITE, fg=theme.MUTED,
                                              font=(theme.FONT, 9), bd=0, padx=0, pady=0))
            self.caption.grid(row=3, column=0, sticky="ew", padx=13, pady=(0, 10))
        else:
            self.title.grid(row=0, column=0, sticky="ew", padx=(11, 5), pady=8)
            self.value.grid(row=0, column=1, sticky="e", padx=(5, 11), pady=8)
        def activate(_event):
            command()
            return "break"
        for part in [self] + self.winfo_children():
            part.bind("<Button-1>", activate)
        self.bind("<Return>", activate)
        self.bind("<space>", activate)
        self.bind("<Enter>", lambda _e: self._paint("#EDF7F7"))
        self.bind("<Leave>", lambda _e: self._paint(theme.WHITE))

    def _paint(self, color):
        self.configure(bg=color)
        for widget in self.winfo_children():
            if isinstance(widget, tk.Label):
                widget.configure(bg=color)


class DashboardFigures(ttk.Frame):
    """Four headline totals and three independent summary lists."""

    def __init__(self, parent, open_detail):
        super().__init__(parent)
        self.highlights = ttk.Frame(self)
        self.highlights.pack(fill="x")
        self.summaries = ttk.Frame(self)
        self.summaries.pack(fill="x", pady=(12, 0))
        self.metrics = {}
        self.cards = {}
        self.sections = {}
        self.rows = {}
        self.period_text = tk.StringVar(self)
        self._split = (tk.StringVar(self), tk.StringVar(self))
        self._fonts = [font.Font(root=self, family=theme.FONT, size=pt, weight="bold")
                       for pt in (20, 19, 18, 17, 16, 15, 14)]
        self._normal = font.Font(root=self, family=theme.FONT, size=10)
        self._minor = font.Font(root=self, family=theme.FONT, size=10, weight="bold")
        self._layout = None
        for key, title, _, color in HIGHLIGHTS:
            amount = self.metrics[key] = tk.StringVar(self, "—")
            self.cards[key] = _DetailLink(self.highlights, title, amount,
                                          lambda k=key: open_detail(k), accent=color)
        for name, entries in SECTIONS:
            panel = self.sections[name] = tk.Frame(self.summaries, bg=theme.WHITE,
                                                   highlightthickness=1, highlightbackground=theme.BORDER)
            tk.Label(panel, text=name, anchor="w", bg=theme.WHITE, fg=theme.NAVY,
                     font=(theme.FONT, 12, "bold"), padx=12, pady=10).pack(fill="x")
            last_scope = None
            for key, title in entries:
                filtered = key in PERIOD_DASHBOARD_METRICS
                if filtered != last_scope:
                    label = tk.Label(panel, anchor="w", bg="#EFF4F8", fg="#415B73",
                                     font=(theme.FONT, 9, "bold"), padx=12, pady=4)
                    if filtered:
                        label.configure(textvariable=self.period_text)
                    else:
                        label.configure(text="CURRENT")
                    label.pack(fill="x")
                    last_scope = filtered
                else:
                    tk.Frame(panel, height=1, bg="#E6EDF3").pack(fill="x", padx=12)
                if key not in self.metrics:
                    self.metrics[key] = tk.StringVar(self, "—")
                    self.rows[key] = []
                amount = self._split[len(self.rows[key])] if key == "sales_returns" else self.metrics[key]
                link = _DetailLink(panel, title, amount, lambda k=key: open_detail(k))
                link.pack(fill="x")
                self.rows[key].append(link)

    def show(self, values, period, loss):
        for key, value in values.items():
            if key == "sales_returns":
                self._split[0].set(value[0])
                self._split[1].set(value[1])
                value = f"Physical returns: {value[0]}\nCredit notes: {value[1]}"
            self.metrics[key].set(value)
        scope = "Custom dates" if period == CUSTOM else period
        self.period_text.set(scope.upper())
        for key, _, note, accent in HIGHLIGHTS:
            card = self.cards[key]
            if key == "net_profit" and loss:
                accent = LOSS
            card.stripe.configure(bg=accent)
            card.value.configure(fg=accent)
            when = scope if key in PERIOD_DASHBOARD_METRICS else "Current"
            card.caption.configure(text=f"{when}  ·  {note}")

    @staticmethod
    def _position(frame, widgets, columns, maximum, *, panels=False):
        for col in range(maximum):
            weight = (36, 36, 28)[col] if panels and columns == 3 else 1
            frame.columnconfigure(col, weight=weight if col < columns else 0,
                                  uniform="group" if col < columns else "")
        for i, widget in enumerate(widgets):
            row, col = divmod(i, columns)
            span = 2 if panels and columns == 2 and i == 2 else 1
            widget.grid(row=row, column=col, columnspan=span, sticky="new" if panels else "nsew",
                        padx=(5 if col else 0, 5 if col + span < columns else 0),
                        pady=(10 if row else 0, 0))

    def layout(self, width):
        amounts = [self.metrics[k].get() for k in self.cards]
        # Use viewport width, never the previous requested size of the page.
        # Keep exact rupee amounts readable, including negative and large totals.
        minimum = max(self._normal.measure("0" * 18), *(self._fonts[-1].measure(s) for s in amounts)) + 42
        columns = 4 if width >= 4 * minimum else 2 if width >= 2 * minimum else 1
        room = max(60, width // columns - 42)
        number_font = next((f for f in self._fonts if all(f.measure(s) <= room for s in amounts)),
                           self._fonts[-1])
        unit = self._normal.measure("0")
        panel_columns = 3 if width >= unit * 92 else 2 if width >= unit * 73 else 1
        layout = (columns, panel_columns)
        if self._layout != layout:
            self._position(self.highlights, self.cards.values(), columns, 4)
            self._position(self.summaries, self.sections.values(), panel_columns, 3, panels=True)
            self._layout = layout
        for card in self.cards.values():
            card.value.configure(font=number_font, wraplength=room)
        for links in self.rows.values():
            for link in links:
                # Allow unusually long amounts to use their own line at high DPI.
                if panel_columns == 3:
                    fraction = .28 if link.master is self.sections["Business Overview"] else .36
                    panel_width = int(width * fraction) - 14
                elif panel_columns == 2 and link.master is self.sections["Business Overview"]:
                    panel_width = width - 14
                else:
                    panel_width = width // panel_columns - 14
                stacked = self._minor.measure(str(link.value.cget("text"))) + unit * 13 + 38 > panel_width
                link.title.grid_configure(columnspan=2 if stacked else 1, pady=(7, 0) if stacked else 8)
                link.value.grid_configure(row=int(stacked), column=0 if stacked else 1,
                                          columnspan=2 if stacked else 1, pady=(2, 7) if stacked else 8)
                link.value.configure(wraplength=max(60, panel_width - 28) if stacked else 0)
        return layout
