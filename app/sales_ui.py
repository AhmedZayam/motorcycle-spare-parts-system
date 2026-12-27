"""Phase 3.1 Tkinter sales workflow: one finalized invoice, multiple investors and purchase-cost tracking.

No payments are collected in this tab. Their allocation comes in the next phase.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import os
from pathlib import Path
import sqlite3
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

from scripts.money import format_pkr
from .sales import (sale_customers,sale_products,sale_investors,models_for_sale,
                    quantity,price_paisa,preview_sale,post_sale,invoice_list,invoice_detail)
from .invoice_pdf import render_invoice
from .sales_reporting import (discounted_line, remaining_allocation,
                              invoice_quantities, quantity_label)
from .store import _event, stamp


class SalesTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master,padding=14)
        self.app=app
        self.items=[]
        self.draft_allocations={}
        self.customer_ids={};self.customers={}
        self.product_ids={};self.products={}
        self.model_ids={};self.investor_ids={}
        ttk.Label(self,text='Sales & Invoicing',style='Page.TLabel').pack(anchor='w',pady=(0,4))
        ttk.Label(self,text='Finalize one customer invoice. Stock is deducted from the chosen investor(s) in the order it was received; all sales are unpaid until payments are recorded later.').pack(anchor='w',pady=(0,8))
        head=ttk.LabelFrame(self,text='Sale information',padding=10)
        head.pack(fill='x',pady=(0,8))
        self.sale_type=ttk.Combobox(head,state='readonly',values=['PRE_ORDER','DISTRIBUTION_RUN'])
        self.sale_type.set('PRE_ORDER')
        self.date_entry=ttk.Entry(head);self.date_entry.insert(0,date.today().isoformat())
        self.customer=ttk.Combobox(head,state='readonly');self.customer.bind('<<ComboboxSelected>>',self.choose_customer)
        self.customer_name=ttk.Entry(head);self.customer_shop=ttk.Entry(head)
        self.customer_phone=ttk.Entry(head);self.customer_address=ttk.Entry(head)
        self.save_customer=tk.BooleanVar(value=False)
        fields=(('Sale type',self.sale_type),('Actual sale date YYYY-MM-DD',self.date_entry),
                ('Saved customer (or Quick / new)',self.customer),('Customer name',self.customer_name),
                ('Shop / dealership name',self.customer_shop),('Phone',self.customer_phone),
                ('Address',self.customer_address))
        for idx,(name,widget) in enumerate(fields):
            col=idx%2; row=(idx//2)*2
            ttk.Label(head,text=name).grid(row=row,column=col,sticky='w',padx=5)
            widget.grid(row=row+1,column=col,sticky='ew',padx=5,pady=(2,6))
        head.columnconfigure(0,weight=1);head.columnconfigure(1,weight=1)
        ttk.Checkbutton(head,text='Save this new customer for future use',variable=self.save_customer).grid(row=8,column=0,sticky='w',padx=5)
        ttk.Button(head,text='Edit company invoice header',command=self.edit_company).grid(row=8,column=1,sticky='e',padx=5)

        product_box=ttk.LabelFrame(self,text='Add product line',padding=10)
        product_box.pack(fill='x',pady=(0,8))
        self.product=ttk.Combobox(product_box,state='readonly');self.product.bind('<<ComboboxSelected>>',self.on_product)
        self.model=ttk.Combobox(product_box,state='readonly')
        self.qty=ttk.Entry(product_box);self.unit_price=ttk.Entry(product_box)
        self.discounted_price=ttk.Entry(product_box)
        self.line_discount_preview=tk.StringVar(value='Total price discount: Rs. 0.00 | Line total: Rs. 0.00')
        pairs=(('Product',self.product),('Motorcycle type (optional)',self.model),
               ('Quantity to sell',self.qty),('Selling price / unit (Rs.)',self.unit_price),
               ('Discounted Price -- PKR (per unit)',self.discounted_price))
        for idx,(label,widget) in enumerate(pairs):
            row=idx//3*2;col=idx%3
            ttk.Label(product_box,text=label).grid(row=row,column=col,sticky='w',padx=4)
            widget.grid(row=row+1,column=col,sticky='ew',padx=4,pady=(2,7))
        for i in range(3):product_box.columnconfigure(i,weight=1)
        ttk.Label(product_box,textvariable=self.line_discount_preview).grid(row=4,column=0,columnspan=3,sticky='w',padx=4,pady=(3,1))
        self.qty.bind('<KeyRelease>',lambda _: self._on_qty_changed(),add='+')
        self.qty.bind('<FocusOut>',lambda _: self._on_qty_changed(),add='+')
        self.unit_price.bind('<KeyRelease>',lambda _: self._on_unit_price_changed(),add='+')
        self.discounted_price.bind('<KeyRelease>',lambda _: self._update_line_discount(),add='+')

        own=ttk.LabelFrame(self,text='Assign stock to real investor(s) for this product',padding=10)
        own.pack(fill='x',pady=(0,8))
        self.investor=ttk.Combobox(own,state='readonly');self.owner_qty=ttk.Entry(own)
        ttk.Label(own,text='Investor with available stock').grid(row=0,column=0,sticky='w',padx=4)
        ttk.Label(own,text='Quantity supplied by this investor').grid(row=0,column=1,sticky='w',padx=4)
        self.investor.grid(row=1,column=0,sticky='ew',padx=4,pady=(2,6))
        self.owner_qty.grid(row=1,column=1,sticky='ew',padx=4,pady=(2,6))
        ttk.Button(own,text='+ Assign investor quantity',command=self.assign_investor).grid(row=1,column=2,padx=4)
        ttk.Button(own,text='Clear allocations',command=self.clear_allocations).grid(row=1,column=3,padx=4)
        own.columnconfigure(0,weight=2);own.columnconfigure(1,weight=1)
        self.allocation_status=tk.StringVar(value='Total: 0 | Assigned: 0 | Remaining to assign: 0')
        ttk.Label(own,textvariable=self.allocation_status).grid(row=2,column=0,columnspan=4,sticky='w',padx=4,pady=(4,0))
        ttk.Button(self,text='Add product line to invoice',style='Accent.TButton',command=self.stage_item).pack(anchor='w',pady=(0,8))

        ttk.Label(self,text='Invoice product lines (investors are internal only)').pack(anchor='w',pady=(1,4))
        area=ttk.Frame(self);area.pack(fill='x',pady=(0,8))
        columns=('Product','Bike','Quantity','Owners','Price','Discount','Line net')
        self.item_tree=ttk.Treeview(area,columns=columns,show='headings',height=8,selectmode='browse')
        for col,w in zip(columns,(245,175,95,190,135,125,140)):
            self.item_tree.heading(col,text=col);self.item_tree.column(col,width=w,minwidth=90)
        self.item_tree.pack(side='left',fill='x',expand=True)
        item_scroll=ttk.Scrollbar(area,orient='vertical',command=self.item_tree.yview)
        self.item_tree.configure(yscrollcommand=item_scroll.set);item_scroll.pack(side='right',fill='y')
        act=ttk.Frame(self);act.pack(fill='x',pady=(0,8))
        ttk.Button(act,text='Remove selected line',command=self.remove_item).pack(side='left')
        ttk.Button(act,text='Clear all lines',command=self.clear_items).pack(side='left',padx=8)

        sums=ttk.LabelFrame(self,text='Invoice totals and confirmation',padding=10)
        sums.pack(fill='x',pady=(0,9))
        self.inv_discount=ttk.Entry(sums);self.inv_discount.insert(0,'0')
        self.tax=ttk.Entry(sums);self.tax.insert(0,'0')
        self.remarks=ttk.Entry(sums)
        for i,(label,widget) in enumerate((('Invoice discount (Rs.)',self.inv_discount),
                 ('Tax percentage (0 = no tax)',self.tax),('Remarks (optional)',self.remarks))):
            ttk.Label(sums,text=label).grid(row=0,column=i,sticky='w',padx=4)
            widget.grid(row=1,column=i,sticky='ew',padx=4,pady=(2,8))
            sums.columnconfigure(i,weight=1)
        self.preview=tk.StringVar(value='Add a product and investor allocation to preview totals.')
        ttk.Label(sums,textvariable=self.preview,font=('Segoe UI',10,'bold')).grid(row=2,column=0,columnspan=3,sticky='w',padx=4)
        self.consent=tk.BooleanVar(value=False)
        ttk.Checkbutton(sums,text='I confirm authorization/verbal consent for all investor stock allocations',variable=self.consent).grid(row=3,column=0,columnspan=3,sticky='w',pady=(6,4),padx=4)
        ttk.Button(sums,text='Refresh totals',command=self.show_preview).grid(row=4,column=0,sticky='w',padx=4)
        ttk.Button(sums,text='FINALIZE SALE / DEDUCT STOCK',style='Accent.TButton',command=self.save_sale).grid(row=4,column=2,sticky='e',padx=4)
        ttk.Separator(self).pack(fill='x',pady=(5,9))
        ttk.Label(self,text='Previous customer invoices — select an invoice to print A4 or 80mm').pack(anchor='w',pady=(0,5))
        history_box=ttk.Frame(self);history_box.pack(fill='both',expand=True)
        hc=('Invoice','Sale date','Type','Customer','Qty sold','Lines','Total','Outstanding','Status')
        self.history=ttk.Treeview(history_box,columns=hc,show='headings',height=12,selectmode='browse')
        for c,w in zip(hc,(130,100,130,180,85,70,140,135,110)):
            self.history.heading(c,text=c);self.history.column(c,width=w)
        self.history.grid(row=0,column=0,sticky='nsew')
        vs=ttk.Scrollbar(history_box,orient='vertical',command=self.history.yview)
        hs=ttk.Scrollbar(history_box,orient='horizontal',command=self.history.xview)
        self.history.configure(yscrollcommand=vs.set,xscrollcommand=hs.set)
        vs.grid(row=0,column=1,sticky='ns')
        hs.grid(row=1,column=0,sticky='ew')
        history_box.rowconfigure(0,weight=1);history_box.columnconfigure(0,weight=1)
        buttons=ttk.Frame(self);buttons.pack(fill='x',pady=(7,3))
        ttk.Button(buttons,text='Print selected A4 PDF',command=lambda:self.print_selected('A4')).pack(side='left')
        ttk.Button(buttons,text='Print selected 80mm PDF',command=lambda:self.print_selected('THERMAL_80MM')).pack(side='left',padx=8)
        ttk.Button(buttons,text='Invoice details',command=self.show_selected).pack(side='left')
        ttk.Button(buttons,text='Refresh customers, products, stock and invoices',command=self.refresh).pack(side='right')
        self.refresh()

    def _set_choices(self,combo,mapping,values):
        mapping.clear();mapping.update(values)
        previous=combo.get();combo['values']=list(mapping)
        if previous in mapping:combo.set(previous)
        else:combo.set(next(iter(mapping)) if mapping else '')

    def refresh(self):
        self.customers={r['id']:dict(r) for r in sale_customers(self.app.conn)}
        self._set_choices(self.customer,self.customer_ids,[('Quick / new customer',None)]+[(f"{r['shop_name'] or r['customer_name']} — {r['customer_name']}",r['id']) for r in self.customers.values()])
        self.products={r['id']:dict(r) for r in sale_products(self.app.conn)}
        self._set_choices(self.product,self.product_ids,[(f"{r['sku']} — {r['product_name']} ({r['unit_name']}) | available {r['available']:g}",r['id']) for r in self.products.values()])
        self.on_product()
        for iid in self.history.get_children():self.history.delete(iid)
        invoice_rows=invoice_list(self.app.conn)
        item_counts=invoice_quantities(self.app.conn,[r['id'] for r in invoice_rows])
        for row in invoice_rows:
            line_count, sold_qty=item_counts.get(row['id'],(0,Decimal(0)))
            self.history.insert('','end',iid=row['id'],values=(row['invoice_number'],row['actual_sale_date'],row['sale_type'].replace('_',' '),
                row['customer'] or '-',quantity_label(sold_qty),line_count,format_pkr(row['grand_total_paisa']),format_pkr(row['outstanding_paisa']),row['status']))

    def choose_customer(self,_=None):
        ident=self.customer_ids.get(self.customer.get())
        if ident is None:
            for field in (self.customer_name,self.customer_shop,self.customer_phone,self.customer_address):field.delete(0,'end')
            return
        row=self.customers[ident]
        for field,value in zip((self.customer_name,self.customer_shop,self.customer_phone,self.customer_address),
                               (row['customer_name'],row['shop_name'],row['phone_number'],row['address'])):
            field.delete(0,'end');field.insert(0,value or '')
        self.save_customer.set(False)

    def on_product(self,_=None):
        product_id=self.product_ids.get(self.product.get())
        self.model_ids.clear();self.investor_ids.clear()
        if not product_id:
            self.model['values']=[];self.model.set('');self.investor['values']=[];self.investor.set('')
            return
        model_values=[('Not specified',None)]
        for model in models_for_sale(self.app.conn,product_id):
            label=' '.join(str(x) for x in (model['make_name'],model['model_name']) if x)
            if model['model_year']:label+=f" ({model['model_year']})"
            model_values.append((label,model['id']))
        self._set_choices(self.model,self.model_ids,model_values)
        self._set_choices(self.investor,self.investor_ids,[(f"{r['investor_code']} — {r['full_name']} (available {r['available_qty']:g})",r['id'])
                 for r in sale_investors(self.app.conn,product_id)])
        self.unit_price.delete(0,'end')
        self.unit_price.insert(0,f"{self.products[product_id]['default_selling_price_paisa']/100:.2f}")
        self.discounted_price.delete(0,'end')
        self.discounted_price.insert(0,self.unit_price.get())
        self.clear_allocations()
        self._update_line_discount()

    def _on_unit_price_changed(self):
        # Updating the regular price resets the per-unit discounted price; the
        # operator can immediately enter a new discounted figure after that.
        self.discounted_price.delete(0,'end')
        self.discounted_price.insert(0,self.unit_price.get())
        self._update_line_discount()

    def _on_qty_changed(self):
        self._show_allocations()
        self._update_line_discount()

    def _update_line_discount(self):
        try:
            amount,net=discounted_line(self.unit_price.get(),self.discounted_price.get(),self.qty.get())
            self.line_discount_preview.set('Total price discount: '+format_pkr(amount)+
                                           '  |  Discounted line total: '+format_pkr(net))
        except ValueError:
            self.line_discount_preview.set('Enter valid quantity, original price and discounted price (per unit).')

    def assign_investor(self):
        try:
            ident=self.investor_ids.get(self.investor.get())
            if not ident:raise ValueError('Choose an investor with available stock for this product.')
            qty=quantity(self.owner_qty.get())
            product_id=self.product_ids.get(self.product.get())
            row=self.app.conn.execute('SELECT available_qty FROM inventory_balances WHERE product_id=? AND investor_id=?',(product_id,ident)).fetchone()
            if row is None or qty+self.draft_allocations.get(ident,Decimal(0)) > Decimal(str(row['available_qty'])):
                raise ValueError('The investor does not have enough available stock.')
            # Do not let an investor allocation exceed the total sale quantity.
            remaining_allocation(self.qty.get(),[*self.draft_allocations.values(),qty])
            self.draft_allocations[ident]=self.draft_allocations.get(ident,Decimal(0))+qty
            self.owner_qty.delete(0,'end');self._show_allocations()
        except ValueError as exc:messagebox.showwarning('Investor allocation',str(exc),parent=self)

    def _show_allocations(self):
        total=sum(self.draft_allocations.values(),Decimal(0))
        try:
            wanted=quantity(self.qty.get())
            remaining=wanted-total
            self.allocation_status.set(f'Total: {quantity_label(wanted)}  |  Assigned: {quantity_label(total)}  |  '
                                       f'Remaining to assign: {quantity_label(remaining)}  |  '
                                       f'{len(self.draft_allocations)} investor(s)')
        except ValueError:
            self.allocation_status.set(f'Assigned: {quantity_label(total)}  |  Enter quantity to sell above.')

    def clear_allocations(self):
        self.draft_allocations={};self._show_allocations()

    def stage_item(self):
        try:
            product_id=self.product_ids.get(self.product.get())
            if not product_id:raise ValueError('Select a registered product.')
            q=quantity(self.qty.get())
            unit=price_paisa(self.unit_price.get(),'Selling price')
            disc,net_line=discounted_line(self.unit_price.get(),self.discounted_price.get(),q)
            assigned = sum(self.draft_allocations.values(), Decimal(0))
            if assigned != q:
                if assigned == 0:
                    raise ValueError(
                        'You entered a sale quantity, but no investor stock has been assigned yet.\n\n'
                        '1. Choose the investor who owns the stock.\n'
                        '2. Enter their supplied quantity.\n'
                        '3. Click "+ Assign investor quantity" to record it.\n'
                        '4. Confirm Assigned quantity matches Quantity to sell.\n'
                        '5. Then click "Add product line to invoice".'
                    )
                raise ValueError(
                    f'Quantity to sell: {q:g}. Assigned to investors: {assigned:g}.\n'
                    'Assign the remaining quantity, or clear and reassign the correct amounts.'
                )
            if disc>q*unit:raise ValueError('Item discount cannot exceed line gross.')
            obj={'product_id':product_id,'model_id':self.model_ids.get(self.model.get()),
                 'quantity':str(q),'unit_price':self.unit_price.get().strip(),
                 'item_discount':f'{Decimal(disc)/Decimal(100):.2f}',
                 'allocations':[{'investor_id':investor_id,'quantity':str(qty)} for investor_id,qty in self.draft_allocations.items()],
                 'label':self.product.get(),'bike':self.model.get(),'owners':len(self.draft_allocations)}
            preview_sale([obj])
            self.items.append(obj)
            self.qty.delete(0,'end')
            self.discounted_price.delete(0,'end');self.discounted_price.insert(0,self.unit_price.get())
            self._update_line_discount()
            self.clear_allocations();self.render_items()
        except ValueError as exc:messagebox.showwarning('Invalid product line',str(exc),parent=self)

    def render_items(self):
        self.item_tree.delete(*self.item_tree.get_children())
        for i,line in enumerate(self.items):
            total=preview_sale([line])
            self.item_tree.insert('','end',iid=str(i),values=(line['label'],line['bike'],line['quantity'],
                f"{line['owners']} investor(s)",format_pkr(price_paisa(line['unit_price'])),
                format_pkr(price_paisa(line['item_discount'])),format_pkr(total['taxable_amount_paisa'])))
        self.show_preview()

    def remove_item(self):
        chosen=self.item_tree.selection()
        if chosen:
            self.items.pop(int(chosen[0]));self.render_items()

    def clear_items(self):
        self.items=[];self.render_items()

    def show_preview(self):
        if not self.items:
            self.preview.set('Add a product and investor allocation to preview totals.');return
        try:
            totals=preview_sale(self.items,self.inv_discount.get(),self.tax.get())
        except ValueError as exc:
            self.preview.set('Correct invoice totals: '+str(exc));return
        self.preview.set('Subtotal: '+format_pkr(totals['subtotal_paisa'])+'  |  Item discount: '+format_pkr(totals['item_discount_total_paisa'])+
                         '  |  Invoice discount: '+format_pkr(totals['invoice_discount_total_paisa'])+'  |  Tax: '+format_pkr(totals['tax_amount_paisa'])+
                         '  |  GRAND TOTAL: '+format_pkr(totals['grand_total_paisa']))

    def save_sale(self):
        if not self.items:
            messagebox.showwarning('Empty invoice','Add product lines and investor allocations first.',parent=self);return
        if not self.consent.get():
            messagebox.showwarning('Investor consent','Confirm verbal investor allocation consent before finalizing.',parent=self);return
        try:
            totals=preview_sale(self.items,self.inv_discount.get(),self.tax.get())
        except ValueError as exc:
            messagebox.showerror('Invoice calculation error',str(exc),parent=self);return
        if not messagebox.askyesno('Finalize customer sale',
                 f"Finalize this invoice for {format_pkr(totals['grand_total_paisa'])}?\n\n"
                 'Stock will be permanently deducted from the oldest available inventory first. The invoice cannot be directly edited or deleted.\n'
                 'No payment will be recorded at this stage.',parent=self):return
        try:
            result=post_sale(self.app.conn,sale_type=self.sale_type.get(),actual_sale_date=self.date_entry.get(),
               lines=self.items,customer_id=self.customer_ids.get(self.customer.get()),
               customer_name=self.customer_name.get(),customer_shop=self.customer_shop.get(),
               customer_phone=self.customer_phone.get(),customer_address=self.customer_address.get(),
               save_customer=self.save_customer.get(),invoice_discount=self.inv_discount.get(),
               tax_percentage=self.tax.get(),remarks=self.remarks.get(),consent_confirmed=True)
        except (sqlite3.Error,ValueError) as exc:
            messagebox.showerror('Sale not posted',str(exc),parent=self);return
        sale_id=result['sale_id']
        messagebox.showinfo('Invoice finalized',f"Invoice {result['invoice_number']} saved.\n"
            f"Total: {format_pkr(result['grand_total_paisa'])}\n"
            'Stock deducted from assigned investor stock batches. Payment outstanding.',parent=self)
        self.items=[];self.render_items();self.clear_allocations();self.consent.set(False)
        self.inv_discount.delete(0,'end');self.inv_discount.insert(0,'0')
        self.remarks.delete(0,'end');self.app.refresh_all()
        self.app.status.set('Finalized invoice '+result['invoice_number']+' — '+format_pkr(result['grand_total_paisa']))
        if messagebox.askyesno('Generate invoice PDF','Create an A4 PDF invoice now? You can print 80mm later from invoice history.',parent=self):
            self._print_pdf(sale_id,'A4')

    def show_selected(self):
        ids=self.history.selection()
        if not ids:
            messagebox.showinfo('Select invoice','Select an invoice from history.',parent=self);return
        try:
            detail=invoice_detail(self.app.conn,ids[0])
        except ValueError as exc:
            messagebox.showerror('Invoice',str(exc),parent=self);return
        sale=detail['sale']
        lines='\n'.join(f"{r['sku_snapshot']} {r['product_name_snapshot']}: {r['quantity']} {r['unit_name_snapshot']}"
            for r in detail['items'])
        messagebox.showinfo('Invoice '+sale['invoice_number'],f"Actual sale date: {sale['actual_sale_date']}\n"
            f"Customer: {sale['customer_shop_snapshot'] or sale['customer_name_snapshot']}\n\n{lines}\n\n"
            f"Product lines: {len(detail['items'])}\nTotal quantity sold: {quantity_label(sum((Decimal(str(r['quantity'])) for r in detail['items']),Decimal(0)))}\n\nTotal: {format_pkr(sale['grand_total_paisa'])}\nOutstanding: {format_pkr(detail['outstanding_paisa'])}",parent=self)

    def print_selected(self,paper):
        ids=self.history.selection()
        if not ids:
            messagebox.showinfo('Select invoice','Select an invoice from history.',parent=self);return
        self._print_pdf(ids[0],paper)

    def _print_pdf(self,sale_id,paper):
        try:
            sale=self.app.conn.execute('SELECT invoice_number FROM sales WHERE id=?',(sale_id,)).fetchone()
            if sale is None:raise ValueError('Invoice not found.')
            suffix='_A4' if paper=='A4' else '_80mm'
            name=f"{sale['invoice_number']}{suffix}.pdf"
            directory=Path(__file__).resolve().parents[1]/'reports'/'invoices'
            dest=filedialog.asksaveasfilename(parent=self,title='Save customer invoice PDF',defaultextension='.pdf',initialdir=str(directory),
                                               initialfile=name,filetypes=[('PDF documents','*.pdf')])
            if not dest:return
            path=render_invoice(self.app.conn,sale_id,dest,paper=paper)
        except (RuntimeError,ValueError,OSError,sqlite3.Error) as exc:
            messagebox.showerror('Cannot generate invoice',str(exc),parent=self);return
        if messagebox.askyesno('Invoice PDF created',f"Created:\n{path}\n\nOpen it now?",parent=self):
            try:
                if os.name=='nt':os.startfile(path)
            except OSError as exc:messagebox.showwarning('Could not open PDF',str(exc),parent=self)

    def edit_company(self):
        current=self.app.conn.execute('SELECT * FROM company_settings WHERE id=1').fetchone()
        window=tk.Toplevel(self);window.title('Company invoice header');window.transient(self.winfo_toplevel())
        window.geometry('570x390');window.grab_set()
        entries={};frame=ttk.Frame(window,padding=15);frame.pack(fill='both',expand=True)
        settings=(('Business name','business_name'),('Address','address'),('Phone','contact_number'),
                  ('Email','email'),('NTN / STRN','ntn_strn'),('Logo file path (optional)','logo_path'))
        for idx,(label,key) in enumerate(settings):
            ttk.Label(frame,text=label).grid(row=idx,column=0,sticky='w',pady=7)
            field=ttk.Entry(frame,width=48);field.grid(row=idx,column=1,sticky='ew',padx=9,pady=7)
            field.insert(0,(current[key] or '') if current else ('Motorcycle Spare Parts' if key=='business_name' else ''))
            entries[key]=field
        frame.columnconfigure(1,weight=1)
        def save():
            data={key:entry.get().strip() for key,entry in entries.items()}
            if not data['business_name']:
                messagebox.showwarning('Missing name','Enter business name.',parent=window);return
            now=stamp()
            try:
                with self.app.conn:
                    self.app.conn.execute('BEGIN IMMEDIATE')
                    self.app.conn.execute('''INSERT INTO company_settings
                        (id,business_name,logo_path,address,contact_number,email,ntn_strn,currency_code,currency_symbol,tax_enabled,tax_percentage,updated_at)
                        VALUES(1,?,?,?,?,?,?,'PKR','Rs.',0,0,?)
                        ON CONFLICT(id) DO UPDATE SET business_name=excluded.business_name,
                           logo_path=excluded.logo_path,address=excluded.address,contact_number=excluded.contact_number,
                           email=excluded.email,ntn_strn=excluded.ntn_strn,updated_at=excluded.updated_at''',
                        (data['business_name'],data['logo_path'],data['address'],data['contact_number'],data['email'],data['ntn_strn'],now))
                    _event(self.app.conn,'company_settings','1','UPDATE',data,now)
            except sqlite3.Error as exc:
                messagebox.showerror('Cannot save',str(exc),parent=window);return
            window.destroy()
        ttk.Button(frame,text='Save company details',style='Accent.TButton',command=save).grid(row=6,column=1,sticky='e',pady=(12,0))
