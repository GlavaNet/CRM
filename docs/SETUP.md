# Setup

```bash
pip install -r requirements.txt
playwright install chromium
python server.py
```

That's it — the database and its schema get created automatically, no
separate migration step for a fresh install. Open `http://localhost:5000`
and go to **Settings** to add your business name, email, phone, and
address before sending your first quote — those show up on every
quote/invoice you generate, and there's nothing filled in by default.

Prefer Docker? See [Docker](DOCKER.md) — same app, same `.env`, runs in
a container instead.

## About `.env`

`.env` is optional and only covers non-personal config — default labor
rates, the port, where data gets written, Ollama settings. There's no
business info in it. Copy `.env.example` if you want to change any of
that from the defaults:

```bash
cp .env.example .env
```

If you skip this entirely, the app runs fine with its built-in defaults.

## Environment variables

| Variable       | Default                   | What it does |
|----------------|----------------------------|---------------|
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
│   ├── migrate_to_sqlite.py  one-time import from the old JSON-file version
│   ├── backup.sh, restore.sh, check-deps.sh, setup.sh
│   └── install-backup-cron.sh, install-backup-systemd.sh
├── quote_engine.py           the AI interview + Ollama client
├── db.py                     opens the SQLite connection, applies schema.sql
├── schema.sql                 the actual database schema
├── app.html                   the whole frontend
├── requirements.txt
├── .env.example               copy this to .env
├── Dockerfile, Dockerfile.backup, docker-compose.yml, .dockerignore
│                              see docs/DOCKER.md
├── docker/
│   └── backup-crontab         schedule for the optional in-container backup sidecar
├── docs/
│   └── SETUP.md, API.md, DATABASE.md, BACKUP.md, DOCKER.md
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
set `CRM_DATA_DIR` (see above). That's handy if you're running the scraper
as a separate scheduled process and want it sharing state with the web
server.
