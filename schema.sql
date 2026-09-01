-- ============================================================================
-- GlavaNet CRM — SQLite schema
-- Normalizes the current flat-JSON model (clients/*.json, quotes/*.json,
-- invoices/*.json) into relational tables: clients, contacts, jobs,
-- quotes (+ line items), invoices (+ line items + payments), plus
-- revision history for quotes/invoices.
-- ============================================================================

PRAGMA foreign_keys = ON;

-- ─── Clients ────────────────────────────────────────────────────────────────
-- One row per client/company. Replaces clients/*.json.
CREATE TABLE clients (
    client_id   TEXT PRIMARY KEY,          -- slug, e.g. "acme-plumbing-co"
    name        TEXT NOT NULL DEFAULT '',  -- primary contact name (legacy field)
    company     TEXT NOT NULL DEFAULT '',
    address     TEXT NOT NULL DEFAULT '',
    notes       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- ─── Contacts ───────────────────────────────────────────────────────────────
-- Was an embedded list (client.contacts[]) — now a proper child table so a
-- client can have multiple named contacts (site contact, billing contact...).
CREATE TABLE contacts (
    contact_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id   TEXT NOT NULL REFERENCES clients(client_id) ON DELETE CASCADE,
    name        TEXT NOT NULL DEFAULT '',
    role        TEXT NOT NULL DEFAULT '',   -- e.g. "Site Manager", "Billing"
    email       TEXT NOT NULL DEFAULT '',
    phone       TEXT NOT NULL DEFAULT '',
    is_primary  INTEGER NOT NULL DEFAULT 0, -- 0/1
    notes       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX idx_contacts_client ON contacts(client_id);

-- ─── Jobs ───────────────────────────────────────────────────────────────────
-- New entity. Previously "job" was just a free-text field on a quote/invoice's
-- embedded client block (client.job). A job now groups the site/project so
-- multiple quotes and invoices (e.g. a revision, then a change-order invoice)
-- can be tied to the same physical project.
CREATE TABLE jobs (
    job_id      TEXT PRIMARY KEY,            -- e.g. "JOB-001"
    client_id   TEXT REFERENCES clients(client_id) ON DELETE SET NULL,
    title       TEXT NOT NULL DEFAULT '',    -- what was in client.job
    site_address TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'open' -- open | in_progress | complete | cancelled
                CHECK (status IN ('open','in_progress','complete','cancelled')),
    notes       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX idx_jobs_client ON jobs(client_id);

-- ─── Quotes ─────────────────────────────────────────────────────────────────
-- One row per CURRENT quote state. Replaces quotes/*.json top-level fields.
CREATE TABLE quotes (
    quote_id        TEXT PRIMARY KEY,        -- e.g. "Q-001"
    client_id       TEXT REFERENCES clients(client_id) ON DELETE SET NULL,
    job_id          TEXT REFERENCES jobs(job_id) ON DELETE SET NULL,

    -- embedded "client" snapshot block, kept for point-in-time accuracy
    client_name     TEXT NOT NULL DEFAULT '',
    client_contact  TEXT NOT NULL DEFAULT '',
    -- Links to a specific contacts row when the quote was created via the
    -- client-contact picker (auto-filled single contact, or dropdown pick
    -- among several). NULL for manually-typed or legacy contact names.
    client_contact_id INTEGER REFERENCES contacts(contact_id) ON DELETE SET NULL,
    client_address  TEXT NOT NULL DEFAULT '',
    client_phone    TEXT NOT NULL DEFAULT '',
    client_job      TEXT NOT NULL DEFAULT '',

    terms           TEXT NOT NULL DEFAULT '',
    tax_rate        REAL NOT NULL DEFAULT 0,
    tax_hw          INTEGER NOT NULL DEFAULT 1,  -- 0/1: tax hardware line items
    tax_lab         INTEGER NOT NULL DEFAULT 0,  -- 0/1: tax labor line items
    grand_total     REAL NOT NULL DEFAULT 0,

    business_json   TEXT NOT NULL DEFAULT '{}',  -- snapshot of business info at save time
    transcript_json TEXT,                        -- AI interview transcript, if any

    revision        INTEGER NOT NULL DEFAULT 1,
    saved_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX idx_quotes_client ON quotes(client_id);
CREATE INDEX idx_quotes_job    ON quotes(job_id);

-- Hardware / BOM line items on a quote.
CREATE TABLE quote_bom_rows (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    quote_id    TEXT NOT NULL REFERENCES quotes(quote_id) ON DELETE CASCADE,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    sku         TEXT NOT NULL DEFAULT '',
    name        TEXT NOT NULL DEFAULT '',
    qty         REAL NOT NULL DEFAULT 1,
    unit_cost   REAL NOT NULL DEFAULT 0,
    margin_pct  REAL NOT NULL DEFAULT 25,
    -- unit_price / extended are derivable (unit_cost / (1 - margin_pct/100)) * qty
    -- but stored too since the frontend persists them as-saved.
    unit_price  REAL NOT NULL DEFAULT 0,
    extended    REAL NOT NULL DEFAULT 0
);
CREATE INDEX idx_quote_bom_quote ON quote_bom_rows(quote_id);

-- Labor line items on a quote.
CREATE TABLE quote_labor_rows (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    quote_id    TEXT NOT NULL REFERENCES quotes(quote_id) ON DELETE CASCADE,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    task        TEXT NOT NULL DEFAULT '',
    type        TEXT NOT NULL DEFAULT 'hourly',  -- hourly | flat
    qty         REAL NOT NULL DEFAULT 1,
    rate        REAL NOT NULL DEFAULT 125
);
CREATE INDEX idx_quote_labor_quote ON quote_labor_rows(quote_id);

-- Quote revision history (was quote.revisions[], a full-snapshot stack).
-- Kept as a JSON snapshot blob rather than re-normalizing every historical
-- BOM/labor row set — this is an archive, not queried in detail.
CREATE TABLE quote_revisions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    quote_id        TEXT NOT NULL REFERENCES quotes(quote_id) ON DELETE CASCADE,
    revision_number INTEGER NOT NULL,
    revision_label  TEXT NOT NULL DEFAULT '',
    snapshot_json   TEXT NOT NULL,   -- full prior quote state as JSON
    saved_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX idx_quote_revisions_quote ON quote_revisions(quote_id);

-- ─── Invoices ───────────────────────────────────────────────────────────────
-- One row per CURRENT invoice state. Replaces invoices/*.json top-level fields.
CREATE TABLE invoices (
    invoice_id       TEXT PRIMARY KEY,        -- e.g. "INV-001"
    source_quote_id  TEXT REFERENCES quotes(quote_id) ON DELETE SET NULL,
    client_id        TEXT REFERENCES clients(client_id) ON DELETE SET NULL,
    job_id           TEXT REFERENCES jobs(job_id) ON DELETE SET NULL,

    -- embedded "client" snapshot block
    client_name      TEXT NOT NULL DEFAULT '',
    client_contact   TEXT NOT NULL DEFAULT '',
    -- See quotes.client_contact_id for what this links to and when it's set.
    client_contact_id INTEGER REFERENCES contacts(contact_id) ON DELETE SET NULL,
    client_address   TEXT NOT NULL DEFAULT '',
    client_phone     TEXT NOT NULL DEFAULT '',
    client_job       TEXT NOT NULL DEFAULT '',

    invoice_date     TEXT NOT NULL DEFAULT '',
    due_date         TEXT NOT NULL DEFAULT '',

    terms            TEXT NOT NULL DEFAULT '',
    tax_rate         REAL NOT NULL DEFAULT 0,
    tax_hw           INTEGER NOT NULL DEFAULT 1,
    tax_lab          INTEGER NOT NULL DEFAULT 0,
    grand_total      REAL NOT NULL DEFAULT 0,

    deposit_pct      REAL NOT NULL DEFAULT 50,
    deposit_due      REAL NOT NULL DEFAULT 0,
    balance_due      REAL NOT NULL DEFAULT 0,
    amount_paid      REAL NOT NULL DEFAULT 0,
    amount_remaining REAL NOT NULL DEFAULT 0,

    status           TEXT NOT NULL DEFAULT 'draft'
                     CHECK (status IN ('draft','sent','partial','paid','void')),
    notes            TEXT NOT NULL DEFAULT '',
    business_json    TEXT NOT NULL DEFAULT '{}',

    revision         INTEGER NOT NULL DEFAULT 1,
    saved_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX idx_invoices_client ON invoices(client_id);
CREATE INDEX idx_invoices_job    ON invoices(job_id);
CREATE INDEX idx_invoices_quote  ON invoices(source_quote_id);
CREATE INDEX idx_invoices_status ON invoices(status);

-- Hardware / BOM line items on an invoice.
CREATE TABLE invoice_bom_rows (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id  TEXT NOT NULL REFERENCES invoices(invoice_id) ON DELETE CASCADE,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    sku         TEXT NOT NULL DEFAULT '',
    name        TEXT NOT NULL DEFAULT '',
    qty         REAL NOT NULL DEFAULT 1,
    unit_cost   REAL NOT NULL DEFAULT 0,
    margin_pct  REAL NOT NULL DEFAULT 25,
    unit_price  REAL NOT NULL DEFAULT 0,
    extended    REAL NOT NULL DEFAULT 0
);
CREATE INDEX idx_invoice_bom_invoice ON invoice_bom_rows(invoice_id);

-- Labor line items on an invoice.
CREATE TABLE invoice_labor_rows (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id  TEXT NOT NULL REFERENCES invoices(invoice_id) ON DELETE CASCADE,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    task        TEXT NOT NULL DEFAULT '',
    type        TEXT NOT NULL DEFAULT 'hourly',
    qty         REAL NOT NULL DEFAULT 1,
    rate        REAL NOT NULL DEFAULT 125
);
CREATE INDEX idx_invoice_labor_invoice ON invoice_labor_rows(invoice_id);

-- Payments ledger (was invoice.payments[]).
CREATE TABLE payments (
    payment_id  TEXT PRIMARY KEY,             -- 8-char uuid, as generated today
    invoice_id  TEXT NOT NULL REFERENCES invoices(invoice_id) ON DELETE CASCADE,
    amount      REAL NOT NULL,
    method      TEXT NOT NULL DEFAULT 'other'
               CHECK (method IN ('cash','check','credit_card','bank_transfer',
                                  'zelle','venmo','other')),
    payment_date TEXT NOT NULL DEFAULT '',    -- YYYY-MM-DD
    note        TEXT NOT NULL DEFAULT '',
    recorded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX idx_payments_invoice ON payments(invoice_id);

-- Invoice revision history (was invoice.revisions[]).
CREATE TABLE invoice_revisions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id      TEXT NOT NULL REFERENCES invoices(invoice_id) ON DELETE CASCADE,
    revision_number INTEGER NOT NULL,
    revision_label  TEXT NOT NULL DEFAULT '',
    snapshot_json   TEXT NOT NULL,   -- full prior invoice state (incl. payments) as JSON
    saved_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX idx_invoice_revisions_invoice ON invoice_revisions(invoice_id);

-- ─── Settings (optional, single-row table for business/rates config) ────────
CREATE TABLE settings (
    id            INTEGER PRIMARY KEY CHECK (id = 1),  -- singleton row
    rates_json    TEXT NOT NULL DEFAULT '{}',
    business_json TEXT NOT NULL DEFAULT '{}',
    updated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- ─── Convenience views ────────────────────────────────────────────────────────

-- Client lifetime revenue, equivalent to client_revenue_summary() in crm.py
CREATE VIEW client_revenue AS
SELECT
    c.client_id,
    c.company,
    c.name,
    COALESCE(SUM(CASE WHEN i.status != 'void' THEN i.grand_total ELSE 0 END), 0)      AS lifetime_billed,
    COALESCE(SUM(CASE WHEN i.status != 'void' THEN i.amount_paid ELSE 0 END), 0)      AS total_paid,
    COALESCE(SUM(CASE WHEN i.status != 'void' THEN i.amount_remaining ELSE 0 END), 0) AS outstanding
FROM clients c
LEFT JOIN invoices i ON i.client_id = c.client_id
GROUP BY c.client_id;

-- Documents (quotes + invoices) not yet linked to any client
-- (client linkage is now a direct FK, so "unlinked" = client_id IS NULL)
CREATE VIEW unlinked_quotes AS
SELECT quote_id, client_name AS client, client_job AS job, grand_total, saved_at
FROM quotes WHERE client_id IS NULL;

CREATE VIEW unlinked_invoices AS
SELECT invoice_id, client_name AS client, client_job AS job, status, grand_total, saved_at
FROM invoices WHERE client_id IS NULL;
