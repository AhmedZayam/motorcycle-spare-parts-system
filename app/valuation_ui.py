"""Phase 2.3: read-only stock valuation dashboard and investor drill-down windows."""
from datetime import datetime
import sqlite3
import tkinter as tk
from tkinter import ttk, messagebox

from scripts.money import format_pkr
from .valuation import StockValuationError, snapshot, investor_products, quantity_text
from .sales_reporting import sales_snapshot, quantity_label
from .payment_reporting_ui import PaymentBreakdownWindow
from .purchase_factory import factory_summary
from .dashboard_insights_ui import DailyPulsePanel, RecentActivityPanel, LowStockWindow


class StockDashboardTab(ttk.Frame):
    """The Dashboard tab. Click any investor row to open an investor detail page."""

    def __init__(self, master, app):
        super().__init__(master, padding=16)
        self.app = app
        self._details = {}
        self._payment_details = {}
        self._low_stock_window = None
        self.data = None
        self._current_ids = set()
        ttk.Label(self, text="Stock Valuation Dashboard", style="Page.TLabel").pack(anchor="w", pady=(0, 4))
        ttk.Label(self, text="Available stock is valued at its actual purchase cost. Defective stock is displayed separately, not valued.").pack(anchor="w", pady=(0, 12))

        toolbar = ttk.Frame(self)
        toolbar.pack(fill="x", pady=(0, 10))
        ttk.Label(toolbar, text="Shop inventory · Local database · PKR").pack(side="left")
        ttk.Button(toolbar, text="Refresh dashboard", command=self.refresh).pack(side="right")

        cards = ttk.Frame(self)
        cards.pack(fill="x", pady=(0, 13))
        self.total_var = tk.StringVar(value="—")
        self.stock_products_var = tk.StringVar(value="—")
        self.investors_var = tk.StringVar(value="—")
        self.low_stock_var = tk.StringVar(value="—")
        self._card(cards, 0, "COLLECTIVE STOCK VALUE", self.total_var)
        self._card(cards, 1, "PRODUCTS (CATALOG / IN STOCK)", self.stock_products_var)
        self._card(cards, 2, "INVESTORS", self.investors_var)
        self._card(cards, 3, "LOW-STOCK PRODUCT ALERTS", self.low_stock_var, self.open_low_stock)
        self.daily_pulse = DailyPulsePanel(self, app)
        self.daily_pulse.pack(fill="x", pady=(1,12))

        # A small live sales summary belongs on the main Dashboard. The complete
        # investor profit report is in the separate Sales & Profit tab.
        ttk.Label(self,text='Sales and stock totals (all finalized invoices)',style='Section.TLabel').pack(anchor='w',pady=(4,5))
        sales_cards=ttk.Frame(self);sales_cards.pack(fill='x',pady=(0,12))
        self.sales_invoices_var=tk.StringVar(value='—')
        self.sales_qty_var=tk.StringVar(value='—')
        self.stock_qty_var=tk.StringVar(value='—')
        self.sales_profit_var=tk.StringVar(value='—')
        self._card(sales_cards,0,'TOTAL SALES INVOICES',self.sales_invoices_var)
        self._card(sales_cards,1,'TOTAL QUANTITY SOLD*',self.sales_qty_var)
        self._card(sales_cards,2,'AVAILABLE INVENTORY QUANTITY*',self.stock_qty_var)
        self._card(sales_cards,3,'COMBINED GROSS PROFIT (AFTER ACTUAL PURCHASE COST)',self.sales_profit_var)
        money_cards=ttk.Frame(self);money_cards.pack(fill='x',pady=(0,12))
        self.gross_sales_var=tk.StringVar(value='—')
        self.net_sales_var=tk.StringVar(value='—')
        self.invoice_total_var=tk.StringVar(value='—')
        self.business_profit_var=tk.StringVar(value='—')
        self._card(money_cards,0,'GROSS SALES (BEFORE DISCOUNTS)',self.gross_sales_var)
        self._card(money_cards,1,'NET SALES (EXCL. TAX)',self.net_sales_var)
        self._card(money_cards,2,'TOTAL INVOICED (INC. TAX)',self.invoice_total_var)
        self._card(money_cards,3,'NET BUSINESS PROFIT',self.business_profit_var)
        expense_cards=ttk.Frame(self);expense_cards.pack(fill='x',pady=(0,12))
        self.business_expenses_var=tk.StringVar(value='—')
        self._card(expense_cards,0,'COLLECTIVE BUSINESS EXPENSES',self.business_expenses_var,
                   lambda:self.app.tabs.select(self.app._scroll_pages[str(self.app.expenses)]))
        payment_cards=ttk.Frame(self);payment_cards.pack(fill='x',pady=(0,12))
        self.customer_due_var=tk.StringVar(value='—')
        self.customer_collected_var=tk.StringVar(value='—')
        self._card(payment_cards,0,'CUSTOMER OUTSTANDING',self.customer_due_var,lambda:self.open_payment_breakdown('outstanding'))
        self._card(payment_cards,1,'CUSTOMER PAYMENTS COLLECTED',self.customer_collected_var,lambda:self.open_payment_breakdown('collected'))
        factory_cards=ttk.Frame(self);factory_cards.pack(fill='x',pady=(0,12))
        self.factory_purchases_var=tk.StringVar(value='—')
        self.factory_returns_var=tk.StringVar(value='—')
        self.factory_paid_var=tk.StringVar(value='—')
        self.factory_due_var=tk.StringVar(value='—')
        self._card(factory_cards,0,'FACTORY STOCK RECEIVED',self.factory_purchases_var)
        self._card(factory_cards,1,'FACTORY STOCK RETURNS',self.factory_returns_var)
        self._card(factory_cards,2,'FACTORY PAYMENTS',self.factory_paid_var)
        self._card(factory_cards,3,'FACTORY BALANCE DUE',self.factory_due_var)
        ttk.Label(self,text='* Quantities include mixed product units (pieces, pairs, etc.). Open Sales & Profit for each investor.').pack(anchor='w',pady=(0,8))

        header = ttk.Frame(self)
        header.pack(fill="x", pady=(2, 6))
        ttk.Label(header, text="Investor-wise stock valuation", style="Section.TLabel").pack(side="left")
        ttk.Label(header, text="Click an investor to open their inventory page").pack(side="right")

        area = ttk.Frame(self)
        area.pack(fill="both", expand=True)
        columns = ("code", "name", "products", "value", "status")
        self.tree = ttk.Treeview(area, columns=columns, show="headings", height=12, selectmode="browse")
        definitions = (
            ("code", "Investor code", 150, "w"),
            ("name", "Investor", 255, "w"),
            ("products", "Types in stock", 150, "center"),
            ("value", "Available stock value (Rs.)", 235, "e"),
            ("status", "Status", 100, "center"),
        )
        for key, title, width, anchor in definitions:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor=anchor, minwidth=85)
        scrollbar = ttk.Scrollbar(area, orient="vertical", command=self.tree.yview)
        horizontal=ttk.Scrollbar(area,orient='horizontal',command=self.tree.xview)
        self.tree.configure(yscrollcommand=scrollbar.set,xscrollcommand=horizontal.set)
        self.tree.grid(row=0,column=0,sticky='nsew')
        scrollbar.grid(row=0,column=1,sticky='ns')
        horizontal.grid(row=1,column=0,sticky='ew')
        area.rowconfigure(0,weight=1);area.columnconfigure(0,weight=1)
        self.tree.bind("<ButtonRelease-1>", self._open_by_click)
        self.tree.bind("<Return>", lambda _: self.open_selected())
        self.tree.bind("<Double-1>", self._open_by_click)

        bottom = ttk.Frame(self)
        bottom.pack(fill="x", pady=(8, 0))
        ttk.Button(bottom, text="Open selected investor details", command=self.open_selected).pack(side="left")
        self.updated_var = tk.StringVar(value="Not refreshed")
        ttk.Label(bottom, textvariable=self.updated_var).pack(side="right")
        self.recent_panel=RecentActivityPanel(self,app)
        self.recent_panel.pack(fill="both", expand=True, pady=(10,6))
        self._responsive_card_groups=(cards,sales_cards,money_cards,expense_cards,payment_cards,factory_cards)
        self._card_cols=4
        self.refresh()

    def on_viewport_resize(self,width):
        self.daily_pulse.on_viewport_resize(width)
        columns=1 if width<590 else 2 if width<920 else 4
        if columns==getattr(self,'_card_cols',None):return
        self._card_cols=columns
        for group in self._responsive_card_groups:
            for index,child in enumerate(group.winfo_children()):
                child.grid_configure(row=index//columns,column=index%columns)
            for column in range(4):group.columnconfigure(column,weight=1 if column<columns else 0)

    @staticmethod
    def _card(parent, index, title, variable, command=None):
        frame = ttk.LabelFrame(parent, text=title, padding=(14, 8))
        frame.grid(row=0, column=index, sticky="nsew", padx=(0 if index == 0 else 5, 5))
        parent.columnconfigure(index, weight=1, uniform="cards")
        number=ttk.Label(frame, textvariable=variable, font=("Segoe UI", 17, "bold"))
        number.pack(anchor="w")
        if command:
            hint=ttk.Label(frame,text='Click to view details',foreground='#205e91')
            hint.pack(anchor='w')
            for widget in (frame,number,hint):
                widget.configure(cursor='hand2')
                widget.bind('<Button-1>',lambda _e:command())
        return frame

    def refresh(self):
        try:
            data = snapshot(self.app.conn)
        except (StockValuationError, sqlite3.Error, ValueError) as exc:
            self.data = None
            self._current_ids.clear()
            self.total_var.set("REVIEW REQUIRED")
            self.stock_products_var.set("—")
            self.investors_var.set("—")
            self.low_stock_var.set("—")
            for item in self.tree.get_children():
                self.tree.delete(item)
            self.updated_var.set("Cannot calculate valuations: " + str(exc))
            messagebox.showerror("Stock valuation requires review", str(exc), parent=self)
            return
        self.data = data
        self.total_var.set(format_pkr(data["collective_value_paisa"]))
        self.stock_products_var.set(f"{data['catalog_product_count']} / {data['active_stock_product_count']}")
        self.investors_var.set(str(data["investor_count"]))
        self.low_stock_var.set(str(data["low_stock_count"]))
        try:
            sales=sales_snapshot(self.app.conn)
            self.sales_invoices_var.set(str(sales['invoice_count']))
            self.sales_qty_var.set(quantity_label(sales['quantity_sold']))
            self.stock_qty_var.set(quantity_label(sales['collective_available_qty']))
            self.sales_profit_var.set(format_pkr(sales['combined_gross_profit_paisa']))
            self.gross_sales_var.set(format_pkr(sales['gross_sales_paisa']))
            self.net_sales_var.set(format_pkr(sales['adjusted_net_sales_paisa']))
            self.invoice_total_var.set(format_pkr(sales['invoiced_total_paisa']))
            self.business_profit_var.set(format_pkr(sales['net_business_profit_paisa']))
            self.business_expenses_var.set(format_pkr(sales['business_expenses_paisa']))
            due=self.app.conn.execute("""SELECT COALESCE(SUM(b.outstanding_amount_paisa),0)
                FROM invoice_investor_balances b JOIN sales s ON s.id=b.sale_id
                WHERE s.status='FINALIZED'""").fetchone()[0]
            collected=self.app.conn.execute("""SELECT COALESCE(SUM(amount_paisa),0)
                FROM customer_payments WHERE allocation_status='ALLOCATED'""").fetchone()[0]
            self.customer_due_var.set(format_pkr(int(due)))
            self.customer_collected_var.set(format_pkr(int(collected)))
            factory=factory_summary(self.app.conn)
            self.factory_purchases_var.set(format_pkr(factory['gross_purchase_value_paisa']))
            self.factory_returns_var.set(format_pkr(factory['purchase_returns_paisa']))
            self.factory_paid_var.set(format_pkr(factory['total_factory_payments_paisa']))
            self.factory_due_var.set(format_pkr(factory['remaining_to_pay_paisa']))
        except (sqlite3.Error,ValueError):
            for val in (self.sales_invoices_var,self.sales_qty_var,self.stock_qty_var,self.sales_profit_var,
                        self.gross_sales_var,self.net_sales_var,self.invoice_total_var,self.business_profit_var,self.business_expenses_var,self.customer_due_var,self.customer_collected_var):
                val.set('REVIEW')
        for item in self.tree.get_children():
            self.tree.delete(item)
        self._current_ids = set()
        for row in data["investors"]:
            self._current_ids.add(row["id"])
            self.tree.insert("", "end", iid=row["id"], values=(
                row["code"], row["name"], row["product_count"],
                format_pkr(row["value_paisa"]),
                "Active" if row["is_active"] else "Inactive",
            ))
        try:
            self.daily_pulse.refresh()
            self.recent_panel.refresh()
        except (sqlite3.Error, ValueError) as exc:
            self.daily_pulse.day_var.set("Daily activity unavailable: " + str(exc))
            self.recent_panel.summary.set("Recent records unavailable: " + str(exc))
        self.updated_var.set("Last local refresh: " + datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

    def open_low_stock(self):
        win = self._low_stock_window
        if win is not None and win.winfo_exists():
            win.lift(); win.focus_set(); win.refresh()
            return win
        win = LowStockWindow(self.app)
        self._low_stock_window = win
        return win

    def open_payment_breakdown(self, mode):
        if mode not in ('outstanding', 'collected'):
            raise ValueError('Unsupported payment summary.')
        win=self._payment_details.get(mode)
        if win is not None and win.winfo_exists():
            win.lift();win.focus_set();win.refresh()
            return win
        win=PaymentBreakdownWindow(self.app,mode)
        self._payment_details[mode]=win
        win.protocol('WM_DELETE_WINDOW',lambda k=mode:self._close_payment_breakdown(k))
        return win

    def _close_payment_breakdown(self, mode):
        win=self._payment_details.pop(mode,None)
        if win is not None and win.winfo_exists():win.destroy()

    def _open_by_click(self, event):
        if self.tree.identify_region(event.x, event.y) != "cell":
            return
        investor_id = self.tree.identify_row(event.y)
        if investor_id in self._current_ids:
            self.after_idle(lambda ident=investor_id: self.open_investor(ident))

    def open_selected(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("Select investor", "Select an investor to view their stock.", parent=self)
            return
        self.open_investor(selected[0])

    def open_investor(self, investor_id):
        if investor_id not in self._current_ids:
            return
        prior = self._details.get(investor_id)
        if prior is not None and prior.winfo_exists():
            prior.lift()
            prior.focus_set()
            prior.refresh()
            return
        window = InvestorStockWindow(self.app, investor_id)
        self._details[investor_id] = window
        window.protocol("WM_DELETE_WINDOW", lambda i=investor_id: self._close_details(i))

    def _close_details(self, investor_id):
        window = self._details.pop(investor_id, None)
        if window is not None and window.winfo_exists():
            window.destroy()


class InvestorStockWindow(tk.Toplevel):
    """Separate window with one investor's stock, product cost values and inventory batches."""

    def __init__(self, app, investor_id):
        super().__init__(app)
        self.app = app
        self.investor_id = investor_id
        self.products = {}
        self.title("Investor Inventory Details — Motorcycle Spare Parts")
        self.geometry(f"{min(1200,max(480,app.winfo_width()-25))}x{min(730,max(350,app.winfo_height()-30))}")
        self.minsize(480, 350)
        self.transient(app)

        from .page_scroll import ScrollPage
        scroll=ScrollPage(self);scroll.pack(fill='both',expand=True)
        wrapper = ttk.Frame(scroll.body, padding=17)
        wrapper.pack(fill="both", expand=True)
        scroll.install_content(wrapper)
        self.scroll_host=scroll
        top = ttk.Frame(wrapper)
        top.pack(fill="x", pady=(0, 8))
        self.title_var = tk.StringVar(value="Investor inventory")
        ttk.Label(top, textvariable=self.title_var, style="Page.TLabel").pack(side="left")
        ttk.Button(top, text="Back to dashboard", command=self.destroy).pack(side="right")
        ttk.Label(wrapper, text="Remaining inventory is valued at actual purchase cost, not selling price. Defective quantities are unvalued.").pack(anchor="w", pady=(0, 10))

        summary = ttk.Frame(wrapper)
        summary.pack(fill="x", pady=(0, 11))
        self.total_var = tk.StringVar(value="—")
        self.products_var = tk.StringVar(value="—")
        self.defective_var = tk.StringVar(value="—")
        for col, (label, var) in enumerate((
            ("AVAILABLE STOCK VALUE", self.total_var),
            ("PRODUCT TYPES IN STOCK", self.products_var),
            ("DEFECTIVE QUANTITIES", self.defective_var),
        )):
            tile = ttk.LabelFrame(summary, text=label, padding=(12, 9))
            tile.grid(row=0, column=col, sticky="nsew", padx=5)
            summary.columnconfigure(col, weight=1, uniform="investor_summary")
            ttk.Label(tile, textvariable=var, font=("Segoe UI", 16, "bold")).pack(anchor="w")

        searchrow = ttk.Frame(wrapper)
        searchrow.pack(fill="x", pady=(0, 8))
        ttk.Label(searchrow, text="Search by SKU, product or motorcycle:").pack(side="left", padx=(0, 8))
        self.search = ttk.Entry(searchrow)
        self.search.pack(side="left", expand=True, fill="x")
        self.search.bind("<KeyRelease>", lambda _: self.apply_filter())
        ttk.Button(searchrow, text="Refresh", command=self.refresh).pack(side="left", padx=(8, 0))

        frame = ttk.Frame(wrapper)
        frame.pack(fill="both", expand=True)
        defs = (
            ("sku", "SKU", 110, "w"),
            ("product", "Product", 200, "w"),
            ("models", "Compatible motorcycles", 265, "w"),
            ("unit", "Unit", 90, "w"),
            ("available", "Available", 115, "e"),
            ("defective", "Defective", 100, "e"),
            ("value", "Actual purchase cost", 170, "e"),
        )
        self.tree = ttk.Treeview(frame, columns=[x[0] for x in defs], show="headings", selectmode="browse")
        for key, label, width, anchor in defs:
            self.tree.heading(key, text=label)
            self.tree.column(key, width=width, minwidth=70, anchor=anchor)
        vs = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        hs = ttk.Scrollbar(frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vs.grid(row=0, column=1, sticky="ns")
        hs.grid(row=1, column=0, sticky="ew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        self.tree.bind("<Double-1>", lambda _: self.view_layers())

        footer = ttk.Frame(wrapper)
        footer.pack(fill="x", pady=(9, 0))
        ttk.Button(footer, text="View selected product's purchase-cost details", command=self.view_layers).pack(side="left")
        self.filtered_var = tk.StringVar(value="")
        ttk.Label(footer, textvariable=self.filtered_var).pack(side="right")
        self.refresh()

    def refresh(self):
        try:
            investor, rows = investor_products(self.app.conn, self.investor_id)
        except (StockValuationError, ValueError, sqlite3.Error) as exc:
            self.products.clear()
            for item in self.tree.get_children():
                self.tree.delete(item)
            messagebox.showerror("Investor stock unavailable", str(exc), parent=self)
            return
        self.title_var.set(f"{investor['name']}  ·  {investor['code']}")
        self.total_var.set(format_pkr(investor["value_paisa"]))
        self.products_var.set(str(investor["product_count"]))
        self.defective_var.set(f"{sum(1 for r in rows if r['defective'] > 0)} product types")
        self.products = {r["id"]: r for r in rows}
        self.apply_filter()

    def apply_filter(self):
        text = self.search.get().strip().casefold()
        for item in self.tree.get_children():
            self.tree.delete(item)
        displayed = 0
        for product_id, row in self.products.items():
            if text and text not in " ".join((row["sku"], row["product_name"],
                                              row["compatible_motorcycles"])).casefold():
                continue
            self.tree.insert("", "end", iid=product_id, values=(
                row["sku"], row["product_name"], row["compatible_motorcycles"], row["unit"],
                quantity_text(row["available"]), quantity_text(row["defective"]),
                format_pkr(row["value_paisa"]),
            ))
            displayed += 1
        self.filtered_var.set(f"Showing {displayed} of {len(self.products)} products · Totals include all investor stock")

    def view_layers(self):
        selection = self.tree.selection()
        if not selection or selection[0] not in self.products:
            messagebox.showinfo("Select product", "Select a product row to view its purchase-cost layers.", parent=self)
            return
        row = self.products[selection[0]]
        window = tk.Toplevel(self)
        window.title(f"Purchase Cost Details — {row['sku']}")
        window.geometry("870x400")
        window.transient(self)
        wrap = ttk.Frame(window, padding=14)
        wrap.pack(fill="both", expand=True)
        ttk.Label(wrap, text=f"{row['product_name']} · {row['sku']}", style="Page.TLabel").pack(anchor="w", pady=(0, 5))
        ttk.Label(wrap, text="Remaining inventory batches belonging to this investor. All monetary figures are purchase costs.").pack(anchor="w", pady=(0, 10))
        cols = ("date", "type", "reference", "qty", "cost", "value")
        spec = (("date", "Received at", 170), ("type", "Batch type", 100),
                ("reference", "Reference", 145), ("qty", "Remaining qty", 105),
                ("cost", "Unit cost", 110), ("value", "Batch value", 125))
        scrollbox=ttk.Frame(wrap)
        # The purchase-cost detail table must be accessible at a narrow popup width.
        view=ttk.Treeview(scrollbox, columns=cols, show='headings')
        for key,label,width in spec:
            view.heading(key,text=label)
            view.column(key,width=width,anchor='e' if key in ('qty','cost','value') else 'w')
        vy=ttk.Scrollbar(scrollbox,orient='vertical',command=view.yview)
        vx=ttk.Scrollbar(scrollbox,orient='horizontal',command=view.xview)
        view.configure(yscrollcommand=vy.set,xscrollcommand=vx.set)
        view.grid(row=0,column=0,sticky='nsew');vy.grid(row=0,column=1,sticky='ns');vx.grid(row=1,column=0,sticky='ew')
        scrollbox.rowconfigure(0,weight=1);scrollbox.columnconfigure(0,weight=1)
        scrollbox.pack(fill='both',expand=True)
        for layer in row["layers"]:
            view.insert("", "end", values=(
                layer["received_at"], layer["batch_type"], layer["reference"],
                quantity_text(layer["quantity"]), format_pkr(layer["unit_cost_paisa"]),
                format_pkr(layer["value_paisa"]),
            ))
        ttk.Label(wrap, text=f"Product's available actual purchase cost value: {format_pkr(row['value_paisa'])}").pack(anchor="e", pady=(9, 0))
        ttk.Button(wrap, text="Close", command=window.destroy).pack(anchor="e", pady=(7, 0))
