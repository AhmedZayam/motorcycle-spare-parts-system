"""Read-only drill-down windows launched by the two payment dashboard cards."""
from __future__ import annotations

import sqlite3
import tkinter as tk
from tkinter import ttk, messagebox
from datetime import datetime

from scripts.money import format_pkr
from .payment_reporting import outstanding_breakdown, payment_breakdown


class PaymentBreakdownWindow(tk.Toplevel):
    def __init__(self, app, mode='outstanding'):
        super().__init__(app)
        if mode not in ('outstanding','collected'):
            raise ValueError('Unknown payment dashboard detail view.')
        self.app=app
        self.mode=mode
        self.data=None
        self.trees=[]
        self.title(('Customer Outstanding' if mode=='outstanding' else 'Customer Payments Collected') + ' — Motorcycle Spare Parts')
        self.geometry(f'{min(1200,max(480,app.winfo_width()-25))}x{min(740,max(350,app.winfo_height()-30))}');self.minsize(480,350)
        self.configure(background='#f2f4f7')
        from .page_scroll import ScrollPage
        scroll=ScrollPage(self);scroll.pack(fill='both',expand=True)
        frame=ttk.Frame(scroll.body,padding=16);frame.pack(fill='both',expand=True)
        scroll.install_content(frame)
        self.scroll_host=scroll
        top=ttk.Frame(frame);top.pack(fill='x',pady=(0,8))
        ttk.Label(top,text='Customer Outstanding Balances' if mode=='outstanding' else 'Customer Payments Collected',
                  style='Page.TLabel').pack(side='left')
        ttk.Button(top,text='Close details',command=self.destroy).pack(side='right')
        self.summary_var=tk.StringVar(value='Loading…')
        ttk.Label(frame,textvariable=self.summary_var,font=('Segoe UI',12,'bold')).pack(anchor='w',pady=(0,10))
        sf=ttk.Frame(frame);sf.pack(fill='x',pady=(0,8))
        ttk.Label(sf,text='Search customer, investor, invoice or receipt:').pack(side='left')
        self.query=tk.StringVar()
        self.search=ttk.Entry(sf,textvariable=self.query)
        self.search.pack(side='left',fill='x',expand=True,padx=(8,8))
        ttk.Button(sf,text='Clear',command=lambda:self.query.set('')).pack(side='left',padx=(0,8))
        ttk.Button(sf,text='Refresh',command=self.refresh).pack(side='left')
        self.notebook=ttk.Notebook(frame);self.notebook.pack(fill='both',expand=True)
        if mode=='outstanding':
            self.customer_tree=self._make('By Customer',(
                ('customer','Customer / shop',295),('phone','Phone',150),('invoices','Invoices',95),
                ('paid','Paid (Rs.)',170),('outstanding','Still owed (Rs.)',185)))
            self.investor_tree=self._make('By Investor',(
                ('code','Code',135),('investor','Investor',270),('customers','Customers',100),
                ('paid','Paid (Rs.)',185),('outstanding','Still owed (Rs.)',185)))
            self.detail_tree=self._make('Invoice Details',(
                ('invoice','Invoice',135),('customer','Customer / shop',240),('investor','Investor',215),
                ('paid','Paid (Rs.)',155),('outstanding','Still owed (Rs.)',180)))
        else:
            self.customer_tree=self._make('By Customer',(
                ('customer','Customer / shop',340),('phone','Phone',180),('receipts','Receipts',130),
                ('collected','Collected (Rs.)',220)))
            self.investor_tree=self._make('By Investor',(
                ('code','Code',145),('investor','Investor',330),('receipts','Receipts',130),
                ('collected','Allocated paid (Rs.)',230)))
            self.detail_tree=self._make('Payment / Invoice Details',(
                ('date','Date',110),('customer','Customer / shop',220),('invoice','Invoice',135),
                ('payment','Applied (Rs.)',155),('method','Method',135),('receipt','Receipt ID',200)))
            self.owner_tree=self._make('Investor Payment Shares',(
                ('date','Date',110),('investor','Investor',200),('customer','Customer / shop',200),
                ('invoice','Invoice',140),('payment','Investor share (Rs.)',190),('receipt','Receipt ID',165)))
        ttk.Label(frame,text='Read-only financial details · Amounts are exact PKR values · '
                  'Quick-sale invoices without a saved customer are shown separately.',
                  foreground='#5a6575').pack(anchor='w',pady=(8,0))
        self.query.trace_add('write',lambda *_:self.populate())
        self.refresh()

    def _make(self,label,columns):
        page=ttk.Frame(self.notebook,padding=5)
        self.notebook.add(page,text=label)
        page.columnconfigure(0,weight=1);page.rowconfigure(0,weight=1)
        keys=[c[0] for c in columns]
        tree=ttk.Treeview(page,columns=keys,show='headings',height=18,selectmode='browse')
        for key,title,width in columns:
            tree.heading(key,text=title)
            tree.column(key,width=width,minwidth=75,anchor='e' if key in ('paid','outstanding','collected','payment') else 'w')
        y=ttk.Scrollbar(page,orient='vertical',command=tree.yview)
        x=ttk.Scrollbar(page,orient='horizontal',command=tree.xview)
        tree.configure(yscrollcommand=y.set,xscrollcommand=x.set)
        tree.grid(row=0,column=0,sticky='nsew')
        y.grid(row=0,column=1,sticky='ns');x.grid(row=1,column=0,sticky='ew')
        self.trees.append(tree)
        return tree

    def refresh(self):
        try:
            self.data=(outstanding_breakdown(self.app.conn) if self.mode=='outstanding' else
                       payment_breakdown(self.app.conn))
        except (sqlite3.Error,ValueError) as exc:
            self.data=None
            for tree in self.trees:
                for iid in tree.get_children():tree.delete(iid)
            self.summary_var.set('REVIEW REQUIRED: '+str(exc))
            messagebox.showerror('Payment report requires review',str(exc),parent=self)
            return
        if self.mode=='outstanding':
            self.summary_var.set(f"Total outstanding: {format_pkr(self.data['total_paisa'])}"
                f"   ·   Customers: {len(self.data['customers'])}   ·   Investors: {len(self.data['investors'])}")
        else:
            self.summary_var.set(f"Total collected: {format_pkr(self.data['total_paisa'])}"
                f"   ·   Receipts: {self.data['receipt_count']}   ·   Customers: {len(self.data['customers'])}")
        self.populate()

    def populate(self):
        if self.data is None:return
        for tree in self.trees:
            for iid in tree.get_children():tree.delete(iid)
        q=self.query.get().strip().casefold()
        def matches(*values):return not q or any(q in str(v or '').casefold() for v in values)
        for idx,r in enumerate(self.data['customers']):
            if not matches(r['customer'],r['contact'],r['phone'],r['key']):continue
            if self.mode=='outstanding':
                v=(r['customer'] + (' (quick invoice)' if not r['saved'] else ''),r['phone'],
                   r['invoice_count'],format_pkr(r['paid_paisa']),format_pkr(r['due_paisa']))
            else:
                v=(r['customer'],r['phone'],r['receipt_count'],format_pkr(r['collected_paisa']))
            self.customer_tree.insert('','end',iid=str(idx),values=v)
        for idx,r in enumerate(self.data['investors']):
            if not matches(r['investor_code'],r['investor']):continue
            if self.mode=='outstanding':
                v=(r['investor_code'],r['investor'],r['customer_count'],
                   format_pkr(r['paid_paisa']),format_pkr(r['due_paisa']))
            else:
                v=(r['investor_code'],r['investor'],r['receipt_count'],format_pkr(r['collected_paisa']))
            self.investor_tree.insert('','end',iid=str(idx),values=v)
        if self.mode=='outstanding':
            for idx,r in enumerate(self.data['details']):
                if not matches(r['customer'],r['investor_code'],r['investor'],r['invoice_number']):continue
                self.detail_tree.insert('','end',iid=str(idx),values=(r['invoice_number'],r['customer'],
                   f"{r['investor_code']} — {r['investor']}",format_pkr(r['paid_paisa']),format_pkr(r['due_paisa'])))
        else:
            for idx,r in enumerate(self.data['receipt_lines']):
                if not matches(r['customer'],r['invoice_number'],r['receipt_id'],r['payment_method'],r['reference_number']):continue
                self.detail_tree.insert('','end',iid=str(idx),values=(r['payment_date'],r['customer'],r['invoice_number'],
                   format_pkr(r['amount_paisa']),r['payment_method'],r['receipt_id'][:16]))
            for idx,r in enumerate(self.data['investor_shares']):
                if not matches(r['customer'],r['investor_code'],r['investor'],r['invoice_number'],r['receipt_id']):continue
                self.owner_tree.insert('','end',iid=str(idx),values=(r['payment_date'],r['investor'],r['customer'],
                     r['invoice_number'],format_pkr(r['amount_paisa']),r['receipt_id'][:16]))
