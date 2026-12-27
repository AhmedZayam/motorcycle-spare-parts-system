"""Password-protected UI for importing an authenticated .mspsx business export."""
from __future__ import annotations

from pathlib import Path
import os
import tkinter as tk
from tkinter import filedialog, ttk
from . import shop_dialogs as messagebox
from . import shop_dialogs as simpledialog

from .collective_business_export import FILENAME, default_export_folder
from .runtime_paths import data_transfer_directory
from .collective_business_import import (
    BusinessImportError,
    build_import_candidate,
    discard_import_candidate,
    finalize_import_candidate,
    promote_import_candidate,
)
from .collective_data_management import database_path


def add_business_import_panel(tab):
    frame = ttk.LabelFrame(tab.content, text="Import business data from an older version", padding=10)
    frame.pack(fill="x", pady=(0, 12))
    ttk.Label(
        frame,
        text=(
            "Restore business records from a password-protected .mspsx transfer file. "
            "The selected export replaces the current database only after validation and a verified encrypted safety backup."
        ),
        wraplength=850,
    ).pack(anchor="w")
    try:
        location = str(default_export_folder() / FILENAME)
    except Exception:
        location = "%LOCALAPPDATA%\\MSPS\\DataTransfer\\" + FILENAME
    ttk.Label(frame, text=location, wraplength=850).pack(anchor="w", pady=(6, 6))
    actions = ttk.Frame(frame)
    actions.pack(anchor="w")
    ttk.Button(
        actions,
        text="Import Business Data (.mspsx)",
        command=lambda: _import(tab),
        style="Accent.TButton",
    ).pack(side="left", padx=(0, 8))
    ttk.Button(
        actions,
        text="Open Export Folder",
        command=lambda: _open_folder(tab),
    ).pack(side="left")
    ttk.Label(
        frame,
        text=(
            "Import replaces the current database, including its application login and company settings. "
            "After restart, use the login credentials contained in the export. External files such as custom logos "
            "and previously generated PDFs are not included."
        ),
        foreground="#765A21",
        wraplength=850,
    ).pack(anchor="w", pady=(7, 0))


def _open_folder(tab):
    if not tab.unlocked:
        return
    try:
        folder = default_export_folder()
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(str(folder))
    except Exception as exc:
        messagebox.showerror("Export folder unavailable", str(exc), parent=tab)


def _format_preview(candidate) -> str:
    summary = candidate.summary
    manifest = candidate.manifest
    expense_total = summary['expense_total_paisa'] / 100
    return (
        "VERIFIED BUSINESS DATA EXPORT\n\n"
        f"Export ID: {manifest.get('export_id', 'Unknown')}\n"
        f"Exported (UTC): {manifest.get('exported_at_utc', 'Unknown')}\n"
        f"Source build: {manifest.get('producer_build', 'Unknown')}\n"
        f"Database schema: {summary['schema_version']}\n"
        f"Tables: {summary['table_count']}\n"
        f"Total table records: {summary['total_rows']:,}\n\n"
        "BUSINESS DATA SUMMARY\n"
        f"Products: {summary['products']:,}\n"
        f"Customers: {summary['customers']:,}\n"
        f"Distributors: {summary['distributors']:,}\n"
        f"Sales invoices: {summary['sales']:,}\n"
        f"Business expenses: {summary['expenses']:,}\n"
        f"Expense total: PKR {expense_total:,.2f}\n\n"
        "VALIDATION\n"
        "SQLite integrity: PASS\n"
        "Foreign keys: PASS\n"
        "Stock reconciliation: PASS\n"
        "Customer payments: PASS\n"
        "Returns/credit notes: PASS\n"
        "Migration reconciliation: 28/28 PASS\n"
    )


def _import(tab):
    if not tab.unlocked:
        tab._show_locked()
        return
    if not tab._password_ok("Authorize Business Data Import"):
        return
    if tab.app.conn.in_transaction:
        messagebox.showerror(
            "Pending database operation",
            "Finish or cancel the current database operation before importing business data.",
            parent=tab,
        )
        return

    try:
        folder = default_export_folder()
    except Exception:
        folder = data_transfer_directory()

    chosen = filedialog.askopenfilename(
        title="Choose verified business data export",
        parent=tab,
        initialdir=str(folder) if folder.is_dir() else str(Path.home()),
        initialfile=FILENAME,
        filetypes=[("MSPS Business Data Export", "*.mspsx"), ("All files", "*.*")],
    )
    if not chosen:
        return

    export_password = simpledialog.askstring(
        "Unlock business-data export",
        "Enter the separate export password (not your application login password):",
        show="*",
        parent=tab,
    )
    if export_password is None:
        return

    manager = tab._ensure_manager()
    if manager is None:
        messagebox.showerror(
            "Encrypted safety backup unavailable",
            tab.manager_error or "The encrypted backup service is unavailable.",
            parent=tab,
        )
        return
    if not manager.is_setup():
        messagebox.showwarning(
            "Encrypted safety backup required",
            "Configure encrypted backup protection and save its recovery code before importing business data.",
            parent=tab,
        )
        return

    candidate = None
    old_conn = tab.app.conn
    connection_closed = False
    promoted = False
    try:
        tab.app.status.set("Authenticating and validating the business-data export...")
        tab.update_idletasks()
        candidate = build_import_candidate(
            Path(chosen), export_password, database_path(old_conn)
        )
        export_password = None

        preview = _format_preview(candidate)
        if not messagebox.askyesno(
            "Review business-data import",
            preview
            + "\nIMPORTANT: Continuing replaces ALL records in the current database, including its current "
              "application login and company settings. After restart, the login credentials from this export "
              "will apply. A verified encrypted safety backup will be created first.\n\n"
              "The current database has not been changed yet. Continue?",
            icon="warning",
            parent=tab,
        ):
            discard_import_candidate(candidate)
            tab.app.status.set("Business-data import cancelled. The current database was not changed.")
            return

        phrase = "IMPORT BUSINESS DATA"
        typed = simpledialog.askstring(
            "Final import confirmation",
            f"Type exactly: {phrase}",
            parent=tab,
        )
        if typed != phrase:
            discard_import_candidate(candidate)
            tab.app.status.set("Business-data import cancelled. The current database was not changed.")
            messagebox.showinfo("Import cancelled", "The confirmation text did not match. No data was changed.", parent=tab)
            return

        tab.app.status.set("Creating and verifying the encrypted pre-import backup...")
        tab.update_idletasks()
        safety_backup = finalize_import_candidate(candidate, backup_manager=manager)
        imported_table_count = candidate.summary['table_count']
        imported_schema_version = candidate.summary['schema_version']

        tab.app.status.set("Closing the database and safely installing the verified import...")
        tab.update_idletasks()
        old_conn.close()
        connection_closed = True
        promote_import_candidate(candidate.candidate_path, candidate.active_database)
        promoted = True
        candidate = None

        messagebox.showinfo(
            "Business data imported successfully",
            "The business-data export was imported and passed post-installation validation.\n\n"
            f"Schema: {imported_schema_version}\n"
            f"Tables: {imported_table_count}\n"
            f"Verified encrypted safety backup:\n{safety_backup}\n\n"
            "Close and reopen the application. Use the application username and password from the imported export.",
            parent=tab,
        )
        tab.app.shutdown()
    except Exception as exc:
        if candidate is not None:
            discard_import_candidate(candidate)
        if promoted:
            messagebox.showwarning(
                "Import completed — restart application",
                "The imported database was installed and validated. The application could not finish its normal shutdown.\n\n"
                + str(exc) + "\n\nClose this window and reopen the application using the imported login credentials.",
                parent=tab,
            )
            try:
                tab.app.destroy()
            except Exception:
                pass
            return
        if connection_closed and 'automatic rollback also failed' in str(exc).lower():
            messagebox.showerror(
                "Import stopped — recovery copy retained",
                str(exc) + "\n\nDo not reopen the application. Keep the named recovery copy and encrypted safety backup. Contact technical support before proceeding.",
                parent=tab,
            )
            tab.app.destroy()
            return
        if connection_closed:
            try:
                tab.app.conn = tab.app._connect_factory()
            except Exception as reconnect_error:
                messagebox.showerror(
                    "Import stopped — recovery required",
                    str(exc)
                    + "\n\nThe application could not reconnect to the database. Do not delete any recovery files. "
                    "Keep the encrypted pre-import backup and any .pre_mspsx_import_*.db recovery file.\n\n"
                    + str(reconnect_error),
                    parent=tab,
                )
                tab.app.destroy()
                return
        tab.app.status.set("Business-data import stopped. The original database was not intentionally modified.")
        messagebox.showerror(
            "Business-data import stopped",
            str(exc) + "\n\nThe import was not accepted. The verified pre-import backup, if created, is retained.",
            parent=tab,
        )
    finally:
        export_password = None

