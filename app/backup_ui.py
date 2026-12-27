"""Simple shop-facing encrypted backups/recovery. Keep operators away from SQL details."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog
from pathlib import Path

from .backup_service import BackupManager, BackupError


class BackupsTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master,padding=14)
        self.app=app
        self.manager=BackupManager(Path(app.conn.execute("PRAGMA database_list").fetchone()[2]))
        self.paths={}
        ttk.Label(self,text='Backup & Recovery',style='Page.TLabel').pack(anchor='w',pady=(0,6))
        ttk.Label(self,text='Protect your shop records. Backups are encrypted and verified before saving.',
                  wraplength=760).pack(anchor='w',pady=(0,10))
        self.status=tk.StringVar()
        ttk.Label(self,textvariable=self.status,foreground='#195A91',wraplength=850).pack(anchor='w',pady=(0,12))
        section=ttk.LabelFrame(self,text='1. Secure your backups',padding=12)
        section.pack(fill='x',pady=(0,10))
        ttk.Label(section,text='Set up once. Save your recovery code OFF this laptop; you will need it if the laptop is lost.',
                  wraplength=760).pack(anchor='w',pady=(0,6))
        keys=ttk.Frame(section);keys.pack(fill='x')
        self.setup_button=ttk.Button(keys,text='Set up secure backups',command=self.setup_key,style='Accent.TButton')
        self.setup_button.pack(side='left',padx=(0,8))
        self.reveal_button=ttk.Button(keys,text='Show recovery code',command=self.reveal_key)
        self.reveal_button.pack(side='left')
        actions=ttk.LabelFrame(self,text='2. Create a backup',padding=12)
        actions.pack(fill='x',pady=(0,10))
        row=ttk.Frame(actions);row.pack(fill='x')
        ttk.Button(row,text='Backup now',command=self.backup_now,style='Accent.TButton').pack(side='left',padx=(0,8))
        ttk.Button(row,text='Save to USB / another folder',command=self.external_backup).pack(side='left',padx=(0,8))
        ttk.Button(row,text='Set daily extra copy folder',command=self.choose_secondary).pack(side='left',padx=(0,8))
        ttk.Label(actions,text='Automatic encrypted local backup: once a day when this application is open. '
                  'Optional extra copy: USB, external drive or a synced folder (if available).',
                  wraplength=800,foreground='#44596C').pack(anchor='w',pady=(7,0))
        listing=ttk.LabelFrame(self,text='3. Backup history — select Verify to check a backup',padding=10)
        listing.pack(fill='both',expand=True)
        rows=ttk.Frame(listing);rows.pack(fill='x',pady=(0,7))
        ttk.Button(rows,text='Refresh list',command=self.refresh).pack(side='left',padx=(0,8))
        ttk.Button(rows,text='Verify selected',command=self.verify_selected).pack(side='left',padx=(0,8))
        ttk.Button(rows,text='Restore selected',command=self.restore_selected).pack(side='left',padx=(0,8))
        ttk.Button(rows,text='Restore from USB / file',command=self.restore_external).pack(side='left')
        frame=ttk.Frame(listing);frame.pack(fill='both',expand=True)
        cols=(('created','Created',205),('kind','Type',160),('size','File size',100),('name','Backup file',420))
        self.tree=ttk.Treeview(frame,columns=[x[0] for x in cols],show='headings',height=12,selectmode='browse')
        for key,title,width in cols:
            self.tree.heading(key,text=title)
            self.tree.column(key,width=width,minwidth=90,stretch=False)
        vertical=ttk.Scrollbar(frame,orient='vertical',command=self.tree.yview)
        horizontal=ttk.Scrollbar(frame,orient='horizontal',command=self.tree.xview)
        self.tree.configure(yscrollcommand=vertical.set,xscrollcommand=horizontal.set)
        self.tree.grid(row=0,column=0,sticky='nsew')
        vertical.grid(row=0,column=1,sticky='ns')
        horizontal.grid(row=1,column=0,sticky='ew')
        frame.columnconfigure(0,weight=1);frame.rowconfigure(0,weight=1)
        ttk.Label(listing,text='Restore replaces CURRENT records with an older snapshot. '
                  'A safety backup is created first; the shop then closes and must be reopened.',
                  wraplength=800,foreground='#775B22').pack(anchor='w',pady=(9,0))
        self.refresh()

    def _recover_code_dialog(self, code: str):
        popup=tk.Toplevel(self)
        popup.title('Recovery code — save outside this laptop')
        popup.geometry('760x310')
        popup.minsize(510,270)
        popup.transient(self.winfo_toplevel())
        popup.grab_set()
        holder=ttk.Frame(popup,padding=16);holder.pack(fill='both',expand=True)
        ttk.Label(holder,text='Your private recovery code',font=('Segoe UI',15,'bold')).pack(anchor='w',pady=(0,10))
        ttk.Label(holder,text='Write or print this code and keep it in a safe location away from the shop laptop. '
                  'You will need it to restore an encrypted backup on another computer.',
                  wraplength=695).pack(anchor='w',pady=(0,12))
        code_text=tk.Text(holder,height=3,wrap='word',font=('Consolas',12,'bold'))
        code_text.insert('1.0',code)
        code_text.configure(state='disabled')
        code_text.pack(fill='x')
        ttk.Button(holder,text='Copy recovery code',command=lambda: self._copy(code)).pack(anchor='w',pady=(9,5))
        saved=tk.BooleanVar(value=False)
        ttk.Checkbutton(holder,text='I saved the recovery code in a safe place OFF this laptop',variable=saved).pack(anchor='w')
        def close():
            if not saved.get():
                messagebox.showwarning('Save your recovery code',
                                       'Please save the code somewhere else and tick the confirmation.',parent=popup)
                return
            popup.destroy()
        ttk.Button(holder,text='Done',command=close,style='Accent.TButton').pack(anchor='e')
        popup.protocol('WM_DELETE_WINDOW',close)
        popup.wait_window()

    def _copy(self, text):
        self.clipboard_clear();self.clipboard_append(text)
        self.status.set('Recovery code copied. Store it OFF this laptop.')

    def setup_key(self):
        try:
            code=self.manager.setup()
        except (BackupError,OSError) as exc:
            messagebox.showerror('Backup setup failed',str(exc),parent=self)
            return
        self._recover_code_dialog(code)
        self.refresh()
        messagebox.showinfo('Backups enabled','Secure local backups are enabled. Keep the recovery code safely.',parent=self)
        # First daily backup starts immediately; future days are checked on open.
        self.app.check_daily_backup()

    def reveal_key(self):
        try:
            self._recover_code_dialog(self.manager.show_recovery_code())
        except (BackupError,OSError) as exc:
            messagebox.showerror('Cannot show recovery code',str(exc),parent=self)

    def backup_now(self):
        self._backup_to(None)

    def external_backup(self):
        folder=filedialog.askdirectory(title='Choose USB, external drive or backup folder',parent=self)
        if folder:
            self._backup_to(Path(folder))

    def _backup_to(self,folder):
        try:
            path=self.manager.create_backup(folder=folder)
            messagebox.showinfo('Backup complete',f'Encrypted backup saved and verified:\n{path}',parent=self)
        except (BackupError,OSError) as exc:
            messagebox.showerror('Backup failed',str(exc),parent=self)
        self.refresh()

    def choose_secondary(self):
        choice=messagebox.askyesnocancel('Daily extra copy',
              'Yes: select an additional folder (USB, external drive or synced folder).\n'
              'No: disable the extra copy and keep automatic local backups only.\n'
              'Cancel: no change.',parent=self)
        if choice is None:
            return
        if choice:
            folder=filedialog.askdirectory(title='Choose daily extra backup folder',parent=self)
            if not folder:
                return
            new=Path(folder)
        else:
            new=None
        try:
            self.manager.set_secondary_directory(new)
            self.refresh()
        except (BackupError,OSError) as exc:
            messagebox.showerror('Backup folder not saved',str(exc),parent=self)

    def refresh(self):
        self.setup_button.configure(state='disabled' if self.manager.is_setup() else 'normal')
        self.reveal_button.configure(state='normal' if self.manager.is_setup() else 'disabled')
        loc=self.manager.secondary_directory()
        self.status.set(('Secure backups are ON' if self.manager.is_setup() else 'Backup protection is not set up')+
              f'  |  Daily extra copy: {loc if loc else "off"}')
        self.paths.clear()
        for item in self.tree.get_children(): self.tree.delete(item)
        for idx,entry in enumerate(self.manager.list_local_backups()):
            iid=str(idx)
            self.paths[iid]=entry.path
            self.tree.insert('', 'end', iid=iid,values=(entry.created,entry.kind,
                           f'{entry.size_bytes/1024:,.1f} KB',entry.path.name))

    def _chosen(self):
        chosen=self.tree.selection()
        if not chosen:
            messagebox.showinfo('Choose a backup','Select a backup in the list first.',parent=self)
            return None
        return self.paths.get(chosen[0])

    def verify_selected(self):
        path=self._chosen()
        if path is None:return
        self._verify(path)

    def _verify(self,path):
        try:
            details=self.manager.verify(path)
            messagebox.showinfo('Backup verified',f'Backup is valid and readable.\n'
                    f'Created: {details["created"]}\nDatabase version: {details["schema"]}',parent=self)
        except BackupError as exc:
            messagebox.showerror('Backup could not be verified',str(exc),parent=self)

    def restore_selected(self):
        path=self._chosen()
        if path is not None:self._restore(path)

    def restore_external(self):
        chosen=filedialog.askopenfilename(title='Choose encrypted shop backup',parent=self,
                        filetypes=[('Motorcycle Spare Parts Backup','*.msbk'),('All files','*.*')])
        if chosen:
            self._restore(Path(chosen))

    def _restore(self,path):
        # The recovery code is needed when archives were made under another Windows login.
        code = None
        try:
            self.manager.verify(path)
        except BackupError as problem:
            if 'incorrect recovery code or damaged file' not in str(problem).lower() and \
               'local backup key' not in str(problem).lower() and \
               'could not unlock' not in str(problem).lower():
                messagebox.showerror('Backup verification failed',str(problem),parent=self)
                return
            code=simpledialog.askstring('Recovery code required',
                   'Enter the recovery code saved when this backup was created:',parent=self)
            if not code:
                return
            try:
                self.manager.verify(path, recovery_code=code)
            except BackupError as exc:
                messagebox.showerror('Backup cannot be opened',str(exc),parent=self)
                return
        if not messagebox.askyesno('IMPORTANT — Replace current data?',
                'Restoring an old backup replaces ALL current business records with the saved version.\n'
                'A safety backup of current records will be created automatically first.\n\n'
                f'Selected backup: {path.name}\n\nContinue?',icon='warning',parent=self):
            return
        if simpledialog.askstring('Confirm restoration','Type RESTORE to confirm:',parent=self) != 'RESTORE':
            messagebox.showinfo('Restore cancelled','No records were changed.',parent=self)
            return
        # There must be no open application SQLite connection at file replacement time.
        # The process intentionally exits after success OR failure: reopen the shop.
        if getattr(self.app, '_backup_running', False):
            messagebox.showwarning('Backup in progress',
                'A daily backup is still being verified. Wait until it finishes and try restoring again.',
                parent=self)
            return
        self.app.conn.close()
        try:
            safety=self.manager.restore_offline(path,recovery_code=code)
        except (BackupError,OSError) as exc:
            messagebox.showerror('Restoration stopped',str(exc)+'\n\nClose and reopen the shop application.',parent=self)
        else:
            messagebox.showinfo('Restoration successful',
                'The selected encrypted backup has been restored.\n'
                f'Safety backup of prior records:\n{safety}\n\n'
                'The shop will close. Reopen it to continue.',parent=self)
        finally:
            self.app.shutdown()
