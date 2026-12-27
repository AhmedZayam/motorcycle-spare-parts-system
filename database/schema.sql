-- Motorcycle Spare Parts Inventory & Sales Management System
-- Logical/physical schema v1.1
-- Target: SQLite local database. Use UUID TEXT primary keys so IDs survive cloud sync.
-- Monetary values are stored as INTEGER paisa (100 paisa = Rs. 1.00). Quantities retain NUMERIC(14,3).

PRAGMA foreign_keys = ON;
PRAGMA user_version = 101;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    version_name TEXT NOT NULL,
    applied_at TEXT NOT NULL,
    checksum_sha256 TEXT NOT NULL
);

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
    default_selling_price_paisa INTEGER NOT NULL DEFAULT 0 CHECK (default_selling_price_paisa >= 0) CHECK (typeof(default_selling_price_paisa) = 'integer'),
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
    purchase_price_per_unit_paisa INTEGER NOT NULL CHECK (purchase_price_per_unit_paisa >= 0) CHECK (typeof(purchase_price_per_unit_paisa) = 'integer'),
    line_total_paisa INTEGER NOT NULL CHECK (line_total_paisa >= 0) CHECK (typeof(line_total_paisa) = 'integer'),
    created_at TEXT NOT NULL
);

-- One FIFO batch per investor/product purchase allocation.
CREATE TABLE IF NOT EXISTS inventory_batches (
    id TEXT PRIMARY KEY,
    purchase_line_id TEXT UNIQUE REFERENCES purchase_lines(id),
    stock_adjustment_id TEXT UNIQUE REFERENCES stock_adjustments(id),
    sales_return_line_id TEXT UNIQUE REFERENCES sales_return_lines(id) DEFERRABLE INITIALLY DEFERRED,
    product_id TEXT NOT NULL REFERENCES products(id),
    investor_id TEXT NOT NULL REFERENCES investors(id),
    batch_type TEXT NOT NULL CHECK (batch_type IN ('PURCHASE','RETURN','ADJUSTMENT')),
    original_quantity NUMERIC(14,3) NOT NULL CHECK (original_quantity >= 0),
    remaining_quantity NUMERIC(14,3) NOT NULL CHECK (remaining_quantity >= 0),
    unit_cost_paisa INTEGER NOT NULL CHECK (unit_cost_paisa >= 0) CHECK (typeof(unit_cost_paisa) = 'integer'),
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
    unit_cost_paisa INTEGER CHECK (unit_cost_paisa IS NULL OR (typeof(unit_cost_paisa)='integer' AND unit_cost_paisa>=0)),
    reason TEXT NOT NULL,
    adjustment_timestamp TEXT NOT NULL,
    created_at TEXT NOT NULL,
    cost_trace_status TEXT NOT NULL DEFAULT 'NOT_REQUIRED'
        CHECK (cost_trace_status IN ('NOT_REQUIRED','COMPLETE','REVIEW_REQUIRED')),
    CHECK (adjustment_type <> 'INCREASE' OR unit_cost_paisa IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS stock_adjustment_batch_consumptions (
    id TEXT PRIMARY KEY,
    stock_adjustment_id TEXT NOT NULL REFERENCES stock_adjustments(id),
    inventory_batch_id TEXT NOT NULL REFERENCES inventory_batches(id),
    quantity_consumed NUMERIC(14,3) NOT NULL CHECK (quantity_consumed > 0),
    unit_cost_paisa INTEGER NOT NULL CHECK (unit_cost_paisa >= 0) CHECK (typeof(unit_cost_paisa) = 'integer'),
    total_cost_paisa INTEGER NOT NULL CHECK (total_cost_paisa >= 0) CHECK (typeof(total_cost_paisa) = 'integer'),
    created_at TEXT NOT NULL,
    UNIQUE(stock_adjustment_id, inventory_batch_id)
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
    subtotal_paisa INTEGER NOT NULL DEFAULT 0 CHECK (typeof(subtotal_paisa) = 'integer') CHECK (subtotal_paisa >= 0),
    item_discount_total_paisa INTEGER NOT NULL DEFAULT 0 CHECK (typeof(item_discount_total_paisa) = 'integer') CHECK (item_discount_total_paisa >= 0),
    invoice_discount_total_paisa INTEGER NOT NULL DEFAULT 0 CHECK (typeof(invoice_discount_total_paisa) = 'integer') CHECK (invoice_discount_total_paisa >= 0),
    taxable_amount_paisa INTEGER NOT NULL DEFAULT 0 CHECK (typeof(taxable_amount_paisa) = 'integer') CHECK (taxable_amount_paisa >= 0),
    tax_percentage NUMERIC(5,2) NOT NULL DEFAULT 0,
    tax_amount_paisa INTEGER NOT NULL DEFAULT 0 CHECK (typeof(tax_amount_paisa) = 'integer') CHECK (tax_amount_paisa >= 0),
    grand_total_paisa INTEGER NOT NULL DEFAULT 0 CHECK (typeof(grand_total_paisa) = 'integer') CHECK (grand_total_paisa >= 0),
    status TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT','FINALIZED','CANCELLED')),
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
    product_name_snapshot TEXT NOT NULL,
    sku_snapshot TEXT NOT NULL,
    snapshot_quality TEXT NOT NULL DEFAULT 'CAPTURED_AT_SALE'
        CHECK (snapshot_quality IN ('CAPTURED_AT_SALE','MIGRATED_CURRENT_CATALOG')),
    motorcycle_make_snapshot TEXT,
    motorcycle_model_snapshot TEXT,
    motorcycle_year_snapshot TEXT,
    quantity NUMERIC(14,3) NOT NULL CHECK (quantity > 0),
    unit_name_snapshot TEXT NOT NULL,
    selling_price_per_unit_paisa INTEGER NOT NULL CHECK (selling_price_per_unit_paisa >= 0) CHECK (typeof(selling_price_per_unit_paisa) = 'integer'),
    gross_amount_paisa INTEGER NOT NULL CHECK (typeof(gross_amount_paisa) = 'integer') CHECK (gross_amount_paisa >= 0),
    item_discount_amount_paisa INTEGER NOT NULL DEFAULT 0 CHECK (typeof(item_discount_amount_paisa) = 'integer') CHECK (item_discount_amount_paisa >= 0),
    line_net_before_invoice_discount_paisa INTEGER NOT NULL CHECK (typeof(line_net_before_invoice_discount_paisa) = 'integer') CHECK (line_net_before_invoice_discount_paisa >= 0),
    created_at TEXT NOT NULL
);

-- A sale item may be supplied by more than one investor.
CREATE TABLE IF NOT EXISTS sale_allocations (
    id TEXT PRIMARY KEY,
    sale_item_id TEXT NOT NULL REFERENCES sale_items(id),
    investor_id TEXT NOT NULL REFERENCES investors(id),
    quantity NUMERIC(14,3) NOT NULL CHECK (quantity > 0),
    allocated_invoice_discount_paisa INTEGER NOT NULL DEFAULT 0 CHECK (typeof(allocated_invoice_discount_paisa) = 'integer') CHECK (allocated_invoice_discount_paisa >= 0),
    net_sales_revenue_paisa INTEGER NOT NULL DEFAULT 0 CHECK (typeof(net_sales_revenue_paisa) = 'integer') CHECK (net_sales_revenue_paisa >= 0),
    fifo_cogs_paisa INTEGER NOT NULL DEFAULT 0 CHECK (typeof(fifo_cogs_paisa) = 'integer') CHECK (fifo_cogs_paisa >= 0),
    investor_consent_confirmed INTEGER NOT NULL DEFAULT 0 CHECK (investor_consent_confirmed IN (0,1)),
    created_at TEXT NOT NULL,
    UNIQUE(sale_item_id, investor_id)
);

-- Records exactly which FIFO batches were consumed by each investor allocation.
CREATE TABLE IF NOT EXISTS fifo_consumptions (
    id TEXT PRIMARY KEY,
    sale_allocation_id TEXT NOT NULL REFERENCES sale_allocations(id),
    inventory_batch_id TEXT NOT NULL REFERENCES inventory_batches(id),
    quantity_consumed NUMERIC(14,3) NOT NULL CHECK (quantity_consumed > 0),
    unit_cost_paisa INTEGER NOT NULL CHECK (typeof(unit_cost_paisa) = 'integer') CHECK (unit_cost_paisa >= 0),
    total_cost_paisa INTEGER NOT NULL CHECK (typeof(total_cost_paisa) = 'integer') CHECK (total_cost_paisa >= 0)
);

-- Investor share of the invoice receivable, used for proportional payment allocation.
CREATE TABLE IF NOT EXISTS invoice_investor_balances (
    id TEXT PRIMARY KEY,
    sale_id TEXT NOT NULL REFERENCES sales(id),
    investor_id TEXT NOT NULL REFERENCES investors(id),
    net_receivable_paisa INTEGER NOT NULL DEFAULT 0 CHECK (typeof(net_receivable_paisa) = 'integer') CHECK (net_receivable_paisa >= 0),
    amount_paid_paisa INTEGER NOT NULL DEFAULT 0 CHECK (typeof(amount_paid_paisa) = 'integer') CHECK (amount_paid_paisa >= 0),
    outstanding_amount_paisa INTEGER NOT NULL DEFAULT 0 CHECK (typeof(outstanding_amount_paisa) = 'integer') CHECK (outstanding_amount_paisa >= 0),
    UNIQUE(sale_id, investor_id)
);

CREATE TABLE IF NOT EXISTS customer_payments (
    id TEXT PRIMARY KEY,
    payment_date TEXT NOT NULL,
    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0) CHECK (typeof(amount_paisa) = 'integer'),
    allocation_status TEXT NOT NULL DEFAULT 'DRAFT'
        CHECK (allocation_status IN ('DRAFT','ALLOCATED','REVIEW_REQUIRED')),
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
    amount_allocated_paisa INTEGER NOT NULL CHECK (amount_allocated_paisa > 0) CHECK (typeof(amount_allocated_paisa) = 'integer'),
    UNIQUE(payment_id, sale_id)
);

CREATE TABLE IF NOT EXISTS payment_investor_allocations (
    id TEXT PRIMARY KEY,
    payment_invoice_allocation_id TEXT NOT NULL REFERENCES payment_invoice_allocations(id),
    investor_id TEXT NOT NULL REFERENCES investors(id),
    amount_allocated_paisa INTEGER NOT NULL CHECK (amount_allocated_paisa >= 0) CHECK (typeof(amount_allocated_paisa) = 'integer'),
    UNIQUE(payment_invoice_allocation_id, investor_id)
);

CREATE TABLE IF NOT EXISTS sales_returns (
    id TEXT PRIMARY KEY,
    return_reference TEXT NOT NULL UNIQUE,
    idempotency_key TEXT NOT NULL UNIQUE,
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
    cost_source_batch_id TEXT REFERENCES inventory_batches(id),
    restored_batch_id TEXT REFERENCES inventory_batches(id) DEFERRABLE INITIALLY DEFERRED,
    unit_cost_paisa INTEGER NOT NULL CHECK (typeof(unit_cost_paisa)='integer' AND unit_cost_paisa>=0),
    returned_cost_paisa INTEGER NOT NULL CHECK (typeof(returned_cost_paisa)='integer' AND returned_cost_paisa>=0),
    cost_trace_status TEXT NOT NULL CHECK (cost_trace_status IN ('SOURCE_BATCH','MANUAL_COST','REVIEW_REQUIRED')),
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
    unit_cost_paisa INTEGER NOT NULL CHECK (unit_cost_paisa >= 0) CHECK (typeof(unit_cost_paisa) = 'integer'),
    line_total_paisa INTEGER NOT NULL CHECK (line_total_paisa >= 0) CHECK (typeof(line_total_paisa) = 'integer'),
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
    sales_return_id TEXT REFERENCES sales_returns(id),
    issue_date TEXT NOT NULL,
    reason TEXT,
    total_amount_paisa INTEGER NOT NULL DEFAULT 0 CHECK (typeof(total_amount_paisa) = 'integer') CHECK (total_amount_paisa >= 0),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS credit_note_lines (
    id TEXT PRIMARY KEY,
    credit_note_id TEXT NOT NULL REFERENCES credit_notes(id),
    sale_item_id TEXT REFERENCES sale_items(id),
    product_id TEXT NOT NULL REFERENCES products(id),
    investor_id TEXT REFERENCES investors(id),
    sales_return_line_id TEXT REFERENCES sales_return_lines(id),
    attribution_status TEXT NOT NULL DEFAULT 'CONFIRMED'
        CHECK (attribution_status IN ('CONFIRMED','REVIEW_REQUIRED')),
    quantity NUMERIC(14,3) NOT NULL DEFAULT 0 CHECK (quantity >= 0),
    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0) CHECK (typeof(amount_paisa) = 'integer')
);

-- Collective factory/supplier payment register; deliberately not investor-allocated.
CREATE TABLE IF NOT EXISTS supplier_payments (
    id TEXT PRIMARY KEY,
    supplier_id TEXT REFERENCES suppliers(id),
    payment_date TEXT NOT NULL,
    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0) CHECK (typeof(amount_paisa) = 'integer'),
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
    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0) CHECK (typeof(amount_paisa) = 'integer'),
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
    idempotency_key TEXT NOT NULL UNIQUE,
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




CREATE INDEX IF NOT EXISTS idx_credit_notes_return ON credit_notes(sales_return_id);
CREATE INDEX IF NOT EXISTS idx_credit_note_lines_return_line ON credit_note_lines(sales_return_line_id);
CREATE INDEX IF NOT EXISTS idx_stock_adjustment_consumptions_adjustment ON stock_adjustment_batch_consumptions(stock_adjustment_id);
CREATE INDEX IF NOT EXISTS idx_stock_adjustment_consumptions_batch ON stock_adjustment_batch_consumptions(inventory_batch_id);
CREATE INDEX IF NOT EXISTS idx_sales_return_lines_item_investor ON sales_return_lines(sale_item_id, investor_id);
CREATE INDEX IF NOT EXISTS idx_payment_allocations_sale ON payment_invoice_allocations(sale_id);

CREATE TRIGGER IF NOT EXISTS trg_invoice_cancellation_guard
BEFORE INSERT ON invoice_cancellations
BEGIN
    SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM sales WHERE id=NEW.sale_id AND status='FINALIZED')
        THEN RAISE(ABORT,'Only a finalized invoice can be cancelled.') END;
    SELECT CASE WHEN EXISTS (SELECT 1 FROM payment_invoice_allocations WHERE sale_id=NEW.sale_id)
        THEN RAISE(ABORT,'Invoice cannot be cancelled because customer payment has been allocated.') END;
    SELECT CASE WHEN EXISTS (SELECT 1 FROM sales_returns WHERE original_sale_id=NEW.sale_id)
      OR EXISTS (SELECT 1 FROM sales_return_lines srl JOIN sale_items si ON si.id=srl.sale_item_id WHERE si.sale_id=NEW.sale_id)
        THEN RAISE(ABORT,'Invoice cannot be cancelled because a physical return has been recorded.') END;
    SELECT CASE WHEN EXISTS (SELECT 1 FROM credit_notes WHERE original_sale_id=NEW.sale_id)
        THEN RAISE(ABORT,'Invoice cannot be cancelled because a credit note has already been issued.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_sales_cancel_requires_record
BEFORE UPDATE OF status ON sales
WHEN NEW.status='CANCELLED' AND OLD.status<>'CANCELLED'
BEGIN
    SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM invoice_cancellations WHERE sale_id=OLD.id)
        THEN RAISE(ABORT,'Create an invoice cancellation record before changing invoice status.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_sales_finalized_fields_immutable
BEFORE UPDATE OF invoice_number,sale_type,actual_sale_date,entry_timestamp,customer_id,
 customer_name_snapshot,customer_shop_snapshot,customer_phone_snapshot,customer_address_snapshot,
 subtotal_paisa,item_discount_total_paisa,invoice_discount_total_paisa,taxable_amount_paisa,
 tax_percentage,tax_amount_paisa,grand_total_paisa,remarks
ON sales WHEN OLD.status IN ('FINALIZED','CANCELLED')
BEGIN SELECT RAISE(ABORT,'Finalized invoices cannot be edited.'); END;

CREATE TRIGGER IF NOT EXISTS trg_sales_finalized_no_delete
BEFORE DELETE ON sales WHEN OLD.status IN ('FINALIZED','CANCELLED')
BEGIN SELECT RAISE(ABORT,'Finalized invoices cannot be deleted.'); END;

CREATE TRIGGER IF NOT EXISTS trg_sales_return_line_allocation_guard
BEFORE INSERT ON sales_return_lines WHEN NEW.sale_item_id IS NOT NULL
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM sale_allocations sa JOIN sale_items si ON si.id=sa.sale_item_id
        WHERE sa.sale_item_id=NEW.sale_item_id AND sa.investor_id=NEW.investor_id
          AND si.product_id=NEW.product_id
    ) THEN RAISE(ABORT,'Return investor/product does not match the original sale allocation.') END;
    SELECT CASE WHEN NEW.quantity_returned > (
        SELECT COALESCE(MAX(sa.quantity),0) - COALESCE((
            SELECT SUM(x.quantity_returned) FROM sales_return_lines x
            WHERE x.sale_item_id=NEW.sale_item_id AND x.investor_id=NEW.investor_id
        ),0)
        FROM sale_allocations sa
        WHERE sa.sale_item_id=NEW.sale_item_id AND sa.investor_id=NEW.investor_id
    ) THEN RAISE(ABORT,'Returned quantity exceeds the investor quantity sold.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_return_batch_owner_guard
BEFORE INSERT ON inventory_batches WHEN NEW.batch_type='RETURN'
BEGIN
    SELECT CASE WHEN NEW.sales_return_line_id IS NULL
        THEN RAISE(ABORT,'Return inventory batch must reference a sales return line.') END;
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM sales_return_lines srl WHERE srl.id=NEW.sales_return_line_id
          AND srl.product_id=NEW.product_id AND srl.investor_id=NEW.investor_id
          AND srl.product_condition='GOOD_RESELLABLE'
    ) THEN RAISE(ABORT,'Return batch must match a good/resalable return line.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_stock_adjustment_consumption_guard
BEFORE INSERT ON stock_adjustment_batch_consumptions
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM stock_adjustments sa JOIN inventory_batches ib
          ON ib.id=NEW.inventory_batch_id AND ib.product_id=sa.product_id AND ib.investor_id=sa.investor_id
        WHERE sa.id=NEW.stock_adjustment_id AND sa.adjustment_type='DECREASE'
    ) THEN RAISE(ABORT,'FIFO batch does not belong to this stock adjustment investor/product.') END;
    SELECT CASE WHEN NEW.quantity_consumed >
        (SELECT remaining_quantity FROM inventory_batches WHERE id=NEW.inventory_batch_id)
        THEN RAISE(ABORT,'Stock adjustment exceeds remaining FIFO batch quantity.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_stock_adjustment_consumption_decrease_batch
AFTER INSERT ON stock_adjustment_batch_consumptions
BEGIN
    UPDATE inventory_batches SET remaining_quantity=remaining_quantity-NEW.quantity_consumed
    WHERE id=NEW.inventory_batch_id;
END;

CREATE TRIGGER IF NOT EXISTS trg_stock_adjustment_consumption_no_update
BEFORE UPDATE ON stock_adjustment_batch_consumptions
BEGIN SELECT RAISE(ABORT,'Stock adjustment FIFO consumption history is immutable.'); END;

CREATE TRIGGER IF NOT EXISTS trg_stock_adjustment_consumption_no_delete
BEFORE DELETE ON stock_adjustment_batch_consumptions
BEGIN SELECT RAISE(ABORT,'Stock adjustment FIFO consumption history cannot be deleted.'); END;

CREATE TRIGGER IF NOT EXISTS trg_payment_invoice_allocation_guard
BEFORE INSERT ON payment_invoice_allocations
BEGIN
    SELECT CASE WHEN (SELECT status FROM sales WHERE id=NEW.sale_id)<>'FINALIZED'
        THEN RAISE(ABORT,'Payments can only be allocated to finalized invoices.') END;
    SELECT CASE WHEN NEW.amount_allocated_paisa >
        (SELECT amount_paisa FROM customer_payments WHERE id=NEW.payment_id) -
        COALESCE((SELECT SUM(amount_allocated_paisa) FROM payment_invoice_allocations WHERE payment_id=NEW.payment_id),0)
        THEN RAISE(ABORT,'Payment allocation exceeds the unallocated payment amount.') END;
    SELECT CASE WHEN (SELECT allocation_status FROM customer_payments WHERE id=NEW.payment_id) <> 'DRAFT'
        THEN RAISE(ABORT,'Only a draft payment can receive invoice allocations.') END;
    SELECT CASE WHEN NEW.amount_allocated_paisa >
        COALESCE((SELECT SUM(outstanding_amount_paisa) FROM invoice_investor_balances WHERE sale_id=NEW.sale_id),0)
        THEN RAISE(ABORT,'Payment allocation exceeds invoice outstanding balance.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_payment_investor_allocation_guard
BEFORE INSERT ON payment_investor_allocations
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM invoice_investor_balances iib
        JOIN payment_invoice_allocations pia ON pia.sale_id=iib.sale_id
        WHERE pia.id=NEW.payment_invoice_allocation_id AND iib.investor_id=NEW.investor_id
    ) THEN RAISE(ABORT,'Investor is not allocated to this invoice.') END;
    SELECT CASE WHEN NEW.amount_allocated_paisa >
        (SELECT amount_allocated_paisa FROM payment_invoice_allocations WHERE id=NEW.payment_invoice_allocation_id) -
        COALESCE((SELECT SUM(amount_allocated_paisa) FROM payment_investor_allocations
                  WHERE payment_invoice_allocation_id=NEW.payment_invoice_allocation_id),0)
        THEN RAISE(ABORT,'Investor allocations exceed the invoice payment allocation.') END;
    SELECT CASE WHEN NEW.amount_allocated_paisa >
        (SELECT outstanding_amount_paisa FROM invoice_investor_balances
         WHERE sale_id=(SELECT sale_id FROM payment_invoice_allocations WHERE id=NEW.payment_invoice_allocation_id)
           AND investor_id=NEW.investor_id)
        THEN RAISE(ABORT,'Investor allocation exceeds investor outstanding balance.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_payment_investor_allocation_apply
AFTER INSERT ON payment_investor_allocations
BEGIN
    UPDATE invoice_investor_balances
    SET amount_paid_paisa=amount_paid_paisa+NEW.amount_allocated_paisa,
        outstanding_amount_paisa=outstanding_amount_paisa-NEW.amount_allocated_paisa
    WHERE sale_id=(SELECT sale_id FROM payment_invoice_allocations WHERE id=NEW.payment_invoice_allocation_id)
      AND investor_id=NEW.investor_id;
END;

CREATE TRIGGER IF NOT EXISTS trg_credit_note_line_consistency
BEFORE INSERT ON credit_note_lines WHEN NEW.sale_item_id IS NOT NULL
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM sale_items si WHERE si.id=NEW.sale_item_id AND si.product_id=NEW.product_id
          AND si.sale_id=(SELECT original_sale_id FROM credit_notes WHERE id=NEW.credit_note_id)
    ) THEN RAISE(ABORT,'Credit note line does not match the original invoice item.') END;
    SELECT CASE WHEN NEW.investor_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM sale_allocations sa WHERE sa.sale_item_id=NEW.sale_item_id AND sa.investor_id=NEW.investor_id
    ) THEN RAISE(ABORT,'Credit note investor does not match the original sale allocation.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_credit_note_line_requires_investor
BEFORE INSERT ON credit_note_lines WHEN NEW.investor_id IS NULL
BEGIN SELECT RAISE(ABORT,'Credit note line must identify the investor whose revenue is corrected.'); END;

CREATE TRIGGER IF NOT EXISTS trg_credit_notes_no_update
BEFORE UPDATE ON credit_notes
BEGIN SELECT RAISE(ABORT,'Issued credit notes are immutable; issue a separate correction if needed.'); END;
CREATE TRIGGER IF NOT EXISTS trg_credit_notes_no_delete
BEFORE DELETE ON credit_notes
BEGIN SELECT RAISE(ABORT,'Issued credit notes cannot be deleted.'); END;
CREATE TRIGGER IF NOT EXISTS trg_credit_note_lines_no_update
BEFORE UPDATE ON credit_note_lines
BEGIN SELECT RAISE(ABORT,'Credit note lines are immutable.'); END;
CREATE TRIGGER IF NOT EXISTS trg_credit_note_lines_no_delete
BEFORE DELETE ON credit_note_lines
BEGIN SELECT RAISE(ABORT,'Credit note lines cannot be deleted.'); END;
CREATE TRIGGER IF NOT EXISTS trg_sales_return_no_update
BEFORE UPDATE ON sales_returns
BEGIN SELECT RAISE(ABORT,'Recorded sales returns are immutable.'); END;
CREATE TRIGGER IF NOT EXISTS trg_sales_return_no_delete
BEFORE DELETE ON sales_returns
BEGIN SELECT RAISE(ABORT,'Recorded sales returns cannot be deleted.'); END;
CREATE TRIGGER IF NOT EXISTS trg_sales_return_lines_no_update
BEFORE UPDATE ON sales_return_lines
BEGIN SELECT RAISE(ABORT,'Recorded sales return lines are immutable.'); END;
CREATE TRIGGER IF NOT EXISTS trg_sales_return_lines_no_delete
BEFORE DELETE ON sales_return_lines
BEGIN SELECT RAISE(ABORT,'Recorded sales return lines cannot be deleted.'); END;


CREATE TRIGGER IF NOT EXISTS trg_sale_item_insert_only_draft
BEFORE INSERT ON sale_items
WHEN (SELECT status FROM sales WHERE id=NEW.sale_id) <> 'DRAFT'
BEGIN SELECT RAISE(ABORT,'Sale items can only be added while an invoice is being prepared.'); END;

CREATE TRIGGER IF NOT EXISTS trg_sale_item_immutable_update
BEFORE UPDATE ON sale_items
WHEN (SELECT status FROM sales WHERE id=OLD.sale_id) IN ('FINALIZED','CANCELLED')
BEGIN SELECT RAISE(ABORT,'Finalized invoice items cannot be edited.'); END;

CREATE TRIGGER IF NOT EXISTS trg_sale_item_immutable_delete
BEFORE DELETE ON sale_items
WHEN (SELECT status FROM sales WHERE id=OLD.sale_id) IN ('FINALIZED','CANCELLED')
BEGIN SELECT RAISE(ABORT,'Finalized invoice items cannot be deleted.'); END;

CREATE TRIGGER IF NOT EXISTS trg_sale_allocation_insert_only_draft
BEFORE INSERT ON sale_allocations
WHEN (SELECT s.status FROM sales s JOIN sale_items si ON si.sale_id=s.id WHERE si.id=NEW.sale_item_id) <> 'DRAFT'
BEGIN SELECT RAISE(ABORT,'Sale allocations can only be added while an invoice is being prepared.'); END;

CREATE TRIGGER IF NOT EXISTS trg_sale_allocation_immutable_update
BEFORE UPDATE ON sale_allocations
WHEN (SELECT s.status FROM sales s JOIN sale_items si ON si.sale_id=s.id WHERE si.id=OLD.sale_item_id) IN ('FINALIZED','CANCELLED')
BEGIN SELECT RAISE(ABORT,'Finalized investor allocations cannot be edited.'); END;

CREATE TRIGGER IF NOT EXISTS trg_sale_allocation_immutable_delete
BEFORE DELETE ON sale_allocations
WHEN (SELECT s.status FROM sales s JOIN sale_items si ON si.sale_id=s.id WHERE si.id=OLD.sale_item_id) IN ('FINALIZED','CANCELLED')
BEGIN SELECT RAISE(ABORT,'Finalized investor allocations cannot be deleted.'); END;

CREATE TRIGGER IF NOT EXISTS trg_fifo_consumption_insert_only_draft
BEFORE INSERT ON fifo_consumptions
WHEN (SELECT s.status FROM sales s JOIN sale_items si ON si.sale_id=s.id
      JOIN sale_allocations sa ON sa.sale_item_id=si.id
      WHERE sa.id=NEW.sale_allocation_id) <> 'DRAFT'
BEGIN SELECT RAISE(ABORT,'FIFO consumption can only be recorded while finalizing an invoice.'); END;

CREATE TRIGGER IF NOT EXISTS trg_fifo_consumption_immutable_update
BEFORE UPDATE ON fifo_consumptions
BEGIN SELECT RAISE(ABORT,'FIFO consumption history is immutable.'); END;

CREATE TRIGGER IF NOT EXISTS trg_fifo_consumption_immutable_delete
BEFORE DELETE ON fifo_consumptions
BEGIN SELECT RAISE(ABORT,'FIFO consumption history cannot be deleted.'); END;

CREATE TRIGGER IF NOT EXISTS trg_stock_adjustment_consumption_total_guard
BEFORE INSERT ON stock_adjustment_batch_consumptions
BEGIN
    SELECT CASE WHEN NEW.quantity_consumed + COALESCE((
        SELECT SUM(quantity_consumed) FROM stock_adjustment_batch_consumptions
        WHERE stock_adjustment_id=NEW.stock_adjustment_id
    ),0) > (
        SELECT quantity FROM stock_adjustments WHERE id=NEW.stock_adjustment_id
    ) THEN RAISE(ABORT,'FIFO batch consumptions exceed the stock adjustment quantity.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_credit_note_return_link_guard
BEFORE INSERT ON credit_notes
WHEN NEW.sales_return_id IS NOT NULL
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM sales_returns sr
        WHERE sr.id=NEW.sales_return_id AND sr.original_sale_id=NEW.original_sale_id
    ) THEN RAISE(ABORT,'Credit note return link must belong to the same original invoice.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_credit_note_line_return_link_guard
BEFORE INSERT ON credit_note_lines
WHEN NEW.sales_return_line_id IS NOT NULL
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM sales_return_lines srl
        JOIN sales_returns sr ON sr.id=srl.sales_return_id
        WHERE srl.id=NEW.sales_return_line_id
          AND sr.original_sale_id=(SELECT original_sale_id FROM credit_notes WHERE id=NEW.credit_note_id)
          AND srl.product_id=NEW.product_id
          AND srl.investor_id=NEW.investor_id
          AND (NEW.sale_item_id IS NULL OR srl.sale_item_id=NEW.sale_item_id)
    ) THEN RAISE(ABORT,'Credit note return-line link does not match the original sale, product and investor.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_credit_note_not_over_original_revenue
BEFORE INSERT ON credit_note_lines
WHEN NEW.sale_item_id IS NOT NULL AND NEW.investor_id IS NOT NULL
BEGIN
    SELECT CASE WHEN NEW.amount_paisa > (
        SELECT COALESCE(sa.net_sales_revenue_paisa,0) - COALESCE((
            SELECT SUM(cnl.amount_paisa)
            FROM credit_note_lines cnl
            JOIN credit_notes cn ON cn.id=cnl.credit_note_id
            WHERE cn.original_sale_id=(SELECT original_sale_id FROM credit_notes WHERE id=NEW.credit_note_id)
              AND cnl.sale_item_id=NEW.sale_item_id
              AND cnl.investor_id=NEW.investor_id
        ),0)
        FROM sale_allocations sa
        WHERE sa.sale_item_id=NEW.sale_item_id AND sa.investor_id=NEW.investor_id
    ) THEN RAISE(ABORT,'Credit note exceeds remaining net revenue for this investor allocation.') END;
END;

CREATE VIEW IF NOT EXISTS v_investor_credit_note_totals AS
SELECT investor_id, SUM(amount_paisa) AS credit_note_total_paisa
FROM credit_note_lines
WHERE investor_id IS NOT NULL
GROUP BY investor_id;

CREATE VIEW IF NOT EXISTS v_investor_sales_profit AS
WITH sales_totals AS (
    SELECT sa.investor_id,
           SUM(sa.net_sales_revenue_paisa) AS net_sales_revenue_before_credit_paisa,
           SUM(sa.fifo_cogs_paisa) AS fifo_cogs_paisa
    FROM sale_allocations sa
    JOIN sale_items si ON si.id=sa.sale_item_id
    JOIN sales s ON s.id=si.sale_id
    WHERE s.status='FINALIZED'
    GROUP BY sa.investor_id
),
credit_totals AS (
    SELECT investor_id, SUM(amount_paisa) AS credit_note_total_paisa
    FROM credit_note_lines
    WHERE investor_id IS NOT NULL
    GROUP BY investor_id
),
good_return_costs AS (
    SELECT investor_id, SUM(returned_cost_paisa) AS good_return_cost_paisa
    FROM sales_return_lines
    WHERE product_condition='GOOD_RESELLABLE'
      AND cost_trace_status IN ('SOURCE_BATCH','MANUAL_COST')
    GROUP BY investor_id
)
SELECT i.id AS investor_id,
       COALESCE(st.net_sales_revenue_before_credit_paisa,0) AS net_sales_revenue_before_credit_paisa,
       COALESCE(ct.credit_note_total_paisa,0) AS credit_note_total_paisa,
       COALESCE(st.net_sales_revenue_before_credit_paisa,0)-COALESCE(ct.credit_note_total_paisa,0)
           AS adjusted_net_sales_revenue_paisa,
       COALESCE(st.fifo_cogs_paisa,0) AS fifo_cogs_paisa,
       COALESCE(gr.good_return_cost_paisa,0) AS good_return_cost_paisa,
       COALESCE(st.fifo_cogs_paisa,0)-COALESCE(gr.good_return_cost_paisa,0)
           AS adjusted_fifo_cogs_paisa,
       COALESCE(st.net_sales_revenue_before_credit_paisa,0)-COALESCE(ct.credit_note_total_paisa,0)
           -(COALESCE(st.fifo_cogs_paisa,0)-COALESCE(gr.good_return_cost_paisa,0))
           AS adjusted_gross_profit_paisa
FROM investors i
LEFT JOIN sales_totals st ON st.investor_id=i.id
LEFT JOIN credit_totals ct ON ct.investor_id=i.id
LEFT JOIN good_return_costs gr ON gr.investor_id=i.id;

CREATE VIEW IF NOT EXISTS v_credit_note_attribution_review AS
SELECT cnl.id AS credit_note_line_id, cn.credit_note_number,
       cn.original_sale_id, cnl.product_id, cnl.amount_paisa
FROM credit_note_lines cnl
JOIN credit_notes cn ON cn.id=cnl.credit_note_id
WHERE cnl.investor_id IS NULL OR cnl.attribution_status='REVIEW_REQUIRED';

CREATE TRIGGER IF NOT EXISTS trg_customer_payment_finalize_guard
BEFORE UPDATE OF allocation_status ON customer_payments
WHEN NEW.allocation_status='ALLOCATED' AND OLD.allocation_status<>'ALLOCATED'
BEGIN
    SELECT CASE WHEN COALESCE((
        SELECT SUM(amount_allocated_paisa) FROM payment_invoice_allocations WHERE payment_id=NEW.id
    ),0) <> NEW.amount_paisa
        THEN RAISE(ABORT,'Customer payment must be fully allocated to invoices before it is finalized.') END;
    SELECT CASE WHEN EXISTS (
        SELECT 1 FROM payment_invoice_allocations pia
        WHERE pia.payment_id=NEW.id
          AND COALESCE((SELECT SUM(pia2.amount_allocated_paisa)
                        FROM payment_investor_allocations pia2
                        WHERE pia2.payment_invoice_allocation_id=pia.id),0) <> pia.amount_allocated_paisa
    ) THEN RAISE(ABORT,'Each invoice payment allocation must be fully distributed among its investors.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_allocated_payment_no_financial_edit
BEFORE UPDATE OF payment_date,amount_paisa,payment_method,other_method_name,reference_number,remarks
ON customer_payments
WHEN OLD.allocation_status='ALLOCATED'
BEGIN SELECT RAISE(ABORT,'Allocated customer payments are immutable.'); END;

CREATE TRIGGER IF NOT EXISTS trg_allocated_payment_no_delete
BEFORE DELETE ON customer_payments
WHEN OLD.allocation_status='ALLOCATED'
BEGIN SELECT RAISE(ABORT,'Allocated customer payments cannot be deleted.'); END;

CREATE TRIGGER IF NOT EXISTS trg_payment_invoice_allocation_no_edit
BEFORE UPDATE ON payment_invoice_allocations
WHEN (SELECT allocation_status FROM customer_payments WHERE id=OLD.payment_id)='ALLOCATED'
BEGIN SELECT RAISE(ABORT,'Allocated invoice payment records are immutable.'); END;

CREATE TRIGGER IF NOT EXISTS trg_payment_invoice_allocation_no_delete
BEFORE DELETE ON payment_invoice_allocations
WHEN (SELECT allocation_status FROM customer_payments WHERE id=OLD.payment_id)='ALLOCATED'
BEGIN SELECT RAISE(ABORT,'Allocated invoice payment records cannot be deleted.'); END;

CREATE TRIGGER IF NOT EXISTS trg_payment_investor_allocation_no_edit
BEFORE UPDATE ON payment_investor_allocations
WHEN (SELECT cp.allocation_status
      FROM customer_payments cp
      JOIN payment_invoice_allocations pia ON pia.payment_id=cp.id
      WHERE pia.id=OLD.payment_invoice_allocation_id)='ALLOCATED'
BEGIN SELECT RAISE(ABORT,'Allocated investor payment records are immutable.'); END;

CREATE TRIGGER IF NOT EXISTS trg_payment_investor_allocation_no_delete
BEFORE DELETE ON payment_investor_allocations
WHEN (SELECT cp.allocation_status
      FROM customer_payments cp
      JOIN payment_invoice_allocations pia ON pia.payment_id=cp.id
      WHERE pia.id=OLD.payment_invoice_allocation_id)='ALLOCATED'
BEGIN SELECT RAISE(ABORT,'Allocated investor payment records cannot be deleted.'); END;

CREATE TRIGGER IF NOT EXISTS trg_stock_adjustments_no_update
BEFORE UPDATE ON stock_adjustments
BEGIN SELECT RAISE(ABORT,'Stock adjustment records are immutable.'); END;

CREATE TRIGGER IF NOT EXISTS trg_stock_adjustments_no_delete
BEFORE DELETE ON stock_adjustments
BEGIN SELECT RAISE(ABORT,'Stock adjustment records cannot be deleted.'); END;

CREATE TRIGGER IF NOT EXISTS trg_invoice_cancellations_no_update
BEFORE UPDATE ON invoice_cancellations
BEGIN SELECT RAISE(ABORT,'Invoice cancellation records are immutable.'); END;

CREATE TRIGGER IF NOT EXISTS trg_invoice_cancellations_no_delete
BEFORE DELETE ON invoice_cancellations
BEGIN SELECT RAISE(ABORT,'Invoice cancellation records cannot be deleted.'); END;

CREATE TRIGGER IF NOT EXISTS trg_sales_return_line_condition_guard
BEFORE INSERT ON sales_return_lines
BEGIN
    SELECT CASE WHEN NEW.product_condition='DEFECTIVE' AND NEW.restored_batch_id IS NOT NULL
        THEN RAISE(ABORT,'Defective returns cannot be restored to an available FIFO batch.') END;
    SELECT CASE WHEN NEW.product_condition='GOOD_RESELLABLE' AND NEW.restored_batch_id IS NULL
        THEN RAISE(ABORT,'Good/resalable returns must identify the restored FIFO batch.') END;
    SELECT CASE WHEN NEW.restored_batch_id IS NOT NULL
        AND EXISTS (SELECT 1 FROM inventory_batches WHERE id=NEW.restored_batch_id)
        AND NOT EXISTS (
            SELECT 1 FROM inventory_batches ib
            WHERE ib.id=NEW.restored_batch_id
              AND ib.product_id=NEW.product_id
              AND ib.investor_id=NEW.investor_id
        )
        THEN RAISE(ABORT,'Restored FIFO batch must belong to the same product and investor.') END;
    SELECT CASE WHEN NEW.cost_source_batch_id IS NOT NULL
        AND NOT EXISTS (
            SELECT 1 FROM inventory_batches ib
            WHERE ib.id=NEW.cost_source_batch_id
              AND ib.product_id=NEW.product_id
              AND ib.investor_id=NEW.investor_id
        )
        THEN RAISE(ABORT,'Return cost source batch must belong to the same product and investor.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_adjustment_batch_owner_guard
BEFORE INSERT ON inventory_batches
WHEN NEW.batch_type='ADJUSTMENT'
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM stock_adjustments sa
        WHERE sa.id=NEW.stock_adjustment_id
          AND sa.adjustment_type='INCREASE'
          AND sa.product_id=NEW.product_id
          AND sa.investor_id=NEW.investor_id
          AND sa.quantity=NEW.original_quantity
          AND sa.unit_cost_paisa=NEW.unit_cost_paisa
    ) THEN RAISE(ABORT,'Adjustment FIFO batch must match a manual stock increase record.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_purchase_batch_owner_guard
BEFORE INSERT ON inventory_batches
WHEN NEW.batch_type='PURCHASE'
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM purchase_lines pl
        WHERE pl.id=NEW.purchase_line_id
          AND pl.product_id=NEW.product_id
          AND pl.investor_id=NEW.investor_id
          AND pl.quantity_received=NEW.original_quantity
          AND pl.purchase_price_per_unit_paisa=NEW.unit_cost_paisa
    ) THEN RAISE(ABORT,'Purchase FIFO batch must match its original purchase allocation.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_sales_return_only_finalized_invoice
BEFORE INSERT ON sales_returns
WHEN NEW.original_sale_id IS NOT NULL
BEGIN
    SELECT CASE WHEN (SELECT status FROM sales WHERE id=NEW.original_sale_id)<>'FINALIZED'
        THEN RAISE(ABORT,'Physical returns can only reference a finalized invoice.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_credit_note_only_finalized_invoice
BEFORE INSERT ON credit_notes
BEGIN
    SELECT CASE WHEN (SELECT status FROM sales WHERE id=NEW.original_sale_id)<>'FINALIZED'
        THEN RAISE(ABORT,'Credit notes can only reference a finalized invoice.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_fifo_consumption_owner_and_cost_guard
BEFORE INSERT ON fifo_consumptions
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1
        FROM sale_allocations sa
        JOIN sale_items si ON si.id=sa.sale_item_id
        JOIN inventory_batches ib ON ib.id=NEW.inventory_batch_id
        WHERE sa.id=NEW.sale_allocation_id
          AND ib.product_id=si.product_id
          AND ib.investor_id=sa.investor_id
          AND ib.unit_cost_paisa=NEW.unit_cost_paisa
          AND ib.remaining_quantity>=NEW.quantity_consumed
    ) THEN RAISE(ABORT,'FIFO consumption must use an available batch owned by the sale investor for the same product and cost.') END;
    SELECT CASE WHEN NEW.total_cost_paisa <> CAST(ROUND(NEW.quantity_consumed*NEW.unit_cost_paisa) AS INTEGER)
        THEN RAISE(ABORT,'FIFO consumption total cost does not match quantity multiplied by unit cost.') END;
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM inventory_balances ibal
        JOIN sale_allocations sa ON sa.investor_id=ibal.investor_id
        JOIN sale_items si ON si.id=sa.sale_item_id
        WHERE sa.id=NEW.sale_allocation_id
          AND ibal.product_id=si.product_id
          AND ibal.available_qty>=NEW.quantity_consumed
    ) THEN RAISE(ABORT,'Investor available stock is insufficient for FIFO consumption.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_fifo_consumption_apply_stock
AFTER INSERT ON fifo_consumptions
BEGIN
    UPDATE inventory_batches
    SET remaining_quantity=remaining_quantity-NEW.quantity_consumed
    WHERE id=NEW.inventory_batch_id;
    UPDATE inventory_balances
    SET available_qty=available_qty-NEW.quantity_consumed
    WHERE product_id=(SELECT si.product_id FROM sale_allocations sa
                     JOIN sale_items si ON si.id=sa.sale_item_id
                     WHERE sa.id=NEW.sale_allocation_id)
      AND investor_id=(SELECT investor_id FROM sale_allocations WHERE id=NEW.sale_allocation_id);
END;

CREATE TRIGGER IF NOT EXISTS trg_sale_finalize_guard
BEFORE UPDATE OF status ON sales
WHEN OLD.status='DRAFT' AND NEW.status='FINALIZED'
BEGIN
    SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM sale_items WHERE sale_id=NEW.id)
        THEN RAISE(ABORT,'An invoice must contain at least one product line.') END;
    SELECT CASE WHEN EXISTS (
        SELECT 1 FROM sale_items si
        WHERE si.sale_id=NEW.id
          AND ABS(si.quantity-COALESCE((
              SELECT SUM(sa.quantity) FROM sale_allocations sa WHERE sa.sale_item_id=si.id
          ),0))>0.000001
    ) THEN RAISE(ABORT,'Every invoice line must be fully allocated to investor stock.') END;
    SELECT CASE WHEN EXISTS (
        SELECT 1 FROM sale_allocations sa
        JOIN sale_items si ON si.id=sa.sale_item_id
        WHERE si.sale_id=NEW.id
          AND (sa.investor_consent_confirmed<>1 OR
               ABS(sa.quantity-COALESCE((
                   SELECT SUM(fc.quantity_consumed) FROM fifo_consumptions fc
                   WHERE fc.sale_allocation_id=sa.id
               ),0))>0.000001)
    ) THEN RAISE(ABORT,'Every investor allocation must have confirmed consent and complete FIFO consumption.') END;
    SELECT CASE WHEN NEW.subtotal_paisa <> COALESCE((
        SELECT SUM(gross_amount_paisa) FROM sale_items WHERE sale_id=NEW.id
    ),0) THEN RAISE(ABORT,'Invoice subtotal does not match its product lines.') END;
    SELECT CASE WHEN NEW.item_discount_total_paisa <> COALESCE((
        SELECT SUM(item_discount_amount_paisa) FROM sale_items WHERE sale_id=NEW.id
    ),0) THEN RAISE(ABORT,'Invoice item discount total does not match its product lines.') END;
    SELECT CASE WHEN NEW.invoice_discount_total_paisa <> COALESCE((
        SELECT SUM(allocated_invoice_discount_paisa)
        FROM sale_allocations sa JOIN sale_items si ON si.id=sa.sale_item_id
        WHERE si.sale_id=NEW.id
    ),0) THEN RAISE(ABORT,'Invoice discount is not fully allocated among investors.') END;
    SELECT CASE WHEN NEW.taxable_amount_paisa <>
        NEW.subtotal_paisa-NEW.item_discount_total_paisa-NEW.invoice_discount_total_paisa
        THEN RAISE(ABORT,'Invoice taxable amount does not reconcile with discounts.') END;
    SELECT CASE WHEN NEW.tax_amount_paisa <> CAST(ROUND(NEW.taxable_amount_paisa*NEW.tax_percentage/100.0) AS INTEGER)
        THEN RAISE(ABORT,'Invoice tax amount does not match the configured rate and taxable amount.') END;
    SELECT CASE WHEN NEW.grand_total_paisa <> NEW.taxable_amount_paisa+NEW.tax_amount_paisa
        THEN RAISE(ABORT,'Invoice grand total does not reconcile.') END;
    SELECT CASE WHEN NEW.taxable_amount_paisa <> COALESCE((
        SELECT SUM(net_sales_revenue_paisa)
        FROM sale_allocations sa JOIN sale_items si ON si.id=sa.sale_item_id
        WHERE si.sale_id=NEW.id
    ),0) THEN RAISE(ABORT,'Investor net sales revenue does not reconcile with invoice taxable amount.') END;
    SELECT CASE WHEN EXISTS (
        SELECT 1 FROM sale_allocations sa
        JOIN sale_items si ON si.id=sa.sale_item_id
        WHERE si.sale_id=NEW.id
          AND sa.fifo_cogs_paisa <> COALESCE((
              SELECT SUM(fc.total_cost_paisa) FROM fifo_consumptions fc
              WHERE fc.sale_allocation_id=sa.id
          ),0)
    ) THEN RAISE(ABORT,'Investor FIFO cost does not reconcile with batch consumption details.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_sales_status_transition_guard
BEFORE UPDATE OF status ON sales
WHEN NOT (
    (OLD.status='DRAFT' AND NEW.status='FINALIZED')
    OR (OLD.status='FINALIZED' AND NEW.status='CANCELLED')
)
BEGIN
    SELECT RAISE(ABORT,'Invalid invoice status transition.');
END;

CREATE TRIGGER IF NOT EXISTS trg_invoice_balance_only_finalized
BEFORE INSERT ON invoice_investor_balances
WHEN (SELECT status FROM sales WHERE id=NEW.sale_id)<>'FINALIZED'
BEGIN SELECT RAISE(ABORT,'Investor invoice balances can only be created for finalized invoices.'); END;

CREATE TRIGGER IF NOT EXISTS trg_invoice_balance_identity_immutable
BEFORE UPDATE OF id,sale_id,investor_id ON invoice_investor_balances
BEGIN SELECT RAISE(ABORT,'Invoice investor balance identity is immutable.'); END;

CREATE TRIGGER IF NOT EXISTS trg_invoice_balance_receivable_only_on_cancel
BEFORE UPDATE OF net_receivable_paisa ON invoice_investor_balances
WHEN (SELECT status FROM sales WHERE id=OLD.sale_id)<>'CANCELLED'
BEGIN SELECT RAISE(ABORT,'Invoice receivable can only be reversed through an authorized cancellation.'); END;

CREATE TRIGGER IF NOT EXISTS trg_credit_note_line_requires_original_item
BEFORE INSERT ON credit_note_lines
WHEN NEW.sale_item_id IS NULL
BEGIN SELECT RAISE(ABORT,'A credit note line must reference a product line on the original invoice.'); END;

CREATE TRIGGER IF NOT EXISTS trg_stock_adjustment_decrease_requires_fifo_cost
BEFORE INSERT ON stock_adjustments
WHEN NEW.adjustment_type='DECREASE'
 AND (NEW.unit_cost_paisa IS NULL OR NEW.cost_trace_status<>'COMPLETE')
BEGIN SELECT RAISE(ABORT,'A stock decrease must record its FIFO-derived weighted cost and complete batch trace.'); END;

CREATE VIEW IF NOT EXISTS v_sales_return_cost_review AS
SELECT srl.id AS sales_return_line_id, sr.return_reference,
       sr.original_sale_id, srl.product_id, srl.investor_id,
       srl.quantity_returned, srl.returned_cost_paisa
FROM sales_return_lines srl
JOIN sales_returns sr ON sr.id=srl.sales_return_id
WHERE srl.cost_trace_status='REVIEW_REQUIRED';

CREATE TRIGGER IF NOT EXISTS trg_sales_return_cost_consistency
BEFORE INSERT ON sales_return_lines
BEGIN
    SELECT CASE WHEN NEW.returned_cost_paisa <> CAST(ROUND(NEW.quantity_returned*NEW.unit_cost_paisa) AS INTEGER)
        THEN RAISE(ABORT,'Returned product cost must equal quantity multiplied by unit cost, rounded to paisa.') END;
    SELECT CASE WHEN NEW.cost_source_batch_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM inventory_batches ib
        WHERE ib.id=NEW.cost_source_batch_id
          AND ib.unit_cost_paisa=NEW.unit_cost_paisa
          AND ib.product_id=NEW.product_id
          AND ib.investor_id=NEW.investor_id
    ) THEN RAISE(ABORT,'Return cost does not match the identified FIFO source batch.') END;
END;

CREATE UNIQUE INDEX IF NOT EXISTS idx_purchase_entries_null_supplier_invoice
ON purchase_entries(supplier_invoice_number,supplier_invoice_date)
WHERE supplier_id IS NULL;

CREATE INDEX IF NOT EXISTS idx_purchase_return_lines_batch ON purchase_return_lines(inventory_batch_id);

CREATE TRIGGER IF NOT EXISTS trg_purchase_line_total_guard
BEFORE INSERT ON purchase_lines
BEGIN
    SELECT CASE WHEN NEW.line_total_paisa <> CAST(ROUND(NEW.quantity_received*NEW.purchase_price_per_unit_paisa) AS INTEGER)
        THEN RAISE(ABORT,'Purchase line total must equal quantity multiplied by unit purchase price.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_purchase_return_header_supplier_guard
BEFORE INSERT ON purchase_returns
WHEN NEW.purchase_entry_id IS NOT NULL
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM purchase_entries pe
        WHERE pe.id=NEW.purchase_entry_id
          AND (NEW.supplier_id IS NULL OR pe.supplier_id=NEW.supplier_id)
    ) THEN RAISE(ABORT,'Purchase return supplier must match the original purchase entry.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_purchase_return_line_guard
BEFORE INSERT ON purchase_return_lines
BEGIN
    SELECT CASE WHEN NEW.inventory_batch_id IS NULL
        THEN RAISE(ABORT,'A purchase return must identify the FIFO batch being returned.') END;
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM inventory_batches ib
        WHERE ib.id=NEW.inventory_batch_id
          AND ib.batch_type='PURCHASE'
          AND ib.product_id=NEW.product_id
          AND ib.investor_id=NEW.investor_id
          AND ib.purchase_line_id=NEW.purchase_line_id
          AND ib.unit_cost_paisa=NEW.unit_cost_paisa
          AND ib.remaining_quantity>=NEW.quantity_returned
    ) THEN RAISE(ABORT,'Purchase return must match an available original purchase FIFO batch.') END;
    SELECT CASE WHEN NEW.line_total_paisa <> CAST(ROUND(NEW.quantity_returned*NEW.unit_cost_paisa) AS INTEGER)
        THEN RAISE(ABORT,'Purchase return line total must equal quantity multiplied by FIFO unit cost.') END;
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM inventory_balances ibal
        WHERE ibal.product_id=NEW.product_id
          AND ibal.investor_id=NEW.investor_id
          AND ibal.available_qty>=NEW.quantity_returned
    ) THEN RAISE(ABORT,'Insufficient available investor stock for purchase return.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_purchase_return_line_apply_stock
AFTER INSERT ON purchase_return_lines
BEGIN
    UPDATE inventory_batches
    SET remaining_quantity=remaining_quantity-NEW.quantity_returned
    WHERE id=NEW.inventory_batch_id;
    UPDATE inventory_balances
    SET available_qty=available_qty-NEW.quantity_returned
    WHERE product_id=NEW.product_id AND investor_id=NEW.investor_id;
END;

CREATE TRIGGER IF NOT EXISTS trg_purchase_returns_no_update
BEFORE UPDATE ON purchase_returns
BEGIN SELECT RAISE(ABORT,'Recorded purchase returns are immutable.'); END;
CREATE TRIGGER IF NOT EXISTS trg_purchase_returns_no_delete
BEFORE DELETE ON purchase_returns
BEGIN SELECT RAISE(ABORT,'Recorded purchase returns cannot be deleted.'); END;
CREATE TRIGGER IF NOT EXISTS trg_purchase_return_lines_no_update
BEFORE UPDATE ON purchase_return_lines
BEGIN SELECT RAISE(ABORT,'Recorded purchase return lines are immutable.'); END;
CREATE TRIGGER IF NOT EXISTS trg_purchase_return_lines_no_delete
BEFORE DELETE ON purchase_return_lines
BEGIN SELECT RAISE(ABORT,'Recorded purchase return lines cannot be deleted.'); END;

CREATE VIEW IF NOT EXISTS v_factory_payment_summary AS
WITH purchases AS (
    SELECT COALESCE(SUM(pl.line_total_paisa),0) AS gross_purchase_value_paisa
    FROM purchase_lines pl
),
returns AS (
    SELECT COALESCE(SUM(prl.line_total_paisa),0) AS purchase_returns_paisa
    FROM purchase_return_lines prl
),
payments AS (
    SELECT COALESCE(SUM(amount_paisa),0) AS total_factory_payments_paisa
    FROM supplier_payments
),
balance AS (
    SELECT purchases.gross_purchase_value_paisa,
           returns.purchase_returns_paisa,
           purchases.gross_purchase_value_paisa-returns.purchase_returns_paisa
             AS net_purchase_value_paisa,
           payments.total_factory_payments_paisa
    FROM purchases,returns,payments
)
SELECT gross_purchase_value_paisa,purchase_returns_paisa,net_purchase_value_paisa,
       total_factory_payments_paisa,
       CASE WHEN net_purchase_value_paisa>total_factory_payments_paisa
            THEN net_purchase_value_paisa-total_factory_payments_paisa ELSE 0 END
            AS remaining_to_pay_paisa,
       CASE WHEN total_factory_payments_paisa>net_purchase_value_paisa
            THEN total_factory_payments_paisa-net_purchase_value_paisa ELSE 0 END
            AS factory_credit_paisa
FROM balance;

CREATE TRIGGER IF NOT EXISTS trg_purchase_return_requires_original_entry
BEFORE INSERT ON purchase_returns
WHEN NEW.purchase_entry_id IS NULL
BEGIN SELECT RAISE(ABORT,'A factory purchase return must reference its original purchase entry.'); END;

CREATE TRIGGER IF NOT EXISTS trg_purchase_return_line_original_entry_guard
BEFORE INSERT ON purchase_return_lines
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1
        FROM purchase_returns pr
        JOIN purchase_entries pe ON pe.id=pr.purchase_entry_id
        JOIN purchase_lines pl ON pl.purchase_entry_id=pe.id
        WHERE pr.id=NEW.purchase_return_id
          AND pl.id=NEW.purchase_line_id
          AND (pr.supplier_id IS NULL OR pe.supplier_id=pr.supplier_id)
    ) THEN RAISE(ABORT,'Purchase return line must belong to the purchase entry and supplier recorded on its return header.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_sale_item_amount_consistency
BEFORE UPDATE OF status ON sales
WHEN OLD.status='DRAFT' AND NEW.status='FINALIZED'
BEGIN
    SELECT CASE WHEN EXISTS (
        SELECT 1 FROM sale_items si
        WHERE si.sale_id=NEW.id
          AND (si.gross_amount_paisa<>CAST(ROUND(si.quantity*si.selling_price_per_unit_paisa) AS INTEGER)
            OR si.item_discount_amount_paisa>si.gross_amount_paisa
            OR si.line_net_before_invoice_discount_paisa<>si.gross_amount_paisa-si.item_discount_amount_paisa)
    ) THEN RAISE(ABORT,'Sale line gross, discount and net amounts do not reconcile.') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_purchase_line_no_update
BEFORE UPDATE ON purchase_lines
BEGIN SELECT RAISE(ABORT,'Recorded purchase lines are immutable.'); END;
CREATE TRIGGER IF NOT EXISTS trg_purchase_line_no_delete
BEFORE DELETE ON purchase_lines
BEGIN SELECT RAISE(ABORT,'Recorded purchase lines cannot be deleted.'); END;
CREATE TRIGGER IF NOT EXISTS trg_purchase_entry_no_update
BEFORE UPDATE ON purchase_entries
BEGIN SELECT RAISE(ABORT,'Recorded factory purchase references are immutable.'); END;
CREATE TRIGGER IF NOT EXISTS trg_purchase_entry_no_delete
BEFORE DELETE ON purchase_entries
BEGIN SELECT RAISE(ABORT,'Recorded factory purchase references cannot be deleted.'); END;
