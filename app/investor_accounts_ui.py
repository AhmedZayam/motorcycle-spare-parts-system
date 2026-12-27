"""Simple shop-only cloud investor account management (Phase 4.2)."""
from __future__ import annotations
from contextlib import closing
from pathlib import Path
import queue
import secrets
import threading
import tkinter as tk
from tkinter import ttk,messagebox

from .db import connect
from .investor_account_client import account_operation, admin_config, InvestorAccountClientError


class InvestorAccountsTab(ttk.Frame):
    def __init__(self,master,app):
        super().__init__(master,padding=16)
        self.app=app
        self.db_path=Path(app.conn.execute('PRAGMA database_list').fetchone()[2])
        self.owners={}
        self.pending=False
        self._results=queue.Queue(maxsize=1)
        self._poll_job=None
        self.notice=tk.StringVar(value='')
        ttk.Label(self,text='Investor Accounts',style='Page.TLabel').pack(anchor='w',pady=(0,6))
        ttk.Label(self,text='Give each investor read-only access to their own information. Shop sales and stock remain on this laptop.',
                  wraplength=800).pack(anchor='w',pady=(0,12))
        wrapper=ttk.LabelFrame(self,text='Create or manage investor access',padding=12)
        wrapper.pack(fill='x',pady=5)
        ttk.Label(wrapper,text='Investor').pack(anchor='w')
        self.owner=ttk.Combobox(wrapper,state='readonly',width=44)
        self.owner.pack(fill='x',pady=(2,8))
        ttk.Label(wrapper,text='Login username (only needed for a new account)').pack(anchor='w')
        self.username=ttk.Entry(wrapper,width=45)
        self.username.pack(fill='x',pady=(2,10))
        buttons=ttk.Frame(wrapper);buttons.pack(fill='x')
        self.buttons=[]
        for label,kind in [('Create account','create'),('Reset password','reset'),
                           ('Activate','activate'),('Deactivate','deactivate')]:
            button=ttk.Button(buttons,text=label,command=lambda k=kind:self.action(k))
            button.pack(side='left',padx=(0,6),pady=3)
            self.buttons.append(button)
        ttk.Label(wrapper,text='New and reset passwords are generated securely and shown once. They are never saved in shop.db.',
                  wraplength=760).pack(anchor='w',pady=(9,0))
        ttk.Label(self,textvariable=self.notice,foreground='#35556C',wraplength=800).pack(anchor='w',pady=(7,9))
        history=ttk.LabelFrame(self,text='Accounts on connected server',padding=10)
        history.pack(fill='both',expand=True,pady=5)
        ttk.Button(history,text='Refresh account list',command=self.refresh_accounts).pack(anchor='w',pady=(0,7))
        table_outer=ttk.Frame(history);table_outer.pack(fill='both',expand=True)
        self.table=ttk.Treeview(table_outer,columns=('investor','username','state'),show='headings',height=8)
        for key,label,width in [('investor','Investor',260),('username','Username',200),('state','Access',120)]:
            self.table.heading(key,text=label)
            self.table.column(key,width=width,stretch=True)
        scroll_x=ttk.Scrollbar(table_outer,orient='horizontal',command=self.table.xview)
        scroll_y=ttk.Scrollbar(table_outer,orient='vertical',command=self.table.yview)
        self.table.configure(xscrollcommand=scroll_x.set,yscrollcommand=scroll_y.set)
        self.table.grid(row=0,column=0,sticky='nsew')
        scroll_y.grid(row=0,column=1,sticky='ns')
        scroll_x.grid(row=1,column=0,sticky='ew')
        table_outer.columnconfigure(0,weight=1)
        table_outer.rowconfigure(0,weight=1)
        self.table.bind('<<TreeviewSelect>>',self.pick_account)
        ttk.Label(self,text='Accounts are available only after a trusted HTTPS cloud server is configured. Localhost is for development testing only.',
                  wraplength=780).pack(anchor='w',pady=(8,0))
        self.refresh()

    def refresh(self):
        selected=self.owner.get()
        self.owners={}
        for r in self.app.conn.execute('SELECT id,investor_code,full_name,is_active FROM investors ORDER BY investor_code'):
            label=f"{r['investor_code']} — {r['full_name']}"+(' (inactive)' if not r['is_active'] else '')
            self.owners[label]=r['id']
        self.owner['values']=list(self.owners)
        if selected in self.owners:self.owner.set(selected)
        elif self.owners:self.owner.current(0)
        else:self.owner.set('')
        try:admin_config()
        except InvestorAccountClientError:
            self.notice.set('Not connected. No investor account data leaves this computer until cloud hosting is configured.')
        else:
            if not self.pending:self.notice.set('Connected. Use Refresh account list to see current access.')

    def _selected(self):
        return self.owners.get(self.owner.get())

    def refresh_accounts(self):
        self._start('list')

    def action(self,kind):
        if not self._selected():
            messagebox.showerror('Choose investor','Select an investor first.',parent=self);return
        if kind=='create' and not self.username.get().strip():
            messagebox.showerror('Username needed','Enter a username for this investor.',parent=self);return
        label={'create':'Create account','reset':'Reset password','activate':'Activate account','deactivate':'Deactivate account'}[kind]
        if not messagebox.askyesno(label,f'{label} for {self.owner.get()}?',parent=self):return
        self._start(kind)

    def _start(self,kind):
        if self.pending:return
        try:admin_config()
        except InvestorAccountClientError as exc:
            self.notice.set(str(exc));return
        self.pending=True
        for b in self.buttons:b.configure(state='disabled')
        self.notice.set('Contacting account server… The shop stays usable.')
        ident=self._selected();username=self.username.get().strip()
        password=secrets.token_urlsafe(20) if kind in ('create','reset') else None
        db=self.db_path
        def worker():
            try:
                with closing(connect(db)) as conn:
                    result=account_operation(conn,kind,investor_id=ident,username=username,password=password)
                self._results.put(('ok',kind,result,password))
            except Exception as exc:
                self._results.put(('error',kind,str(exc)[:190],None))
        threading.Thread(target=worker,daemon=True,name='investor_accounts_admin').start()
        self._poll_job=self.after(200,self._poll)

    def _poll(self):
        try:state,kind,response,password=self._results.get_nowait()
        except queue.Empty:
            if self.winfo_exists():self._poll_job=self.after(200,self._poll)
            return
        self._poll_job=None
        self.pending=False
        for b in self.buttons:b.configure(state='normal')
        if state=='error':
            self.notice.set(response)
        elif kind=='list':
            self.table.delete(*self.table.get_children())
            owners={v:k for k,v in self.owners.items()}
            for acct in response.get('accounts',[]):
                self.table.insert('',tk.END,iid=acct['investor_id'],values=(
                    owners.get(acct['investor_id'],'Unknown investor'),acct['username'],
                    'Active' if acct['is_active'] else 'Disabled'))
            self.notice.set(f"{len(response.get('accounts',[]))} investor account(s) on the connected server.")
        elif kind in ('create','reset'):
            self.notice.set('Password generated. Share it privately with the investor; it will not be stored locally.')
            self._show_one_time(password)
            self.refresh_accounts()
        else:
            self.notice.set('Account access updated on the server.')
            self.refresh_accounts()

    def _show_one_time(self,password):
        win=tk.Toplevel(self)
        win.title('One-time investor password')
        win.transient(self.winfo_toplevel())
        win.grab_set()
        win.geometry('530x230')
        frm=ttk.Frame(win,padding=16);frm.pack(fill='both',expand=True)
        ttk.Label(frm,text='Copy this password now. It will not be shown again.',wraplength=470).pack(anchor='w')
        field=ttk.Entry(frm,font=('Consolas',13),width=45)
        field.insert(0,password);field.configure(state='readonly')
        field.pack(fill='x',pady=12)
        ttk.Label(frm,text='Share privately. The investor must change it after login.',wraplength=470).pack(anchor='w')
        row=ttk.Frame(frm);row.pack(anchor='e',pady=14)
        def copy():
            win.clipboard_clear();win.clipboard_append(password)
            messagebox.showinfo('Copied','Password copied. Clear the clipboard after sharing.',parent=win)
        ttk.Button(row,text='Copy password',command=copy).pack(side='left',padx=6)
        ttk.Button(row,text='I have saved it',command=win.destroy).pack(side='left')
        win.protocol('WM_DELETE_WINDOW',win.destroy)

    def pick_account(self,_event=None):
        selection=self.table.selection()
        if not selection:return
        ident=selection[0]
        for label,value in self.owners.items():
            if value==ident:self.owner.set(label);break
        self.username.delete(0,tk.END)
        self.username.insert(0,self.table.item(ident,'values')[1])

    def cancel_poll(self):
        if self._poll_job is not None:
            try:self.after_cancel(self._poll_job)
            except tk.TclError:pass
            self._poll_job=None
