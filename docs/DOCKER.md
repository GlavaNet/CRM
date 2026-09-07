# Docker

Runs the same app as the bare-metal setup — nothing Docker-specific in
`server.py` or any of the modules. The container just wraps
`python server.py` with Playwright's Chromium pre-installed and a
non-root user.

## Quick start

```bash
cp .env.example .env    # fill in whatever you need, same as bare-metal
docker compose up -d --build
```

Open `http://localhost:5000`. First run creates `./data/` on the host
(bind-mounted into the container at `/data`) with `crm.db` and its schema
— same as running `python server.py` directly.

## What's in each file

- **`Dockerfile`** — builds the main app image: Python 3.11, pinned
  `requirements.txt`, `playwright install --with-deps chromium`, runs as
  a non-root user.
- **`docker-compose.yml`** — the `crm` service (always runs), plus two
  optional profiles (`ollama`, `backup` — see below).
- **`Dockerfile.backup`** / **`docker/backup-crontab`** — optional
  sidecar for running `scripts/backup.sh` on a schedule inside a
  container instead of on the host. See **Backups**, below.
- **`.dockerignore`** — keeps `data/`, `.env`, and anything with
  credentials out of the build context.

## Where data lives

Same convention as bare-metal, just bind-mounted instead of relative to
the repo:

```
./data/                 → /data inside the container
├── crm.db
├── catalogs/
├── catalog_staging/
└── scrape_logs/
```

`CRM_DATA_DIR` is set to `/data` inside the container by
`docker-compose.yml` — don't override it in `.env`, or the bind mount
below won't line up with what the app actually writes to.
`CRM_DB_PATH` / `CRM_CATALOGS_DIR` / `CATALOG_STAGING_DIR` /
`SCRAPE_LOG_DIR` all default relative to `CRM_DATA_DIR`, same as
bare-metal (see [Setup](SETUP.md)), so nothing else needs to be set.

Because it's a bind mount and not a named volume, `./data` is a real
directory on the host the whole time — `scripts/backup.sh` can point
straight at it with no Docker-specific changes.

## The AI interview (Ollama)

Off by default — `OLLAMA_URL` falls back to `http://localhost:11434`,
same as bare-metal, which won't resolve to anything from inside a
container unless you're running Ollama on the host with the port
exposed.

To run Ollama in its own container instead:

```bash
docker compose --profile ollama up -d
```

and set in `.env`:

```
OLLAMA_URL=http://ollama:11434
```

Everything else works without this — clients, quotes, invoices, and
catalogs don't touch Ollama at all.

## Backups

Two options. Pick one.

**Host-side (recommended)** — run `scripts/backup.sh` on the host
exactly as documented in [Backups](BACKUP.md), pointed at `./data`. This
is the default assumption in `docker-compose.yml` and needs nothing
extra: the data directory is a real bind-mounted folder on the host the
whole time.

**In-container** — if the host doesn't have `age`/`rclone`/`sqlite3`
installed and you'd rather not install them there, a sidecar image
bundles `backup.sh` / `restore.sh` / `check-deps.sh` with their
dependencies and runs `backup.sh` on a cron schedule inside the
container:

```bash
docker compose --profile backup up -d --build
```

Same `.env` variables as bare-metal (`BACKUP_LOCAL_DIR`,
`BACKUP_AGE_RECIPIENT`, `BACKUP_USE_RCLONE`, etc. — see
[Backups](BACKUP.md)), with one difference: set
`BACKUP_LOCAL_DIR=/backup/local` (the fixed container-side path) and
point the `./backups` bind mount in `docker-compose.yml` at wherever you
actually want backups to land on the host. Schedule is in
`docker/backup-crontab` — edit and rebuild to change it.

Only one of these should be running at a time — don't enable the
`backup` profile and a host cron job for the same data.

## Rebuilding after a pull

```bash
docker compose up -d --build
```

Rebuilds the image if `requirements.txt`, the Dockerfile, or app code
changed. `./data` isn't touched — it's a bind mount, not baked into the
image.

## A couple of things worth knowing

- The container runs as a non-root user (`appuser`, uid 1000). If `./data`
  already exists from a bare-metal run owned by a different user, you may
  need `chown -R 1000:1000 ./data` once before the container can write to
  it.
- Playwright's Chromium is installed at image-build time via
  `playwright install --with-deps chromium`, matching whatever version
  `requirements.txt` pins — no separate step needed inside the container.
- Don't run the container alongside a bare-metal `python server.py`
  against the same `./data` — same restriction as running two bare-metal
  processes against one `crm.db` (see the main [README](../README.md)).
