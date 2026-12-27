from __future__ import annotations

import sqlite3
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk
from . import shop_dialogs as messagebox
from . import shop_dialogs as simpledialog

from .page_scroll import ScrollPage
from .collective_data_management import (
    CATEGORY_LABELS,
    DataManagementError,
    backup_manager_for_collective,
    build_deletion_candidate,
    database_path,
    plan_deletion,
    preview_text,
    promote_deletion_candidate,
    verify_application_password,
)


class CollectiveDataManagementTab(ScrollPage):
    """Locked Data Management area for Collective Edition."""

    def __init__(self, master, app):
        super().__init__(master, padding=16)
        self.app = app
        self.db_path = database_path(app.conn)
        self.manager = None
        self.manager_error = None
        self.unlocked = False
        self.failed_password_attempts = 0
        self.category_vars = {key: tk.BooleanVar(value=False) for key in CATEGORY_LABELS}
        self.preview = None
        # Preserve the established content attribute used by this module and
        # the import/export panels while sharing the common ScrollPage surface.
        self.content = self.body
        self._show_locked()

    def _clear(self):
        for child in self.content.winfo_children():
            child.destroy()

    def _set_tab_label(self, label: str):
        try:
            if hasattr(self.master, "set_caption"):
                self.master.set_caption(label)
            else:
                self.master.tab(self, text=label)
        except tk.TclError:
            pass

    def _username(self) -> str:
        value = getattr(self.app, "username", "")
        if value:
            return str(value)
        row = self.app.conn.execute("SELECT username FROM shop_user ORDER BY created_at LIMIT 1").fetchone()
        return str(row[0]) if row else ""

    def _password_ok(self, title: str) -> bool:
        password = simpledialog.askstring(title, "Re-enter your existing application login password:",
                                          show="*", parent=self)
        if password is None:
            return False
        try:
            valid = verify_application_password(self.app.conn, self._username(), password)
        except Exception as exc:
            messagebox.showerror("Password verification failed", str(exc), parent=self)
            return False
        if not valid:
            self.failed_password_attempts += 1
            remaining = max(0, 3 - self.failed_password_attempts)
            messagebox.showerror("Incorrect password",
                                 f"The application password is incorrect. {remaining} attempt(s) remaining.",
                                 parent=self)
            if self.failed_password_attempts >= 3:
                self._show_locked()
                messagebox.showwarning("Data Management locked",
                                       "Three unsuccessful password attempts. Unlock the section again to continue.",
                                       parent=self)
            return False
        self.failed_password_attempts = 0
        return True

    def _show_locked(self):
        self.unlocked = False
        self._set_tab_label("Data Management (Locked)")
        self._clear()
        ttk.Label(self.content, text="Data Management", style="Page.TLabel").pack(anchor="w", pady=(0, 8))
        ttk.Label(
            self.content,
            text="This protected area contains permanent business-data deletion and reset controls. "
                 "Unlocking requires the existing application login password. Each destructive operation "
                 "requires password re-verification again.",
            wraplength=850,
        ).pack(anchor="w", pady=(0, 14))
        ttk.Button(self.content, text="Unlock Data Management", command=self.unlock,
                   style="Accent.TButton").pack(anchor="w")
        ttk.Label(self.content, text="The original investor-edition database is not connected to this section.",
                  foreground="#526577", wraplength=850).pack(anchor="w", pady=(12, 0))

    def unlock(self):
        if not self._password_ok("Unlock Data Management"):
            return
        self.unlocked = True
        self._show_unlocked()

    def _ensure_manager(self):
        if self.manager is None and self.manager_error is None:
            try:
                self.manager = backup_manager_for_collective(self.db_path)
            except Exception as exc:
                self.manager_error = str(exc)
        return self.manager

    def _show_unlocked(self):
        manager = self._ensure_manager()
        self._set_tab_label("Data Management")
        self._clear()
        ttk.Label(self.content, text="Data Management", style="Page.TLabel").pack(anchor="w", pady=(0, 8))
        ttk.Label(
            self.content,
            text="Selective deletion follows linked transaction dependencies. The preview shows every table "
                 "and record count that will be affected before anything is changed.",
            wraplength=850,
        ).pack(anchor="w", pady=(0, 12))

        backup_frame = ttk.LabelFrame(self.content, text="Encrypted safety backup", padding=10)
        backup_frame.pack(fill="x", pady=(0, 12))
        backup_status = ("Unavailable" if manager is None else ("Configured" if manager.is_setup() else "Not configured"))
        ttk.Label(backup_frame, text=f"Backup protection: {backup_status}").pack(anchor="w")
        backup_actions = ttk.Frame(backup_frame)
        backup_actions.pack(anchor="w", pady=(7, 0))
        ready = manager is not None
        configured = ready and manager.is_setup()
        ttk.Button(backup_actions, text="Set up encrypted backups", command=self.setup_backup,
                   state="disabled" if configured or not ready else "normal").pack(side="left", padx=(0, 6))
        ttk.Button(backup_actions, text="Show recovery code", command=self.show_recovery_code,
                   state="normal" if configured else "disabled").pack(side="left", padx=(0, 6))
        ttk.Button(backup_actions, text="Restore an encrypted backup", command=self.restore_backup,
                   state="normal" if configured else "disabled").pack(side="left")
        backup_note = ("Encrypted backup service unavailable: " + self.manager_error) if manager is None else \
            "Deletion is blocked until encrypted backup protection is configured and a verified safety backup can be created."
        ttk.Label(backup_frame, text=backup_note, foreground="#765A21", wraplength=850).pack(anchor="w", pady=(7, 0))

        from .collective_business_export_ui import add_business_export_panel
        add_business_export_panel(self)

        from .collective_business_import_ui import add_business_import_panel
        add_business_import_panel(self)

        categories_frame = ttk.LabelFrame(self.content, text="Select data categories", padding=10)
        categories_frame.pack(fill="x", pady=(0, 12))
        for index, (key, label) in enumerate(CATEGORY_LABELS.items()):
            ttk.Checkbutton(categories_frame, text=label, variable=self.category_vars[key],
                            command=self._clear_preview).grid(row=index // 2, column=index % 2,
                                                              sticky="w", padx=(0, 24), pady=4)
        categories_frame.columnconfigure(0, weight=1)
        categories_frame.columnconfigure(1, weight=1)

        actions = ttk.Frame(self.content)
        actions.pack(fill="x", pady=(0, 8))
        ttk.Button(actions, text="Preview selected deletion", command=self.preview_selected,
                   style="Accent.TButton").pack(side="left", padx=(0, 8))
        ttk.Button(actions, text="Delete selected data", command=self.delete_selected, style="Danger.TButton").pack(side="left", padx=(0, 8))
        ttk.Button(actions, text="Full Business Reset", command=self.full_reset, style="Danger.TButton").pack(side="left", padx=(0, 8))
        ttk.Button(
            actions,
            text="Complete Data Erasure",
            command=self.complete_erasure,
            style="Danger.TButton",
        ).pack(side="left")

        self.preview_box = tk.Text(self.content, height=18, wrap="word", font=("Consolas", 9),
                                   relief="solid", borderwidth=1)
        self.preview_box.pack(fill="both", expand=True, pady=(4, 12))
        self.preview_box.insert(
            "1.0",
            "Select one or more categories, then choose Preview selected deletion.\n\n"
            "Full Business Reset removes transactions and stock but preserves products, motorcycle models "
            "and compatibility.\n\n"
            "Complete Data Erasure also removes the product catalogue, motorcycle models and compatibility. "
            "Both operations preserve login, company settings, expense categories, schema, migration audit "
            "records and backup history. A verified encrypted pre-operation backup is retained for recovery."
        )
        self.preview_box.configure(state="disabled")

        ttk.Label(
            self.content,
            text="Reports generated from the database will reflect the remaining records. Invoice PDFs saved "
                 "outside the database are not deleted. This is a local operation; remote "
                 "cloud records are not automatically deleted. Complete Data Erasure retains a verified "
                 "encrypted pre-erasure backup for recovery.",
            foreground="#765A21", wraplength=850,
        ).pack(anchor="w", pady=(0, 8))
        ttk.Button(self.content, text="Lock Data Management", command=self._show_locked).pack(anchor="e")

    def _clear_preview(self):
        self.preview = None
        if hasattr(self, "preview_box"):
            self.preview_box.configure(state="normal")
            self.preview_box.delete("1.0", "end")
            self.preview_box.insert("1.0", "Selection changed. Preview the deletion again before proceeding.")
            self.preview_box.configure(state="disabled")

    def _selected_categories(self):
        return [key for key, variable in self.category_vars.items() if variable.get()]

    def _write_preview(self, text: str):
        self.preview_box.configure(state="normal")
        self.preview_box.delete("1.0", "end")
        self.preview_box.insert("1.0", text)
        self.preview_box.configure(state="disabled")

    def preview_selected(self):
        if not self.unlocked:
            self._show_locked()
            return
        try:
            self.preview, text = preview_text(self.app.conn, self._selected_categories())
        except (DataManagementError, sqlite3.Error, ValueError) as exc:
            messagebox.showerror("Preview could not be prepared", str(exc), parent=self)
            return
        self._write_preview(text)
        if not self.preview.has_changes:
            messagebox.showinfo("Nothing to delete", "The selected categories contain no records.", parent=self)

    def _setup_recovery_code_dialog(self, code: str):
        popup = tk.Toplevel(self)
        popup.title("Save your encrypted-backup recovery code")
        popup.geometry("720x300")
        popup.minsize(520, 260)
        popup.transient(self.winfo_toplevel())
        popup.grab_set()
        holder = ttk.Frame(popup, padding=16)
        holder.pack(fill="both", expand=True)
        ttk.Label(holder, text="Private recovery code", font=("Segoe UI", 15, "bold")).pack(anchor="w", pady=(0, 8))
        ttk.Label(holder, text="Save this code somewhere safe away from this computer. It is needed to restore an encrypted backup on another Windows account or computer.",
                  wraplength=660).pack(anchor="w", pady=(0, 10))
        code_box = tk.Text(holder, height=3, wrap="word", font=("Consolas", 12, "bold"))
        code_box.insert("1.0", code)
        code_box.configure(state="disabled")
        code_box.pack(fill="x")
        ttk.Button(holder, text="Copy recovery code", command=lambda: self._copy(code)).pack(anchor="w", pady=(8, 6))
        saved = tk.BooleanVar(value=False)
        ttk.Checkbutton(holder, text="I saved the recovery code in a safe place away from this computer", variable=saved).pack(anchor="w")

        def close():
            if not saved.get():
                messagebox.showwarning("Save the recovery code", "Please save the code and tick the confirmation.", parent=popup)
                return
            popup.destroy()

        ttk.Button(holder, text="Done", command=close, style="Accent.TButton").pack(anchor="e", pady=(8, 0))
        popup.protocol("WM_DELETE_WINDOW", close)
        popup.wait_window()

    def _copy(self, text: str):
        self.clipboard_clear()
        self.clipboard_append(text)
        self.app.status.set("Recovery code copied. Store it away from this computer.")

    def setup_backup(self):
        manager = self._ensure_manager()
        if manager is None:
            messagebox.showerror("Backup service unavailable", self.manager_error or "Encrypted backup service is unavailable.", parent=self)
            return
        try:
            code = manager.setup()
        except Exception as exc:
            messagebox.showerror("Backup setup failed", str(exc), parent=self)
            return
        self._setup_recovery_code_dialog(code)
        self._show_unlocked()
        messagebox.showinfo("Backup protection enabled", "Encrypted backup protection is configured.", parent=self)

    def show_recovery_code(self):
        if not self._password_ok("Confirm Backup Recovery Code Access"):
            return
        manager = self._ensure_manager()
        if manager is None:
            messagebox.showerror("Backup service unavailable", self.manager_error or "Encrypted backup service is unavailable.", parent=self)
            return
        try:
            self._setup_recovery_code_dialog(manager.show_recovery_code())
        except Exception as exc:
            messagebox.showerror("Cannot show recovery code", str(exc), parent=self)

    def _confirm_deletion_dialog(self, heading: str, summary: str, phrase: str) -> bool:
        # Show a scrollable deletion summary with fixed final-confirmation controls.
        parent = self.winfo_toplevel()
        parent.update_idletasks()

        window = tk.Toplevel(parent)
        window.title(heading.title())
        window.transient(parent)
        window.resizable(True, True)

        screen_width = window.winfo_screenwidth()
        screen_height = window.winfo_screenheight()
        width = max(480, min(860, screen_width - 60))
        height = max(420, min(760, screen_height - 80))

        parent_width = max(1, parent.winfo_width())
        parent_height = max(1, parent.winfo_height())
        x = parent.winfo_rootx() + max(0, (parent_width - width) // 2)
        y = parent.winfo_rooty() + max(0, (parent_height - height) // 2)
        x = max(0, min(max(0, screen_width - width), x))
        y = max(0, min(max(0, screen_height - height), y))
        window.geometry(f"{width}x{height}+{x}+{y}")
        window.minsize(min(width, 560), min(height, 420))

        outer = ttk.Frame(window, padding=18)
        outer.grid(row=0, column=0, sticky="nsew")
        window.grid_rowconfigure(0, weight=1)
        window.grid_columnconfigure(0, weight=1)
        outer.grid_columnconfigure(0, weight=1)
        outer.grid_rowconfigure(2, weight=1)

        ttk.Label(
            outer,
            text=heading.title(),
            font=("Segoe UI", 16, "bold"),
        ).grid(row=0, column=0, sticky="w", pady=(0, 8))

        ttk.Label(
            outer,
            text=(
                "Review the records below. The operation will only proceed after "
                "a verified encrypted safety backup has been created."
            ),
            wraplength=max(420, width - 80),
            justify="left",
        ).grid(row=1, column=0, sticky="ew", pady=(0, 12))

        summary_frame = ttk.Frame(outer)
        summary_frame.grid(row=2, column=0, sticky="nsew", pady=(0, 14))
        summary_frame.grid_rowconfigure(0, weight=1)
        summary_frame.grid_columnconfigure(0, weight=1)

        summary_box = tk.Text(
            summary_frame,
            wrap="word",
            height=14,
            padx=12,
            pady=10,
            borderwidth=1,
            relief="solid",
            font=("Segoe UI", 10),
            undo=False,
        )
        summary_scroll = ttk.Scrollbar(
            summary_frame,
            orient="vertical",
            command=summary_box.yview,
        )
        summary_box.configure(yscrollcommand=summary_scroll.set)
        summary_box.grid(row=0, column=0, sticky="nsew")
        summary_scroll.grid(row=0, column=1, sticky="ns")

        details = (
            summary.strip()
            + "\n\nA verified encrypted pre-operation backup will be retained "
              "for recovery. The original live database is replaced only after "
              "the candidate database passes validation."
        )
        summary_box.insert("1.0", details)
        summary_box.configure(state="disabled")

        ttk.Label(
            outer,
            text=f"Final confirmation — type exactly: {phrase}",
            font=("Segoe UI", 10, "bold"),
        ).grid(row=3, column=0, sticky="w", pady=(0, 6))

        phrase_var = tk.StringVar()
        phrase_entry = ttk.Entry(
            outer,
            textvariable=phrase_var,
            font=("Segoe UI", 11),
        )
        phrase_entry.grid(row=4, column=0, sticky="ew", ipady=5)

        button_row = ttk.Frame(outer)
        button_row.grid(row=5, column=0, sticky="e", pady=(14, 0))

        outcome = {"confirmed": False}

        def cancel():
            window.destroy()

        def confirm():
            if phrase_var.get() != phrase:
                return
            outcome["confirmed"] = True
            window.destroy()

        def update_confirm_state(*_args):
            if phrase_var.get() == phrase:
                confirm_button.state(["!disabled"])
            else:
                confirm_button.state(["disabled"])

        cancel_button = ttk.Button(
            button_row,
            text="Cancel",
            command=cancel,
        )
        cancel_button.pack(side="right", padx=(8, 0))

        confirm_label = (
            "Confirm Erasure" if phrase == "ERASE ALL BUSINESS DATA"
            else ("Confirm Reset" if phrase == "RESET BUSINESS DATA"
                  else "Delete Selected Data")
        )
        confirm_button = ttk.Button(
            button_row,
            text=confirm_label,
            command=confirm,
            state="disabled",
        )
        confirm_button.pack(side="right")

        phrase_var.trace_add("write", update_confirm_state)
        update_confirm_state()
        phrase_entry.bind("<Return>", lambda _event: (confirm(), "break")[1])
        window.bind("<Return>", lambda _event: (confirm(), "break")[1])
        window.bind("<Escape>", lambda _event: (cancel(), "break")[1])
        window.protocol("WM_DELETE_WINDOW", cancel)

        window.grab_set()
        phrase_entry.focus_set()
        window.wait_window()
        return outcome["confirmed"]

    def _confirm_and_execute(self, *, full_reset: bool, complete_erasure: bool = False):
        if not self.unlocked:
            self._show_locked()
            return
        manager = self._ensure_manager()
        if manager is None:
            messagebox.showerror("Backup service unavailable", self.manager_error or "Encrypted backup service is unavailable.", parent=self)
            return
        if not manager.is_setup():
            messagebox.showwarning("Encrypted backup required", "Set up encrypted backup protection before deleting business data.", parent=self)
            return
        categories = [] if (full_reset or complete_erasure) else self._selected_categories()
        try:
            plan, text = preview_text(
                self.app.conn,
                categories,
                full_reset=full_reset,
                complete_erasure=complete_erasure,
            )
        except (DataManagementError, sqlite3.Error, ValueError) as exc:
            messagebox.showerror("Deletion preview failed", str(exc), parent=self)
            return
        if not plan.has_changes:
            messagebox.showinfo("Nothing to delete", "There are no records in the selected scope.", parent=self)
            return
        if not self._password_ok("Confirm Data Management Password"):
            return
        heading = (
            "COMPLETE DATA ERASURE" if complete_erasure
            else ("FULL BUSINESS RESET" if full_reset else "DELETE SELECTED BUSINESS DATA")
        )
        phrase = (
            "ERASE ALL BUSINESS DATA" if complete_erasure
            else ("RESET BUSINESS DATA" if full_reset else "DELETE SELECTED DATA")
        )
        if not self._confirm_deletion_dialog(heading, text, phrase):
            return

        result = None
        candidate_path = None
        promoted = False
        old_conn = self.app.conn
        db_file = database_path(old_conn)
        try:
            self.app.status.set("Creating encrypted backup and verifying deletion candidate...")
            self.update_idletasks()
            result = build_deletion_candidate(
                old_conn,
                backup_manager=manager,
                categories=categories,
                full_reset=full_reset,
                complete_erasure=complete_erasure,
                expected_plan=plan,
            )
            candidate_path = Path(result["candidate_path"])
            old_conn.close()
            self.app.conn = None
            promote_deletion_candidate(candidate_path, db_file)
            promoted = True
            self.app.conn = self.app._connect_factory()
            self.app.username = self._username()
            self.db_path = database_path(self.app.conn)
            self.manager = None
            self.manager_error = None
            self._ensure_manager()
            self.app.refresh_all()
            self.app.status.set("Data Management completed. Database integrity and reconciliation checks passed.")
            self.preview = None
            if full_reset or complete_erasure:
                for variable in self.category_vars.values():
                    variable.set(False)
            self._show_unlocked()
            messagebox.showinfo(
                "Data Management completed",
                f"Records affected: {result['plan'].total_rows:,}\n"
                f"Database integrity: PASS\nForeign-key errors: 0\nSchema: 204\n\n"
                f"Encrypted safety backup:\n{result['backup_path']}",
                parent=self,
            )
        except Exception as exc:
            if self.app.conn is None:
                try:
                    self.app.conn = self.app._connect_factory()
                except Exception:
                    if candidate_path is not None:
                        candidate_path.unlink(missing_ok=True)
                    self.app.destroy()
                    message = ("The verified database replacement was completed, but the application could not reconnect. "
                               "Close and reopen the application.\n\n" if promoted else
                               "The original database was not replaced. Close and reopen the application.\n\n")
                    messagebox.showerror("Data Management stopped", message + str(exc))
                    return
            if candidate_path is not None:
                candidate_path.unlink(missing_ok=True)
            if promoted:
                self.app.status.set("Database replaced and verified; close and reopen if the screen did not refresh.")
                messagebox.showwarning("Database replaced; reopen application",
                                       "The verified database replacement is in place, but the application could not complete its screen refresh.\n\n" + str(exc) + "\n\nClose and reopen the application.", parent=self)
            else:
                self.app.status.set("Data Management stopped. The original database was not replaced.")
                messagebox.showerror("Data Management stopped", str(exc) + "\n\nThe original database was not replaced.", parent=self)

    def delete_selected(self):
        self._confirm_and_execute(full_reset=False)

    def full_reset(self):
        self._confirm_and_execute(full_reset=True)

    def complete_erasure(self):
        self._confirm_and_execute(full_reset=False, complete_erasure=True)

    def restore_backup(self):
        if not self.unlocked:
            self._show_locked()
            return
        if not self._password_ok("Confirm Backup Restoration Password"):
            return
        chosen = filedialog.askopenfilename(
            title="Choose encrypted business backup", parent=self,
            filetypes=[("Encrypted Motorcycle Spare Parts backup", "*.msbk"), ("All files", "*.*")],
        )
        if not chosen:
            return
        archive = Path(chosen)
        manager = self._ensure_manager()
        if manager is None:
            messagebox.showerror("Backup service unavailable", self.manager_error or "Encrypted backup service is unavailable.", parent=self)
            return
        try:
            manager.verify(archive)
        except Exception as exc:
            messagebox.showerror("Backup verification failed", str(exc), parent=self)
            return
        if not messagebox.askyesno(
            "Replace current business data?",
            "Restoring this backup replaces all current business records. "
            "A verified encrypted safety backup of the current database will be created first.\n\n"
            f"Selected backup: {archive.name}\n\nContinue?",
            icon="warning", parent=self,
        ):
            return
        if simpledialog.askstring("Final restoration confirmation", "Type exactly: RESTORE BUSINESS DATA", parent=self) != "RESTORE BUSINESS DATA":
            messagebox.showinfo("Restoration cancelled", "No data was changed.", parent=self)
            return
        self.app.conn.close()
        try:
            safety = manager.restore_offline(archive)
            messagebox.showinfo("Restoration successful", f"Backup restored. Safety backup:\n{safety}\n\nClose and reopen the application.", parent=self)
        except Exception as exc:
            messagebox.showerror("Restoration stopped", str(exc) + "\n\nClose and reopen the application.", parent=self)
        finally:
            self.app.shutdown()

    def refresh(self):
        if not self.unlocked:
            return
        self.db_path = database_path(self.app.conn)
        self.manager = None
        self.manager_error = None
        self._ensure_manager()
