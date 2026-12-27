"""Phase 3.7: readable, scrollable manual stock correction form and audit history."""
from __future__ import annotations

from decimal import Decimal
import sqlite3
import tkinter as tk
from tkinter import ttk, messagebox

from scripts.money import format_pkr
from .stock_adjustments import (adjustment_options,stock_position,
    post_stock_adjustment,adjustment_history,adjustment_totals)
from .valuation import quantity_text


class StockAdjustmentsTab(ttk.Frame):
    REASONS=('Physical stock count correction','Missing / lost stock',
             'Damaged stock removed from sale','Other (explain below)')

    def __init__(self,master,app):
        super().__init__(master,padding=14)
        self.app=app
        self.products={};self.investors={}
        ttk.Label(self,text='Stock Adjustments',style='Page.TLabel').pack(anchor='w',pady=(0,7))
        ttk.Label(self,text='SRS 8.3: adjust stock for the selected product AND investor. '
                  'Every correction is permanent and linked to the stock record.').pack(anchor='w',pady=(0,8))
        panel=ttk.LabelFrame(self,text='Record a manual stock correction',padding=12)
        panel.pack(fill='x',pady=(0,10))
        ttk.Label(panel,text='Product').grid(row=0,column=0,sticky='w',pady=(2,1))
        ttk.Label(panel,text='Investor / owner').grid(row=0,column=1,sticky='w',padx=(12,0),pady=(2,1))
        self.product=ttk.Combobox(panel,state='readonly',width=44)
        self.product.grid(row=1,column=0,sticky='ew')
        self.investor=ttk.Combobox(panel,state='readonly',width=44)
        self.investor.grid(row=1,column=1,sticky='ew',padx=(12,0))
        self.product.bind('<<ComboboxSelected>>',lambda _:self.refresh_position())
        self.investor.bind('<<ComboboxSelected>>',lambda _:self.refresh_position())
        self.position=tk.StringVar(value='Choose a product and investor to see available stock.')
        ttk.Label(panel,textvariable=self.position,foreground='#195A91',wraplength=930).grid(
            row=2,column=0,columnspan=2,sticky='w',pady=(10,9))
        ttk.Label(panel,text='Adjustment type').grid(row=3,column=0,sticky='w')
        ttk.Label(panel,text='Quantity (up to 3 decimals)').grid(row=3,column=1,sticky='w',padx=(12,0))
        self.movement=ttk.Combobox(panel,values=['INCREASE','DECREASE'],state='readonly',width=22)
        self.movement.grid(row=4,column=0,sticky='ew')
        self.movement.set('DECREASE')
        self.movement.bind('<<ComboboxSelected>>',lambda _:self._cost_mode())
        self.quantity=ttk.Entry(panel)
        self.quantity.grid(row=4,column=1,sticky='ew',padx=(12,0))
        ttk.Label(panel,text='Manual unit purchase cost (PKR; only for INCREASE)').grid(row=5,column=0,sticky='w',pady=(8,1))
        ttk.Label(panel,text='Reason category').grid(row=5,column=1,sticky='w',padx=(12,0),pady=(8,1))
        self.unit_cost=ttk.Entry(panel)
        self.unit_cost.grid(row=6,column=0,sticky='ew')
        self.reason_type=ttk.Combobox(panel,values=self.REASONS,state='readonly')
        self.reason_type.grid(row=6,column=1,sticky='ew',padx=(12,0))
        self.reason_type.set(self.REASONS[0])
        ttk.Label(panel,text='Additional reason / explanation (required for Other)').grid(
            row=7,column=0,columnspan=2,sticky='w',pady=(8,1))
        self.explanation=ttk.Entry(panel)
        self.explanation.grid(row=8,column=0,columnspan=2,sticky='ew')
        ttk.Label(panel,text='DECREASE uses recorded purchase costs from the current investor stock. '
                  'Damaged/missing stock is removed from available inventory, not added to defective returns. '
                  'Adjustments do not create invoices, refunds, factory payments or sales profit.',
                  wraplength=930,foreground='#685827').grid(row=9,column=0,columnspan=2,sticky='w',pady=(9,8))
        actions=ttk.Frame(panel)
        actions.grid(row=10,column=0,columnspan=2,sticky='ew',pady=(1,1))
        ttk.Button(actions,text='CONFIRM & POST ADJUSTMENT',style='Accent.TButton',
                   command=self.post).pack(side='left',padx=(0,9))
        ttk.Button(actions,text='Refresh stock balances',command=self.refresh).pack(side='left')
        panel.columnconfigure(0,weight=1);panel.columnconfigure(1,weight=1)
        self._cost_mode()
        history=ttk.LabelFrame(self,text='Permanent adjustment history (read only)',padding=9)
        history.pack(fill='both',expand=True)
        header=ttk.Frame(history);header.pack(fill='x',pady=(0,6))
        ttk.Label(header,text='Search SKU, product, investor, or reason:').pack(side='left')
        self.search=ttk.Entry(header,width=35)
        self.search.pack(side='left',padx=8,fill='x',expand=True)
        self.search.bind('<Return>',lambda _:self.refresh_history())
        ttk.Button(header,text='Search / Refresh',command=self.refresh_history).pack(side='left')
        self.summary=tk.StringVar(value='')
        ttk.Label(history,textvariable=self.summary).pack(anchor='w',pady=(0,6))
        tree_wrap=ttk.Frame(history)
        tree_wrap.pack(fill='both',expand=True)
        cols=[('date','Timestamp',195),('type','Type',98),('sku','SKU',115),
              ('product','Product',190),('investor','Investor',190),('qty','Quantity',115),
              ('cost','Stock value change',155),('reason','Reason',320),('id','Reference',290)]
        self.tree=ttk.Treeview(tree_wrap,columns=[c[0] for c in cols],show='headings',height=13)
        for field,title,width in cols:
            self.tree.heading(field,text=title)
            self.tree.column(field,width=width,minwidth=75,stretch=False,
                             anchor='e' if field in ('qty','cost') else 'w')
        y=ttk.Scrollbar(tree_wrap,orient='vertical',command=self.tree.yview)
        x=ttk.Scrollbar(tree_wrap,orient='horizontal',command=self.tree.xview)
        self.tree.configure(yscrollcommand=y.set,xscrollcommand=x.set)
        self.tree.grid(row=0,column=0,sticky='nsew')
        y.grid(row=0,column=1,sticky='ns');x.grid(row=1,column=0,sticky='ew')
        tree_wrap.columnconfigure(0,weight=1);tree_wrap.rowconfigure(0,weight=1)
        self.refresh()

    def _cost_mode(self):
        if self.movement.get()=='INCREASE':
            self.unit_cost.configure(state='normal')
        else:
            self.unit_cost.configure(state='normal')
            self.unit_cost.delete(0,'end')
            self.unit_cost.configure(state='disabled')

    def refresh(self):
        prevp=self.products.get(self.product.get())
        previ=self.investors.get(self.investor.get())
        options=adjustment_options(self.app.conn)
        self.products={f"{r['sku']} — {r['product_name']} ({r['unit_name']})":r['id']
                       for r in options['products']}
        self.investors={f"{r['investor_code']} — {r['full_name']}":r['id']
                        for r in options['investors']}
        self.product['values']=list(self.products)
        self.investor['values']=list(self.investors)
        self.product.set(next((k for k,v in self.products.items() if v==prevp),
                              next(iter(self.products),'')))
        self.investor.set(next((k for k,v in self.investors.items() if v==previ),
                               next(iter(self.investors),'')))
        self.refresh_position();self.refresh_history()

    def refresh_position(self):
        p=self.products.get(self.product.get());i=self.investors.get(self.investor.get())
        if not p or not i:
            self.position.set('Choose a product and investor to see available stock.');return
        try:
            s=stock_position(self.app.conn,product_id=p,investor_id=i)
            self.position.set(f"Available: {quantity_text(s['available_qty'])} {s['unit_name']}  |  "
                 f"Defective: {quantity_text(s['defective_qty'])}  |  "
                 f"Actual purchase cost value: {format_pkr(s['fifo_stock_value_paisa'])}")
        except (sqlite3.Error,ValueError) as exc:
            self.position.set('Cannot verify available stock: '+str(exc))

    def _reason(self):
        category=self.reason_type.get().strip()
        detail=self.explanation.get().strip()
        if category not in self.REASONS:raise ValueError('Select a valid reason category.')
        if category.startswith('Other') and not detail:
            raise ValueError('Explain the reason for an Other adjustment.')
        return (('Other' if category.startswith('Other') else category)+
                (': '+detail if detail else ''))

    def post(self):
        try:
            p=self.products.get(self.product.get());i=self.investors.get(self.investor.get())
            if not p or not i:raise ValueError('Select a valid product and investor.')
            qty=self.quantity.get().strip()
            reason=self._reason()
            movement=self.movement.get()
            cost=self.unit_cost.get().strip() if movement=='INCREASE' else None
            confirmed=messagebox.askyesno('Confirm permanent stock adjustment',
                f'{movement} {qty} unit(s) of {self.product.get()}\n'
                f'Investor: {self.investor.get()}\nReason: {reason}\n\n'
                'This entry is permanent. Continue?',parent=self)
            if not confirmed:return
            response=post_stock_adjustment(self.app.conn,product_id=p,investor_id=i,
                adjustment_type=movement,quantity=qty,reason=reason,unit_cost=cost)
            self.quantity.delete(0,'end');self.explanation.delete(0,'end')
            self.refresh()
            self.app.refresh_all()
            self.app.status.set('Stock adjustment saved: '+response['id'])
            messagebox.showinfo('Stock adjustment recorded',
                f"{movement} {response['quantity']} unit(s)\n"
                f"Available: {response['before_qty']} → {response['after_qty']}\n"
                f"Stock value change: {format_pkr(response['signed_stock_value_paisa'])}\n\n"
                'This transaction is permanent and appears in Reports → Stock Adjustments.',parent=self)
        except (sqlite3.Error,ValueError) as exc:
            messagebox.showerror('Stock adjustment NOT recorded',str(exc),parent=self)

    def refresh_history(self):
        try:
            results=adjustment_history(self.app.conn,search=self.search.get())
            counts=adjustment_totals(self.app.conn)
            self.summary.set(f"All-time adjustments: {counts['adjustment_count']}   |   "
                f"Increased quantity: {quantity_text(counts['increased_qty'])}   |   "
                f"Decreased quantity: {quantity_text(counts['decreased_qty'])}. "
                'Quantities may mix product units.')
            for item in self.tree.get_children():self.tree.delete(item)
            for row in results:
                qty=Decimal(str(row['quantity']))
                from scripts.money import line_total_paisa
                value=(line_total_paisa(qty,int(row['unit_cost_paisa'])) if row['adjustment_type']=='INCREASE'
                       else -int(row['consumed_cost_paisa']))
                self.tree.insert('','end',iid=row['id'],values=(row['adjustment_timestamp'],
                    row['adjustment_type'],row['sku'],row['product_name'],
                    f"{row['investor_code']} {row['full_name']}",quantity_text(qty),
                    format_pkr(value),row['reason'],row['id']))
        except (sqlite3.Error,ValueError) as exc:
            self.summary.set('Adjustment history needs review: '+str(exc))
