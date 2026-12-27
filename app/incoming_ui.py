"""Tkinter Incoming Stock entry, for Phase 2.2. Does not edit purchase history."""
from datetime import date
from decimal import Decimal
import sqlite3
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog
from scripts.money import format_pkr
from .stock_entry import (active_products,active_investors,list_suppliers,add_supplier,
                          receive_stock,recent_receipts,receipt_lines,_quantity)
from .store import _price


class IncomingStockTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=14)
        self.app = app
        self.lines = []
        self.product_ids = {}
        self.investor_ids = {}
        self.supplier_ids = {}
        ttk.Label(self,text='Incoming Stock',style='Page.TLabel').pack(anchor='w',pady=(0,5))
        ttk.Label(self,text='Enter received inventory against a factory invoice. This is not a factory purchase-order module.').pack(anchor='w',pady=(0,9))
        head = ttk.LabelFrame(self,text='Factory invoice reference',padding=10)
        head.pack(fill='x',pady=(0,8))
        self.inv_no = ttk.Entry(head)
        self.inv_date = ttk.Entry(head)
        self.inv_date.insert(0,date.today().isoformat())
        self.supplier = ttk.Combobox(head,state='readonly')
        self.remarks = ttk.Entry(head)
        for i,(lbl,w) in enumerate((('Factory invoice number',self.inv_no),('Invoice date (YYYY-MM-DD)',self.inv_date),
                                    ('Factory / supplier (optional)',self.supplier),('Remarks (optional)',self.remarks))):
            row=(i//2)*2
            col=i%2
            ttk.Label(head,text=lbl).grid(row=row,column=col,sticky='w',padx=(5,15))
            w.grid(row=row+1,column=col,sticky='ew',padx=(5,15),pady=(2,5))
        head.columnconfigure(0,weight=1)
        head.columnconfigure(1,weight=1)
        ttk.Button(head,text='+ Add factory/supplier',command=self.add_supplier).grid(row=4,column=0,sticky='w',padx=5,pady=(3,0))
        line_frame=ttk.LabelFrame(self,text='Stock items — select the actual investor owning each quantity',padding=10)
        line_frame.pack(fill='x',pady=(0,8))
        self.product=ttk.Combobox(line_frame,state='readonly')
        self.investor=ttk.Combobox(line_frame,state='readonly')
        self.quantity=ttk.Entry(line_frame)
        self.unit_cost=ttk.Entry(line_frame)
        for i,(label,widget) in enumerate((('Product',self.product),('Investor',self.investor),
                                           ('Quantity received',self.quantity),('Unit purchase price (Rs.)',self.unit_cost))):
            ttk.Label(line_frame,text=label).grid(row=0,column=i,sticky='w',padx=4)
            widget.grid(row=1,column=i,sticky='ew',padx=4,pady=(3,8))
            line_frame.columnconfigure(i,weight=1)
        ttk.Button(line_frame,text='Add item to invoice',style='Accent.TButton',command=self.stage_line).grid(row=2,column=0,sticky='w',padx=4)
        ttk.Button(line_frame,text='Remove selected item',command=self.remove_line).grid(row=2,column=1,sticky='w',padx=4)
        ttk.Button(line_frame,text='Clear items',command=self.clear_lines).grid(row=2,column=2,sticky='w',padx=4)
        stage=ttk.Frame(self)
        stage.pack(fill='x',pady=(0,8))
        columns=('Product','Investor','Quantity','Purchase price','Line total')
        self.line_tree=ttk.Treeview(stage,columns=columns,show='headings',height=8,selectmode='browse')
        for c,w in zip(columns,(300,200,110,150,160)):
            self.line_tree.heading(c,text=c)
            self.line_tree.column(c,width=w,anchor='w')
        self.line_tree.pack(fill='x')
        controls=ttk.Frame(self)
        controls.pack(fill='x',pady=(0,8))
        self.total_var=tk.StringVar(value='Invoice total: Rs. 0.00')
        ttk.Label(controls,textvariable=self.total_var,font=('Segoe UI',11,'bold')).pack(side='left')
        ttk.Button(controls,text='Save incoming invoice / Post stock',style='Accent.TButton',command=self.save_receipt).pack(side='right')
        ttk.Separator(self,orient='horizontal').pack(fill='x',pady=(0,7))
        ttk.Label(self,text='Previously received invoices (permanent history)').pack(anchor='w',pady=(0,5))
        lower=ttk.Frame(self)
        lower.pack(fill='both',expand=True)
        self.history=ttk.Treeview(lower,columns=('Invoice','Date','Factory','Items','Value'),show='headings',height=15,selectmode='browse')
        for c,w in [('Invoice',170),('Date',120),('Factory',200),('Items',80),('Value',160)]:
            self.history.heading(c,text=c)
            self.history.column(c,width=w,anchor='w')
        self.history.pack(fill='both',expand=True)
        self.history.bind('<<TreeviewSelect>>',self.history_details)
        self.history.bind('<Double-1>',lambda ev:self.show_history())
        ttk.Button(self,text='Refresh products, investors, suppliers and invoices',command=self.refresh).pack(anchor='e',pady=(6,0))
        self.refresh()

    def add_supplier(self):
        name=simpledialog.askstring('Add factory/supplier','Factory/supplier name:',parent=self)
        if name is None:
            return
        if not name.strip():
            messagebox.showwarning('Missing name','Enter a factory/supplier name.',parent=self)
            return
        phone=simpledialog.askstring('Supplier phone','Phone (optional):',parent=self)
        if phone is None:
            return
        try:
            new_id=add_supplier(self.app.conn,name=name,phone=phone)
        except (ValueError,sqlite3.Error) as exc:
            messagebox.showerror('Could not add supplier',str(exc),parent=self)
            return
        self.refresh()
        for label,ident in self.supplier_ids.items():
            if ident==new_id:
                self.supplier.set(label)
                break
        self.app.status.set('Factory/supplier added to the local database.')

    def refresh(self):
        self._update_combo(self.product, 'product_ids',
                           [(f"{r['sku']} — {r['product_name']} ({r['unit_name']})",r['id']) for r in active_products(self.app.conn)])
        self._update_combo(self.investor,'investor_ids',
                           [(f"{r['investor_code']} — {r['full_name']}",r['id']) for r in active_investors(self.app.conn)])
        self._update_combo(self.supplier,'supplier_ids',
                           [('Unspecified supplier',None)]+[(f"{r['supplier_name']} [{r['id'][:8]}]",r['id']) for r in list_suppliers(self.app.conn)])
        for item in self.history.get_children():
            self.history.delete(item)
        for row in recent_receipts(self.app.conn):
            self.history.insert('','end',iid=row['id'],values=(row['supplier_invoice_number'],
                row['supplier_invoice_date'],row['supplier_name'],row['line_count'],format_pkr(row['total_paisa'])))

    def _update_combo(self, widget, mapping_name, values):
        mapping=dict(values)
        old=widget.get()
        setattr(self,mapping_name,mapping)
        widget['values']=list(mapping)
        if old in mapping:
            widget.set(old)
        elif mapping:
            widget.set(next(iter(mapping)))
        else:
            widget.set('')

    def stage_line(self):
        try:
            product_id=self.product_ids.get(self.product.get())
            investor_id=self.investor_ids.get(self.investor.get())
            if not product_id or not investor_id:
                raise ValueError('Select an active product and an active investor first.')
            qty=_quantity(self.quantity.get())
            cost=_price(self.unit_cost.get())
            from scripts.money import line_total_paisa
            amount=line_total_paisa(qty,cost)
            self.lines.append({'product_id':product_id,'investor_id':investor_id,
                               'quantity':str(qty),'unit_cost':self.unit_cost.get().strip(),
                               'unit_cost_paisa':cost,'line_total_paisa':amount,
                               'product_label':self.product.get(),'investor_label':self.investor.get()})
            self.quantity.delete(0,'end')
            self.unit_cost.delete(0,'end')
            self._render_lines()
        except ValueError as exc:
            messagebox.showwarning('Invalid stock line',str(exc),parent=self)

    def _render_lines(self):
        for item in self.line_tree.get_children():
            self.line_tree.delete(item)
        for n,line in enumerate(self.lines):
            self.line_tree.insert('','end',iid=str(n),values=(line['product_label'],line['investor_label'],
                line['quantity'],format_pkr(line['unit_cost_paisa']),format_pkr(line['line_total_paisa'])))
        self.total_var.set('Invoice total: '+format_pkr(sum(l['line_total_paisa'] for l in self.lines)))

    def remove_line(self):
        selection=self.line_tree.selection()
        if selection:
            del self.lines[int(selection[0])]
            self._render_lines()

    def clear_lines(self):
        self.lines=[]
        self._render_lines()

    def save_receipt(self):
        if not messagebox.askyesno('Confirm incoming stock',
            'Post this invoice to inventory? Investor ownership, actual purchase cost, and quantities will become permanent.',parent=self):
            return
        try:
            # Re-validate everything at posting time. The service verifies product/owner is active.
            result=receive_stock(self.app.conn,invoice_number=self.inv_no.get(),
                invoice_date=self.inv_date.get(),supplier_id=self.supplier_ids.get(self.supplier.get()),
                remarks=self.remarks.get(),lines=self.lines)
        except (ValueError,sqlite3.Error) as exc:
            messagebox.showerror('Invoice not posted',str(exc),parent=self)
            return
        messagebox.showinfo('Stock received',f"Invoice {result['invoice_number']} saved.\n"
            f"{result['line_count']} stock allocation(s) posted.\n"
            f"Total: {format_pkr(result['total_paisa'])}",parent=self)
        self.inv_no.delete(0,'end')
        self.inv_date.delete(0,'end')
        self.inv_date.insert(0,date.today().isoformat())
        self.remarks.delete(0,'end')
        self.clear_lines()
        self.app.refresh_all()
        self.app.status.set(f"Incoming stock posted: {result['invoice_number']} — {format_pkr(result['total_paisa'])}.")

    def history_details(self,_=None):
        ids=self.history.selection()
        if not ids:
            return
        lines=receipt_lines(self.app.conn,ids[0])
        detail='\n'.join(f"{r['sku']} {r['product_name']} | {r['investor_code']} | {r['quantity_received']:g} | "
                         f"{format_pkr(r['purchase_price_per_unit_paisa'])} = {format_pkr(r['line_total_paisa'])}" for r in lines)
        if detail:
            self.app.status.set('Selected receipt: '+self.history.item(ids[0],'values')[0] + f' ({len(lines)} allocation(s)).')
            # Double-click for complete receipt details.

    def show_history(self):
        ids=self.history.selection()
        if not ids: return
        lines=receipt_lines(self.app.conn,ids[0])
        detail='\n'.join(f"{r['sku']} / {r['product_name']} — {r['investor_code']}: "
                           f"{r['quantity_received']:g} × {format_pkr(r['purchase_price_per_unit_paisa'])} = "
                           f"{format_pkr(r['line_total_paisa'])}" for r in lines)
        messagebox.showinfo('Recorded stock allocations',detail or 'No lines',parent=self)
