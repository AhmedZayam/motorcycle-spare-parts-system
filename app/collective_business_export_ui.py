"""Small integration with the existing password-protected Data Management tab."""
from __future__ import annotations

import os
from tkinter import ttk
from . import shop_dialogs as messagebox
from . import shop_dialogs as simpledialog

from .collective_business_export import default_export_folder, export_business_data
from .collective_data_management import database_path


def add_business_export_panel(tab):
    frame = ttk.LabelFrame(tab.content, text="Transfer data to a newer version", padding=10)
    frame.pack(fill="x", pady=(0, 12))
    ttk.Label(frame, text="Export the complete business database to a password-protected migration file. "
              "This does not delete or change your existing records. Export again immediately before moving to a newer version.",
              wraplength=850).pack(anchor="w")
    try:
        location = str(default_export_folder() / "MSPS_Business_Data.mspsx")
    except Exception:
        location = "%LOCALAPPDATA%\\MSPS\\DataTransfer\\MSPS_Business_Data.mspsx"
    ttk.Label(frame, text=location, wraplength=850).pack(anchor="w", pady=(6, 6))
    actions = ttk.Frame(frame)
    actions.pack(anchor="w")
    ttk.Button(actions, text="Export Complete Business Data", command=lambda: _export(tab), style="Accent.TButton").pack(side="left", padx=(0, 8))
    ttk.Button(actions, text="Open Export Folder", command=lambda: _open_folder(tab)).pack(side="left")
    ttk.Label(frame, text="Keep the separate export password safe. External files (such as a custom logo or previously generated PDFs) are not included.", wraplength=850).pack(anchor="w", pady=(6, 0))


def _open_folder(tab):
    if not tab.unlocked:
        return
    try:
        folder = default_export_folder()
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(str(folder))
    except Exception as exc:
        messagebox.showerror("Export folder unavailable", str(exc), parent=tab)


def _export(tab):
    if not tab.unlocked or not tab._password_ok("Authorize Business Data Export"):
        return
    password = simpledialog.askstring("Protect export", "Create a separate export password (at least 12 characters).\nKeep it safe: it is required to import your data in a future version.", show="*", parent=tab)
    if password is None:
        return
    if len(password) < 12 or len(password) > 1024 or not password.strip():
        messagebox.showerror("Invalid export password", "Use 12 to 1024 characters.", parent=tab)
        return
    confirm = simpledialog.askstring("Confirm export password", "Re-enter the separate export password:", show="*", parent=tab)
    if confirm is None:
        return
    if confirm != password:
        messagebox.showerror("Passwords do not match", "No export was created.", parent=tab)
        return
    if tab.app.conn.in_transaction:
        messagebox.showerror("Pending changes", "Finish or cancel the current transaction before exporting.", parent=tab)
        return
    try:
        path, manifest = export_business_data(database_path(tab.app.conn), password)
    except Exception as exc:
        messagebox.showerror("Data export stopped", str(exc) + "\n\nNo live business records were modified.", parent=tab)
        return
    messagebox.showinfo("Business data exported and verified", f"File: {path}\n\nSchema: {manifest['database_schema']}\nTables: {len(manifest['table_counts'])}\nExported (UTC): {manifest['exported_at_utc']}\n\nKeep the export password and make a separate copy of the encrypted file. Re-export immediately before changing versions.", parent=tab)
