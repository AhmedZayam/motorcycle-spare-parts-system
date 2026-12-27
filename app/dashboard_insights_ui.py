"""Simple read-only SRS daily dashboard widgets and low-stock drill-down."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk, messagebox

from scripts.money import format_pkr
from .dashboard_insights import daily_pulse, recent_invoices, recent_transactions, low_stock_details
from .valuation import quantity_text


class DailyPulsePanel(ttk.LabelFrame):
    def __init__(self, master, app):
        super().__init__(master, text="Today's business", padding=10)
        self.app = app
        self.day_var = tk.StringVar(value='Based on actual sale and factory invoice dates')
        ttk.Label(self, textvariable=self.day_var, foreground='#44596C').pack(anchor='w',pady=(0,6))
        self.cards = ttk.Frame(self)
        self.cards.pack(fill='x')
        specs = (
            ('SALES INVOICES TODAY', 'sales_invoices', False),
            ('TODAY\'S INVOICED SALES (INC. TAX)', 'sales_invoiced_paisa', True),
            ('FACTORY INVOICES TODAY', 'purchase_invoices', False),
            ('TODAY\'S INCOMING PURCHASE VALUE', 'purchase_value_paisa', True),
        )
        self.labels={}
        self._card_widgets=[]
        for i,(caption,key,is_money) in enumerate(specs):
            holder = ttk.LabelFrame(self.cards,text=caption,padding=(8,5))
            holder.grid(row=0,column=i,sticky='nsew',padx=(0,5),pady=2)
            var = tk.StringVar(value='—')
            ttk.Label(holder,textvariable=var,font=('Segoe UI',14,'bold')).pack(anchor='w')
            self.labels[key]=(var,is_money)
            self._card_widgets.append(holder)
        self._columns=4
        for c in range(4): self.cards.columnconfigure(c,weight=1)

    def on_viewport_resize(self,width):
        cols=1 if width<565 else 2 if width<950 else 4
        if cols==self._columns: return
        self._columns=cols
        for i,child in enumerate(self._card_widgets):
            child.grid_configure(row=i//cols,column=i%cols)
        for c in range(4):self.cards.columnconfigure(c,weight=1 if c<cols else 0)

    def refresh(self):
        data=daily_pulse(self.app.conn)
        self.day_var.set('Date: '+data['day']+'   |   Sales: actual sale date   |   Purchases: factory invoice date')
        for key,(var,money) in self.labels.items():
            var.set(format_pkr(data[key]) if money else str(data[key]))


def _table(master, columns, height):
    frame=ttk.Frame(master)
    frame.pack(fill='both',expand=True)
    names=[x[0] for x in columns]
    tree=ttk.Treeview(frame,columns=names,show='headings',height=height,selectmode='browse')
    for key,title,width in columns:
        tree.heading(key,text=title)
        tree.column(key,width=width,minwidth=75,anchor='w')
    vert=ttk.Scrollbar(frame,orient='vertical',command=tree.yview)
    horiz=ttk.Scrollbar(frame,orient='horizontal',command=tree.xview)
    tree.configure(yscrollcommand=vert.set,xscrollcommand=horiz.set)
    tree.grid(row=0,column=0,sticky='nsew')
    vert.grid(row=0,column=1,sticky='ns')
    horiz.grid(row=1,column=0,sticky='ew')
    frame.columnconfigure(0,weight=1);frame.rowconfigure(0,weight=1)
    return tree


class RecentActivityPanel(ttk.LabelFrame):
    def __init__(self,master,app):
        super().__init__(master,text='Recent business records',padding=10)
        self.app=app
        ttk.Label(self,text='Read-only preview. Use Sales or Reports for full details.',foreground='#44596C').pack(anchor='w',pady=(0,4))
        book=ttk.Notebook(self)
        book.pack(fill='both',expand=True)
        invoices=ttk.Frame(book,padding=5);transactions=ttk.Frame(book,padding=5)
        book.add(invoices,text='Recent invoices')
        book.add(transactions,text='Recent transactions')
        self.invoice_tree=_table(invoices,(
            ('invoice','Invoice',130),('sale_date','Sale date',105),('customer','Customer / shop',210),
            ('amount','Total (Rs.)',155),('status','Status',110)),height=6)
        self.txn_tree=_table(transactions,(
            ('when','Recorded at',145),('action','Action',150),('reference','Reference',180),
            ('detail','Details',260)),height=6)
        self.summary=tk.StringVar(value='')
        ttk.Label(self,textvariable=self.summary,foreground='#44596C').pack(anchor='w',pady=(4,0))

    def refresh(self):
        invoices=recent_invoices(self.app.conn)
        transactions=recent_transactions(self.app.conn)
        for item in self.invoice_tree.get_children():self.invoice_tree.delete(item)
        for item in self.txn_tree.get_children():self.txn_tree.delete(item)
        for i,row in enumerate(invoices):
            self.invoice_tree.insert('',tk.END,iid=str(i),values=(
                row['invoice_number'],row['actual_sale_date'],row['customer'],
                format_pkr(int(row['grand_total_paisa'])),row['status']))
        for i,row in enumerate(transactions):
            self.txn_tree.insert('',tk.END,iid=str(i),values=(
                str(row['event_time'])[:19].replace('T',' '),row['action'],row['reference'],row['detail']))
        self.summary.set(f'Latest {len(invoices)} invoice(s) and {len(transactions)} transaction(s) shown.')


class LowStockWindow(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app)
        self.app=app
        self.title('Low-stock alerts — collective and investor-wise')
        self.geometry('990x560')
        self.minsize(480,320)
        outer=ttk.Frame(self,padding=12);outer.pack(fill='both',expand=True)
        ttk.Label(outer,text='Products below their minimum stock quantity',font=('Segoe UI',14,'bold')).pack(anchor='w')
        ttk.Label(outer,text='Separate warnings for the shared warehouse and each investor who has a recorded stock balance.',
                  wraplength=850).pack(anchor='w',pady=(3,7))
        toolbar=ttk.Frame(outer);toolbar.pack(fill='x',pady=(0,6))
        ttk.Button(toolbar,text='Refresh alerts',command=self.refresh).pack(side='left')
        ttk.Button(toolbar,text='Open Inventory',command=lambda:app.go_to_section('Inventory (read only)')).pack(side='left',padx=6)
        self.total=tk.StringVar(value='')
        ttk.Label(toolbar,textvariable=self.total).pack(side='right')
        book=ttk.Notebook(outer);book.pack(fill='both',expand=True)
        overall=ttk.Frame(book,padding=6);owners=ttk.Frame(book,padding=6)
        book.add(overall,text='Collective stock')
        book.add(owners,text='Investor stock')
        self.overall=_table(overall,(
            ('sku','SKU',100),('name','Product',230),('available','Available',130),
            ('minimum','Minimum',130),('shortage','Below minimum',130),('unit','Unit',90)),height=14)
        self.owners=_table(owners,(
            ('investor','Investor',195),('sku','SKU',110),('product','Product',220),
            ('available','Available',110),('minimum','Minimum',110),('shortage','Below minimum',120)),height=14)
        self.refresh()

    def refresh(self):
        try: data=low_stock_details(self.app.conn)
        except Exception as exc:
            messagebox.showerror('Could not load alerts',str(exc),parent=self)
            return
        for tree in (self.overall,self.owners):
            for row in tree.get_children():tree.delete(row)
        for i,row in enumerate(data['collective']):
            self.overall.insert('',tk.END,iid=str(i),values=(row['sku'],row['product_name'],
                quantity_text(row['available']),quantity_text(row['minimum']),quantity_text(row['shortage']),row['unit']))
        for i,row in enumerate(data['investors']):
            self.owners.insert('',tk.END,iid=str(i),values=(row['investor_code']+' — '+row['investor_name'],
                row['sku'],row['product_name'],quantity_text(row['available']),quantity_text(row['minimum']),
                quantity_text(row['shortage'])))
        self.total.set(f"Collective: {len(data['collective'])}   |   Investor: {len(data['investors'])}")
