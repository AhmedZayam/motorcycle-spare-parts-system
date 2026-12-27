"""GUI smoke test for shared scrolling, nested handoff, dynamic widgets and restore refresh.

Run on Windows normally, or on Linux with: xvfb-run -a python tests/smoke_universal_page_scroll.py
"""
from __future__ import annotations

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import tkinter as tk
from tkinter import ttk
from app.page_scroll import ScrollPage

root = tk.Tk()
root.geometry("560x430")
root.title("Universal scroll smoke")
notebook = ttk.Notebook(root)
notebook.pack(fill="both", expand=True)

page_one_host = ttk.Frame(notebook)
page_two_host = ttk.Frame(notebook)
notebook.add(page_one_host, text="Page One")
notebook.add(page_two_host, text="Page Two")

page_one = ScrollPage(page_one_host, padding=8)
page_one.pack(fill="both", expand=True)
page_two = ScrollPage(page_two_host, padding=8)
page_two.pack(fill="both", expand=True)

entry = ttk.Entry(page_one.body)
entry.pack(anchor="w")
combo = ttk.Combobox(page_one.body, state="readonly", values=("First", "Second"))
combo.set("Second")
combo.pack(anchor="w")

tree_frame = ttk.Frame(page_one.body, width=360, height=125)
tree_frame.pack(anchor="w", pady=4)
tree_frame.pack_propagate(False)
tree = ttk.Treeview(tree_frame, columns=tuple(f"c{i}" for i in range(7)), show="headings", height=4)
for i in range(7):
    tree.heading(f"c{i}", text=f"Column {i}")
    tree.column(f"c{i}", width=150, stretch=False)
tree.pack(fill="both", expand=True)
for i in range(60):
    tree.insert("", "end", values=(f"Row {i}",) * 7)

wide_content = ttk.Frame(page_one.body, width=1100, height=20)
wide_content.pack(anchor="w")
wide_content.pack_propagate(False)
for i in range(38):
    ttk.Label(page_one.body, text=f"Long content row {i}").pack(anchor="w")
for i in range(38):
    ttk.Label(page_two.body, text=f"Second page row {i}").pack(anchor="w")

root.update_idletasks()
root.update()
assert page_one._scrollable("vertical")
assert page_one._scrollable("x")
assert page_two._scrollable("vertical")

# Wheel over an Entry scrolls only the page containing the pointer.
initial_one = page_one.canvas.yview()[0]
initial_two = page_two.canvas.yview()[0]
entry.event_generate("<MouseWheel>", delta=-120)
root.update()
assert page_one.canvas.yview()[0] > initial_one, page_one.canvas.yview()
assert page_two.canvas.yview()[0] == initial_two, page_two.canvas.yview()

# A Combobox wheel is intercepted before its class binding can change selection.
combo.event_generate("<MouseWheel>", delta=-120)
root.update()
assert combo.get() == "Second", combo.get()

# Shift+wheel over a nested wide Treeview scrolls the table, not the page.
page_one.canvas.yview_moveto(0)
tree_x_before = tree.xview()[0]
page_x_before = page_one.canvas.xview()[0]
tree.event_generate("<Shift-MouseWheel>", delta=-120)
root.update()
assert tree.xview()[0] > tree_x_before, tree.xview()
assert page_one.canvas.xview()[0] == page_x_before, page_one.canvas.xview()

# A nested Treeview consumes vertical wheel movement until it reaches its edge.
tree.yview_moveto(0)
tree_y_before = tree.yview()[0]
page_y_before = page_one.canvas.yview()[0]
tree.event_generate("<MouseWheel>", delta=-120)
root.update()
assert tree.yview()[0] > tree_y_before, tree.yview()
assert page_one.canvas.yview()[0] == page_y_before, page_one.canvas.yview()

# At the nested table boundary, movement is handed to the containing page.
tree.yview_moveto(1)
page_y_before = page_one.canvas.yview()[0]
tree.event_generate("<MouseWheel>", delta=-120)
root.update()
assert page_one.canvas.yview()[0] > page_y_before, page_one.canvas.yview()

# Widgets created after page construction are enrolled through their Map event.
dynamic = ttk.Entry(page_one.body)
dynamic.pack(anchor="w", before=entry)
for i in range(20):
    ttk.Label(page_one.body, text=f"Dynamic content {i}").pack(anchor="w")
root.update()
page_one.canvas.yview_moveto(0)
dynamic.event_generate("<MouseWheel>", delta=-120)
root.update()
assert page_one.canvas.yview()[0] > 0, page_one.canvas.yview()

# The same shared router is installed once for both pages in this Tk root.
assert page_one._router is page_two._router

# A restore-style refresh must leave a valid scroll region and usable controls.
page_one._queue_geometry(restore=True)
root.after(120, root.quit)
root.mainloop()
page_one.refresh_geometry()
assert page_one.canvas.bbox(page_one.window_id) is not None

root.destroy()
print("PASS: shared router, page isolation, nested scrolling/handoff, Combobox safety, dynamic widgets, restore refresh")
