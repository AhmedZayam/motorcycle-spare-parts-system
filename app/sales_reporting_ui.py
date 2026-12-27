"""Local shop Sales & Profit reporting; read-only and investor-aware."""
from __future__ import annotations

import sqlite3
import tkinter as tk
from tkinter import ttk, messagebox

from scripts.money import format_pkr
from .sales_reporting import sales_snapshot, quantity_label


class SalesProfitTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=16)
        self.app=app
        ttk.Label(self, text='Sales & Profit Overview', style='Page.TLabel').pack(anchor='w', pady=(0,5))
        ttk.Label(self, text='All-time finalized invoices only. Gross profit is calculated after actual purchase cost and excludes tax; business expenses are collective.').pack(anchor='w',pady=(0,10))
        top=ttk.Frame(self);top.pack(fill='x',pady=(0,8))
        ttk.Button(top,text='Refresh sales and profit',command=self.refresh).pack(side='right')
        self.vars={name:tk.StringVar(value='—') for name in (
            'invoice_count','quantity_sold','collective_available_qty','gross_sales',
            'total_invoiced','net_sales','gross_profit','net_business_profit',
            'stock_products','lines','discounts','tax','expenses','credits')}
        cards=ttk.Frame(self);cards.pack(fill='x',pady=(0,12))
        sections=[
            ('FINALIZED INVOICES','invoice_count'),('TOTAL QUANTITY SOLD*','quantity_sold'),
            ('CURRENT STOCK QUANTITY*','collective_available_qty'),('STOCK PRODUCT TYPES','stock_products'),
            ('GROSS SALES (BEFORE DISCOUNTS)','gross_sales'),('NET SALES (EXCL. TAX, AFTER CREDITS)','net_sales'),
            ('TOTAL INVOICED (INCLUDING TAX)','total_invoiced'),('COMBINED GROSS PROFIT (ACTUAL PURCHASE COST)','gross_profit'),
            ('BUSINESS EXPENSES','expenses'),('NET BUSINESS PROFIT','net_business_profit'),
            ('SALES PRODUCT LINES','lines'),('ITEM + INVOICE DISCOUNTS','discounts'),
        ]
        for ix,(label,key) in enumerate(sections):
            row,col=divmod(ix,4)
            tile=ttk.LabelFrame(cards,text=label,padding=(8,7))
            tile.grid(row=row,column=col,sticky='nsew',padx=3,pady=3)
            ttk.Label(tile,textvariable=self.vars[key],font=('Segoe UI',13,'bold')).pack(anchor='w')
            cards.columnconfigure(col,weight=1,uniform='report_cards')
        ttk.Label(self,text='* Quantities add units from all products (e.g., pieces + pairs). They are not counts of identical items.').pack(anchor='w',pady=(0,12))
        ttk.Label(self,text='Profit by Investor',style='Section.TLabel').pack(anchor='w',pady=(2,6))
        shell=ttk.Frame(self);shell.pack(fill='both',expand=True)
        defs=(('code','Investor code',135),('name','Investor',200),('qty','Qty sold*',105),
              ('sales','Net sales (Rs.)',165),('cogs','Actual purchase cost (Rs.)',165),
              ('profit','Gross profit (Rs.)',180))
        self.tree=ttk.Treeview(shell,columns=[x[0] for x in defs],show='headings',height=12)
        for key,label,width in defs:
            self.tree.heading(key,text=label)
            self.tree.column(key,width=width,anchor='e' if key in ('sales','cogs','profit','qty') else 'w')
        self.tree.grid(row=0,column=0,sticky='nsew')
        sv=ttk.Scrollbar(shell,orient='vertical',command=self.tree.yview)
        sh=ttk.Scrollbar(shell,orient='horizontal',command=self.tree.xview)
        self.tree.configure(yscrollcommand=sv.set,xscrollcommand=sh.set)
        sv.grid(row=0,column=1,sticky='ns');sh.grid(row=1,column=0,sticky='ew')
        shell.columnconfigure(0,weight=1);shell.rowconfigure(0,weight=1)
        self.note=tk.StringVar(value='')
        ttk.Label(self,textvariable=self.note).pack(anchor='w',pady=(6,0))
        self._cards_frame=cards
        self._cards_columns=4
        self.refresh()

    def on_viewport_resize(self,width):
        columns=1 if width<590 else 2 if width<920 else 4
        if columns==self._cards_columns:return
        self._cards_columns=columns
        for idx,tile in enumerate(self._cards_frame.winfo_children()):
            tile.grid_configure(row=idx//columns,column=idx%columns)
        for col in range(4):
            self._cards_frame.columnconfigure(col,weight=1 if col<columns else 0)

    def refresh(self):
        try:
            d=sales_snapshot(self.app.conn)
        except (sqlite3.Error,ValueError) as exc:
            self.note.set('Sales ledger requires review: '+str(exc))
            for v in self.vars.values():v.set('REVIEW')
            for item in self.tree.get_children():self.tree.delete(item)
            return
        figures={
            'invoice_count':str(d['invoice_count']),
            'quantity_sold':quantity_label(d['quantity_sold']),
            'collective_available_qty':quantity_label(d['collective_available_qty']),
            'stock_products':str(d['stock_product_types']),
            'gross_sales':format_pkr(int(d['gross_sales_paisa'])),
            'net_sales':format_pkr(int(d['adjusted_net_sales_paisa'])),
            'total_invoiced':format_pkr(int(d['invoiced_total_paisa'])),
            'gross_profit':format_pkr(int(d['combined_gross_profit_paisa'])),
            'net_business_profit':format_pkr(int(d['net_business_profit_paisa'])),
            'expenses':format_pkr(int(d['business_expenses_paisa'])),
            'lines':str(d['product_lines']),
            'discounts':format_pkr(int(d['product_discounts_paisa'])+int(d['invoice_discounts_paisa'])),
        }
        for key,val in figures.items():self.vars[key].set(val)
        for item in self.tree.get_children():self.tree.delete(item)
        for i in d['investors']:
            self.tree.insert('','end',iid=i['id'],values=(
                i['investor_code'],i['full_name'],quantity_label(i['quantity_sold']),
                format_pkr(int(i['net_sales_paisa'])),format_pkr(int(i['fifo_cogs_paisa'])),
                format_pkr(int(i['gross_profit_paisa']))))
        self.note.set('Net sales and gross profit include recorded credits and qualified return adjustments. '
                      'Unpaid invoices still count as sales; they are NOT cash collected.')
