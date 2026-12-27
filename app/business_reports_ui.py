"""Scrollable shop Reports tab, SRS 19: unified read-only preview and print/export."""
from __future__ import annotations

import os
import sqlite3
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from .business_reports import (REPORTS, FILTERS, build_report, selector_lists)
from .business_report_exports import export_pdf as save_pdf, export_xlsx as save_xlsx, _display
from .date_picker import DatePickerField, preset_bounds
from .report_export_preferences import (
    last_export_directory, remember_export_directory, business_report_filename,
)
from .expense_ownership_schema import EXPENSE_SCOPE_COLLECTIVE


FIELDS = (('investor_id','Investor'),('product_id','Product'),('model_id','Motorcycle model'),
          ('customer_id','Customer'),('supplier_id','Factory / supplier'))


class BusinessReportsTab(ttk.Frame):
    """Only SELECTs from the database; export snapshots are complete (not page-limited)."""
    def __init__(self, master, app):
        super().__init__(master,padding=12)
        self.app=app
        self.current_report=None
        self._key_by_label={v:k for k,v in REPORTS.items()}
        self._lists={}
        self._choices={}
        ttk.Label(self,text='Business Reports',style='Page.TLabel').pack(anchor='w',pady=(0,5))
        ttk.Label(self,text='Read-only reports from existing records. Print PDF or export Excel with all matching rows.').pack(anchor='w',pady=(0,8))
        filters=ttk.LabelFrame(self,text='Report selection and filters',padding=10)
        filters.pack(fill='x',pady=(0,10))
        ttk.Label(filters,text='Report type').grid(row=0,column=0,sticky='w',padx=4)
        self.report_choice=ttk.Combobox(filters,state='readonly',values=tuple(REPORTS.values()),width=43)
        self.report_choice.grid(row=1,column=0,columnspan=3,sticky='ew',padx=4,pady=(0,6))
        self.report_choice.set(REPORTS['sales'])
        self.report_choice.bind('<<ComboboxSelected>>',self._report_changed)
        ttk.Label(filters,text='Quick dates').grid(row=0,column=3,sticky='w',padx=4)
        self.quick=ttk.Combobox(filters,state='readonly',width=19,
                                values=('All dates','Today','This Week','This Month','Custom dates'))
        self.quick.set('All dates')
        self.quick.grid(row=1,column=3,sticky='ew',padx=4,pady=(0,6))
        self.quick.bind('<<ComboboxSelected>>',self._quick_changed)
        ttk.Label(filters,text='From date').grid(row=2,column=0,sticky='w',padx=4)
        self.start=DatePickerField(filters,width=14,on_select=self._date_changed)
        self.start.grid(row=3,column=0,columnspan=2,sticky='ew',padx=4,pady=(0,8))
        ttk.Label(filters,text='To date').grid(row=2,column=2,sticky='w',padx=4)
        self.end=DatePickerField(filters,width=14,on_select=self._date_changed)
        self.end.grid(row=3,column=2,columnspan=2,sticky='ew',padx=4,pady=(0,8))
        self.fields={};self.field_labels={}
        for index,(key,label) in enumerate(FIELDS):
            r,c=divmod(index,3)
            field_label=ttk.Label(filters,text=label)
            field_label.grid(row=4+r*2,column=c,sticky='w',padx=4)
            combo=ttk.Combobox(filters,state='readonly',width=25)
            combo.grid(row=5+r*2,column=c,sticky='ew',padx=4,pady=(0,6))
            self.fields[key]=combo;self.field_labels[key]=field_label
        for i in range(4):filters.columnconfigure(i,weight=1)
        controls=ttk.Frame(filters)
        controls.grid(row=9,column=0,columnspan=4,sticky='w',pady=(8,0))
        ttk.Button(controls,text='Generate / Refresh',style='Accent.TButton',command=self.refresh).pack(side='left',padx=(0,8))
        ttk.Button(controls,text='Clear all filters',command=self.clear_filters).pack(side='left',padx=(0,8))
        ttk.Button(controls,text='Print / Save PDF',command=self.export_pdf).pack(side='left',padx=(0,8))
        ttk.Button(controls,text='Export Excel (.xlsx)',command=self.export_xlsx).pack(side='left')
        self.status_var=tk.StringVar(value='Select a report and click Generate / Refresh.')
        ttk.Label(self,textvariable=self.status_var,font=('Segoe UI',10,'bold')).pack(anchor='w',pady=(0,6))
        self.note_var=tk.StringVar(value='')
        ttk.Label(self,textvariable=self.note_var,wraplength=1000,justify='left').pack(anchor='w',pady=(0,9))
        view=ttk.Frame(self)
        view.pack(fill='both',expand=True)
        self.tree=ttk.Treeview(view,show='headings',height=16,selectmode='browse')
        y=ttk.Scrollbar(view,orient='vertical',command=self.tree.yview)
        x=ttk.Scrollbar(view,orient='horizontal',command=self.tree.xview)
        self.tree.configure(yscrollcommand=y.set,xscrollcommand=x.set)
        self.tree.grid(row=0,column=0,sticky='nsew');y.grid(row=0,column=1,sticky='ns');x.grid(row=1,column=0,sticky='ew')
        view.rowconfigure(0,weight=1);view.columnconfigure(0,weight=1)
        self._load_selectors()
        self._report_changed()

    def _load_selectors(self):
        data=selector_lists(self.app.conn)
        report_key=self._key_by_label.get(self.report_choice.get(),'sales')
        for key,combo in self.fields.items():
            selected=self._choices.get(key,{}).get(combo.get())
            choices={'All':None}
            if report_key == 'expenses' and key == 'investor_id':
                choices['Collective']=EXPENSE_SCOPE_COLLECTIVE
            for row in data[key]:
                label=f"{row['label']}  [{row['id'][:8]}]"
                choices[label]=row['id']
            self._choices[key]=choices
            combo['values']=list(choices)
            combo.set(next((label for label,ident in choices.items() if selected is not None and ident==selected),'All'))

    def _report_changed(self,_event=None):
        key=self._key_by_label.get(self.report_choice.get(),'sales')
        active=FILTERS[key]
        self.field_labels['investor_id'].configure(text='Expense owner' if key=='expenses' else 'Investor')
        for field,combo in self.fields.items():
            combo.configure(state='readonly' if field in active else 'disabled')
            if field not in active:
                combo.set('All')
        state='normal' if 'date' in active else 'disabled'
        self.quick.configure(state='readonly' if 'date' in active else 'disabled')
        self.start.entry.configure(state=state)
        self.end.entry.configure(state=state)
        self.start.button.configure(state=state)
        self.end.button.configure(state=state)
        if 'date' not in active:
            self.quick.set('All dates')
            for field in (self.start,self.end):
                field.entry.configure(state='normal');field.delete(0,'end');field.entry.configure(state='disabled')
        self.current_report=None
        self.refresh()

    def _date_changed(self):
        self.quick.set('Custom dates')
        self.refresh()

    def _quick_changed(self,_event=None):
        label=self.quick.get()
        if label=='Custom dates':return
        low,high=preset_bounds(label)
        for field,picked in ((self.start,low),(self.end,high)):
            field.delete(0,'end')
            if picked:field.insert(0,picked.isoformat())
        self.refresh()

    def clear_filters(self):
        for field in (self.start,self.end):
            field.entry.configure(state='normal')
            field.delete(0,'end')
        for combo in self.fields.values():combo.set('All')
        self.quick.set('All dates')
        self._report_changed()

    def _params(self):
        key=self._key_by_label[self.report_choice.get()]
        args={'date_from':self.start.get().strip(),'date_to':self.end.get().strip()}
        for name,combo in self.fields.items():
            args[name]=self._choices[name].get(combo.get())
        return key,args

    def _build(self):
        key,args=self._params()
        return build_report(self.app.conn,key,**args)

    def refresh(self):
        try:
            self._load_selectors()
            report=self._build()
            self.current_report=report
            columns=[col.key for col in report.columns]
            self.tree.configure(columns=columns)
            for col in report.columns:
                self.tree.heading(col.key,text=col.title)
                self.tree.column(col.key,width=155 if col.kind=='text' else 130, minwidth=100,
                                 stretch=False, anchor='e' if col.kind in ('money','qty','count') else 'w')
            for item in self.tree.get_children():self.tree.delete(item)
            for n,row in enumerate(report.rows[:500]):
                self.tree.insert('','end',iid=str(n),values=[_display(row.get(c.key),c.kind) for c in report.columns])
            summary='   |   '.join(f'{col.title}: {_display(report.totals[col.key],col.kind)}'
                                   for col in report.columns if col.key in report.totals and col.kind=='money')
            self.status_var.set(f'{report.title}  |  {len(report.rows)} matching rows'
                                + ('  |  Preview first 500; exports include all' if len(report.rows)>500 else ''))
            self.note_var.set(report.note + ('\nFILTERED TOTALS: '+summary if summary else ''))
        except (ValueError,sqlite3.Error) as exc:
            self.current_report=None
            self.status_var.set('Report could not be generated: '+str(exc))
            messagebox.showerror('Report error',str(exc),parent=self)

    def _report_for_export(self):
        # Re-read the current filters, not an older cached preview.
        self._load_selectors()
        return self._build()

    def export_pdf(self):
        try:
            report=self._report_for_export()
            path=filedialog.asksaveasfilename(parent=self,title='Save printable business report',
                defaultextension='.pdf',filetypes=[('PDF document','*.pdf')],
                initialdir=last_export_directory(),
                initialfile=business_report_filename(report,'.pdf'))
            if not path:return
            created=save_pdf(report,path)
            remember_export_directory(created)
            if hasattr(os,'startfile'):
                try:os.startfile(str(created))
                except OSError:pass
            messagebox.showinfo('PDF report saved',f'{len(report.rows)} entries exported.\nOpen the PDF and press Ctrl+P to print.\n\n{created}',parent=self)
        except (RuntimeError,ValueError,OSError,sqlite3.Error) as exc:
            messagebox.showerror('PDF export failed',str(exc),parent=self)

    def export_xlsx(self):
        try:
            report=self._report_for_export()
            path=filedialog.asksaveasfilename(parent=self,title='Export business report to Excel',
                defaultextension='.xlsx',filetypes=[('Excel workbook','*.xlsx')],
                initialdir=last_export_directory(),
                initialfile=business_report_filename(report,'.xlsx'))
            if not path:return
            created=save_xlsx(report,path)
            remember_export_directory(created)
            messagebox.showinfo('Excel report saved',f'{len(report.rows)} entries exported.\n\n{created}',parent=self)
        except (RuntimeError,ValueError,OSError,sqlite3.Error) as exc:
            messagebox.showerror('Excel export failed',str(exc),parent=self)
