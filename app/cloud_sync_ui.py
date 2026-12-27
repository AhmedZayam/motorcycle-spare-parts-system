"""Simple, nonblocking synchronization status for the shop operator."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import ttk,messagebox

from .db import connect
from .cloud_sync import sync_configuration, sync_once, status, SyncError


class CloudSyncTab(ttk.Frame):
    def __init__(self,master,app):
        super().__init__(master,padding=16)
        self.app=app
        self.db_path=Path(app.conn.execute('PRAGMA database_list').fetchone()[2])
        self.pending=tk.StringVar(value='—')
        self.synced=tk.StringVar(value='—')
        self.last=tk.StringVar(value='Never')
        self.state=tk.StringVar(value='Not connected')
        self.message=tk.StringVar(value='')
        self._running=False
        self._results=queue.Queue(maxsize=1)
        self._poll_job=None
        ttk.Label(self,text='Cloud Sync Status',style='Page.TLabel').pack(anchor='w',pady=(0,8))
        ttk.Label(self,text='The shop keeps working offline. Remote investor accounts are a separate, upcoming feature.',
                  wraplength=780).pack(anchor='w',pady=(0,12))
        panel=ttk.LabelFrame(self,text='Synchronization overview',padding=13)
        panel.pack(fill='x',pady=(0,10))
        for caption,var in [('Connection',self.state),('Waiting events',self.pending),
                            ('Synced events',self.synced),('Last successful upload',self.last)]:
            line=ttk.Frame(panel);line.pack(fill='x',pady=3)
            ttk.Label(line,text=caption+':',width=28).pack(side='left')
            ttk.Label(line,textvariable=var).pack(side='left')
        ttk.Label(panel,textvariable=self.message,foreground='#6A4B18',wraplength=780).pack(anchor='w',pady=(10,0))
        controls=ttk.Frame(self);controls.pack(fill='x',pady=(0,14))
        self.sync_btn=ttk.Button(controls,text='Sync now',style='Accent.TButton',command=self.sync_now)
        self.sync_btn.pack(side='left',padx=(0,8))
        ttk.Button(controls,text='Refresh status',command=self.refresh).pack(side='left')
        desc=ttk.LabelFrame(self,text='What is sent?',padding=12)
        desc.pack(fill='x',pady=6)
        ttk.Label(desc,text='Only investor-specific stock quantities and values, sales, gross profit after actual purchase cost, purchase totals, attributable invoice balances, and collective factory figures. No passwords, addresses, phone numbers, full database or raw event payloads are uploaded.',wraplength=760).pack(anchor='w',pady=(2,10))
        ttk.Label(desc,text='Cloud setup is controlled by the shop owner or developer. A secure HTTPS endpoint and secret sync token are required. Unconfigured installations never upload data.',wraplength=760).pack(anchor='w')
        ttk.Label(self,text='Automatic check every 5 minutes while the app is open. A failed upload retries later. The shop remains fully usable without internet.',wraplength=760).pack(anchor='w',pady=(10,0))
        self.refresh()

    def refresh(self):
        try:
            data=status(self.app.conn)
            self.pending.set(f"{data['pending']} pending + {data['failed']} retrying")
            self.synced.set(str(data['synced']))
            self.last.set(data['last_successful_sync_at'] or 'Never')
            try:
                config=sync_configuration()
                self.state.set('Ready to sync' if config else 'Not connected (setup needed)')
            except SyncError as exc:
                self.state.set('Configuration incomplete')
                self.message.set(str(exc))
            else:
                if not self._running:
                    self.message.set((data['last_error'] or '')[:220] if data['sync_status']=='FAILED' else
                                    ('Cloud investor portal is not deployed yet.' if config else
                                     'Set up a cloud endpoint before enabling uploads.'))
        except Exception as exc:
            self.message.set('Status unavailable: '+str(exc)[:200])

    def sync_now(self, *, silent=False):
        if self._running:return False
        try:
            config=sync_configuration()
            if not config:
                if not silent:
                    messagebox.showinfo('Cloud not connected',
                        'Cloud hosting and an upload token must be configured first. Your local shop still works normally.',parent=self)
                self.refresh()
                return False
        except SyncError as exc:
            if not silent:messagebox.showerror('Cloud setup',str(exc),parent=self)
            self.refresh();return False
        self._running=True
        self.sync_btn.configure(state='disabled')
        self.state.set('Uploading…')
        self.message.set('The shop remains usable during this upload.')
        db_path=self.db_path
        url,token=config
        def worker():
            try:
                with closing(connect(db_path)) as conn:
                    result=sync_once(conn,url=url,token=token)
                self._results.put(('ok',result))
            except Exception as exc:
                self._results.put(('error',str(exc)[:250]))
        threading.Thread(target=worker,daemon=True,name='shop_cloud_sync').start()
        self._poll_job=self.after(200,self._poll)
        return True

    def _poll(self):
        try:
            kind,data=self._results.get_nowait()
        except queue.Empty:
            if self.winfo_exists():self._poll_job=self.after(200,self._poll)
            return
        self._poll_job=None
        self._running=False
        self.sync_btn.configure(state='normal')
        self.refresh()
        if kind=='ok':
            self.message.set(f"Upload acknowledged: {data['uploaded_events']} event(s), {data['investor_count']} investor snapshot(s).")
        else:
            self.message.set('Sync failed: '+data+'. Shop data remains local and unchanged.')

    def cancel_poll(self):
        if self._poll_job is not None:
            try:self.after_cancel(self._poll_job)
            except tk.TclError:pass
            self._poll_job=None
