"""Wait for the selected notebook page to finish its scheduled loading work."""
from time import monotonic
import tkinter as tk


def wait_loaded(app, slot):
    stop = monotonic() + 4
    app.update()
    while slot.needs_load():
        if monotonic() > stop:
            messages = [str(widget.cget("text")) for widget in slot.notice.winfo_children()]
            raise AssertionError(f"{slot.title} did not finish loading: {messages}")
        done = tk.BooleanVar(app)
        app.after(10, done.set, True)
        app.wait_variable(done)
        app.update()
    return slot.content
