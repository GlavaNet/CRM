# GlavaNet CRM

A self-hosted quote/invoice/client CRM for IT and networking work, with an
optional AI-guided interview that turns a plain-English job description into
a priced UniFi/networking quote. Single Flask backend, single-page frontend,
SQLite storage.

## Features

- **Clients** — company/contact records with multiple named contacts,
  lifetime revenue summary (billed / paid / outstanding), linked job history.
- **Quotes** — hardware (BOM) and labor line items, configurable tax
  treatment, full revision history with restore.
- **Invoices** — generate directly from a quote, deposit/balance tracking,
  payment ledger, status lifecycle (`draft → sent → partial → paid`, or
  `void`), revision history with restore.
- **Jobs** — quotes and invoices for the same project are linked under a
  shared job, so a job's full paper trail (revisions, change orders, follow-up
  invoices) stays connected.
- **Product catalogs** — import/export/merge catalogs of hardware SKUs with
  cost and default margin, used to populate quote line items.
- **Vendor scrapers** — scrape a vendor's public site for current pricing
  and specs into a staged catalog, review it, and explicitly ingest it to
  make it live — nothing updates the quote builder's catalog without that
  ingest step.
- **AI quote interview** — optional guided Q&A (via a local Ollama model)
  that interviews you about a job and drafts a starting quote.

## Stack

- **Backend:** Flask (Python 3.10+)
- **Database:** SQLite (`crm.db`), single file, no server process required
- **Frontend:** single static HTML file (`app.html`), no build step
- **Scraping:** [Playwright](https://playwright.dev/python/) (headless Chromium)
- **AI interview (optional):** [Ollama](https://ollama.com) running locally

## Project layout

```
glavanet-crm/
├── server.py                orchestrator — app setup, static file serving, AI session routes
├── crm.py                   clients / quotes / invoices — all SQLite-backed routes
├── catalog.py                product catalog import/export/merge (flat JSON files)
├── scraper_routes.py         Flask routes for triggering scrapes and ingesting staged catalogs
├── scraper_orchestrator.py   runs vendor scrapers, tracks staged-vs-live status, CLI + service mode
├── scrapers/                 one module per vendor (see "Vendor scrapers" below)
│   ├── base.py                shared scraper types + Playwright session helper
│   ├── unifi.py                working scraper for store.ui.com
│   ├── mikrotik.py, synology.py, apc.py, dell_poweredge.py   registered but not yet implemented
│   └── _stub_template.py      copy this to start a new vendor scraper
├── scripts/
│   └── migrate_to_sqlite.py  one-time import from the old flat-JSON data format
├── quote_engine.py           AI interview state machine + Ollama client
├── db.py                     SQLite connection helper, applies schema.sql on first run
├── schema.sql                 database schema (clients, contacts, jobs, quotes, invoices, ...)
├── app.html                   the entire frontend
├── requirements.txt
├── LICENSE
└── data/                      gitignored — created automatically on first run (see below)
```

### Runtime data (`data/`, gitignored)

Everything the app writes at runtime lives under one `data/` directory
next to `server.py`, created automatically on first run:

```
data/
├── crm.db              all client/quote/invoice/payment/job data
├── catalogs/            live product catalogs, one JSON file per vendor — served to the quote builder
├── catalog_staging/      scraped-but-not-yet-ingested catalogs — created on first scrape
└── scrape_logs/          one log file per vendor, appended to on every scrape run
```

`data/` is gitignored so a checkout never risks committing a real
database or scraped vendor pricing. Point it somewhere else with
`CRM_DATA_DIR` (see the environment variable table below) — useful for
keeping data on a different volume, or sharing one data directory between
the web server and a standalone scheduled scraper process.

## Setup

```bash
pip install -r requirements.txt
playwright install chromium
python server.py
```

The server creates `data/` (including `crm.db` and its schema)
automatically on first run — no separate migration or `create-db` step
needed for a fresh install. Open `http://localhost:5000`.

### Environment variables

| Variable       | Default                   | Purpose                                  |
|----------------|----------------------------|-------------------------------------------|
| `PORT`         | `5000`                    | HTTP port                                 |
| `CRM_DATA_DIR` | `<repo root>/data`        | Root directory for all runtime data (db, catalogs, staged scrapes, logs) |
| `CRM_DB_PATH`  | `<data dir>/crm.db`       | Path to the SQLite database file — overrides just the db, independent of `CRM_DATA_DIR` |
| `OLLAMA_URL`   | `http://localhost:11434`  | Ollama server for the AI quote interview  |
| `OLLAMA_MODEL` | `llama3`                  | Model to use for the AI quote interview   |
| `CRM_CATALOGS_DIR`    | `<data dir>/catalogs`         | Live catalog JSON files (served to quote builder) |
| `CATALOG_STAGING_DIR` | `<data dir>/catalog_staging`  | Staged (scraped, not yet ingested) catalogs |
| `SCRAPE_LOG_DIR`      | `<data dir>/scrape_logs`      | Per-vendor scrape log files |

The AI interview is optional — the rest of the app (clients, quotes,
invoices, catalogs) works without Ollama running. `/api/health` reports
whether a model is currently reachable.

## Database

All client/contact/job/quote/invoice/payment data lives in a single SQLite
file (`data/crm.db`), initialized from `schema.sql`. Core tables:

- `clients`, `contacts` — client records and their named contacts
- `jobs` — links quotes and invoices that belong to the same project
- `quotes`, `quote_bom_rows`, `quote_labor_rows`, `quote_revisions`
- `invoices`, `invoice_bom_rows`, `invoice_labor_rows`, `payments`, `invoice_revisions`
- `settings` — business info and default labor rates

A quote or invoice's client link is a foreign key (`client_id`) rather than
a list on the client record; deleting a client unlinks their quotes and
invoices rather than deleting them (`GET /api/clients/unlinked` surfaces
anything without an owner).

Product catalogs are **not** in SQLite — they remain flat JSON files under
`data/catalogs/`, one per catalog, unchanged from the original format.

If you're migrating from an older, pre-SQLite checkout that stored data as
flat JSON files, see `scripts/migrate_to_sqlite.py`.

## Vendor scrapers

Each vendor gets its own scraper module in `scrapers/<vendor_id>.py`,
implementing a shared interface (`VENDOR_ID`, `VENDOR_NAME`, `VENDOR`,
`VENDOR_URL`, `CATEGORY_URLS`, and a `scrape(page_factory)` function) —
see `scrapers/unifi.py` for a working example against `store.ui.com`, or
copy `scrapers/_stub_template.py` to start a new one. `scrapers/mikrotik.py`,
`synology.py`, `apc.py`, and `dell_poweredge.py` are registered but not yet
implemented — they show up in the UI/API with a clear "not implemented"
status rather than being silently absent.

**Scrape and ingest are separate, explicit steps.** Scraping a vendor
writes a *staged* catalog to `data/catalog_staging/<vendor_id>.json` — it
never touches the live catalog the quote builder reads from. Only an
explicit "ingest" action copies a staged catalog into
`data/catalogs/<vendor_id>.json`. This means you can scrape a vendor, see
what changed, and decide whether to adopt it — an "update available"
status doesn't mean anything actually changed until you ingest it.

Status per vendor (shown in the Catalogs page, and via
`GET /api/scrapers/vendors`):

| Status | Meaning |
|---|---|
| `not_scraped` | no staged catalog exists yet |
| `not_ingested` | staged catalog exists, nothing has been ingested yet |
| `up_to_date` | staged and live catalogs match (by content hash — cosmetic re-scrapes don't trigger a false "update available") |
| `update_available` | staged catalog differs from what's currently live |
| `scrape_failed` | the most recent scrape produced zero products |

**Running scrapes:**

- **From the UI** — Catalogs page → Vendor scrapers card → Scrape / Ingest
  per vendor, or "Refresh all" to scrape every implemented vendor.
- **On demand via the API** — `POST /api/scrapers/vendors/<id>/scrape`,
  `POST /api/scrapers/vendors/<id>/ingest`, `POST /api/scrapers/scrape-all`.
  These block for the duration of the scrape (can be several minutes for a
  vendor with a large catalog).
- **From the command line** (run from the repo root) —
  ```bash
  python scraper_orchestrator.py                       # scrape every vendor once
  python scraper_orchestrator.py --vendors unifi         # scrape just one
  python scraper_orchestrator.py --vendors unifi --ingest # scrape and auto-ingest
  ```
- **As a scheduled background service** — run under whatever process
  supervisor you use (systemd, supervisord, a persistent `tmux` session):
  ```bash
  python scraper_orchestrator.py --serve --schedule "03:00"
  ```
  This scrapes every implemented vendor once a day at the given time
  (24h `HH:MM`, local time) and writes to the same `data/catalog_staging/`
  directory the UI reads from — new staged catalogs show up as
  "update available" in the UI on their own schedule; ingesting them is
  still a separate, manual action either way.

Scraper directories default to living under `data/` next to `server.py`
(see "Runtime data" above), but can be pointed elsewhere — e.g. to share
state between a standalone scheduled process and the web server running on
a different host — via `CRM_DATA_DIR`, or individually via
`CRM_CATALOGS_DIR`, `CATALOG_STAGING_DIR`, and `SCRAPE_LOG_DIR`.

## API overview

All routes are JSON over HTTP, served by Flask.

**Clients** — `GET/POST /api/clients`, `GET/DELETE /api/clients/<id>`,
`GET /api/clients/search`, `GET /api/clients/unlinked`,
`POST /api/clients/<id>/link`, `POST /api/clients/<id>/unlink`

**Quotes** — `GET/POST /api/quotes`, `GET/DELETE /api/quotes/<id>`,
`GET /api/quotes/<id>/revisions`, `POST /api/quotes/<id>/revisions/restore`

**Invoices** — `GET/POST /api/invoices`, `GET/DELETE /api/invoices/<id>`,
`POST /api/invoices/from-quote/<quote_id>`,
`POST /api/invoices/<id>/status`,
`POST /api/invoices/<id>/payments`, `DELETE /api/invoices/<id>/payments/<payment_id>`,
`GET /api/invoices/<id>/revisions`, `POST /api/invoices/<id>/revisions/restore`

**Catalogs** — `GET/POST /api/catalogs`, `GET/DELETE /api/catalogs/<id>`,
`GET /api/catalogs/merged`, `POST /api/catalogs/<id>/activate` /
`deactivate`, `POST /api/catalogs/<id>/products`,
`DELETE /api/catalogs/<id>/products/<sku>`, `GET /api/catalogs/<id>/export`,
`POST /api/catalogs/import`

**Vendor scrapers** — `GET /api/scrapers/vendors`,
`GET /api/scrapers/vendors/<id>`, `POST /api/scrapers/vendors/<id>/scrape`,
`POST /api/scrapers/vendors/<id>/ingest`, `POST /api/scrapers/scrape-all`

**Settings** — `GET/POST /api/settings`

**AI interview** — `GET /api/health`, `GET /api/models`,
`POST /api/session/start`, `POST /api/session/respond`,
`POST /api/session/quote`, `GET /api/session/transcript`,
`GET /api/session/list`

## Backing up

The database is one file, and everything else worth backing up sits
alongside it under `data/`:

```bash
cp data/crm.db data/crm.db.backup
```

SQLite databases are safe to copy while the server is stopped; for a
running server, use `sqlite3 data/crm.db ".backup data/crm.db.backup"` to
avoid copying a file mid-write. For a full backup including catalogs,
`tar -czf backup.tar.gz data/` covers everything the app persists.

## Notes

- Only one server process should run against a given `data/crm.db` at a
  time — SQLite handles concurrent reads fine, but this app doesn't pool
  connections across processes.
- The AI interview stores its in-progress session state in memory, not in
  the database — restarting the server clears any interview in progress
  (saved quotes are unaffected).
