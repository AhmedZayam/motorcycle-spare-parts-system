"""Business Expenses tab with Collective or investor-specific ownership."""
from __future__ import annotations

from datetime import date
import sqlite3
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog, filedialog

from scripts.money import format_pkr
from .date_picker import DatePickerField, preset_bounds
from .report_export_preferences import (
    last_export_directory, remember_export_directory, expense_report_filename,
)
from .expense_reports import report_snapshot, export_pdf as create_expense_pdf, export_xlsx as create_expense_xlsx
from .expenses import (METHODS, SUGGESTED_CATEGORIES, add_expense_category,
                       expense_categories, expense_summary, expense_history,
                       category_totals, post_expense, expense_owner_options)
from .expense_ownership_schema import EXPENSE_SCOPE_ALL, EXPENSE_SCOPE_COLLECTIVE


class BusinessExpensesTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master,padding=14)
        self.app=app
        self.category_ids={};self.filter_category_ids={}
        self.owner_ids={};self.owner_filter_ids={}
        self.current_categories=[]
        # Exports always use the last successfully applied filters.
        self._applied_filter_params = None
        self._applied_filter_summary = None
        ttk.Label(self,text='Business Expenses',style='Page.TLabel').pack(anchor='w',pady=(0,6))
        ttk.Label(self,text='Record each expense as Collective or assign it to one investor. All expenses remain included in collective net business profit; investor gross-profit figures are unchanged.').pack(anchor='w',pady=(0,9))

        entry=ttk.LabelFrame(self,text='Record business expense',padding=12)
        entry.pack(fill='x',pady=(0,12))
        self.when=DatePickerField(entry,width=16,initial=date.today().isoformat(),allow_clear=False)
        self.category=ttk.Combobox(entry,state='readonly',width=28)
        self.owner=ttk.Combobox(entry,state='readonly',width=30)
        self.description=ttk.Entry(entry,width=35)
        self.amount=ttk.Entry(entry,width=20)
        self.method=ttk.Combobox(entry,state='readonly',values=METHODS,width=22)
        self.method.set('CASH')
        self.remarks=ttk.Entry(entry,width=35)
        definitions=[('Date (YYYY-MM-DD)',self.when),('Expense category',self.category),
                     ('Expense owner',self.owner),('Description',self.description),
                     ('Amount (Rs.)',self.amount),('Payment method',self.method),
                     ('Remarks (optional)',self.remarks)]
        for i,(title,field) in enumerate(definitions):
            row,col=divmod(i,4)
            ttk.Label(entry,text=title).grid(row=row*2,column=col,sticky='w',padx=5,pady=(2,0))
            field.grid(row=row*2+1,column=col,sticky='ew',padx=5,pady=(0,7))
        for col in range(4):entry.columnconfigure(col,weight=1)
        controls=ttk.Frame(entry);controls.grid(row=4,column=0,columnspan=4,sticky='w',pady=(4,0))
        ttk.Button(controls,text='+ Add expense category',command=self.add_category).pack(side='left',padx=(5,8))
        ttk.Button(controls,text='RECORD EXPENSE',style='Accent.TButton',command=self.record_expense).pack(side='left',padx=8)
        ttk.Label(controls,text='Collective is selected by default').pack(side='left',padx=8)
        ttk.Label(self,text='Suggested categories: '+', '.join(SUGGESTED_CATEGORIES)).pack(anchor='w',pady=(0,12))

        search=ttk.LabelFrame(self,text='Expense history and filters',padding=10)
        search.pack(fill='x',pady=(0,8))
        self.from_date=DatePickerField(search,width=14,on_select=self._date_chosen)
        self.to_date=DatePickerField(search,width=14,on_select=self._date_chosen)
        self.category_filter=ttk.Combobox(search,state='readonly',width=22)
        self.owner_filter=ttk.Combobox(search,state='readonly',width=27)
        self.search=ttk.Entry(search,width=28)
        filter_fields=(('From (YYYY-MM-DD)',self.from_date),('To (YYYY-MM-DD)',self.to_date),
                       ('Category',self.category_filter),('Expense owner',self.owner_filter),
                       ('Search expense text',self.search))
        for i,(title,field) in enumerate(filter_fields):
            ttk.Label(search,text=title).grid(row=0,column=i,sticky='w',padx=4)
            field.grid(row=1,column=i,sticky='ew',padx=4,pady=(2,6))
            search.columnconfigure(i,weight=1)
        filter_controls=ttk.Frame(search)
        filter_controls.grid(row=2,column=0,columnspan=5,sticky='w',padx=4,pady=(5,3))
        ttk.Label(filter_controls,text='Quick dates:').pack(side='left',padx=(0,5))
        self.date_preset=ttk.Combobox(filter_controls,state='readonly',width=15,
             values=('All dates','Today','This Week','This Month','Custom dates'))
        self.date_preset.set('All dates')
        self.date_preset.pack(side='left',padx=(0,8))
        self.date_preset.bind('<<ComboboxSelected>>',self._apply_preset)
        ttk.Button(filter_controls,text='Apply filters',command=self.refresh).pack(side='left',padx=(0,8))
        ttk.Button(filter_controls,text='Clear filters',command=self.clear_filters).pack(side='left')
        exports=ttk.Frame(search)
        exports.grid(row=3,column=0,columnspan=5,sticky='w',padx=4,pady=(5,0))
        ttk.Button(exports,text='Print / Save PDF Report',command=self.export_pdf).pack(side='left',padx=(0,9))
        ttk.Button(exports,text='Export Excel (.xlsx)',command=self.export_xlsx).pack(side='left')
        ttk.Label(exports,text='Exports use the last applied owner and date filters.').pack(side='left',padx=(10,0))
        self.totals=tk.StringVar(value='')
        ttk.Label(self,textvariable=self.totals,font=('Segoe UI',11,'bold')).pack(anchor='w',pady=(0,8))

        table_box=ttk.Frame(self);table_box.pack(fill='both',expand=True)
        defs=[('date','Date',125),('category','Category',160),('description','Description',260),
              ('amount','Amount',145),('method','Method',140),('owner','Expense owner',220),('remarks','Remarks',220)]
        self.table=ttk.Treeview(table_box,columns=[c[0] for c in defs],show='headings',height=12,selectmode='browse')
        for col,title,width in defs:
            self.table.heading(col,text=title)
            self.table.column(col,width=width,anchor='e' if col=='amount' else 'w',minwidth=80,stretch=False)
        y=ttk.Scrollbar(table_box,orient='vertical',command=self.table.yview)
        x=ttk.Scrollbar(table_box,orient='horizontal',command=self.table.xview)
        self.table.configure(yscrollcommand=y.set,xscrollcommand=x.set)
        self.table.grid(row=0,column=0,sticky='nsew');y.grid(row=0,column=1,sticky='ns');x.grid(row=1,column=0,sticky='ew')
        table_box.rowconfigure(0,weight=1);table_box.columnconfigure(0,weight=1)
        ttk.Label(self,text='Category totals (all recorded expenses; read only)').pack(anchor='w',pady=(12,5))
        self.category_totals_var=tk.StringVar(value='')
        ttk.Label(self,textvariable=self.category_totals_var,justify='left').pack(anchor='w')
        self.refresh()

    def _refresh_categories(self):
        previous_id=self.category_ids.get(self.category.get())
        filter_id=self.filter_category_ids.get(self.category_filter.get())
        entries=expense_categories(self.app.conn)
        self.category_ids={r['category_name']:r['id'] for r in entries if r['is_active']}
        labels=list(self.category_ids)
        self.category['values']=labels
        self.category.set(next((label for label,ident in self.category_ids.items() if ident==previous_id),
                               labels[0] if labels else ''))
        self.filter_category_ids={'All categories':None}
        self.filter_category_ids.update({r['category_name']:r['id'] for r in entries})
        self.category_filter['values']=list(self.filter_category_ids)
        self.category_filter.set(next((label for label,ident in self.filter_category_ids.items() if filter_id is not None and ident==filter_id),
                                      'All categories'))

    def _refresh_owners(self):
        previous_entry=self.owner_ids.get(self.owner.get())
        previous_filter=self.owner_filter_ids.get(self.owner_filter.get(),EXPENSE_SCOPE_ALL)
        active=expense_owner_options(self.app.conn,active_only=True)
        all_owners=expense_owner_options(self.app.conn,active_only=False)
        self.owner_ids={'Collective':None}
        for row in active:
            label=f"{row['investor_code']} - {row['full_name']}"
            self.owner_ids[label]=row['id']
        self.owner['values']=list(self.owner_ids)
        self.owner.set(next((label for label,ident in self.owner_ids.items() if ident==previous_entry),'Collective'))

        self.owner_filter_ids={'All owners':EXPENSE_SCOPE_ALL,'Collective':EXPENSE_SCOPE_COLLECTIVE}
        for row in all_owners:
            label=f"{row['investor_code']} - {row['full_name']}"
            self.owner_filter_ids[label]=row['id']
        self.owner_filter['values']=list(self.owner_filter_ids)
        self.owner_filter.set(next((label for label,ident in self.owner_filter_ids.items() if ident==previous_filter),'All owners'))

    def add_category(self):
        name=simpledialog.askstring('Add expense category','Enter category name (e.g. Rent, Transport, Packaging):',parent=self)
        if name is None:return
        try:
            new_id=add_expense_category(self.app.conn,name)
            self._refresh_categories()
            self.category.set(next((k for k,v in self.category_ids.items() if v==new_id),''))
            self.app.status.set('Expense category added to local database.')
        except (sqlite3.Error,ValueError) as exc:
            messagebox.showerror('Category not added',str(exc),parent=self)

    def record_expense(self):
        category_id=self.category_ids.get(self.category.get())
        owner_id=self.owner_ids.get(self.owner.get())
        owner_label=self.owner.get() or 'Collective'
        try:
            if not category_id:raise ValueError('Add or choose an expense category first.')
            if not messagebox.askyesno('Confirm expense',
                f'Record this expense under {owner_label}? All expenses are included in collective net business profit. The owner tag does not change investor gross-profit calculations.',parent=self):return
            result=post_expense(self.app.conn,expense_date=self.when.get(),category_id=category_id,
                description=self.description.get(),amount=self.amount.get(),payment_method=self.method.get(),
                remarks=self.remarks.get(),investor_id=owner_id)
            for field in (self.description,self.amount,self.remarks):field.delete(0,'end')
            self.owner.set('Collective')
            self.app.refresh_all()
            messagebox.showinfo('Expense recorded',f"Business expense saved under {owner_label}: {format_pkr(result['amount_paisa'])}",parent=self)
        except (sqlite3.Error,ValueError) as exc:
            messagebox.showerror('Expense not recorded',str(exc),parent=self)

    def _date_chosen(self):
        self.date_preset.set('Custom dates')
        self.refresh()

    def _apply_preset(self, _event=None):
        selection=self.date_preset.get()
        start,end=preset_bounds(selection)
        for widget,chosen in ((self.from_date,start),(self.to_date,end)):
            widget.delete(0,'end')
            if chosen is not None:widget.insert(0,chosen.isoformat())
        self.refresh()

    def clear_filters(self):
        for field in (self.from_date,self.to_date,self.search):field.delete(0,'end')
        self.category_filter.set('All categories')
        self.owner_filter.set('All owners')
        self.date_preset.set('All dates')
        self.refresh()

    def _current_filter_params(self):
        """Collect current editor values; exports later use the applied snapshot."""
        owner_widget=getattr(self,'owner_filter',None)
        owner_map=getattr(self,'owner_filter_ids',{})
        owner_scope=owner_map.get(owner_widget.get(),EXPENSE_SCOPE_ALL) if owner_widget is not None else EXPENSE_SCOPE_ALL
        return {'date_from':self.from_date.get().strip(),
                'date_to':self.to_date.get().strip(),
                'category_id':self.filter_category_ids.get(self.category_filter.get()),
                'search':self.search.get().strip(),
                'investor_id':owner_scope}

    def _export_data(self):
        """Export the exact applied ledger filters, and guard against changed records."""
        if self._applied_filter_params is None:
            raise ValueError('Click Apply filters before exporting an expense report.')
        data = report_snapshot(self.app.conn,**self._applied_filter_params)
        expected = self._applied_filter_summary
        if expected is not None and (data['count'],data['total_paisa']) != expected:
            raise ValueError('Expense records changed since the ledger was last refreshed. '
                             'Click Apply filters, check the totals, and export again.')
        return data

    def export_pdf(self):
        try:
            data=self._export_data()
            filename=filedialog.asksaveasfilename(parent=self,title='Save Printable Expense Report',
                defaultextension='.pdf',filetypes=[('PDF document','*.pdf')],
                initialdir=last_export_directory(),initialfile=expense_report_filename(data,'.pdf'))
            if not filename:return
            created=create_expense_pdf(data,filename)
            remember_export_directory(created)
            if hasattr(__import__('os'),'startfile'):
                try:
                    __import__('os').startfile(str(created))
                    messagebox.showinfo('Report ready',
                        'The PDF report was saved and opened. Use Ctrl+P in your PDF viewer to print.\n\n'+str(created),parent=self)
                except OSError:
                    messagebox.showinfo('Report saved','Open the saved PDF and press Ctrl+P to print.\n\n'+str(created),parent=self)
            else:
                messagebox.showinfo('Report saved','Open the saved PDF and print it using your PDF viewer.\n\n'+str(created),parent=self)
        except (OSError,ValueError,RuntimeError,sqlite3.Error) as exc:
            messagebox.showerror('PDF report not created',str(exc),parent=self)

    def export_xlsx(self):
        try:
            data=self._export_data()
            filename=filedialog.asksaveasfilename(parent=self,title='Export Expense Ledger to Excel',
                defaultextension='.xlsx',filetypes=[('Excel workbook','*.xlsx')],
                initialdir=last_export_directory(),initialfile=expense_report_filename(data,'.xlsx'))
            if not filename:return
            created=create_expense_xlsx(data,filename)
            remember_export_directory(created)
            messagebox.showinfo('Excel report exported',
                f'{data["count"]} matching expenses exported.\n\n'+str(created),parent=self)
        except (OSError,ValueError,RuntimeError,sqlite3.Error) as exc:
            messagebox.showerror('Excel report not created',str(exc),parent=self)

    def refresh(self):
        try:
            self._refresh_categories()
            self._refresh_owners()
            params=self._current_filter_params()
            filtered=expense_summary(self.app.conn,**params)
            alltime=expense_summary(self.app.conn)
            history=expense_history(self.app.conn,**params)
            totals=category_totals(self.app.conn)
            for item in self.table.get_children():self.table.delete(item)
            for row in history:
                self.table.insert('','end',iid=row['id'],values=(row['expense_date'],row['category_name'],
                    row['description'],format_pkr(row['amount_paisa']),row['payment_method'],
                    row['owner_label'],row['remarks']))
            self.totals.set('Filtered: '+format_pkr(filtered['total_paisa'])+
                f" ({filtered['count']} entries)     |     All-time expenses (all owners): "+format_pkr(alltime['total_paisa']))
            self.category_totals_var.set('    |    '.join(f"{r['category_name']}: {format_pkr(r['total_paisa'])}" for r in totals) or 'No expense records yet.')
            self._applied_filter_params=dict(params)
            self._applied_filter_summary=(int(filtered['count']),int(filtered['total_paisa']))
        except (sqlite3.Error,ValueError) as exc:
            self.totals.set('Expense ledger requires review: '+str(exc))
