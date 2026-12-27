"""Phase 3.4 desktop: linked purchase returns and collective factory payment register."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import sqlite3
import tkinter as tk
from tkinter import ttk, messagebox
import uuid

from scripts.money import format_pkr
from .stock_entry import list_suppliers
from .purchase_factory import (factory_summary, purchase_receipts, returnable_purchase_batches,
    purchase_return_history, factory_payment_history, post_purchase_return, post_factory_payment)
from .valuation import quantity_text


def _table(parent, defs, height=7):
    box=ttk.Frame(parent);box.pack(fill='both',expand=True,pady=(4,8))
    tree=ttk.Treeview(box,columns=[x[0] for x in defs],show='headings',height=height,selectmode='browse')
    for col,title,width in defs:
        tree.heading(col,text=title);tree.column(col,width=width,minwidth=65,stretch=True)
    y=ttk.Scrollbar(box,orient='vertical',command=tree.yview)
    x=ttk.Scrollbar(box,orient='horizontal',command=tree.xview)
    tree.configure(yscrollcommand=y.set,xscrollcommand=x.set)
    tree.grid(row=0,column=0,sticky='nsew');y.grid(row=0,column=1,sticky='ns');x.grid(row=1,column=0,sticky='ew')
    box.columnconfigure(0,weight=1);box.rowconfigure(0,weight=1)
    return tree


def _clear(tree):
    for x in tree.get_children():tree.delete(x)


class FactoryReturnsTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master,padding=14)
        self.app=app
        self.receipts={}; self.batches={};self.staged=[];self.payment_suppliers={}
        self.return_token=str(uuid.uuid4());self.payment_token=str(uuid.uuid4())
        ttk.Label(self,text='Factory Returns & Payments',style='Page.TLabel').pack(anchor='w',pady=(0,5))
        ttk.Label(self,text='Incoming stock returns reduce recorded inventory and purchase-cost value. Factory payments are collective only; no factory purchasing or investor payment allocation.').pack(anchor='w',pady=(0,10))
        self.summary=tk.StringVar(value='')
        ttk.Label(self,textvariable=self.summary,font=('Segoe UI',11,'bold')).pack(anchor='w',pady=(0,7))
        self.books=ttk.Notebook(self);self.books.pack(fill='both',expand=True)
        self.return_panel=ttk.Frame(self.books,padding=12)
        self.payment_panel=ttk.Frame(self.books,padding=12)
        self.books.add(self.return_panel,text='Purchase Returns')
        self.books.add(self.payment_panel,text='Collective Factory Payments')
        self._create_returns();self._create_payments();self.refresh()

    def _create_returns(self):
        pane=self.return_panel
        ttk.Label(pane,text='Return stock to its original factory invoice and investor-owned stock batch. Inventory and collective payable update; no cash refund is created.').pack(anchor='w',pady=(0,8))
        find=ttk.Frame(pane);find.pack(fill='x',pady=(0,6))
        ttk.Label(find,text='Factory invoice / supplier:').pack(side='left',padx=(0,7))
        self.return_search=ttk.Entry(find);self.return_search.pack(side='left',fill='x',expand=True)
        ttk.Button(find,text='Search',command=self.load_receipts).pack(side='left',padx=(7,0))
        self.receipt_picker=ttk.Combobox(pane,state='readonly',width=85)
        self.receipt_picker.pack(fill='x',pady=(0,6))
        self.receipt_picker.bind('<<ComboboxSelected>>',lambda _e:self.load_batches())
        ttk.Label(pane,text='Original purchased inventory with remaining stock').pack(anchor='w')
        self.batch_picker=ttk.Combobox(pane,state='readonly',width=95)
        self.batch_picker.pack(fill='x',pady=(3,8))
        opts=ttk.Frame(pane);opts.pack(fill='x',pady=(0,7))
        ttk.Label(opts,text='Quantity returning:').grid(row=0,column=0,sticky='w',padx=(0,8))
        self.return_qty=ttk.Entry(opts,width=18);self.return_qty.grid(row=0,column=1,padx=(0,10))
        ttk.Button(opts,text='+ Add return line',command=self.add_line).grid(row=0,column=2)
        ttk.Button(opts,text='Remove selected',command=self.remove_line).grid(row=0,column=3,padx=7)
        self.lines=_table(pane,[('product','Part',230),('investor','Investor owner',200),('qty','Qty returned',125),
                                ('cost','Unit cost',140),('total','Return value',160)],height=5)
        details=ttk.Frame(pane);details.pack(fill='x',pady=(0,8))
        fields=[]
        self.return_date=ttk.Entry(details);self.return_date.insert(0,date.today().isoformat())
        self.return_reason=ttk.Entry(details);self.return_remarks=ttk.Entry(details)
        for title,entry in [('Return date (YYYY-MM-DD)',self.return_date),('Return reason',self.return_reason),
                            ('Remarks (optional)',self.return_remarks)]:fields.append((title,entry))
        for i,(title,entry) in enumerate(fields):
            ttk.Label(details,text=title).grid(row=0,column=i,sticky='w',padx=5)
            entry.grid(row=1,column=i,sticky='ew',padx=5,pady=(3,0))
            details.columnconfigure(i,weight=1)
        buttons=ttk.Frame(pane);buttons.pack(fill='x',pady=(0,9))
        ttk.Button(buttons,text='POST PURCHASE RETURN / DEDUCT STOCK',style='Accent.TButton',command=self.post_return).pack(side='left')
        ttk.Label(pane,text='Purchase-return history (permanent)').pack(anchor='w')
        self.return_history=_table(pane,[('ref','Return reference',140),('date','Date',115),('invoice','Factory invoice',170),
             ('supplier','Supplier',190),('qty','Qty',100),('total','Value',150)],height=5)

    def _create_payments(self):
        pane=self.payment_panel
        ttk.Label(pane,text='One collective payment ledger; supplier may be selected for reference only. Payments are not matched to factory invoices or allocated among investors.').pack(anchor='w',pady=(0,9))
        self.factory_summary_text=tk.StringVar(value='')
        ttk.Label(pane,textvariable=self.factory_summary_text,font=('Segoe UI',11,'bold')).pack(anchor='w',pady=(0,10))
        form=ttk.LabelFrame(pane,text='Record manual factory payment',padding=10);form.pack(fill='x',pady=(0,12))
        self.pay_date=ttk.Entry(form);self.pay_date.insert(0,date.today().isoformat())
        self.pay_amount=ttk.Entry(form)
        self.pay_method=ttk.Combobox(form,state='readonly',values=('CASH','BANK_TRANSFER','EASYPAISA','JAZZCASH','CHEQUE','OTHER'))
        self.pay_method.set('CASH')
        self.supplier_picker=ttk.Combobox(form,state='readonly')
        self.pay_remarks=ttk.Entry(form)
        for i,(label,entry) in enumerate((('Payment date (YYYY-MM-DD)',self.pay_date),
                 ('Amount paid (Rs.)',self.pay_amount),('Payment method',self.pay_method),
                 ('Factory / supplier (optional)',self.supplier_picker),('Remarks (optional)',self.pay_remarks))):
            col=i%3;r=(i//3)*2
            ttk.Label(form,text=label).grid(row=r,column=col,sticky='w',padx=5)
            entry.grid(row=r+1,column=col,sticky='ew',padx=5,pady=(2,7))
        for i in range(3):form.columnconfigure(i,weight=1)
        ttk.Button(form,text='RECORD COLLECTIVE FACTORY PAYMENT',style='Accent.TButton',command=self.post_payment).grid(row=4,column=0,columnspan=3,sticky='w',padx=5,pady=7)
        ttk.Label(pane,text='Recorded factory payments (permanent)').pack(anchor='w')
        self.payment_history=_table(pane,[('date','Date',115),('amount','Amount',150),('method','Method',135),
                ('supplier','Supplier reference',220),('remarks','Remarks',300)],height=12)

    def refresh(self):
        try:
            sums=factory_summary(self.app.conn)
            self.summary.set('Factory purchases: '+format_pkr(sums['gross_purchase_value_paisa'])+
                '   |   Purchase returns: '+format_pkr(sums['purchase_returns_paisa'])+
                '   |   Factory paid: '+format_pkr(sums['total_factory_payments_paisa'])+
                '   |   Remaining payable: '+format_pkr(sums['remaining_to_pay_paisa']))
            self.factory_summary_text.set('Net incoming stock value: '+format_pkr(sums['net_purchase_value_paisa'])+
               '   |   Remaining payable: '+format_pkr(sums['remaining_to_pay_paisa'])+
               '   |   Advance/excess credit: '+format_pkr(sums['factory_credit_paisa']))
            self.load_receipts()
            self.load_payment_suppliers()
            _clear(self.return_history)
            for row in purchase_return_history(self.app.conn):
                self.return_history.insert('','end',iid=row['id'],values=(row['return_reference'],row['return_date'],
                    row['supplier_invoice_number'],row['supplier_name'],quantity_text(row['returned_qty']),format_pkr(row['total_paisa'])))
            _clear(self.payment_history)
            for row in factory_payment_history(self.app.conn):
                self.payment_history.insert('','end',iid=row['id'],values=(row['payment_date'],
                    format_pkr(row['amount_paisa']),row['payment_method'],row['supplier_name'],row['remarks']))
        except (ValueError,sqlite3.Error) as exc:
            messagebox.showerror('Factory register',str(exc),parent=self)

    def load_payment_suppliers(self):
        old_id=self.payment_suppliers.get(self.supplier_picker.get())
        labels=['Collective / unspecified supplier'];self.payment_suppliers={labels[0]:None}
        for r in list_suppliers(self.app.conn,only_active=False):
            label=f"{r['supplier_name']}";labels.append(label);self.payment_suppliers[label]=r['id']
        self.supplier_picker['values']=labels
        self.supplier_picker.set(next((k for k,v in self.payment_suppliers.items() if v==old_id),labels[0]))

    def load_receipts(self):
        old=self.receipts.get(self.receipt_picker.get());self.receipts={}
        labels=[]
        for r in purchase_receipts(self.app.conn,self.return_search.get()):
            label=f"{r['supplier_invoice_number']} ({r['supplier_invoice_date']}) — {r['supplier_name']}"
            labels.append(label);self.receipts[label]=r['id']
        self.receipt_picker['values']=labels
        chosen=next((k for k,v in self.receipts.items() if v==old),None)
        self.receipt_picker.set(chosen or (labels[0] if labels else ''))
        self.load_batches()

    def load_batches(self):
        receipt_id=self.receipts.get(self.receipt_picker.get())
        self.batches={};labels=[]
        if receipt_id:
            for r in returnable_purchase_batches(self.app.conn,receipt_id):
                label=(f"{r['sku']} — {r['product_name']} | {r['investor_code']} — {r['full_name']}"
                       f" | available {quantity_text(r['remaining_quantity'])} | {format_pkr(r['unit_cost_paisa'])}/unit")
                # Unique label with row id suffix for repeated purchase line/batch combinations.
                label+=f" | {r['batch_id'][:8]}"
                labels.append(label);self.batches[label]=dict(r)
        self.batch_picker['values']=labels
        self.batch_picker.set(labels[0] if labels else '')

    def add_line(self):
        try:
            batch=self.batches.get(self.batch_picker.get())
            if batch is None:raise ValueError('Select an original purchase batch.')
            from .purchase_factory import _qty
            quantity=_qty(self.return_qty.get())
            if any(x['batch_id']==batch['batch_id'] for x in self.staged):
                raise ValueError('This purchase batch has already been added.')
            if quantity>Decimal(str(batch['remaining_quantity'])):
                raise ValueError('Quantity exceeds the available stock in this batch.')
            record=dict(batch);record['quantity']=quantity
            self.staged.append(record)
            self._show_staged()
        except (ValueError,sqlite3.Error) as exc:messagebox.showerror('Return line',str(exc),parent=self)

    def _show_staged(self):
        _clear(self.lines)
        for i,row in enumerate(self.staged):
            amount=Decimal(str(row['quantity']))*int(row['unit_cost_paisa'])
            self.lines.insert('','end',iid=str(i),values=(row['product_name'],row['investor_code'],
              quantity_text(row['quantity']),format_pkr(row['unit_cost_paisa']),format_pkr(int(amount.quantize(Decimal('1'))))))

    def remove_line(self):
        selected=self.lines.selection()
        if selected:
            self.staged.pop(int(selected[0]));self._show_staged()

    def post_return(self):
        try:
            receipt_id=self.receipts.get(self.receipt_picker.get())
            if not receipt_id:raise ValueError('Select an original factory invoice.')
            if any(row['purchase_entry_id']!=receipt_id for row in self.staged):
                raise ValueError('Staged return lines belong to a different invoice. Clear and reselect.')
            if not self.staged:raise ValueError('Add at least one purchased stock line.')
            if not messagebox.askyesno('Confirm factory return',
                'Deduct the staged quantities from their original stock batches? This return is permanent.',parent=self):return
            result=post_purchase_return(self.app.conn,purchase_entry_id=receipt_id,
                return_date=self.return_date.get(),reason=self.return_reason.get(),remarks=self.return_remarks.get(),
                lines=[{'batch_id':r['batch_id'],'quantity':str(r['quantity'])} for r in self.staged],
                idempotency_key=self.return_token)
            self.staged=[];self.return_token=str(uuid.uuid4());self._show_staged()
            self.app.refresh_all()
            messagebox.showinfo('Purchase return saved',f"{result['return_reference']} — {format_pkr(result['total_paisa'])}",parent=self)
        except (ValueError,sqlite3.Error) as exc:
            messagebox.showerror('Purchase return not recorded',str(exc),parent=self)

    def post_payment(self):
        try:
            amount=self.pay_amount.get()
            if not amount.strip():raise ValueError('Enter payment amount.')
            if not messagebox.askyesno('Confirm factory payment',
                'Record this permanent collective payment? It does not settle an individual factory invoice or investor account.',parent=self):return
            result=post_factory_payment(self.app.conn,payment_date=self.pay_date.get(),amount=amount,
                payment_method=self.pay_method.get(),supplier_id=self.payment_suppliers.get(self.supplier_picker.get()),
                remarks=self.pay_remarks.get(),idempotency_key=self.payment_token)
            self.payment_token=str(uuid.uuid4());self.pay_amount.delete(0,'end')
            self.app.refresh_all()
            messagebox.showinfo('Factory payment recorded',f"Recorded: {format_pkr(result['amount_paisa'])}",parent=self)
        except (ValueError,sqlite3.Error) as exc:
            messagebox.showerror('Factory payment not recorded',str(exc),parent=self)
