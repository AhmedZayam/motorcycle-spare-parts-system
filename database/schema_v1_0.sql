-- Motorcycle Spare Parts Inventory & Sales Management System
-- Logical/physical schema v1.0
-- Target: SQLite local database. Use UUID TEXT primary keys so IDs survive cloud sync.
-- Monetary values use NUMERIC(14,2) in PKR. Enable PRAGMA foreign_keys = ON per connection.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS company_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    business_name TEXT NOT NULL,
    logo_path TEXT,
    address TEXT,
    contact_number TEXT,
    email TEXT,
    ntn_strn TEXT,
    currency_code TEXT NOT NULL DEFAULT 'PKR',
    currency_symbol TEXT NOT NULL DEFAULT 'Rs.',
    tax_enabled INTEGER NOT NULL DEFAULT 0 CHECK (tax_enabled IN (0,1)),
    tax_percentage NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (tax_percentage >= 0),
    updated_at TEXT NOT NULL
);

-- One shared shop login, as specified in the SRS (no operator-level accounts).
CREATE TABLE IF NOT EXISTS shop_user (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS investors (
    id TEXT PRIMARY KEY,
    investor_code TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL,
    phone TEXT,
    email TEXT,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS investor_accounts (
    id TEXT PRIMARY KEY,
    investor_id TEXT NOT NULL UNIQUE REFERENCES investors(id),
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
    password_changed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS suppliers (
    id TEXT PRIMARY KEY,
    supplier_name TEXT NOT NULL,
    phone TEXT,
    address TEXT,
    is_primary INTEGER NOT NULL DEFAULT 0 CHECK (is_primary IN (0,1)),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    id TEXT PRIMARY KEY,
    sku TEXT NOT NULL UNIQUE,
    product_name TEXT NOT NULL,
    unit_name TEXT NOT NULL,
    default_selling_price NUMERIC(14,2) NOT NULL DEFAULT 0 CHECK (default_selling_price >= 0),
    minimum_stock_qty NUMERIC(14,3) NOT NULL DEFAULT 0 CHECK (minimum_stock_qty >= 0),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS motorcycle_models (
    id TEXT PRIMARY KEY,
    make_name TEXT,
    model_name TEXT NOT NULL,
    model_year TEXT,
    UNIQUE(make_name, model_name, model_year)
);

CREATE TABLE IF NOT EXISTS product_compatibility (
    product_id TEXT NOT NULL REFERENCES products(id),
    motorcycle_model_id TEXT NOT NULL REFERENCES motorcycle_models(id),
    notes TEXT,
    PRIMARY KEY (product_id, motorcycle_model_id)
);

-- Incoming inventory header; each line below allocates a product quantity to one investor.
CREATE TABLE IF NOT EXISTS purchase_entries (
    id TEXT PRIMARY KEY,
    supplier_id TEXT REFERENCES suppliers(id),
    supplier_invoice_number TEXT NOT NULL,
    supplier_invoice_date TEXT NOT NULL,
    entry_timestamp TEXT NOT NULL,
    remarks TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(supplier_id, supplier_invoice_number, supplier_invoice_date)
);

CREATE TABLE IF NOT EXISTS purchase_lines (
    id TEXT PRIMARY KEY,
    purchase_entry_id TEXT NOT NULL REFERENCES purchase_entries(id),
    product_id TEXT NOT NULL REFERENCES products(id),
    investor_id TEXT NOT NULL REFERENCES investors(id),
    quantity_received NUMERIC(14,3) NOT NULL CHECK (quantity_received > 0),
    purchase_price_per_unit NUMERIC(14,2) NOT NULL CHECK (purchase_price_per_unit >= 0),
    line_total NUMERIC(14,2) NOT NULL CHECK (line_total >= 0),
    created_at TEXT NOT NULL
);

-- One FIFO batch per investor/product purchase allocation.
CREATE TABLE IF NOT EXISTS inventory_batches (
    id TEXT PRIMARY KEY,
    purchase_line_id TEXT UNIQUE REFERENCES purchase_lines(id),
    product_id TEXT NOT NULL REFERENCES products(id),
    investor_id TEXT NOT NULL REFERENCES investors(id),
    batch_type TEXT NOT NULL CHECK (batch_type IN ('PURCHASE','RETURN','ADJUSTMENT')),
    original_quantity NUMERIC(14,3) NOT NULL CHECK (original_quantity >= 0),
    remaining_quantity NUMERIC(14,3) NOT NULL CHECK (remaining_quantity >= 0),
    unit_cost NUMERIC(14,2) NOT NULL CHECK (unit_cost >= 0),
    received_at TEXT NOT NULL,
    source_reference TEXT
);

-- Current stock snapshot for fast shop screens; must reconcile to batches + defective stock.
CREATE TABLE IF NOT EXISTS inventory_balances (
    product_id TEXT NOT NULL REFERENCES products(id),
    investor_id TEXT NOT NULL REFERENCES investors(id),
    available_qty NUMERIC(14,3) NOT NULL DEFAULT 0 CHECK (available_qty >= 0),
    defective_qty NUMERIC(14,3) NOT NULL DEFAULT 0 CHECK (defective_qty >= 0),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (product_id, investor_id)
);

CREATE TABLE IF NOT EXISTS stock_adjustments (
    id TEXT PRIMARY KEY,
    product_id TEXT NOT NULL REFERENCES products(id),
    investor_id TEXT NOT NULL REFERENCES investors(id),
    adjustment_type TEXT NOT NULL CHECK (adjustment_type IN ('INCREASE','DECREASE')),
    quantity NUMERIC(14,3) NOT NULL CHECK (quantity > 0),
    unit_cost NUMERIC(14,2),
    reason TEXT NOT NULL,
    adjustment_timestamp TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- Sale header also carries the centralized, never-reused invoice number.
CREATE TABLE IF NOT EXISTS sales (
    id TEXT PRIMARY KEY,
    invoice_number TEXT NOT NULL UNIQUE,
    sale_type TEXT NOT NULL CHECK (sale_type IN ('PRE_ORDER','DISTRIBUTION_RUN')),
    actual_sale_date TEXT NOT NULL,
    entry_timestamp TEXT NOT NULL,
    customer_id TEXT REFERENCES customers(id),
    customer_name_snapshot TEXT,
    customer_shop_snapshot TEXT,
    customer_phone_snapshot TEXT,
    customer_address_snapshot TEXT,
    subtotal NUMERIC(14,2) NOT NULL DEFAULT 0,
    item_discount_total NUMERIC(14,2) NOT NULL DEFAULT 0,
    invoice_discount_total NUMERIC(14,2) NOT NULL DEFAULT 0,
    taxable_amount NUMERIC(14,2) NOT NULL DEFAULT 0,
    tax_percentage NUMERIC(5,2) NOT NULL DEFAULT 0,
    tax_amount NUMERIC(14,2) NOT NULL DEFAULT 0,
    grand_total NUMERIC(14,2) NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'FINALIZED' CHECK (status IN ('FINALIZED','CANCELLED')),
    remarks TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS customers (
    id TEXT PRIMARY KEY,
    customer_name TEXT NOT NULL,
    shop_name TEXT,
    phone_number TEXT,
    address TEXT,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- customer_id on sales is intentionally not a hard FK because quick sales may be unsaved.
CREATE INDEX IF NOT EXISTS idx_customers_name ON customers(customer_name);
CREATE INDEX IF NOT EXISTS idx_customers_shop ON customers(shop_name);
CREATE INDEX IF NOT EXISTS idx_customers_phone ON customers(phone_number);

CREATE TABLE IF NOT EXISTS sale_items (
    id TEXT PRIMARY KEY,
    sale_id TEXT NOT NULL REFERENCES sales(id),
    product_id TEXT NOT NULL REFERENCES products(id),
    motorcycle_model_id TEXT REFERENCES motorcycle_models(id),
    quantity NUMERIC(14,3) NOT NULL CHECK (quantity > 0),
    unit_name_snapshot TEXT NOT NULL,
    selling_price_per_unit NUMERIC(14,2) NOT NULL CHECK (selling_price_per_unit >= 0),
    gross_amount NUMERIC(14,2) NOT NULL,
    item_discount_amount NUMERIC(14,2) NOT NULL DEFAULT 0,
    line_net_before_invoice_discount NUMERIC(14,2) NOT NULL,
    created_at TEXT NOT NULL
);

-- A sale item may be supplied by more than one investor.
CREATE TABLE IF NOT EXISTS sale_allocations (
    id TEXT PRIMARY KEY,
    sale_item_id TEXT NOT NULL REFERENCES sale_items(id),
    investor_id TEXT NOT NULL REFERENCES investors(id),
    quantity NUMERIC(14,3) NOT NULL CHECK (quantity > 0),
    allocated_invoice_discount NUMERIC(14,2) NOT NULL DEFAULT 0,
    net_sales_revenue NUMERIC(14,2) NOT NULL DEFAULT 0,
    fifo_cogs NUMERIC(14,2) NOT NULL DEFAULT 0,
    investor_consent_confirmed INTEGER NOT NULL DEFAULT 0 CHECK (investor_consent_confirmed IN (0,1)),
    created_at TEXT NOT NULL
);

-- Records exactly which FIFO batches were consumed by each investor allocation.
CREATE TABLE IF NOT EXISTS fifo_consumptions (
    id TEXT PRIMARY KEY,
    sale_allocation_id TEXT NOT NULL REFERENCES sale_allocations(id),
    inventory_batch_id TEXT NOT NULL REFERENCES inventory_batches(id),
    quantity_consumed NUMERIC(14,3) NOT NULL CHECK (quantity_consumed > 0),
    unit_cost NUMERIC(14,2) NOT NULL,
    total_cost NUMERIC(14,2) NOT NULL
);

-- Investor share of the invoice receivable, used for proportional payment allocation.
CREATE TABLE IF NOT EXISTS invoice_investor_balances (
    id TEXT PRIMARY KEY,
    sale_id TEXT NOT NULL REFERENCES sales(id),
    investor_id TEXT NOT NULL REFERENCES investors(id),
    net_receivable NUMERIC(14,2) NOT NULL DEFAULT 0,
    amount_paid NUMERIC(14,2) NOT NULL DEFAULT 0,
    outstanding_amount NUMERIC(14,2) NOT NULL DEFAULT 0,
    UNIQUE(sale_id, investor_id)
);

CREATE TABLE IF NOT EXISTS customer_payments (
    id TEXT PRIMARY KEY,
    payment_date TEXT NOT NULL,
    amount NUMERIC(14,2) NOT NULL CHECK (amount > 0),
    payment_method TEXT NOT NULL CHECK (payment_method IN ('CASH','BANK_TRANSFER','EASYPAISA','JAZZCASH','CHEQUE','OTHER')),
    other_method_name TEXT,
    reference_number TEXT,
    remarks TEXT,
    created_at TEXT NOT NULL
);

-- One payment can be manually split across multiple outstanding invoices.
CREATE TABLE IF NOT EXISTS payment_invoice_allocations (
    id TEXT PRIMARY KEY,
    payment_id TEXT NOT NULL REFERENCES customer_payments(id),
    sale_id TEXT NOT NULL REFERENCES sales(id),
    amount_allocated NUMERIC(14,2) NOT NULL CHECK (amount_allocated > 0),
    UNIQUE(payment_id, sale_id)
);

CREATE TABLE IF NOT EXISTS payment_investor_allocations (
    id TEXT PRIMARY KEY,
    payment_invoice_allocation_id TEXT NOT NULL REFERENCES payment_invoice_allocations(id),
    investor_id TEXT NOT NULL REFERENCES investors(id),
    amount_allocated NUMERIC(14,2) NOT NULL CHECK (amount_allocated >= 0),
    UNIQUE(payment_invoice_allocation_id, investor_id)
);

CREATE TABLE IF NOT EXISTS sales_returns (
    id TEXT PRIMARY KEY,
    return_reference TEXT NOT NULL UNIQUE,
    original_sale_id TEXT REFERENCES sales(id),
    customer_name_snapshot TEXT,
    customer_phone_snapshot TEXT,
    return_date TEXT NOT NULL,
    return_reason TEXT,
    remarks TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sales_return_lines (
    id TEXT PRIMARY KEY,
    sales_return_id TEXT NOT NULL REFERENCES sales_returns(id),
    sale_item_id TEXT REFERENCES sale_items(id),
    product_id TEXT NOT NULL REFERENCES products(id),
    investor_id TEXT NOT NULL REFERENCES investors(id),
    quantity_returned NUMERIC(14,3) NOT NULL CHECK (quantity_returned > 0),
    product_condition TEXT NOT NULL CHECK (product_condition IN ('GOOD_RESELLABLE','DEFECTIVE')),
    restored_batch_id TEXT REFERENCES inventory_batches(id),
    created_at TEXT NOT NULL
);

-- Purchase returns are included because the SRS requires purchase-return reporting
-- and investor portal visibility, although factory procurement itself is out of scope.
CREATE TABLE IF NOT EXISTS purchase_returns (
    id TEXT PRIMARY KEY,
    return_reference TEXT NOT NULL UNIQUE,
    purchase_entry_id TEXT REFERENCES purchase_entries(id),
    supplier_id TEXT REFERENCES suppliers(id),
    return_date TEXT NOT NULL,
    reason TEXT,
    remarks TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS purchase_return_lines (
    id TEXT PRIMARY KEY,
    purchase_return_id TEXT NOT NULL REFERENCES purchase_returns(id),
    purchase_line_id TEXT REFERENCES purchase_lines(id),
    inventory_batch_id TEXT REFERENCES inventory_batches(id),
    product_id TEXT NOT NULL REFERENCES products(id),
    investor_id TEXT NOT NULL REFERENCES investors(id),
    quantity_returned NUMERIC(14,3) NOT NULL CHECK (quantity_returned > 0),
    unit_cost NUMERIC(14,2) NOT NULL CHECK (unit_cost >= 0),
    line_total NUMERIC(14,2) NOT NULL CHECK (line_total >= 0),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS invoice_cancellations (
    id TEXT PRIMARY KEY,
    sale_id TEXT NOT NULL UNIQUE REFERENCES sales(id),
    cancellation_date TEXT NOT NULL,
    reason TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS credit_notes (
    id TEXT PRIMARY KEY,
    credit_note_number TEXT NOT NULL UNIQUE,
    original_sale_id TEXT NOT NULL REFERENCES sales(id),
    issue_date TEXT NOT NULL,
    reason TEXT,
    total_amount NUMERIC(14,2) NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS credit_note_lines (
    id TEXT PRIMARY KEY,
    credit_note_id TEXT NOT NULL REFERENCES credit_notes(id),
    sale_item_id TEXT REFERENCES sale_items(id),
    product_id TEXT NOT NULL REFERENCES products(id),
    quantity NUMERIC(14,3) NOT NULL DEFAULT 0,
    amount NUMERIC(14,2) NOT NULL CHECK (amount >= 0),
    stock_return_processed INTEGER NOT NULL DEFAULT 0 CHECK (stock_return_processed IN (0,1))
);

-- Collective factory/supplier payment register; deliberately not investor-allocated.
CREATE TABLE IF NOT EXISTS supplier_payments (
    id TEXT PRIMARY KEY,
    supplier_id TEXT REFERENCES suppliers(id),
    payment_date TEXT NOT NULL,
    amount NUMERIC(14,2) NOT NULL CHECK (amount > 0),
    payment_method TEXT,
    remarks TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS expense_categories (
    id TEXT PRIMARY KEY,
    category_name TEXT NOT NULL UNIQUE,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1))
);

CREATE TABLE IF NOT EXISTS business_expenses (
    id TEXT PRIMARY KEY,
    expense_date TEXT NOT NULL,
    category_id TEXT REFERENCES expense_categories(id),
    description TEXT NOT NULL,
    amount NUMERIC(14,2) NOT NULL CHECK (amount > 0),
    payment_method TEXT,
    remarks TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS activity_logs (
    id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    transaction_type TEXT,
    transaction_id TEXT,
    event_timestamp TEXT NOT NULL,
    details TEXT
);

CREATE TABLE IF NOT EXISTS sync_outbox (
    id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    operation TEXT NOT NULL CHECK (operation IN ('INSERT','UPDATE','DELETE')),
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    synced_at TEXT,
    sync_status TEXT NOT NULL DEFAULT 'PENDING' CHECK (sync_status IN ('PENDING','SYNCED','FAILED')),
    retry_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
    -- Each outbox row is a distinct event; a record may be updated many times.
);

CREATE TABLE IF NOT EXISTS sync_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    last_successful_sync_at TEXT,
    last_attempt_at TEXT,
    sync_status TEXT NOT NULL DEFAULT 'IDLE' CHECK (sync_status IN ('IDLE','RUNNING','FAILED')),
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS backup_records (
    id TEXT PRIMARY KEY,
    backup_type TEXT NOT NULL CHECK (backup_type IN ('AUTOMATIC_LOCAL','MANUAL_LOCAL','USB_EXTERNAL','CLOUD')),
    file_location TEXT NOT NULL,
    created_at TEXT NOT NULL,
    integrity_verified INTEGER NOT NULL DEFAULT 0 CHECK (integrity_verified IN (0,1)),
    file_checksum TEXT,
    notes TEXT
);

CREATE INDEX IF NOT EXISTS idx_purchase_lines_product_investor ON purchase_lines(product_id, investor_id);
CREATE INDEX IF NOT EXISTS idx_batches_fifo ON inventory_batches(product_id, investor_id, received_at);
CREATE INDEX IF NOT EXISTS idx_sales_actual_date ON sales(actual_sale_date);
CREATE INDEX IF NOT EXISTS idx_sales_customer_snapshot ON sales(customer_phone_snapshot);
CREATE INDEX IF NOT EXISTS idx_sale_items_sale ON sale_items(sale_id);
CREATE INDEX IF NOT EXISTS idx_sale_allocations_investor ON sale_allocations(investor_id);
CREATE INDEX IF NOT EXISTS idx_payments_date ON customer_payments(payment_date);
CREATE INDEX IF NOT EXISTS idx_returns_date ON sales_returns(return_date);
CREATE INDEX IF NOT EXISTS idx_activity_timestamp ON activity_logs(event_timestamp);
CREATE INDEX IF NOT EXISTS idx_sync_pending ON sync_outbox(sync_status, created_at);

CREATE INDEX IF NOT EXISTS idx_purchase_returns_date ON purchase_returns(return_date);
