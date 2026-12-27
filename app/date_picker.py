"""Standard-library date chooser for Tkinter screens.

Click the entry or the calendar button, navigate months using arrows or mouse
wheel, choose a month/year directly, then select a day. All dates are stored
as ISO YYYY-MM-DD, without requiring the user to understand that format.
"""
from __future__ import annotations

import calendar
from datetime import date, timedelta
import tkinter as tk
from tkinter import ttk


MONTHS = tuple(calendar.month_name[i] for i in range(1, 13))


def month_shift(year: int, month: int, delta: int):
    """Shift across year boundaries without depending on any UI or timezone."""
    offset = (int(year) * 12 + int(month) - 1) + int(delta)
    if offset < 12 or offset >= 10000 * 12:
        raise ValueError('Calendar year is outside supported range.')
    return divmod(offset, 12)[0], divmod(offset, 12)[1] + 1


def preset_bounds(preset: str, today: date | None = None):
    """Date limits for SRS Today / This Week / This Month and All dates."""
    today = today or date.today()
    if preset == 'Today':
        return today, today
    if preset == 'This Week':
        first = today - timedelta(days=today.weekday())
        return first, first + timedelta(days=6)
    if preset == 'This Month':
        first = today.replace(day=1)
        next_month = first.replace(year=first.year+1,month=1) if first.month == 12 else first.replace(month=first.month+1)
        return first, next_month-timedelta(days=1)
    if preset == 'All dates':
        return None, None
    raise ValueError('Unknown date preset.')


class DatePickerField(ttk.Frame):
    """Entry-compatible date field with a popover calendar and optional callback."""

    def __init__(self, master, *, width=14, initial='', on_select=None, allow_clear=True):
        super().__init__(master)
        self.on_select = on_select
        self.allow_clear = allow_clear
        self.entry = ttk.Entry(self, width=width)
        self.entry.pack(side='left', fill='x', expand=True)
        self.button = ttk.Button(self, text='Calendar', width=9, command=self.show_calendar)
        self.button.pack(side='left', padx=(3, 0))
        self.entry.bind('<Button-1>', self._open_on_click, add='+')
        self._popup = None
        self._display_year = date.today().year
        self._display_month = date.today().month
        if initial:
            self.insert(0, initial)

    def get(self):
        return self.entry.get()

    def delete(self, first, last=None):
        self.entry.delete(first, last)

    def insert(self, index, string):
        self.entry.insert(index, string)

    def _open_on_click(self, _event=None):
        self.after_idle(self.show_calendar)

    def _start_month(self):
        try:
            selected = date.fromisoformat(self.get().strip())
        except ValueError:
            selected = date.today()
        return selected.year, selected.month

    def show_calendar(self):
        if self._popup is not None and self._popup.winfo_exists():
            self._popup.lift()
            self._popup.focus_set()
            return
        self._display_year, self._display_month = self._start_month()
        root = self.winfo_toplevel()
        self._popup = popup = tk.Toplevel(root)
        popup.title('Select date')
        popup.resizable(False, False)
        popup.transient(root)
        popup.protocol('WM_DELETE_WINDOW', self._close)
        popup.bind('<Escape>', lambda _e: self._close())
        popup.bind('<MouseWheel>', self._wheel)
        popup.bind('<Button-4>', lambda _e: self._change_month(-1))
        popup.bind('<Button-5>', lambda _e: self._change_month(1))
        outer = ttk.Frame(popup, padding=9)
        outer.pack(fill='both', expand=True)
        header = ttk.Frame(outer)
        header.pack(fill='x', pady=(0, 7))
        ttk.Button(header, text='◀', width=3, command=lambda: self._change_month(-1)).pack(side='left')
        self.month_var = tk.StringVar()
        self.month_combo = ttk.Combobox(header, textvariable=self.month_var,
                                        values=MONTHS, state='readonly', width=13)
        self.month_combo.pack(side='left', padx=(5, 4))
        self.month_combo.bind('<<ComboboxSelected>>', self._combo_changed)
        self.year_var = tk.StringVar()
        self.year_combo = ttk.Combobox(header, textvariable=self.year_var,
                                       values=[str(y) for y in range(1900, 2101)],
                                       state='readonly', width=6)
        self.year_combo.pack(side='left', padx=(0, 4))
        self.year_combo.bind('<<ComboboxSelected>>', self._combo_changed)
        ttk.Button(header, text='▶', width=3, command=lambda: self._change_month(1)).pack(side='left')
        self.days = ttk.Frame(outer)
        self.days.pack(fill='both')
        footer = ttk.Frame(outer)
        footer.pack(fill='x', pady=(8, 0))
        ttk.Button(footer, text='Today', command=lambda: self._choose(date.today())).pack(side='left')
        if self.allow_clear:
            ttk.Button(footer, text='Clear date', command=lambda: self._choose(None)).pack(side='left', padx=5)
        ttk.Button(footer, text='Cancel', command=self._close).pack(side='right')
        self._draw_month()
        popup.update_idletasks()
        screen_w, screen_h = popup.winfo_screenwidth(), popup.winfo_screenheight()
        width, height = popup.winfo_reqwidth(), popup.winfo_reqheight()
        left = max(0, min(self.winfo_rootx(), screen_w - width - 8))
        top = self.winfo_rooty() + self.winfo_height() + 2
        if top + height > screen_h - 35:
            top = max(0, self.winfo_rooty() - height - 2)
        popup.geometry(f'+{left}+{top}')
        popup.focus_force()

    def _combo_changed(self, _event=None):
        try:
            new_month = MONTHS.index(self.month_var.get()) + 1
            new_year = int(self.year_var.get())
            if not 1 <= new_year <= 9999:
                return
        except (ValueError, TypeError):
            return
        self._display_year, self._display_month = new_year, new_month
        self._draw_month()

    def _wheel(self, event):
        if getattr(event, 'delta', 0):
            self._change_month(-1 if event.delta > 0 else 1)

    def _change_month(self, by):
        try:
            self._display_year, self._display_month = month_shift(
                self._display_year, self._display_month, by)
        except ValueError:
            return
        self._draw_month()

    def _draw_month(self):
        self.month_var.set(MONTHS[self._display_month - 1])
        self.year_var.set(str(self._display_year))
        for child in self.days.winfo_children():
            child.destroy()
        for col, name in enumerate(('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')):
            ttk.Label(self.days, text=name, anchor='center', width=5).grid(row=0, column=col, padx=1, pady=2)
        cal = calendar.Calendar(firstweekday=0)
        for r, week in enumerate(cal.monthdayscalendar(self._display_year, self._display_month), start=1):
            for col, day in enumerate(week):
                if not day:
                    ttk.Label(self.days, text='', width=5).grid(row=r, column=col)
                else:
                    chosen = date(self._display_year, self._display_month, day)
                    ttk.Button(self.days, text=str(day), width=4,
                               command=lambda d=chosen: self._choose(d)).grid(
                                   row=r, column=col, padx=1, pady=1)

    def _choose(self, chosen):
        self.delete(0, 'end')
        if chosen is not None:
            self.insert(0, chosen.isoformat())
        self._close()
        if self.on_select is not None:
            self.on_select()

    def _close(self):
        popup = self._popup
        self._popup = None
        if popup is not None and popup.winfo_exists():
            popup.destroy()
