-- All money columns are INTEGER paise (₹1.00 = 100). Quantities are REAL
-- (loose items sell in fractional kg/litre). Timestamps are ISO-8601 UTC text.

CREATE TABLE IF NOT EXISTS products (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    brand         TEXT,
    variant       TEXT,                -- e.g. "5kg", "100g", "1L"
    unit          TEXT NOT NULL CHECK (unit IN ('kg','g','litre','ml','packet','dozen','piece')),
    is_loose      INTEGER NOT NULL DEFAULT 0,
    hsn           TEXT NOT NULL,
    gst_rate      REAL NOT NULL CHECK (gst_rate IN (0, 5, 12, 18, 28)),
    cost_price    INTEGER NOT NULL CHECK (cost_price >= 0),   -- paise, per unit
    sell_price    INTEGER NOT NULL CHECK (sell_price >= 0),   -- paise, per unit (GST-inclusive MRP)
    qty           REAL NOT NULL DEFAULT 0 CHECK (qty >= 0),
    reorder_level REAL NOT NULL DEFAULT 0,
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_products_identity
    ON products (name COLLATE NOCASE, IFNULL(brand,'') COLLATE NOCASE, IFNULL(variant,'') COLLATE NOCASE);

-- Vocabulary the agent learns for this store: local/Hindi names, nicknames,
-- shorthand the owner actually uses. Written by the agent via add_product_alias
-- when a term doesn't ground or the owner corrects a match.
CREATE TABLE IF NOT EXISTS product_aliases (
    id         INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    alias      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS customers (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE COLLATE NOCASE,
    phone      TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS khata_entries (
    id          INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    kind        TEXT NOT NULL CHECK (kind IN ('credit','payment')),
    amount      INTEGER NOT NULL CHECK (amount > 0),          -- paise
    bill_id     INTEGER REFERENCES bills(id),
    mode        TEXT CHECK (mode IN ('cash','upi','card')),   -- for payments
    note        TEXT,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS bills (
    id           INTEGER PRIMARY KEY,
    bill_no      TEXT UNIQUE,                                 -- assigned on finalize: INV-YYYYMMDD-NNN
    chat_id      TEXT NOT NULL,
    customer_id  INTEGER REFERENCES customers(id),
    customer_name TEXT,               -- walk-in display name when no khata customer
    status       TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','final','cancelled')),
    payment_mode TEXT CHECK (payment_mode IN ('cash','upi','card','credit')),
    payment_ref  TEXT,
    subtotal     INTEGER,   -- paise: sum of taxable values
    cgst         INTEGER,   -- paise
    sgst         INTEGER,   -- paise
    round_off    INTEGER,   -- paise, signed
    total        INTEGER,   -- paise: grand total after round-off
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    finalized_at TEXT
);

CREATE TABLE IF NOT EXISTS bill_items (
    id            INTEGER PRIMARY KEY,
    bill_id       INTEGER NOT NULL REFERENCES bills(id),
    product_id    INTEGER NOT NULL REFERENCES products(id),
    name_snapshot TEXT NOT NULL,
    hsn           TEXT NOT NULL,
    unit          TEXT NOT NULL,
    qty           REAL NOT NULL CHECK (qty > 0),
    unit_price    INTEGER NOT NULL,   -- paise, GST-inclusive
    gst_rate      REAL NOT NULL,
    taxable_value INTEGER NOT NULL,   -- paise
    cgst          INTEGER NOT NULL,   -- paise
    sgst          INTEGER NOT NULL,   -- paise
    line_total    INTEGER NOT NULL,   -- paise
    UNIQUE (bill_id, product_id)
);

CREATE TABLE IF NOT EXISTS preferences (
    chat_id TEXT NOT NULL,
    key     TEXT NOT NULL,
    value   TEXT NOT NULL,
    PRIMARY KEY (chat_id, key)
);

CREATE TABLE IF NOT EXISTS processed_updates (
    update_id    INTEGER PRIMARY KEY,
    processed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS sessions (
    chat_id    TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS day_closes (
    close_date   TEXT PRIMARY KEY,   -- YYYY-MM-DD (IST business date)
    summary_json TEXT NOT NULL,
    closed_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE INDEX IF NOT EXISTS idx_bills_status ON bills(status);
CREATE INDEX IF NOT EXISTS idx_bills_finalized_at ON bills(finalized_at);
CREATE INDEX IF NOT EXISTS idx_bill_items_bill ON bill_items(bill_id);
CREATE INDEX IF NOT EXISTS idx_khata_customer ON khata_entries(customer_id);
