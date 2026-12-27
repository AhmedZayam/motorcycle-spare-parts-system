"""Phase 3.2 local-only customer payment screen; operational UI, not final branding."""
from __future__ import annotations

from datetime import date
import sqlite3
import tkinter as tk
from tkinter import ttk, messagebox

from scripts.money import format_pkr, from_paisa
from .payments import (PAYMENT_METHODS, customer_groups, customer_invoices,
                       customer_payment_history, investor_receivables,
                       post_payment, preview_receipt, _money_positive)


class PaymentsTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master,padding=15)
        self.app=app
        self.groups={};self.invoices={};self.customer_key=None
        self.staged=[]
        ttk.Label(self,text='Customer Payments & Outstanding Balances',style='Page.TLabel').pack(anchor='w',pady=(0,4))
        ttk.Label(self,text='Record full or partial receipts against existing invoices. A payment may cover several invoices for the same saved customer.').pack(anchor='w',pady=(0,10))
        choose=ttk.LabelFrame(self,text='Customer and outstanding invoices',padding=10)
        choose.pack(fill='x',pady=(0,9))
        row=ttk.Frame(choose);row.pack(fill='x',pady=(0,8))
        ttk.Label(row,text='Customer / quick invoice').pack(side='left',padx=(0,8))
        self.customer=ttk.Combobox(row,state='readonly',width=84)
        self.customer.pack(side='left',expand=True,fill='x')
        self.customer.bind('<<ComboboxSelected>>',lambda _e:self.select_customer())
        ttk.Button(row,text='Refresh',command=self.refresh).pack(side='left',padx=(8,0))
        self.ledger_info=tk.StringVar(value='Select a customer to view outstanding invoices.')
        ttk.Label(choose,textvariable=self.ledger_info).pack(anchor='w',pady=(0,6))
        cols=(('invoice','Invoice',140),('date','Sale date',110),('total','Total',150),('paid','Paid',150),('outstanding','Outstanding',165))
        self.invoice_tree=self._table(choose,cols,height=5)

        receipt=ttk.LabelFrame(self,text='Record customer payment',padding=10)
        receipt.pack(fill='x',pady=(0,9))
        frm=ttk.Frame(receipt);frm.pack(fill='x',pady=(0,8))
        self.pay_date=ttk.Entry(frm);self.pay_date.insert(0,date.today().isoformat())
        self.total=ttk.Entry(frm)
        self.method=ttk.Combobox(frm,state='readonly',values=PAYMENT_METHODS);self.method.set('CASH')
        self.other=ttk.Entry(frm)
        self.reference=ttk.Entry(frm)
        self.remarks=ttk.Entry(frm)
        entries=(('Payment date (YYYY-MM-DD)',self.pay_date),('Amount received (Rs.)',self.total),
                 ('Payment method',self.method),('Other method (if OTHER)',self.other),
                 ('Reference (optional)',self.reference),('Remarks (optional)',self.remarks))
        for i,(label,entry) in enumerate(entries):
            col=i%3;r=(i//3)*2
            ttk.Label(frm,text=label).grid(row=r,column=col,sticky='w',padx=5)
            entry.grid(row=r+1,column=col,sticky='ew',padx=5,pady=(2,6))
        for c in range(3):frm.columnconfigure(c,weight=1)
        self.total.bind('<KeyRelease>',lambda _e:self._remaining())
        assign=ttk.Frame(receipt);assign.pack(fill='x')
        ttk.Label(assign,text='Invoice to receive against').grid(row=0,column=0,sticky='w',padx=5)
        ttk.Label(assign,text='Amount assigned to this invoice (Rs.)').grid(row=0,column=1,sticky='w',padx=5)
        self.invoice_choice=ttk.Combobox(assign,state='readonly')
        self.invoice_choice.grid(row=1,column=0,sticky='ew',padx=5,pady=(2,6))
        self.invoice_amount=ttk.Entry(assign)
        self.invoice_amount.grid(row=1,column=1,sticky='ew',padx=5,pady=(2,6))
        ttk.Button(assign,text='+ Assign to invoice',command=self.add_invoice).grid(row=1,column=2,padx=4)
        assign.columnconfigure(0,weight=2);assign.columnconfigure(1,weight=1)
        self.alloc_status=tk.StringVar(value='Payment not allocated.')
        ttk.Label(receipt,textvariable=self.alloc_status).pack(anchor='w',pady=(5,5))
        self.alloc_tree=self._table(receipt,(('invoice','Invoice',170),('amount','Amount assigned',175)),height=4)
        buttons=ttk.Frame(receipt);buttons.pack(fill='x',pady=(8,1))
        ttk.Button(buttons,text='Remove selected invoice allocation',command=self.remove_invoice).pack(side='left',padx=(0,7))
        ttk.Button(buttons,text='Clear allocations',command=self.clear_allocations).pack(side='left')
        ttk.Button(buttons,text='RECORD PAYMENT / UPDATE BALANCES',style='Accent.TButton',
                   command=self.record).pack(side='right')

        details=ttk.LabelFrame(self,text='Investor-wise customer balances',padding=10)
        details.pack(fill='x',pady=(0,9))
        self.owner_tree=self._table(details,(('code','Investor',150),('receivable','Receivable',165),
             ('paid','Paid',160),('outstanding','Outstanding',175)),height=5)

        history=ttk.LabelFrame(self,text='Payment history — permanent receipts',padding=10)
        history.pack(fill='both',expand=True)
        self.history_tree=self._table(history,(('date','Payment date',115),('invoice','Invoice',125),
            ('amount','Applied (Rs.)',150),('method','Method',145),('reference','Reference',210),
            ('receipt','Receipt ID',160)),height=8)
        ttk.Label(self,text='Note: Receipts never create customer advances. Investor allocations are calculated automatically from remaining balances.').pack(anchor='w',pady=(8,0))
        self.refresh()

    @staticmethod
    def _table(parent,columns,height):
        area=ttk.Frame(parent);area.pack(fill='x',expand=True,pady=(0,3))
        keys=[row[0] for row in columns]
        tree=ttk.Treeview(area,columns=keys,show='headings',height=height,selectmode='browse')
        for key,title,width in columns:
            tree.heading(key,text=title)
            tree.column(key,width=width,anchor='e' if key in ('total','paid','outstanding','amount','receivable') else 'w',minwidth=75)
        tree.grid(row=0,column=0,sticky='nsew')
        sb=ttk.Scrollbar(area,orient='vertical',command=tree.yview)
        sh=ttk.Scrollbar(area,orient='horizontal',command=tree.xview)
        tree.configure(yscrollcommand=sb.set,xscrollcommand=sh.set)
        sb.grid(row=0,column=1,sticky='ns');sh.grid(row=1,column=0,sticky='ew')
        area.columnconfigure(0,weight=1)
        return tree

    @staticmethod
    def _clear_tree(tree):
        for r in tree.get_children():tree.delete(r)

    def refresh(self):
        try:
            groups=customer_groups(self.app.conn,include_fully_paid=True)
            self.groups={}
            labels=[]
            for g in groups:
                label=f"{g['customer']} · {g['invoice_count']} invoice(s) · Due {format_pkr(g['outstanding_paisa'])}"
                if not g['saved']:label+=' · Quick invoice'
                self.groups[label]=g['key'];labels.append(label)
            old=self.customer_key
            self.customer['values']=labels
            match=next((label for label,key in self.groups.items() if key==old),None)
            if match:
                self.customer.set(match)
                self._load_customer()
            elif labels:
                self.customer.set(labels[0]);self.select_customer()
            else:
                self.customer.set('');self.customer_key=None
                self._clear_display()
        except (sqlite3.Error,ValueError) as exc:
            messagebox.showerror('Customer payments',str(exc),parent=self)

    def _clear_display(self):
        self.invoices={};self.invoice_choice['values']=[];self.invoice_choice.set('')
        for tree in (self.invoice_tree,self.owner_tree,self.history_tree):self._clear_tree(tree)
        self.ledger_info.set('No finalized customer invoices yet.')

    def select_customer(self):
        key=self.groups.get(self.customer.get())
        if key!=self.customer_key:
            self.clear_allocations()
        self.customer_key=key
        self._load_customer()

    def _load_customer(self):
        self._clear_display()
        if not self.customer_key:return
        invoices=customer_invoices(self.app.conn,self.customer_key,include_paid=True)
        self.invoices={row['id']:row for row in invoices}
        available=[]
        sum_due=0
        for row in invoices:
            due=int(row['outstanding_paisa']);sum_due+=due
            self.invoice_tree.insert('','end',iid=row['id'],values=(row['invoice_number'],row['actual_sale_date'],
                  format_pkr(row['grand_total_paisa']),format_pkr(row['paid_paisa']),format_pkr(due)))
            if due>0:available.append(f"{row['invoice_number']} — Due {format_pkr(due)}")
        self.invoice_labels={item.split(' — ')[0]:item for item in available}
        self.invoice_by_label={next(r['id'] for r in invoices if r['invoice_number']==label.split(' — ')[0]):label for label in available}
        self.invoice_choice['values']=available
        if available:self.invoice_choice.set(available[0])
        self.ledger_info.set(f'{len(invoices)} finalized invoice(s) · Outstanding: {format_pkr(sum_due)}')
        for row in investor_receivables(self.app.conn,self.customer_key):
            self.owner_tree.insert('','end',iid=row['id'],values=(row['investor_code']+' — '+row['full_name'],
                format_pkr(row['net_receivable_paisa']),format_pkr(row['amount_paid_paisa']),
                format_pkr(row['outstanding_paisa'])))
        for i,row in enumerate(customer_payment_history(self.app.conn,self.customer_key)):
            self.history_tree.insert('','end',iid=f"{row['id']}:{row['sale_id']}",values=(
                row['payment_date'],row['invoice_number'],format_pkr(row['amount_allocated_paisa']),
                row['payment_method'],row['reference_number'] or '',row['id'][:12]))
        self._remaining()

    def _remaining(self):
        try:amount=_money_positive(self.total.get(),'Payment amount')
        except ValueError:amount=0
        assigned=sum(item['amount_paisa'] for item in self.staged)
        diff=amount-assigned
        self.alloc_status.set(f"Received: {format_pkr(amount)}  |  Assigned: {format_pkr(assigned)}  |  "
                              f"{'Over-assigned' if diff<0 else 'Remaining to assign'}: {format_pkr(abs(diff))}")

    def add_invoice(self):
        try:
            if not self.customer_key:raise ValueError('Select a customer first.')
            selected=self.invoice_choice.get()
            inv_no=selected.split(' — ')[0]
            row=next((r for r in self.invoices.values() if r['invoice_number']==inv_no),None)
            if row is None or int(row['outstanding_paisa'])<=0:raise ValueError('Select an outstanding invoice.')
            if any(item['sale_id']==row['id'] for item in self.staged):
                raise ValueError('That invoice is already assigned. Remove it before changing the amount.')
            amount=_money_positive(self.invoice_amount.get(),'Amount assigned to invoice')
            if amount>int(row['outstanding_paisa']):raise ValueError('Assigned amount exceeds invoice outstanding.')
            received=_money_positive(self.total.get(),'Payment amount')
            if amount+sum(a['amount_paisa'] for a in self.staged)>received:
                raise ValueError('Invoice allocations would exceed the received payment amount.')
            entry={'sale_id':row['id'],'invoice_number':row['invoice_number'],'amount_paisa':amount}
            self.staged.append(entry)
            self.alloc_tree.insert('','end',iid=row['id'],values=(entry['invoice_number'],format_pkr(amount)))
            self.invoice_amount.delete(0,'end');self._remaining()
        except (ValueError,sqlite3.Error) as exc:
            messagebox.showwarning('Invoice payment allocation',str(exc),parent=self)

    def remove_invoice(self):
        selected=self.alloc_tree.selection()
        if selected:
            self.staged=[i for i in self.staged if i['sale_id']!=selected[0]]
            self.alloc_tree.delete(selected[0]);self._remaining()

    def clear_allocations(self):
        self.staged=[];self._clear_tree(self.alloc_tree)
        self._remaining()

    def record(self):
        try:
            if not self.customer_key:raise ValueError('Select a customer first.')
            allocations=[{'sale_id':i['sale_id'],'amount':str(from_paisa(i['amount_paisa']))} for i in self.staged]
            plan=preview_receipt(self.app.conn,customer_key=self.customer_key,
                                 amount=self.total.get(),invoice_allocations=allocations)
            text=(f"Record payment of {format_pkr(plan['total_paisa'])} against "
                  f"{len(plan['allocations'])} invoice(s)?\n\n"
                  'This updates customer and investor balances permanently. The receipt cannot be deleted.')
            if not messagebox.askyesno('Confirm customer payment',text,parent=self):return
            result=post_payment(self.app.conn,customer_key=self.customer_key,
                               payment_date=self.pay_date.get(),amount=self.total.get(),
                               payment_method=self.method.get(),invoice_allocations=allocations,
                               other_method_name=self.other.get(),reference_number=self.reference.get(),
                               remarks=self.remarks.get())
        except (ValueError,sqlite3.Error) as exc:
            messagebox.showerror('Could not record customer payment',str(exc),parent=self);return
        self.clear_allocations()
        self.total.delete(0,'end');self.invoice_amount.delete(0,'end')
        self.reference.delete(0,'end');self.remarks.delete(0,'end')
        self.refresh()
        if hasattr(self.app,'sales'):self.app.sales.refresh()
        if hasattr(self.app,'dashboard'):self.app.dashboard.refresh()
        if hasattr(self.app,'profit'):self.app.profit.refresh()
        messagebox.showinfo('Payment recorded',f"Receipt saved: {result['payment_id'][:12]}\n"
                              f"Amount: {format_pkr(result['amount_paisa'])}\n"
                              f"Invoices: {result['invoice_count']}",parent=self)
