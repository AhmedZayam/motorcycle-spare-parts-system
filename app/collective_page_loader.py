"""Load notebook pages on first visit and refresh them when their data changes."""
from __future__ import annotations

from tkinter import ttk


class PageSlot(ttk.Frame):
    """Keep the notebook tab stable while constructing or refreshing its content."""

    def __init__(self, notebook, app, factory, title):
        super().__init__(notebook)
        self.app = app
        self.factory = factory
        self.title = title
        self.content = None
        self.dirty = False
        self._job = None
        self._running = False
        self._action = None
        self.notice = ttk.Frame(self, padding=14)

    def set_caption(self, label):
        self.master.tab(self, text=label)

    def needs_load(self):
        return self.content is None or self.dirty or self._action is not None

    def when_open(self, action):
        self._action = action
        self.activate()

    def activate(self):
        if self._running or self._job is not None or not self.needs_load():
            return
        if self.master.select() != str(self):
            return
        if self.content is None or self.notice.winfo_manager():
            self._show_notice("Loading…")
        # Keep loaded controls visible while refreshing in place.
        self._job = self.after_idle(self._load)

    def _show_notice(self, message):
        for widget in self.notice.winfo_children():
            widget.destroy()
        ttk.Label(self.notice, text=self.title, style="Page.TLabel").pack(anchor="w", pady=(0, 5))
        ttk.Label(self.notice, text=message, wraplength=680, justify="left").pack(anchor="w")
        if self.content is not None and self.content.winfo_manager():
            self.notice.pack(fill="x", before=self.content)
        else:
            self.notice.pack(fill="x")

    def _load(self):
        self._job = None
        if self.master.select() != str(self):
            return
        self._running = True
        new_page = self.content is None
        action, self._action = self._action, None
        self.dirty = False
        try:
            if new_page:
                self.content = self.factory(self, self.app)
            if action is not None:
                action(self.content)
            elif not new_page:
                refresh = getattr(self.content, "refresh", None)
                if refresh is not None:
                    refresh()
        except Exception as exc:
            if new_page and self.content is None:
                for child in self.winfo_children():
                    if child is not self.notice:
                        child.destroy()
            if self._action is None:
                self._action = action
            self.dirty = True
            self._show_notice(f"Could not load this page. {exc}")
            ttk.Button(self.notice, text="Try again", command=self.activate).pack(anchor="w")
            return
        finally:
            self._running = False
        self.notice.pack_forget()
        if not self.content.winfo_manager():
            self.content.pack(fill="both", expand=True)
        if self.needs_load():
            self.activate()

    def destroy(self):
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        super().destroy()
