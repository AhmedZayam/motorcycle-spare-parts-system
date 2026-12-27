"""Phase 3.3 desktop operator screens for SRS sales returns & invoice corrections.

Separate physical returns from financial credit notes. No automatic refunds.
"""
from datetime import date
from decimal import Decimal
import sqlite3
import uuid
import tkinter as tk
from tkinter import ttk, messagebox

from scripts.money import format_pkr
from .returns import (find_sales,returnable_sources,post_sales_return,return_history,
                      issue_credit_note,credit_note_history,cancel_unpaid_invoice)


def make_tree(parent,columns,widths,height=7):
    shell=ttk.Frame(parent);shell.pack(fill='x',pady=(5,6))
    tree=ttk.Treeview(shell,columns=columns,show='headings',height=height,selectmode='browse')
    for col,w in zip(columns,widths):
        tree.heading(col,text=col)
        tree.column(col,width=w,minwidth=65,stretch=True)
    tree.pack(side='left',fill='both',expand=True)
    scroll=ttk.Scrollbar(shell,orient='vertical',command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side='right',fill='y')
    return tree


def group_field(parent,title,widget,row,col):
    ttk.Label(parent,text=title).grid(row=row*2,column=col,sticky='w',padx=5,pady=(4,0))
    widget.grid(row=row*2+1,column=col,sticky='ew',padx=5,pady=(2,5))


class ReturnsCorrectionsTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master,padding=14)
        self.app=app
        self.sale_by_label={}
        self.sources_by_label={}
        self.staged=[]
        self.return_submission_key=str(uuid.uuid4())
        self.manual_product_ids={};self.manual_investor_ids={}
        self.credit_links={}
        ttk.Label(self,text='Returns & Corrections',style='Page.TLabel').pack(anchor='w',pady=(0,4))
        ttk.Label(self,text='Physical returns change stock only. Credit notes change revenue/profit reports separately; no automatic refund or invoice settlement.').pack(anchor='w',pady=(0,9))
        self.notebook=ttk.Notebook(self)
        self.notebook.pack(fill='both',expand=True)
        self.return_page=ttk.Frame(self.notebook,padding=12)
        self.manual_page=ttk.Frame(self.notebook,padding=12)
        self.credit_page=ttk.Frame(self.notebook,padding=12)
        self.cancel_page=ttk.Frame(self.notebook,padding=12)
        for label,page in [('Invoice-linked Return',self.return_page),('Unidentified Return',self.manual_page),
                           ('Separate Credit Note',self.credit_page),('Unpaid Cancellation',self.cancel_page)]:
            self.notebook.add(page,text=label)
        self._build_invoice_returns()
        self._build_manual_returns()
        self._build_credit_notes()
        self._build_cancellations()
        self.refresh()

    def _sale_picker(self,parent,changed=None):
        strip=ttk.Frame(parent);strip.pack(fill='x',pady=(0,7))
        ttk.Label(strip,text='Find invoice by number, customer/shop or phone:').pack(side='left',padx=(0,7))
        entry=ttk.Entry(strip);entry.pack(side='left',fill='x',expand=True)
        selector=ttk.Combobox(parent,state='readonly',width=95)
        selector.pack(fill='x',pady=(0,6))
        if changed:selector.bind('<<ComboboxSelected>>',changed)
        ttk.Button(strip,text='Search / Refresh invoices',command=lambda:self._refresh_invoices(entry.get())).pack(side='left',padx=(7,0))
        return selector,entry

    def _refresh_invoices(self,term=''):
        records=find_sales(self.app.conn,term)
        self.sale_by_label={f"{r['invoice_number']} | {r['actual_sale_date']} | {r['customer']} | Due {format_pkr(r['outstanding_paisa'])}":r['id'] for r in records}
        options=list(self.sale_by_label)
        for combo in (self.return_sale,self.credit_sale,self.cancel_sale):
            current=combo.get()
            combo['values']=options
            if current not in self.sale_by_label:
                combo.set('')
        # Existing selected lists must follow their selected invoice.
        self._fill_source_options()
        self._fill_credit_options()

    def _select_sale(self,combo):
        return self.sale_by_label.get(combo.get())

    def _build_invoice_returns(self):
        p=self.return_page
        ttk.Label(p,text='Find the original invoice first. Select a stock batch, investor and return quantity.').pack(anchor='w')
        self.return_sale,self.return_search=self._sale_picker(p,lambda _e:self._fill_source_options())
        ttk.Label(p,text='Original sale lines / investor stock batches').pack(anchor='w',pady=(6,0))
        self.source_tree=make_tree(p,('Part','Investor','Actual purchase cost','Sold','Already returned','Remaining to return'),
                                   (230,190,130,100,125,160),height=5)
        form=ttk.LabelFrame(p,text='Add physical return line',padding=9);form.pack(fill='x')
        self.return_qty=ttk.Entry(form)
        self.return_condition=ttk.Combobox(form,state='readonly',values=('GOOD_RESELLABLE','DEFECTIVE'))
        self.return_condition.set('GOOD_RESELLABLE')
        group_field(form,'Quantity returned',self.return_qty,0,0)
        group_field(form,'Product condition',self.return_condition,0,1)
        form.columnconfigure(0,weight=1);form.columnconfigure(1,weight=1)
        ttk.Button(form,text='+ Add return line',command=self._stage_return).grid(row=2,column=0,sticky='w',padx=5,pady=5)
        ttk.Button(form,text='Remove selected staged line',command=self._remove_return).grid(row=2,column=1,sticky='w',padx=5,pady=5)
        self.staged_tree=make_tree(p,('Product','Investor','Quantity','Condition','Batch cost'),(230,170,100,180,140),height=4)
        end=ttk.LabelFrame(p,text='Post physical return — stock only',padding=9);end.pack(fill='x')
        self.return_date=ttk.Entry(end);self.return_date.insert(0,date.today().isoformat())
        self.return_reason=ttk.Entry(end)
        group_field(end,'Return date (YYYY-MM-DD)',self.return_date,0,0)
        group_field(end,'Reason (required)',self.return_reason,0,1)
        end.columnconfigure(0,weight=1);end.columnconfigure(1,weight=2)
        ttk.Button(end,text='POST PHYSICAL RETURN (NO CREDIT)',style='Accent.TButton',
                   command=self._post_return).grid(row=2,column=0,columnspan=2,sticky='w',padx=5,pady=7)
        ttk.Label(p,text='Physical return history (immutable)').pack(anchor='w',pady=(8,0))
        self.return_history_tree=make_tree(p,('Reference','Date','Original invoice','Customer','Qty'),
                                            (145,120,150,290,95),height=5)

    def _fill_source_options(self):
        for key in self.source_tree.get_children():self.source_tree.delete(key)
        self.sources_by_label={}
        sale_id=self._select_sale(self.return_sale)
        if not sale_id:return
        for idx,r in enumerate(returnable_sources(self.app.conn,sale_id)):
            available=Decimal(str(r['sold_from_batch']))-Decimal(str(r['returned_from_batch']))
            if available<=0:continue
            key=f'fifo-{idx}';self.sources_by_label[key]=dict(r)
            self.source_tree.insert('','end',iid=key,values=(r['product_name_snapshot'],r['investor_code'],
              format_pkr(r['unit_cost_paisa']),f"{r['sold_from_batch']:g}",f"{r['returned_from_batch']:g}",f'{available:g}'))

    def _stage_return(self):
        selection=self.source_tree.selection()
        if not selection:
            messagebox.showwarning('Select original stock source','Select a source row for the product and investor.',parent=self);return
        src=self.sources_by_label[selection[0]]
        try:
            from .sales import quantity
            q=quantity(self.return_qty.get())
            available=Decimal(str(src['sold_from_batch']))-Decimal(str(src['returned_from_batch']))
            staged=sum((Decimal(x['quantity']) for x in self.staged if x['sale_item_id']==src['sale_item_id']
               and x['investor_id']==src['investor_id'] and x['source_batch_id']==src['source_batch_id']),Decimal('0'))
            if q>available-staged:raise ValueError(f'Only {available-staged} units remain returnable from this stock batch.')
            self.staged.append(dict(sale_item_id=src['sale_item_id'],investor_id=src['investor_id'],
                 source_batch_id=src['source_batch_id'],quantity=str(q),condition=self.return_condition.get(),
                 _product=src['product_name_snapshot'],_investor=src['investor_code'],_cost=src['unit_cost_paisa']))
            self._refresh_staged();self.return_qty.delete(0,'end')
        except ValueError as exc:messagebox.showerror('Invalid return quantity',str(exc),parent=self)

    def _refresh_staged(self):
        for row in self.staged_tree.get_children():self.staged_tree.delete(row)
        for idx,rec in enumerate(self.staged):
            self.staged_tree.insert('','end',iid=str(idx),values=(rec['_product'],rec['_investor'],
                               rec['quantity'],rec['condition'],format_pkr(rec['_cost'])))

    def _remove_return(self):
        selected=self.staged_tree.selection()
        if selected:
            self.staged.pop(int(selected[0]));self._refresh_staged()

    def _post_return(self):
        sale_id=self._select_sale(self.return_sale)
        if not sale_id or not self.staged:
            messagebox.showwarning('Incomplete return','Choose an invoice and add return lines.',parent=self);return
        if not messagebox.askyesno('Confirm physical return',
             'Record the returned products and update investor stock? This does NOT issue a credit note or refund. This cannot be undone.',parent=self):return
        try:
            result=post_sales_return(self.app.conn,sale_id=sale_id,return_date=self.return_date.get(),
                 lines=[{k:v for k,v in rec.items() if not k.startswith('_')} for rec in self.staged],
                 reason=self.return_reason.get(),idempotency_key=self.return_submission_key)
            self.staged=[];self.return_submission_key=str(uuid.uuid4());self._refresh_staged();self.return_reason.delete(0,'end')
            self.refresh();self.app.refresh_all()
            messagebox.showinfo('Physical return posted',f"Return {result['return_reference']} recorded.\nNo credit note or refund was generated.",parent=self)
        except (ValueError,sqlite3.Error) as exc:
            messagebox.showerror('Return not posted',str(exc),parent=self)

    def _build_manual_returns(self):
        p=self.manual_page
        ttk.Label(p,text='SRS fallback only: use when the original invoice cannot be located by number, name or phone.').pack(anchor='w',pady=(0,6))
        frame=ttk.LabelFrame(p,text='Unidentified physical return — manual verification required',padding=10)
        frame.pack(fill='x')
        self.manual_customer=ttk.Entry(frame);self.manual_phone=ttk.Entry(frame)
        self.manual_product=ttk.Combobox(frame,state='readonly');self.manual_investor=ttk.Combobox(frame,state='readonly')
        self.manual_qty=ttk.Entry(frame);self.manual_cost=ttk.Entry(frame)
        self.manual_condition=ttk.Combobox(frame,state='readonly',values=('GOOD_RESELLABLE','DEFECTIVE'))
        self.manual_condition.set('GOOD_RESELLABLE')
        self.manual_date=ttk.Entry(frame);self.manual_date.insert(0,date.today().isoformat())
        self.manual_reason=ttk.Entry(frame)
        fields=[('Customer name / shop',self.manual_customer),('Customer phone (optional)',self.manual_phone),
                ('Returned product',self.manual_product),('Verified stock owner',self.manual_investor),
                ('Quantity',self.manual_qty),('Verified actual purchase cost/unit (Rs.)',self.manual_cost),
                ('Condition',self.manual_condition),('Return date YYYY-MM-DD',self.manual_date),
                ('Reason',self.manual_reason)]
        for idx,(title,widget) in enumerate(fields):group_field(frame,title,widget,idx//2,idx%2)
        for i in range(2):frame.columnconfigure(i,weight=1)
        self.manual_approved=tk.BooleanVar(value=False)
        ttk.Checkbutton(frame,text='I verified the investor ownership, product, original-invoice search and manual purchase cost.',
                        variable=self.manual_approved).grid(row=10,column=0,columnspan=2,sticky='w',pady=8)
        ttk.Button(frame,text='POST VERIFIED MANUAL RETURN (NO CREDIT)',style='Accent.TButton',
            command=self._post_manual).grid(row=11,column=0,columnspan=2,sticky='w',pady=7)
        ttk.Label(p,text='A manual return is inventory-only. It does not adjust an unidentified customer invoice or create a credit.').pack(anchor='w',pady=10)

    def _post_manual(self):
        product_id=self.manual_product_ids.get(self.manual_product.get())
        investor_id=self.manual_investor_ids.get(self.manual_investor.get())
        if not product_id or not investor_id:
            messagebox.showwarning('Select owner and part','Choose the returned product and its verified investor owner.',parent=self);return
        if not self.manual_approved.get():
            messagebox.showwarning('Verification required','Confirm the manual return verification checkbox.',parent=self);return
        if not messagebox.askyesno('Confirm unidentified return',
                'This manual return has no verified original invoice. Add physical inventory only, without refund/credit?',parent=self):return
        try:
            r=post_sales_return(self.app.conn,sale_id=None,return_date=self.manual_date.get(),
                customer_name=self.manual_customer.get(),customer_phone=self.manual_phone.get(),
                reason=self.manual_reason.get(),manual_confirmed=True,
                lines=[{'product_id':product_id,'investor_id':investor_id,
                    'quantity':self.manual_qty.get(),'manual_unit_cost':self.manual_cost.get(),
                    'condition':self.manual_condition.get()}])
            self.manual_approved.set(False);self.manual_qty.delete(0,'end');self.manual_reason.delete(0,'end')
            self.app.refresh_all()
            messagebox.showinfo('Manual return recorded',f"{r['return_reference']} posted. No credit/refund created.",parent=self)
        except (ValueError,sqlite3.Error) as exc:messagebox.showerror('Manual return not posted',str(exc),parent=self)

    def _build_credit_notes(self):
        p=self.credit_page
        ttk.Label(p,text='Financial credit is a separate, explicitly authorized action. It never changes physical stock.').pack(anchor='w',pady=(0,4))
        self.credit_sale,self.credit_search=self._sale_picker(p,lambda _e:self._fill_credit_options())
        box=ttk.LabelFrame(p,text='Manual credit note',padding=10);box.pack(fill='x')
        self.credit_allocation=ttk.Combobox(box,state='readonly',width=105)
        self.credit_allocation.bind('<<ComboboxSelected>>',lambda _e:self._refresh_return_links())
        self.credit_return=ttk.Combobox(box,state='readonly',width=105)
        self.credit_amount=ttk.Entry(box)
        self.credit_date=ttk.Entry(box);self.credit_date.insert(0,date.today().isoformat())
        self.credit_reason=ttk.Entry(box)
        group_field(box,'Original product line + investor share',self.credit_allocation,0,0)
        group_field(box,'Linked physical return line (optional)',self.credit_return,1,0)
        group_field(box,'Credit amount — PKR (total, not per-unit)',self.credit_amount,2,0)
        group_field(box,'Issue date YYYY-MM-DD',self.credit_date,3,0)
        group_field(box,'Credit reason',self.credit_reason,4,0)
        box.columnconfigure(0,weight=1)
        ttk.Label(box,text='Adjusts reported investor revenue/gross profit only. No automatic customer refund, payment reversal, or receivable settlement.').grid(
             row=10,column=0,sticky='w',padx=5,pady=6)
        self.credit_authorized=tk.BooleanVar(value=False)
        ttk.Checkbutton(box,text='I confirm this separate financial correction is explicitly authorized.',
                        variable=self.credit_authorized).grid(row=11,column=0,sticky='w',padx=5,pady=4)
        ttk.Button(box,text='ISSUE SEPARATE CREDIT NOTE',style='Accent.TButton',command=self._post_credit).grid(
             row=12,column=0,sticky='w',padx=5,pady=7)
        ttk.Label(p,text='Issued credit notes (immutable)').pack(anchor='w',pady=(9,0))
        self.credits_tree=make_tree(p,('Credit no.','Date','Original invoice','Amount','Reason'),
                                    (145,115,150,140,330),height=6)
        self.credit_allocations={}

    def _fill_credit_options(self):
        sale_id=self._select_sale(self.credit_sale)
        self.credit_allocations={}
        if sale_id:
            for idx,r in enumerate(returnable_sources(self.app.conn,sale_id)):
                key=(r['sale_item_id'],r['investor_id'])
                if key in self.credit_allocations.values():continue
                self.credit_allocations[f"{r['product_name_snapshot']} | {r['investor_code']} | Item {r['sale_item_id'][:8]}"]=key
        self.credit_allocation['values']=list(self.credit_allocations)
        self.credit_allocation.set('');self._refresh_return_links()

    def _refresh_return_links(self):
        self.credit_links={'No physical-return link':None}
        pair=self.credit_allocations.get(self.credit_allocation.get())
        sale_id=self._select_sale(self.credit_sale)
        if pair and sale_id:
            records=self.app.conn.execute('''SELECT srl.id,srl.quantity_returned,sr.return_reference
                FROM sales_return_lines srl JOIN sales_returns sr ON sr.id=srl.sales_return_id
                WHERE sr.original_sale_id=? AND srl.sale_item_id=? AND srl.investor_id=?
                ORDER BY sr.return_date DESC''',(sale_id,*pair)).fetchall()
            for r in records:
                self.credit_links[f"{r['return_reference']} | qty {r['quantity_returned']} | {r['id'][:8]}"]=r['id']
        self.credit_return['values']=list(self.credit_links)
        self.credit_return.set('No physical-return link')

    def _post_credit(self):
        sale_id=self._select_sale(self.credit_sale)
        pair=self.credit_allocations.get(self.credit_allocation.get())
        if not sale_id or not pair:
            messagebox.showwarning('Select allocation','Choose a finalized invoice and its investor product allocation.',parent=self);return
        if not self.credit_authorized.get():
            messagebox.showwarning('Authorization required','Confirm the separate financial credit authorization.',parent=self);return
        if not messagebox.askyesno('Confirm manual financial credit',
               'Issue an immutable credit note? This affects sales/profit reporting but does NOT automatically refund a customer or settle outstanding balances.',parent=self):return
        try:
            result=issue_credit_note(self.app.conn,sale_id=sale_id,issue_date=self.credit_date.get(),
                    sale_item_id=pair[0],investor_id=pair[1],amount=self.credit_amount.get(),
                    reason=self.credit_reason.get(),
                    sales_return_line_id=self.credit_links.get(self.credit_return.get()))
            self.credit_authorized.set(False);self.credit_amount.delete(0,'end');self.credit_reason.delete(0,'end')
            self.app.refresh_all()
            messagebox.showinfo('Credit note issued',f"{result['credit_note_number']} recorded. Financial settlement remains separate.",parent=self)
        except (ValueError,sqlite3.Error) as exc:messagebox.showerror('Credit note not issued',str(exc),parent=self)

    def _build_cancellations(self):
        p=self.cancel_page
        ttk.Label(p,text='Full cancellation is allowed only if no customer payment, physical return or credit note exists.').pack(anchor='w',pady=(0,6))
        self.cancel_sale,self.cancel_search=self._sale_picker(p)
        box=ttk.LabelFrame(p,text='Cancel unpaid, unadjusted invoice',padding=12);box.pack(fill='x')
        self.cancel_date=ttk.Entry(box);self.cancel_date.insert(0,date.today().isoformat())
        self.cancel_reason=ttk.Entry(box)
        group_field(box,'Cancellation date YYYY-MM-DD',self.cancel_date,0,0)
        group_field(box,'Reason (required)',self.cancel_reason,1,0)
        box.columnconfigure(0,weight=1)
        ttk.Button(box,text='CANCEL FULL UNPAID INVOICE / RESTORE STOCK',style='Accent.TButton',
                   command=self._cancel).grid(row=4,column=0,sticky='w',padx=5,pady=9)
        ttk.Label(p,text='Original invoice remains permanently on record. The invoice number is never reused.').pack(anchor='w',pady=10)

    def _cancel(self):
        sale_id=self._select_sale(self.cancel_sale)
        if not sale_id:
            messagebox.showwarning('Select invoice','Choose an original finalized invoice.',parent=self);return
        if not messagebox.askyesno('Confirm full invoice cancellation',
               'PERMANENT ACTION: cancel this unpaid invoice and restore all stock to its original investors? This cannot be undone.',parent=self):return
        try:
            result=cancel_unpaid_invoice(self.app.conn,sale_id=sale_id,
                       cancellation_date=self.cancel_date.get(),reason=self.cancel_reason.get())
            self.cancel_reason.delete(0,'end')
            self.app.refresh_all()
            messagebox.showinfo('Invoice cancelled',f"{result['invoice_number']} cancelled. Stock/receivables reversed.",parent=self)
        except (ValueError,sqlite3.Error) as exc:messagebox.showerror('Invoice cannot be cancelled',str(exc),parent=self)

    def refresh(self):
        # Preserve active search if the tab is reopened.
        term=''
        for search in (getattr(self,'return_search',None),getattr(self,'credit_search',None),getattr(self,'cancel_search',None)):
            if search is not None and search.get().strip():term=search.get().strip();break
        self._refresh_invoices(term)
        for widget in (self.return_history_tree,self.credits_tree):
            for key in widget.get_children():widget.delete(key)
        for rec in return_history(self.app.conn):
            self.return_history_tree.insert('','end',iid=rec['id'],values=(rec['return_reference'],
                rec['return_date'],rec['invoice_number'],rec['customer'],f"{rec['qty']:g}"))
        for rec in credit_note_history(self.app.conn):
            self.credits_tree.insert('','end',iid=rec['id'],values=(rec['credit_note_number'],
                rec['issue_date'],rec['invoice_number'],format_pkr(rec['total_amount_paisa']),rec['reason']))
        self.manual_product_ids={f"{r['sku']} — {r['product_name']}":r['id'] for r in self.app.conn.execute(
            'SELECT id,sku,product_name FROM products ORDER BY product_name COLLATE NOCASE')}
        self.manual_investor_ids={f"{r['investor_code']} — {r['full_name']}":r['id'] for r in self.app.conn.execute(
            'SELECT id,investor_code,full_name FROM investors ORDER BY investor_code COLLATE NOCASE')}
        self.manual_product['values']=list(self.manual_product_ids)
        self.manual_investor['values']=list(self.manual_investor_ids)
