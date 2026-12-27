"""Universal, restore-safe scrolling for all Tkinter application pages.

Each ScrollPage owns one two-axis Canvas viewport. A single router is installed
per Tk interpreter and uses a private bind tag placed before widget class
bindings, so nested tables/text/canvases scroll first and hand movement to the
page only at their boundaries. New/dynamic widgets are enrolled on Map events.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
import weakref


class _ScrollRouter:
    """One event router shared by every ScrollPage in a Tk interpreter."""

    BIND_TAG = "MSPSUniversalScroll"
    NESTED_SCROLL_CLASSES = frozenset({"Treeview", "Listbox", "Text", "Canvas"})
    SHIFT_MASK = 0x0001

    def __init__(self, root):
        self.root = root
        self.pages = weakref.WeakSet()
        # A custom bind tag runs before each widget's class bindings. This is
        # essential: returning "break" from bind_all would be too late to stop
        # a Combobox or Treeview class binding from also consuming the wheel.
        root.bind_class(self.BIND_TAG, "<MouseWheel>", self._wheel, add="+")
        root.bind_class(self.BIND_TAG, "<Button-4>", self._wheel, add="+")
        root.bind_class(self.BIND_TAG, "<Button-5>", self._wheel, add="+")
        # Geometry changes and Map events cover resize, dynamic controls
        # and restore. Expose events also fire during ordinary redraws.
        root.bind_all("<Map>", self._mapped, add="+")
        root.bind_all("<Unmap>", self._unmapped, add="+")

    def register(self, page: "ScrollPage"):
        self.pages.add(page)
        self.attach_tree(page)

    def _tag_widget(self, widget):
        if getattr(widget, "_msps_scroll_tagged", False):
            return
        tags = widget.bindtags()
        if self.BIND_TAG not in tags:
            # Keep widget-specific bindings ahead of the scroll router.
            insert_at = 1 if len(tags) > 1 else len(tags)
            widget.bindtags(tags[:insert_at] + (self.BIND_TAG,) + tags[insert_at:])
        widget._msps_scroll_tagged = True

    def attach_tree(self, widget):
        """Add the router tag to a widget and its current descendants."""
        try:
            self._tag_widget(widget)
            children = widget.winfo_children()
        except (AttributeError, tk.TclError):
            return
        for child in children:
            self.attach_tree(child)

    def _page_for(self, widget):
        # Tk widgets cannot be reparented. Cache positive ancestry lookups
        # on the widgets so remapping an existing page is cheap.
        if widget is None:
            return None
        cached = getattr(widget, "_msps_scroll_page", None)
        if cached is not None:
            page = cached()
            if page is not None:
                return page
        current = widget
        while current is not None:
            if isinstance(current, ScrollPage) and current in self.pages:
                widget._msps_scroll_page = weakref.ref(current)
                return current
            try:
                current = current.master
            except (AttributeError, tk.TclError):
                return None
        return None

    def _mapped(self, event):
        page = self._page_for(event.widget)
        if page is not None:
            # Every new child gets its own Map event.
            self._tag_widget(event.widget)
            if page._geometry_job is None:
                page._queue_geometry()
        elif event.widget is self.root:
            for candidate in tuple(self.pages):
                if candidate._is_mapped():
                    candidate._queue_geometry(restore=True)

    def _unmapped(self, event):
        page = self._page_for(event.widget)
        if page is not None and page._geometry_job is None and page._is_mapped():
            page._queue_geometry()

    @staticmethod
    def _class(widget):
        try:
            return widget.winfo_class()
        except (AttributeError, tk.TclError):
            return ""

    def _has_combobox_ancestor(self, widget, page):
        current = widget
        while current is not None and current is not page:
            if self._class(current) == "TCombobox":
                return True
            try:
                current = current.master
            except (AttributeError, tk.TclError):
                break
        return False

    def _nested_target(self, widget, page, axis):
        if self._has_combobox_ancestor(widget, page):
            # Mouse-wheel movement over a Combobox must never silently change
            # a selected customer, product, payment method, or operation.
            return None
        current = widget
        while current is not None and current is not page:
            if current is not page.canvas and self._class(current) in self.NESTED_SCROLL_CLASSES:
                method = getattr(current, "xview" if axis == "x" else "yview", None)
                if callable(method):
                    return current
            try:
                current = current.master
            except (AttributeError, tk.TclError):
                break
        return None

    @staticmethod
    def _can_move(widget, axis, steps):
        try:
            first, last = getattr(widget, "xview" if axis == "x" else "yview")()
        except (AttributeError, TypeError, ValueError, tk.TclError):
            return False
        if steps < 0:
            return first > 0.0001
        return last < 0.9999

    def _wheel(self, event):
        widget = getattr(event, "widget", None)
        page = self._page_for(widget)
        if page is None or not page._is_mapped():
            return None
        try:
            # Calendar popups and modal Toplevels are not part of the page's
            # viewport; leave their own wheel interactions untouched.
            if widget.winfo_toplevel() is not page.winfo_toplevel():
                return None
        except (AttributeError, tk.TclError):
            return None

        axis = "x" if (getattr(event, "state", 0) & self.SHIFT_MASK) else "y"
        nested = self._nested_target(widget, page, axis)
        if nested is not None:
            key = ("nested", str(nested), axis)
            steps = page._units(event, key, page.TABLE_ROWS_PER_NOTCH)
            if not steps:
                return "break"
            if self._can_move(nested, axis, steps):
                try:
                    getattr(nested, "xview_scroll" if axis == "x" else "yview_scroll")(
                        steps, "units"
                    )
                except tk.TclError:
                    page._scroll_axis(axis, steps * 2)
            else:
                # A nested list/table has reached its edge; let the page move.
                page._scroll_axis(axis, steps * 2)
            return "break"

        steps = page._units(event, f"page_{axis}", page.PAGE_UNITS_PER_NOTCH)
        if steps and page._scrollable(axis):
            page._scroll_axis(axis, steps)
        # Stop native class bindings (notably Combobox wheel-to-select).
        return "break"


class ScrollPage(ttk.Frame):
    """Reusable vertical + horizontal page viewport with nested scroll handoff."""

    PIXELS_PER_UNIT = 12
    PAGE_UNITS_PER_NOTCH = 4  # 48 pixels per standard Windows wheel notch
    TABLE_ROWS_PER_NOTCH = 2

    def __init__(self, master, *, padding=0, background="#F4F7FB"):
        super().__init__(master)
        self.canvas = tk.Canvas(
            self, highlightthickness=0, borderwidth=0, background=background,
            xscrollincrement=self.PIXELS_PER_UNIT,
            yscrollincrement=self.PIXELS_PER_UNIT,
        )
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.hscrollbar = ttk.Scrollbar(self, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(
            yscrollcommand=self.scrollbar.set,
            xscrollcommand=self.hscrollbar.set,
        )
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.scrollbar.grid(row=0, column=1, sticky="ns")
        self.hscrollbar.grid(row=1, column=0, sticky="ew")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)

        self.body = ttk.Frame(self.canvas, padding=padding)
        self.window_id = self.canvas.create_window((0, 0), anchor="nw", window=self.body)
        self.body.bind("<Configure>", self._content_resized, add="+")
        self.canvas.bind("<Configure>", self._canvas_resized, add="+")
        self.canvas.bind("<Next>", self._next, add="+")
        self.canvas.bind("<Prior>", self._prior, add="+")
        self.canvas.bind("<Home>", self._home, add="+")
        self.canvas.bind("<End>", self._end, add="+")
        self.bind("<Map>", lambda _event: self._queue_geometry(restore=True), add="+")

        self._wheel_remainder = {}
        self._geometry_job = None
        self._restore_job = None
        self._content_size = None
        root = self._root()
        router = getattr(root, "_msps_universal_scroll_router", None)
        if router is None:
            router = _ScrollRouter(root)
            root._msps_universal_scroll_router = router
        self._router = router
        self._router.register(self)
        self._queue_geometry()

    def install_content(self, widget):
        """Register a content subtree and refresh geometry after it is built."""
        self.content = widget
        self._router.attach_tree(widget)
        self.refresh_geometry()

    def _bind_page_wheel(self, widget):
        """Backward-compatible hook; the shared router handles all descendants."""
        self._router.attach_tree(widget)

    def _units(self, event, key, per_notch):
        if getattr(event, "num", None) == 4:
            return -per_notch
        if getattr(event, "num", None) == 5:
            return per_notch
        delta = getattr(event, "delta", 0)
        if not delta:
            return 0
        pending = self._wheel_remainder.get(key, 0.0) - delta * per_notch / 120.0
        steps = int(pending)
        self._wheel_remainder[key] = pending - steps
        return steps

    def _scrollable(self, axis):
        try:
            bounds = self.canvas.bbox(self.window_id)
            if not bounds:
                return False
            if axis in {"x", "horizontal"}:
                return bounds[2] - bounds[0] > self.canvas.winfo_width() + 2
            return bounds[3] - bounds[1] > self.canvas.winfo_height() + 2
        except tk.TclError:
            return False

    def _scroll_axis(self, axis, steps):
        if not steps:
            return
        try:
            if axis == "x":
                self.canvas.xview_scroll(steps, "units")
            else:
                self.canvas.yview_scroll(steps, "units")
        except tk.TclError:
            return

    def _is_mapped(self):
        try:
            return bool(self.winfo_exists() and self.winfo_ismapped())
        except tk.TclError:
            return False

    def _content_resized(self, _event=None):
        self._queue_geometry()

    def _canvas_resized(self, _event=None):
        self._queue_geometry()

    def _queue_geometry(self, restore=False):
        try:
            if not self.winfo_exists():
                return
            if self._geometry_job is None:
                self._geometry_job = self.after_idle(self._update_scrollregion)
            if restore and self._restore_job is None:
                self._restore_job = self.after(80, self._restore_refresh)
        except tk.TclError:
            return

    def _restore_refresh(self):
        self._restore_job = None
        self.refresh_geometry()

    def refresh_geometry(self):
        """Recalculate viewport bounds after content changes, resize, or restore."""
        try:
            if not self.winfo_exists():
                return
            self.update_idletasks()
            self._update_scrollregion()
        except tk.TclError:
            return

    def _update_scrollregion(self):
        self._geometry_job = None
        try:
            if not (self.winfo_exists() and self.canvas.winfo_exists() and self.body.winfo_exists()):
                return
            viewport_width = max(self.canvas.winfo_width(), 1)
            viewport_height = max(self.canvas.winfo_height(), 1)
            content_width = max(self.body.winfo_reqwidth(), viewport_width, 1)
            content_height = max(self.body.winfo_reqheight(), viewport_height, 1)
            size = (content_width, content_height)
            if size != self._content_size:
                self.canvas.itemconfigure(self.window_id, width=content_width, height=content_height)
                self.canvas.configure(scrollregion=(0, 0, *size))
                self._content_size = size
        except tk.TclError:
            return

    # Compatibility helpers retained for older screens and diagnostics.
    def _mouse_wheel(self, event):
        return self._router._wheel(event)

    def _horizontal_wheel(self, event):
        return self._router._wheel(event)

    def _nested_wheel(self, event):
        return self._router._wheel(event)

    def _next(self, _event=None):
        self.canvas.yview_scroll(1, "pages")
        return "break"

    def _prior(self, _event=None):
        self.canvas.yview_scroll(-1, "pages")
        return "break"

    def _home(self, _event=None):
        self.canvas.yview_moveto(0)
        return "break"

    def _end(self, _event=None):
        self.canvas.yview_moveto(1)
        return "break"

    def destroy(self):
        for job_name in ("_geometry_job", "_restore_job"):
            job = getattr(self, job_name, None)
            if job:
                try:
                    self.after_cancel(job)
                except tk.TclError:
                    pass
                setattr(self, job_name, None)
        super().destroy()
