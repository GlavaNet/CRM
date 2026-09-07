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

## Documentation

- **[Setup](docs/SETUP.md)** — installation, `.env` / environment
  variables, repo layout, where the app writes its data
- **[Docker](docs/DOCKER.md)** — running the app in a container instead
  of bare-metal
- **[API](docs/API.md)** — full route reference (clients, quotes,
  invoices, catalogs, vendor scrapers, settings, AI interview)
- **[Database](docs/DATABASE.md)** — schema overview, how tables relate
- **[Backups](docs/BACKUP.md)** — the encrypted 3-2-1 backup script,
  setup, running, and restoring

## A couple of things worth knowing

- Don't run more than one server process against the same `crm.db` at
  once. SQLite's fine with concurrent reads, but this app isn't set up to
  pool connections across processes.
- The AI interview keeps its in-progress state in memory, not the
  database. Restart the server and any interview in progress is gone —
  saved quotes are unaffected either way.
