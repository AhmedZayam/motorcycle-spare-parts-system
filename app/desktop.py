"""Phase 2.3.2: scrollable screens and interactive inventory drill-down."""
import sqlite3
import threading
import queue
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog
from scripts.money import format_pkr
from .auth import has_shop_account, create_initial_account, authenticate
from .db import connect, DatabaseNotReady, ACTIVE_DB
from .store import (list_records, inventory_collective, inventory_by_investor,
                    save_product, save_investor, save_customer)
from .stock_entry import (list_motorcycle_models,model_label,add_motorcycle_model,get_product_model_ids)
from .incoming_ui import IncomingStockTab
from .sales_ui import SalesTab
from .valuation_ui import StockDashboardTab
from .sales_reporting_ui import SalesProfitTab
from .payments_ui import PaymentsTab
from .returns_ui import ReturnsCorrectionsTab
from .purchase_factory_ui import FactoryReturnsTab
from .expenses_ui import BusinessExpensesTab
from .business_reports_ui import BusinessReportsTab
from .stock_adjustments_ui import StockAdjustmentsTab
from .backup_ui import BackupsTab
from .cloud_sync_ui import CloudSyncTab
from .investor_accounts_ui import InvestorAccountsTab
from .activity_retention import prune_expired_activity_logs, record_shop_session_event
from .inventory_details import ProductStockWindow
from .page_scroll import ScrollPage
from .navigation_layout import quick_action_columns

BG = "#F4F7FB"
ACCENT = "#195A91"


class MasterTab(ttk.Frame):
    SPECS = {
        "products": {
            "title": "Products",
            "fields": (("SKU", "sku"), ("Product name", "product_name"),
                       ("Unit (piece/pair/set, not cost)", "unit_name"),
                       ("Selling price (Rs.)", "default_selling_price_paisa"),
                       ("Minimum stock warning threshold", "minimum_stock_qty")),
            "columns": (("SKU", "sku", 110), ("Product", "product_name", 240),
                        ("Unit", "unit_name", 100), ("Price (Rs.)", "default_selling_price_paisa", 135),
                        ("Min. qty", "minimum_stock_qty", 100), ("Status", "is_active", 100)),
        },
        "investors": {
            "title": "Investors",
            "fields": (("Investor code (e.g. OWN-001)", "investor_code"),
                       ("Full name", "full_name"), ("Phone", "phone"), ("Email", "email")),
            "columns": (("Code", "investor_code", 110), ("Name", "full_name", 240),
                        ("Phone", "phone", 150), ("Email", "email", 200), ("Status", "is_active", 100)),
        },
        "customers": {
            "title": "Customers",
            "fields": (("Customer name", "customer_name"), ("Shop name", "shop_name"),
                       ("Phone", "phone_number"), ("Address", "address")),
            "columns": (("Name", "customer_name", 210), ("Shop", "shop_name", 190),
                        ("Phone", "phone_number", 150), ("Address", "address", 250),
                        ("Status", "is_active", 100)),
        },
    }

    def __init__(self, master, app, table):
        super().__init__(master, padding=16)
        self.app, self.table = app, table
        self.definition = self.SPECS[table]
        self.current_id = None
        self.records = {}
        heading = ttk.Frame(self)
        heading.pack(fill="x", pady=(0, 7))
        ttk.Label(heading, text=self.definition["title"], style="Page.TLabel").pack(side="left")
        self.toggle_form_btn = ttk.Button(heading, text="Hide record form — show more rows", command=self.toggle_form)
        self.toggle_form_btn.pack(side="right")
        ttk.Label(self, text="Create or update a record. Existing records are never deleted.").pack(anchor="w", pady=(0, 10))
        form = ttk.LabelFrame(self, text="Record details", padding=12)
        self.form = form
        self.form_visible = True
        form.pack(fill="x", pady=(0, 12))
        self.entries = {}
        for idx, (title, field) in enumerate(self.definition["fields"]):
            column = idx % 2
            group = idx // 2
            ttk.Label(form, text=title).grid(row=group * 2, column=column, sticky="w", padx=(5, 20), pady=(2, 0))
            widget = ttk.Entry(form)
            widget.grid(row=group * 2 + 1, column=column, sticky="ew", padx=(5, 20), pady=(0, 7))
            self.entries[field] = widget
        form.columnconfigure(0, weight=1)
        form.columnconfigure(1, weight=1)
        if self.table == "products":
            ttk.Label(form,text="Compatible motorcycles (click each motorcycle to select or deselect; multiple allowed)").grid(
                row=6,column=0,columnspan=2,sticky="w",padx=5,pady=(5,2))
            choice_frame=ttk.Frame(form)
            choice_frame.grid(row=7,column=0,columnspan=2,sticky="ew",padx=5,pady=(0,4))
            self.model_list=tk.Listbox(choice_frame,selectmode=tk.MULTIPLE,height=4,exportselection=False,
                                       font=("Segoe UI",10))
            # MULTIPLE toggles each row with a plain click; Ctrl is not required.
            self.model_selected_count=tk.StringVar(value="0 motorcycle types selected")
            self.model_list.bind("<<ListboxSelect>>", lambda _e: self._update_model_selection_count())
            self.model_list.pack(side="left",fill="x",expand=True)
            sb=ttk.Scrollbar(choice_frame,orient="vertical",command=self.model_list.yview)
            sb.pack(side="left",fill="y")
            self.model_list.configure(yscrollcommand=sb.set)
            buttons=ttk.Frame(choice_frame)
            buttons.pack(side="left",padx=(10,0),anchor="n")
            ttk.Button(buttons,text="+ Add motorcycle type",command=self.add_motorcycle).pack(anchor="w",pady=(0,4))
            ttk.Button(buttons,text="Refresh model list",command=self.refresh_models).pack(anchor="w",pady=(0,4))
            ttk.Button(buttons,text="Clear selected types",command=self._clear_model_selection).pack(anchor="w")
            self.model_id_order=[]
            self.refresh_models()
            ttk.Label(form,textvariable=self.model_selected_count).grid(
                row=8,column=0,columnspan=2,sticky="w",padx=5,pady=(0,3))
        controls = ttk.Frame(form)
        controls.grid(row=10, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.active = tk.BooleanVar(value=True)
        ttk.Checkbutton(controls, text="Active", variable=self.active).pack(side="left", padx=(5, 20))
        ttk.Button(controls, text="Save new", command=self.save_new, style="Accent.TButton").pack(side="left", padx=(0, 8))
        ttk.Button(controls, text="Update selected", command=self.update).pack(side="left", padx=(0, 8))
        ttk.Button(controls, text="Clear form", command=self.clear).pack(side="left")

        searchrow = ttk.Frame(self)
        self.searchrow = searchrow
        searchrow.pack(fill="x", pady=(0, 6))
        ttk.Label(searchrow, text="Search:").pack(side="left", padx=(0, 8))
        self.search = ttk.Entry(searchrow)
        self.search.pack(side="left", fill="x", expand=True)
        self.search.bind("<KeyRelease>", lambda _: self.refresh())
        ttk.Button(searchrow, text="Refresh", command=self.refresh).pack(side="left", padx=(8, 0))
        columns = [col[1] for col in self.definition["columns"]]
        tree_area = ttk.Frame(self)
        tree_area.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(tree_area, columns=columns, show="headings", height=19, selectmode="browse")
        for text, name, width in self.definition["columns"]:
            self.tree.heading(name, text=text)
            self.tree.column(name, width=width, anchor="w", minwidth=85)
        scroll = ttk.Scrollbar(tree_area, orient="vertical", command=self.tree.yview)
        horizontal=ttk.Scrollbar(tree_area,orient='horizontal',command=self.tree.xview)
        self.tree.configure(yscrollcommand=scroll.set,xscrollcommand=horizontal.set)
        self.tree.grid(row=0,column=0,sticky='nsew')
        scroll.grid(row=0,column=1,sticky='ns')
        horizontal.grid(row=1,column=0,sticky='ew')
        tree_area.rowconfigure(0,weight=1);tree_area.columnconfigure(0,weight=1)
        self.tree.bind("<<TreeviewSelect>>", self.select)
        self.refresh()

    def toggle_form(self):
        """Expand the record list without losing unsaved form input."""
        if self.form_visible:
            self.form.pack_forget()
            self.toggle_form_btn.configure(text="Show record form")
        else:
            self.form.pack(fill="x", pady=(0, 12), before=self.searchrow)
            self.toggle_form_btn.configure(text="Hide record form — show more rows")
        self.form_visible = not self.form_visible
        # Make page scroll range respond immediately to a form collapse/expand.
        if hasattr(self, "scroll_host"):
            self.scroll_host.refresh_geometry()

    def refresh(self):
        selected = self.current_id
        self.records = {r["id"]: dict(r) for r in list_records(self.app.conn, self.table, self.search.get())}
        for item in self.tree.get_children():
            self.tree.delete(item)
        for entity_id, row in self.records.items():
            values = []
            for _, key, _ in self.definition["columns"]:
                value = row.get(key)
                if key == "default_selling_price_paisa":
                    value = format_pkr(value)
                elif key == "is_active":
                    value = "Active" if value else "Inactive"
                else:
                    value = "" if value is None else str(value)
                values.append(value)
            self.tree.insert("", "end", iid=entity_id, values=values)
        if selected in self.records:
            self.tree.selection_set(selected)

    def select(self, _=None):
        ids = self.tree.selection()
        if not ids or ids[0] not in self.records:
            return
        self.current_id = ids[0]
        row = self.records[self.current_id]
        for field, entry in self.entries.items():
            value = row.get(field)
            if field == "default_selling_price_paisa":
                value = f"{value / 100:.2f}"
            entry.delete(0, "end")
            entry.insert(0, "" if value is None else str(value))
        self.active.set(bool(row["is_active"]))
        if self.table == "products":
            self.refresh_models(select_ids=set(get_product_model_ids(self.app.conn,self.current_id)))

    def clear(self):
        self.current_id = None
        for entry in self.entries.values():
            entry.delete(0, "end")
        self.active.set(True)
        if self.table == "products":
            self._clear_model_selection()
        self.tree.selection_remove(self.tree.selection())

    def refresh_models(self,select_ids=None):
        if self.table != "products":
            return
        if select_ids is None:
            select_ids={self.model_id_order[int(i)] for i in self.model_list.curselection()}
        rows=list_motorcycle_models(self.app.conn)
        self.model_list.delete(0,tk.END)
        self.model_id_order=[]
        for row in rows:
            self.model_id_order.append(row['id'])
            self.model_list.insert(tk.END,model_label(row))
        for index,ident in enumerate(self.model_id_order):
            if ident in select_ids:
                self.model_list.selection_set(index)
        self._update_model_selection_count()

    def _update_model_selection_count(self):
        if self.table == "products":
            n=len(self.model_list.curselection())
            self.model_selected_count.set(f"{n} motorcycle type{'s' if n != 1 else ''} selected")

    def _clear_model_selection(self):
        if self.table == "products":
            self.model_list.selection_clear(0,tk.END)
            self._update_model_selection_count()

    def add_motorcycle(self):
        make=simpledialog.askstring("New motorcycle type","Make / manufacturer (e.g. Honda):",parent=self)
        if make is None: return
        model=simpledialog.askstring("New motorcycle type","Model / type (e.g. CD 70):",parent=self)
        if model is None: return
        year=simpledialog.askstring("New motorcycle type","Year or variant (optional, e.g. 2024):",parent=self)
        if year is None: return
        try:
            selected={self.model_id_order[int(i)] for i in self.model_list.curselection()}
            new_id=add_motorcycle_model(self.app.conn,make=make,model=model,year=year)
        except (ValueError,sqlite3.Error) as exc:
            messagebox.showerror("Motorcycle type not saved",str(exc),parent=self)
            return
        selected.add(new_id)
        self.refresh_models(select_ids=selected)
        self.app.status.set('Motorcycle type created. Save the product to link the selected motorcycles.')

    def save_new(self):
        self._save(None)

    def update(self):
        if not self.current_id:
            messagebox.showwarning("Select a record", "Select a row from the list before updating.", parent=self)
            return
        self._save(self.current_id)

    def _save(self, row_id):
        values = {name: entry.get() for name, entry in self.entries.items()}
        try:
            if self.table == "products":
                save_product(self.app.conn, sku=values["sku"], name=values["product_name"],
                             unit=values["unit_name"], selling_price=values["default_selling_price_paisa"],
                             minimum_qty=values["minimum_stock_qty"] or "0", active=self.active.get(), row_id=row_id,
                             model_ids=[self.model_id_order[int(i)] for i in self.model_list.curselection()])
            elif self.table == "investors":
                save_investor(self.app.conn, code=values["investor_code"], name=values["full_name"],
                              phone=values["phone"], email=values["email"], active=self.active.get(), row_id=row_id)
            else:
                save_customer(self.app.conn, name=values["customer_name"], shop=values["shop_name"],
                              phone=values["phone_number"], address=values["address"],
                              active=self.active.get(), row_id=row_id)
        except ValueError as error:
            messagebox.showerror("Invalid data", str(error), parent=self)
            return
        except sqlite3.IntegrityError as error:
            messagebox.showerror("Duplicate or invalid record", str(error), parent=self)
            return
        except sqlite3.Error as error:
            messagebox.showerror("Database error", str(error), parent=self)
            return
        self.clear()
        self.app.refresh_all()
        self.app.status.set(f"{self.definition['title']}: record saved to local database.")


class StockTab(ttk.Frame):
    """Read-only inventory list; opens collective product or investor details."""
    def __init__(self, master, app):
        super().__init__(master, padding=16)
        self.app = app
        self._collective_ids = set()
        self._owner_rows = {}
        self._product_windows = {}
        ttk.Label(self, text="Inventory overview", style="Page.TLabel").pack(anchor="w", pady=(0, 6))
        ttk.Label(self, text="Select a product to see investors holding it, or an investor row to see all their parts.").pack(anchor="w", pady=(0, 12))
        top = ttk.Frame(self)
        top.pack(fill="x", pady=(0, 8))
        ttk.Label(top, text="Search SKU, product, motorcycle or investor:").pack(side="left", padx=(0, 8))
        self.search = ttk.Entry(top)
        self.search.pack(side="left", fill="x", expand=True)
        self.search.bind("<KeyRelease>", lambda _: self.refresh())
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="left", padx=(8, 0))
        notebook = ttk.Notebook(self)
        self.stock_notebook = notebook
        notebook.pack(fill="both", expand=True)
        collective_frame = ttk.Frame(notebook)
        owner_frame = ttk.Frame(notebook)
        notebook.add(collective_frame, text="Collective stock — click a product")
        notebook.add(owner_frame, text="By investor — click an investor row")
        self.collective = self._tree(collective_frame, [("SKU",120), ("Product",280),
            ("Unit",120), ("Available",125), ("Defective",125)])
        self.by_investor = self._tree(owner_frame, [("SKU",115), ("Product",220),
            ("Unit",105), ("Investor code",135), ("Investor",200), ("Available",110), ("Defective",110)])
        self.collective.bind("<ButtonRelease-1>", self._collective_click)
        self.by_investor.bind("<ButtonRelease-1>", self._investor_click)
        self.collective.bind("<Return>", lambda _: self.open_selected())
        self.by_investor.bind("<Return>", lambda _: self.open_selected())
        actions = ttk.Frame(self)
        actions.pack(fill="x", pady=(9,0))
        ttk.Button(actions, text="Open selected details", command=self.open_selected).pack(side="left")
        ttk.Label(actions, text="Collective: product ownership  |  By investor: all the investor's motorcycle parts").pack(side="right")
        self.refresh()

    def _tree(self, frame, columns):
        names = [c[0] for c in columns]
        view = ttk.Treeview(frame, columns=names, show="headings", height=19, selectmode="browse")
        for name, width in columns:
            view.heading(name, text=name)
            view.column(name, width=width, anchor="w")
        scroller = ttk.Scrollbar(frame, orient="vertical", command=view.yview)
        x=ttk.Scrollbar(frame,orient='horizontal',command=view.xview)
        view.configure(yscrollcommand=scroller.set,xscrollcommand=x.set)
        view.grid(row=0,column=0,sticky='nsew')
        scroller.grid(row=0,column=1,sticky='ns')
        x.grid(row=1,column=0,sticky='ew')
        frame.rowconfigure(0,weight=1);frame.columnconfigure(0,weight=1)
        return view

    def refresh(self):
        query = self.search.get()
        for view in (self.collective, self.by_investor):
            for item in view.get_children():
                view.delete(item)
        self._collective_ids.clear()
        self._owner_rows.clear()
        for row in inventory_collective(self.app.conn, query):
            self._collective_ids.add(row["id"])
            self.collective.insert("", "end", iid=row["id"], values=(
                row["sku"], row["product_name"], row["unit_name"],
                f"{row['available']:g}", f"{row['defective']:g}"))
        for row in inventory_by_investor(self.app.conn, query):
            ident = f"{row['investor_id']}|{row['product_id']}"
            self._owner_rows[ident] = row["investor_id"]
            self.by_investor.insert("", "end", iid=ident, values=(
                row["sku"],row["product_name"],row["unit_name"],row["investor_code"],
                row["full_name"],f"{row['available_qty']:g}",f"{row['defective_qty']:g}"))

    def _collective_click(self, event):
        if self.collective.identify_region(event.x, event.y) != "cell":
            return
        ident = self.collective.identify_row(event.y)
        if ident in self._collective_ids:
            self.after_idle(lambda i=ident: self.open_product(i))

    def _investor_click(self, event):
        if self.by_investor.identify_region(event.x, event.y) != "cell":
            return
        ident = self.by_investor.identify_row(event.y)
        if ident in self._owner_rows:
            self.after_idle(lambda i=self._owner_rows[ident]: self.open_investor(i))

    def open_selected(self):
        if self.stock_notebook.select() == str(self.collective.master):
            ids = self.collective.selection()
            if ids:
                self.open_product(ids[0])
            else:
                messagebox.showinfo("Select product", "Select a product row first.", parent=self)
        else:
            ids = self.by_investor.selection()
            if ids and ids[0] in self._owner_rows:
                self.open_investor(self._owner_rows[ids[0]])
            else:
                messagebox.showinfo("Select investor", "Select an investor's stock row first.", parent=self)

    def open_investor(self, investor_id):
        # Reuse the exact dashboard drill-down, no second competing valuation.
        self.app.dashboard.open_investor(investor_id)

    def open_product(self, product_id):
        if product_id not in self._collective_ids:
            return
        old = self._product_windows.get(product_id)
        if old is not None and old.winfo_exists():
            old.lift()
            old.focus_set()
            old.refresh()
            return
        window = ProductStockWindow(self.app, product_id)
        self._product_windows[product_id] = window
        window.protocol("WM_DELETE_WINDOW", lambda i=product_id: self._close_product(i))

    def _close_product(self, product_id):
        window = self._product_windows.pop(product_id, None)
        if window is not None and window.winfo_exists():
            window.destroy()


class ShopDesktop(tk.Tk):
    def __init__(self, conn):
        super().__init__()
        self.conn = conn
        self.title("Motorcycle Spare Parts — Shop")
        self.geometry("1100x780")
        self.minsize(500, 420)
        self.configure(bg=BG)
        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, font=("Segoe UI",10))
        style.configure("Page.TLabel", font=("Segoe UI",19,"bold"), foreground=ACCENT)
        style.configure("TNotebook", background=BG)
        style.configure("TNotebook.Tab", padding=(20, 10), font=("Segoe UI",10,"bold"))
        style.configure("Accent.TButton", foreground="white", background=ACCENT, padding=8)
        style.configure("Treeview", font=("Segoe UI",10), rowheight=28)
        style.configure("Treeview.Heading", font=("Segoe UI",10,"bold"))
        heading = ttk.Frame(self, padding=(18, 13))
        heading.pack(fill="x")
        ttk.Label(heading, text="Motorcycle Spare Parts", style="Page.TLabel").pack(side="left")
        self._phase_label=ttk.Label(heading, text="Local-first shop application · Phase 4.2")
        self._phase_label.pack(side="right")
        # Frequent everyday tasks are one click away. The full menu is retained
        # for less-common operations; nothing in the existing app is removed.
        navigation=ttk.Frame(self,padding=(12,2))
        navigation.pack(fill='x')
        ttk.Label(navigation,text='Quick tasks:').pack(anchor='w',padx=(0,7),pady=(0,3))
        self._quick_actions_frame=ttk.Frame(navigation)
        self._quick_actions_frame.pack(fill='x')
        self._quick_actions = []
        for label, destination in (
                ('Dashboard', 'Dashboard'),
                ('New Sale', 'Sales & Invoices'),
                ('Receive Stock', 'Incoming Stock'),
                ('Payments', 'Customer Payments'),
                ('Inventory', 'Inventory (read only)'),
                ('Reports', 'Reports')):
            button=ttk.Button(self._quick_actions_frame,text=label,
                              command=lambda d=destination:self.go_to_section(d))
            self._quick_actions.append(button)
        self._layout_quick_actions(self.winfo_width())
        chooser=ttk.Frame(self,padding=(12,2))
        chooser.pack(fill='x')
        ttk.Label(chooser,text='All sections:').pack(side='left',padx=(0,7))
        self.section_choice=ttk.Combobox(chooser,state='readonly',width=27)
        self.section_choice.pack(side='left',fill='x',expand=True)
        self.section_choice.bind('<<ComboboxSelected>>',self._choose_section)
        self.open_reports_button=ttk.Button(
            chooser,text='Open Reports',command=lambda:self.go_to_section('Reports'))
        self.open_reports_button.pack(side='left',padx=(8,0))
        # Plain-language explanation of the selected task (no database jargon).
        self.section_explanation=tk.StringVar(value='See sales, stock and payments at a glance.')
        self._section_hint=ttk.Label(self,textvariable=self.section_explanation,
                                     foreground='#44596C',padding=(16,5))
        self._section_hint.pack(fill='x')
        self._section_labels=[]
        self.bind('<Configure>',self._window_resized,add='+')
        # Hide the fourteen cramped duplicate tab headings. The dropdown and
        # quick-task buttons remain usable even with a half-screen window.
        style.layout('Easy.TNotebook.Tab', [])
        self.tabs = ttk.Notebook(self,style='Easy.TNotebook')
        self.tabs.pack(fill="both", expand=True, padx=12, pady=5)
        self._scroll_pages = {}
        self.dashboard = self._add_scroll_tab(lambda host: StockDashboardTab(host, self), "Dashboard")
        self.editors = []
        for table in ("products", "investors", "customers"):
            tab = self._add_scroll_tab(lambda host, kind=table: MasterTab(host, self, kind), table.capitalize())
            self.editors.append(tab)
        self.incoming = self._add_scroll_tab(lambda host: IncomingStockTab(host, self), "Incoming Stock")
        self.sales = self._add_scroll_tab(lambda host: SalesTab(host, self), "Sales & Invoices")
        self.payments = self._add_scroll_tab(lambda host: PaymentsTab(host, self), "Customer Payments")
        self.returns = self._add_scroll_tab(lambda host: ReturnsCorrectionsTab(host, self), "Returns & Corrections")
        self.factory = self._add_scroll_tab(lambda host: FactoryReturnsTab(host, self), "Factory Returns & Payments")
        self.expenses = self._add_scroll_tab(lambda host: BusinessExpensesTab(host, self), "Business Expenses")
        self.adjustments = self._add_scroll_tab(lambda host: StockAdjustmentsTab(host, self), "Stock Adjustments")
        self.reports = self._add_scroll_tab(lambda host: BusinessReportsTab(host, self), "Reports")
        self.backups = self._add_scroll_tab(lambda host: BackupsTab(host, self), "Backup & Recovery")
        self.cloud_sync = self._add_scroll_tab(lambda host: CloudSyncTab(host, self), "Cloud Sync Status")
        self.investor_accounts = self._add_scroll_tab(lambda host: InvestorAccountsTab(host, self), "Investor Accounts")
        self.profit = self._add_scroll_tab(lambda host: SalesProfitTab(host, self), "Sales & Profit")
        self.stock = self._add_scroll_tab(lambda host: StockTab(host, self), "Inventory (read only)")
        # Keep Reports at the top of the complete section list as a discoverable
        # destination, while preserving every section and its original tab order.
        section_values=(['Reports'] if 'Reports' in self._section_labels else []) + [
            label for label in self._section_labels if label!='Reports']
        self.section_choice['values']=section_values
        self.section_choice.set(self._section_labels[0])
        self.after_idle(lambda:self._layout_quick_actions(self.winfo_width()))
        self.tabs.bind("<<NotebookTabChanged>>",self.on_tab_changed)
        self.status = tk.StringVar(value="Connected to activated v1.1 local database. No internet required.")
        ttk.Label(self, textvariable=self.status, padding=(16,9)).pack(fill="x", side="bottom")
        self.protocol("WM_DELETE_WINDOW", self.shutdown)
        self._shop_session_started = False
        # SRS 4.2: automatically expire old disposable activity logs after
        # shop login; never purge permanent financial records or sync outbox.
        try:
            self._expired_activity_logs = prune_expired_activity_logs(self.conn)
        except sqlite3.Error as exc:
            self._expired_activity_logs = None
            self.status.set('Activity-log cleanup warning: ' + str(exc))
        self._backup_running = False
        self._backup_poll_job = None
        self._backup_next_job = self.after(2000, self.check_daily_backup)
        self._cloud_next_job = self.after(15000, self.check_cloud_sync)

    def check_daily_backup(self):
        """Check daily protection without blocking normal shop use."""
        if getattr(self, '_backup_running', False):
            return
        if not self.winfo_exists():
            return
        self._backup_running = True
        self._backup_results = queue.Queue(maxsize=1)

        def worker():
            try:
                _, result = self.backups.manager.daily_backup_if_due()
            except Exception as exc:
                result = f"Automatic backup warning: {exc}. Open Backup & Recovery."
            self._backup_results.put(result)

        threading.Thread(target=worker, daemon=True, name='shop_daily_backup').start()
        self._backup_poll_job = self.after(250, self._poll_daily_backup)

    def _poll_daily_backup(self):
        if not self.winfo_exists():
            return
        try:
            message = self._backup_results.get_nowait()
        except queue.Empty:
            self._backup_poll_job = self.after(250, self._poll_daily_backup)
            return
        self._backup_running = False
        self._backup_poll_job = None
        self.status.set(message)
        self._backup_next_job = self.after(60*60*1000, self.check_daily_backup)

    def check_cloud_sync(self):
        """Start a nonblocking sync only when explicitly configured; recheck in 5 min."""
        if not self.winfo_exists():
            return
        try:
            self.cloud_sync.sync_now(silent=True)
        except Exception as exc:
            self.status.set('Cloud sync check warning: ' + str(exc)[:130])
        self._cloud_next_job = self.after(5*60*1000,self.check_cloud_sync)

    def _add_scroll_tab(self, factory, label):
        scroll = ScrollPage(self.tabs)
        tab = factory(scroll.body)
        tab.pack(fill="both", expand=True)
        tab.scroll_host = scroll
        scroll.install_content(tab)
        self.tabs.add(scroll, text=label)
        self._section_labels.append(label)
        if hasattr(tab,'on_viewport_resize'):
            scroll.canvas.bind('<Configure>',lambda e,t=tab: t.on_viewport_resize(e.width),add='+')
        self._scroll_pages[str(tab)] = scroll
        return tab

    def refresh_all(self):
        for editor in self.editors:
            editor.refresh()
        self.stock.refresh()
        self.incoming.refresh()
        self.sales.refresh()
        self.payments.refresh()
        self.returns.refresh()
        self.factory.refresh()
        self.expenses.refresh()
        self.adjustments.refresh()
        self.reports.refresh()
        self.cloud_sync.refresh()
        self.investor_accounts.refresh()
        self.profit.refresh()
        self.dashboard.refresh()

    def on_tab_changed(self, _=None):
        selected = self.tabs.select()
        if selected:
            label = self._section_labels[self.tabs.index(selected)]
            self.section_choice.set(label)
            self.section_explanation.set(self.SECTION_HELP.get(label, ''))
        if selected == str(self._scroll_pages[str(self.dashboard)]):
            self.dashboard.refresh()
        elif selected == str(self._scroll_pages[str(self.incoming)]):
            self.incoming.refresh()
        elif selected == str(self._scroll_pages[str(self.stock)]):
            self.stock.refresh()
        elif selected == str(self._scroll_pages[str(self.sales)]):
            self.sales.refresh()
        elif selected == str(self._scroll_pages[str(self.payments)]):
            self.payments.refresh()
        elif selected == str(self._scroll_pages[str(self.returns)]):
            self.returns.refresh()
        elif selected == str(self._scroll_pages[str(self.factory)]):
            self.factory.refresh()
        elif selected == str(self._scroll_pages[str(self.expenses)]):
            self.expenses.refresh()
        elif selected == str(self._scroll_pages[str(self.adjustments)]):
            self.adjustments.refresh()
        elif selected == str(self._scroll_pages[str(self.reports)]):
            self.reports.refresh()
        elif selected == str(self._scroll_pages[str(self.cloud_sync)]):
            self.cloud_sync.refresh()
        elif selected == str(self._scroll_pages[str(self.investor_accounts)]):
            self.investor_accounts.refresh()
        elif selected == str(self._scroll_pages[str(self.profit)]):
            self.profit.refresh()
        for tab_path, scroll in self._scroll_pages.items():
            if selected == str(scroll):
                scroll.refresh_geometry()
                break

    SECTION_HELP = {
        'Dashboard': 'Your stock, sales, payments and profit summary.',
        'Products': 'Add a spare part once and choose the motorcycles it fits.',
        'Investors': 'Save the people who own stock in the shared warehouse.',
        'Customers': 'Save repair shops and dealerships for faster invoicing.',
        'Incoming Stock': 'Record new stock received and who owns each quantity.',
        'Sales & Invoices': 'Create a sale, assign stock owners and print an invoice.',
        'Customer Payments': 'Record money received from customers against invoices.',
        'Returns & Corrections': 'Record returned parts or an authorized invoice correction.',
        'Factory Returns & Payments': 'Return received goods to the factory or record factory payments.',
        'Business Expenses': 'Add rent, electricity and other shop-wide expenses.',
        'Stock Adjustments': 'Fix a stock count without creating a sale or a purchase.',
        'Reports': 'Find, print or export detailed business records.',
        'Backup & Recovery': 'Save encrypted backups, verify copies, and restore safely.',
        'Cloud Sync Status': 'See pending uploads and the last successful cloud sync.',
        'Investor Accounts': 'Create and manage secure investor logins when cloud hosting is connected.',
        'Sales & Profit': 'Review sales and gross profit after actual purchase cost for each investor.',
        'Inventory (read only)': 'Check available stock and who owns each product.',
    }

    def go_to_section(self, label):
        if label in self._section_labels:
            self.tabs.select(self._section_labels.index(label))

    def _choose_section(self,_event=None):
        value=self.section_choice.get()
        if value in self._section_labels:
            self.tabs.select(self._section_labels.index(value))

    def _step_tab(self,direction):
        current=self.tabs.index(self.tabs.select())
        self.tabs.select((current+direction)%len(self._section_labels))

    def _layout_quick_actions(self,width):
        """Reflow every shortcut into a responsive grid; never hide an action."""
        columns=quick_action_columns(width)
        for index,button in enumerate(self._quick_actions):
            row,column=divmod(index,columns)
            button.grid(row=row,column=column,sticky='ew',padx=(0,5),pady=(0,3))
        for column in range(len(self._quick_actions)):
            self._quick_actions_frame.columnconfigure(
                column,weight=1 if column<columns else 0,uniform='quick_actions')
        for row in range((len(self._quick_actions)+columns-1)//columns):
            self._quick_actions_frame.rowconfigure(row,weight=0)

    def _window_resized(self,event):
        if event.widget is not self:return
        # Reflow all shortcuts to new rows when space is limited; none disappear.
        self._layout_quick_actions(event.width)
        if event.width<800:
            if self._phase_label.winfo_manager():self._phase_label.pack_forget()
        elif not self._phase_label.winfo_manager():
            self._phase_label.pack(side='right')

    def shutdown(self):
        for attr in ('_backup_poll_job', '_backup_next_job', '_cloud_next_job'):
            job = getattr(self, attr, None)
            if job is not None:
                try:
                    self.after_cancel(job)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        self.cloud_sync.cancel_poll()
        self.investor_accounts.cancel_poll()
        if self._shop_session_started:
            try:
                record_shop_session_event(self.conn, 'LOGOUT')
            except sqlite3.Error:
                pass  # Do not strand the operator in a closed window.
        self.conn.close()
        self.destroy()


def main():
    root = tk.Tk()
    root.withdraw()
    try:
        conn = connect()
    except DatabaseNotReady as exc:
        messagebox.showerror("Database not ready", str(exc), parent=root)
        root.destroy()
        return
    try:
        if not has_shop_account(conn):
            messagebox.showinfo("First-time setup", "Set up the single shared shop login. This is stored only in your local database.", parent=root)
            username = simpledialog.askstring("Create shop account", "Choose a shop username (at least 3 characters):", parent=root)
            password = simpledialog.askstring("Create shop account", "Choose a password (at least 10 characters):", show="*", parent=root) if username is not None else None
            confirm = simpledialog.askstring("Confirm password", "Enter the same password again:", show="*", parent=root) if password is not None else None
            if username is None or password is None or confirm is None:
                return
            if password != confirm:
                messagebox.showerror("Password mismatch", "Password confirmation did not match.", parent=root)
                return
            try:
                create_initial_account(conn, username, password)
            except ValueError as exc:
                messagebox.showerror("Setup error", str(exc), parent=root)
                return
        for remaining in (3,2,1):
            user = simpledialog.askstring("Shop login", "Username:", parent=root)
            if user is None:
                return
            password = simpledialog.askstring("Shop login", "Password:", show="*", parent=root)
            if password is None:
                return
            if authenticate(conn, user, password):
                break
            if remaining == 1:
                messagebox.showerror("Login failed", "Too many attempts. Close and retry after verifying your credentials.", parent=root)
                return
            messagebox.showwarning("Login failed", f"Invalid credentials. {remaining-1} attempt(s) remaining.", parent=root)
        root.destroy()
        app = ShopDesktop(conn)
        try:
            record_shop_session_event(conn, 'LOGIN')
            app._shop_session_started = True
        except sqlite3.Error as exc:
            app.status.set('Login log warning: ' + str(exc))
        app.mainloop()
        conn = None  # ShopDesktop closes it
    finally:
        if conn is not None:
            conn.close()
        if root.winfo_exists():
            root.destroy()
