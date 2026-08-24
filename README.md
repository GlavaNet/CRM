# GlavaNet CRM

A self-hosted CRM for IT/networking work: clients, quotes, invoices, and
product catalogs, plus an optional AI interview that turns a plain-English
job description into a starting quote. Flask backend, single HTML file
for the frontend, SQLite for storage. No build step, no external services
required to run it.

## What it does

- **Clients** — company and contact info, revenue summary (billed / paid
  / outstanding), and a history of everything linked to them.
- **Quotes** — hardware and labor line items, tax handling, full revision
  history so you can go back to an earlier version.
- **Invoices** — generate straight from a quote, track deposits and
  balances, log payments, and move through draft → sent → partial → paid
  (or void). Revisions here too.
- **Jobs** — ties a quote and its resulting invoice(s) together so you can
  see the whole history of a project in one place.
- **Product catalogs** — hardware SKUs with cost and margin, used to fill
  in quote line items. Import/export as JSON.
- **Vendor scrapers** — pull current pricing and specs from a vendor's
  site into a staging area, then you review and explicitly ingest it. It
  never updates your live catalog on its own.
- **AI quote interview** — optional. Talks you through a job and drafts a
  quote, using a local Ollama model.

## Stack

- Flask (Python 3.10+)
- SQLite (`crm.db`) — one file, nothing to install or run separately
- Frontend is one HTML file (`app.html`)
- Scraping uses [Playwright](https://playwright.dev/python/) (headless Chromium)
- AI interview is optional and needs [Ollama](https://ollama.com) running locally

## Layout

```
glavanet-crm/
├── server.py                app setup, static files, AI session routes
├── env_loader.py             tiny .env loader, no dependency
├── crm.py                   clients / quotes / invoices, all SQLite
├── catalog.py                product catalogs (still flat JSON files)
├── scraper_routes.py         routes for triggering scrapes + ingesting
├── scraper_orchestrator.py   runs scrapers, tracks what's changed, CLI/service mode
├── scrapers/                 one file per vendor
│   ├── base.py                shared types + the Playwright session wrapper
│   ├── unifi.py, mikrotik.py, synology.py, apc.py    working
│   ├── dell_poweredge.py      not working — see the file for why
│   └── _stub_template.py      starting point for a new vendor
├── scripts/
│   └── migrate_to_sqlite.py  one-time import from the old JSON-file version
├── quote_engine.py           the AI interview + Ollama client
├── db.py                     opens the SQLite connection, applies schema.sql
├── schema.sql                 the actual database schema
├── app.html                   the whole frontend
├── requirements.txt
├── .env.example               copy this to .env
├── LICENSE
└── data/                      gitignored, shows up the first time you run it
```

### Where the data lives

Everything the app writes ends up under `data/`, created the first time
you run the server:

```
data/
├── crm.db              clients, quotes, invoices, payments, jobs — all of it
├── catalogs/            live product catalogs (one JSON file per vendor)
├── catalog_staging/      scraped catalogs waiting to be ingested
└── scrape_logs/          one log per vendor scraper
```

It's gitignored on purpose — you don't want a real database or scraped
pricing data ending up in version control. If you want it somewhere else,
set `CRM_DATA_DIR` (see below). That's handy if you're running the scraper
as a separate scheduled process and want it sharing state with the web
server.

## Setup

```bash
pip install -r requirements.txt
playwright install chromium
cp .env.example .env   # optional, fill in your business info
python server.py
```

That's it — the database and its schema get created automatically, no
separate migration step for a fresh install. Then open
`http://localhost:5000`.

### About `.env`

Business name, email, phone, address — anything that's actually
personal info about you or your business — lives in `.env`, not in the
code. `.env` never gets committed; `.env.example` is the template that
does, and it has no real values in it, just the list of keys.

```bash
cp .env.example .env
# now edit .env with your actual info
```

You don't have to do this step. If there's no `.env`, or you leave fields
blank, the app just starts with empty defaults and you can fill in your
business info later from the Settings page in the app itself. `.env` is
just a shortcut for pre-filling that on first run — and a way to make
sure nobody's real contact info accidentally ends up hardcoded somewhere
it shouldn't. Once you save settings through the app, those saved values
win over whatever's in `.env` from then on.

You can also set default labor rates and any of the path/port overrides
in `.env` instead of exporting them in your shell — whichever's easier.

### Environment variables

| Variable       | Default                   | What it does |
|----------------|----------------------------|---------------|
| `BUSINESS_NAME`    | `"GlavaNet CRM"` | Shows up on quotes and invoices by default |
| `BUSINESS_TAGLINE` | `""`             | |
| `BUSINESS_EMAIL`   | `""`             | |
| `BUSINESS_PHONE`   | `""`             | |
| `BUSINESS_ADDRESS` | `""`             | |
| `DEFAULT_RATE_STANDARD`     | `125` | Starting hourly rate |
| `DEFAULT_RATE_AFTER_HOURS`  | `175` | |
| `DEFAULT_RATE_PROJECT_MGMT` | `100` | |
| `PORT`         | `5000`                    | |
| `CRM_DATA_DIR` | `<repo root>/data`        | Where everything gets written |
| `CRM_DB_PATH`  | `<data dir>/crm.db`       | Just the database, if you want it somewhere different from the rest |
| `CRM_CATALOGS_DIR`    | `<data dir>/catalogs`         | |
| `CATALOG_STAGING_DIR` | `<data dir>/catalog_staging`  | |
| `SCRAPE_LOG_DIR`      | `<data dir>/scrape_logs`      | |
| `OLLAMA_URL`   | `http://localhost:11434`  | For the AI interview |
| `OLLAMA_MODEL` | `llama3`                  | |

Any of these work in `.env` or as a real exported environment variable.
If both are set, the real environment variable wins — so using `.env`
locally won't ever get in the way of a Docker or systemd setup that sets
these some other way.

The AI interview is entirely optional. Everything else — clients, quotes,
invoices, catalogs — works without Ollama running. Check `/api/health` to
see if it's currently reachable.

## Database

Everything lives in one SQLite file, `data/crm.db`, built from
`schema.sql`. The main tables:

- `clients`, `contacts`
- `jobs` — links a quote to the invoice(s) that came from it
- `quotes`, `quote_bom_rows`, `quote_labor_rows`, `quote_revisions`
- `invoices`, `invoice_bom_rows`, `invoice_labor_rows`, `payments`, `invoice_revisions`
- `settings`

A quote or invoice's client is just a foreign key now, not a list stored
on the client record. Deleting a client unlinks their quotes/invoices
rather than deleting them — check `GET /api/clients/unlinked` if you want
to see what's not attached to anyone.

Catalogs are still flat JSON files under `data/catalogs/`, not in the
database.

Coming from the old pre-SQLite version that stored everything as loose
JSON files? Use `scripts/migrate_to_sqlite.py`.

## Vendor scrapers

Each vendor is its own file in `scrapers/`. They all implement the same
small interface — `VENDOR_ID`, `VENDOR_NAME`, `VENDOR`, `VENDOR_URL`,
`CATEGORY_URLS`, and a `scrape(page_factory)` function. `scrapers/unifi.py`
is a good example of a working one. `_stub_template.py` is there if
you want to add a new vendor. `dell_poweredge.py` is registered but
doesn't actually work — Dell's site blocks headless browsers outright, and
the file explains what I tried and what a real fix would need.

Scraping and ingesting are two separate steps on purpose. A scrape writes
to `data/catalog_staging/<vendor>.json` and stops there — it never
touches what the quote builder actually uses. You have to explicitly
ingest it to make it live, which copies it into `data/catalogs/`. That
way "there's an update available" never means something already changed
under you.

Status per vendor, shown on the Catalogs page and at
`GET /api/scrapers/vendors`:

| Status | Meaning |
|---|---|
| `not_scraped` | haven't run it yet |
| `not_ingested` | scraped, but not made live |
| `up_to_date` | staged and live match |
| `update_available` | staged differs from live |
| `scrape_failed` | last scrape came back with zero products |

**Running a scrape:**

- From the UI — Catalogs page, Vendor scrapers section. Scrape or Ingest
  per vendor, or Refresh all to run everything at once.
- Via the API — `POST /api/scrapers/vendors/<id>/scrape`,
  `POST /api/scrapers/vendors/<id>/ingest`, or `POST /api/scrapers/scrape-all`.
  These block until the scrape finishes, which can take a few minutes for
  a vendor with a lot of products.
- From the command line:
  ```bash
  python scraper_orchestrator.py                        # everything
  python scraper_orchestrator.py --vendors unifi          # just one
  python scraper_orchestrator.py --vendors unifi --ingest  # scrape and ingest
  ```
- As a background job on a schedule — run it under systemd, supervisord,
  a tmux session, whatever you normally use:
  ```bash
  python scraper_orchestrator.py --serve --schedule "03:00"
  ```
  Runs once a day at that time. It still only stages the results —
  ingesting is a separate step either way.

By default the scraper writes into the same `data/` directory as
everything else. If you're running it as a separate process somewhere
else, point it at the same place with `CRM_DATA_DIR`, or set
`CRM_CATALOGS_DIR` / `CATALOG_STAGING_DIR` / `SCRAPE_LOG_DIR` individually.

## API

**Clients** — `GET/POST /api/clients`, `GET/DELETE /api/clients/<id>`,
`GET /api/clients/search`, `GET /api/clients/unlinked`,
`POST /api/clients/<id>/link`, `POST /api/clients/<id>/unlink`

**Quotes** — `GET/POST /api/quotes`, `GET/DELETE /api/quotes/<id>`,
`GET /api/quotes/<id>/revisions`, `POST /api/quotes/<id>/revisions/restore`

**Invoices** — `GET/POST /api/invoices`, `GET/DELETE /api/invoices/<id>`,
`POST /api/invoices/from-quote/<quote_id>`, `POST /api/invoices/<id>/status`,
`POST /api/invoices/<id>/payments`, `DELETE /api/invoices/<id>/payments/<payment_id>`,
`GET /api/invoices/<id>/revisions`, `POST /api/invoices/<id>/revisions/restore`

**Catalogs** — `GET/POST /api/catalogs`, `GET/DELETE /api/catalogs/<id>`,
`GET /api/catalogs/merged`, `POST /api/catalogs/<id>/activate` / `deactivate`,
`POST /api/catalogs/<id>/products`, `DELETE /api/catalogs/<id>/products/<sku>`,
`GET /api/catalogs/<id>/export`, `POST /api/catalogs/import`

**Vendor scrapers** — `GET /api/scrapers/vendors`, `GET /api/scrapers/vendors/<id>`,
`POST /api/scrapers/vendors/<id>/scrape`, `POST /api/scrapers/vendors/<id>/ingest`,
`POST /api/scrapers/scrape-all`

**Settings** — `GET/POST /api/settings`

**AI interview** — `GET /api/health`, `GET /api/models`, `POST /api/session/start`,
`POST /api/session/respond`, `POST /api/session/quote`,
`GET /api/session/transcript`, `GET /api/session/list`

## Backups

It's all one file plus a folder next to it:

```bash
cp data/crm.db data/crm.db.backup
```

That's fine if the server's stopped. If it's running, use
`sqlite3 data/crm.db ".backup data/crm.db.backup"` instead so you don't
copy it mid-write. `tar -czf backup.tar.gz data/` if you want catalogs and
everything else too.

## A couple of things worth knowing

- Don't run more than one server process against the same `crm.db` at
  once. SQLite's fine with concurrent reads, but this app isn't set up to
  pool connections across processes.
- The AI interview keeps its in-progress state in memory, not the
  database. Restart the server and any interview in progress is gone —
  saved quotes are unaffected either way.
