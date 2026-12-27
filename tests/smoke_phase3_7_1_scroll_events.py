"""Run with xvfb-run / a desktop. Check smooth steps and nested horizontal wheel."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import tkinter as tk
from tkinter import ttk
from app.page_scroll import ScrollPage

root=tk.Tk();root.geometry('460x370')
page=ScrollPage(root);page.pack(fill='both',expand=True)
frame=ttk.Frame(page.body);frame.pack(fill='both',expand=True)
entry=ttk.Entry(frame);entry.pack()
tree_frame=ttk.Frame(frame, width=320, height=195);tree_frame.pack(anchor='w');tree_frame.pack_propagate(False)
tree=ttk.Treeview(tree_frame, columns=tuple(f'c{i}' for i in range(8)),show='headings',height=6)
for i in range(8):
    tree.heading(f'c{i}',text=f'Col {i}')
    tree.column(f'c{i}',width=170,stretch=False)
tree.configure(xscrollcommand=lambda *_:None)
tree.pack(fill='both',expand=True)
for i in range(85):ttk.Label(frame,text=f'Long form input line {i}').pack(anchor='w')
page.install_content(frame);root.update()
assert page._scrollable('vertical')
initial=page.canvas.canvasy(0)
entry.event_generate('<MouseWheel>',delta=-120)
root.update()
distance=page.canvas.canvasy(0)-initial
assert 12<=distance<=72, distance
page.canvas.yview_moveto(0);root.update()
initial_x=tree.xview()[0]
tree.event_generate('<Shift-MouseWheel>',delta=-120)
root.update()
assert tree.xview()[0]>initial_x, tree.xview()
assert page.canvas.yview()[0]==0, page.canvas.yview()
# A combo box wheel must not modify the selected business operation.
combo=ttk.Combobox(frame,state='readonly',values=('INCREASE','DECREASE'))
combo.set('DECREASE');combo.pack()
page._bind_page_wheel(combo)
root.update()
combo.event_generate('<MouseWheel>',delta=-120)
root.update()
assert combo.get()=='DECREASE'
root.destroy()
print('PASS: incremental page wheel; table Shift+wheel; combobox selection safe')
