"""
scraper_orchestrator.py
────────────────────────
Runs vendor scrapers, writes staged catalogs, and tracks whether a staged
catalog differs from what's currently live (ingested) in catalogs/.

Directory layout this manages:
    catalog_staging/<vendor_id>.json   scrape output, not served to the app
    catalogs/<vendor_id>.json          live catalog, served by catalog.py

Three ways to use this module:

  1. Manual one-shot, all vendors:
         python scraper_orchestrator.py

  2. Manual one-shot, specific vendors:
         python scraper_orchestrator.py --vendors unifi,mikrotik

  3. As a background service with a daily cron-style schedule:
         python scraper_orchestrator.py --serve --schedule "03:00"

  4. Imported by Flask routes (server-triggered on-demand scrapes) via
     run_scraper(vendor_id, staging_dir) and get_catalog_status(...).

Staged vs. live comparison is done by content hash (see
scrapers.base.build_catalog_dict), not by file mtime, so cosmetic re-runs
that happen to produce identical product data don't get flagged as
"update available."
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scrapers import REGISTRY
from scrapers.base import PlaywrightSession, build_catalog_dict

_BASE_DIR = Path(__file__).parent
_DATA_DIR = Path(os.environ.get("CRM_DATA_DIR", _BASE_DIR / "data"))

# Overridable via env vars so server.py (which already owns BASE_DIR /
# CATALOGS_DIR conventions) can point this module at the same directories
# it uses, rather than this module assuming its own file location is the
# app root. Defaults match running scraper_orchestrator.py standalone from
# the repo root: everything lands under data/, matching server.py's
# defaults, so a standalone `--serve` process and the Flask app agree on
# where staged/live catalogs and logs live without extra configuration.
STAGING_DIR = Path(os.environ.get("CATALOG_STAGING_DIR", _DATA_DIR / "catalog_staging"))
CATALOGS_DIR = Path(os.environ.get("CRM_CATALOGS_DIR", _DATA_DIR / "catalogs"))
LOG_DIR = Path(os.environ.get("SCRAPE_LOG_DIR", _DATA_DIR / "scrape_logs"))


def _ensure_dirs() -> None:
    STAGING_DIR.mkdir(parents=True, exist_ok=True)
    CATALOGS_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)


def _staging_path(vendor_id: str) -> Path:
    return STAGING_DIR / f"{vendor_id}.json"


def _live_path(vendor_id: str) -> Path:
    return CATALOGS_DIR / f"{vendor_id}.json"


def _log(vendor_id: str, message: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    line = f"{datetime.now(timezone.utc).isoformat()} [{vendor_id}] {message}\n"
    with open(LOG_DIR / f"{vendor_id}.log", "a") as f:
        f.write(line)
    print(line, end="")


# ── Single-vendor scrape ────────────────────────────────────────────────────

def run_scraper(vendor_id: str, session: PlaywrightSession | None = None) -> dict:
    """
    Run one vendor's scraper and write its staged catalog file.
    Returns a summary dict: {vendor_id, status, product_count, error_count, errors}.

    If `session` is provided, reuses that PlaywrightSession (for batch runs
    across multiple vendors sharing one browser instance). Otherwise opens
    and closes its own session — convenient for one-off calls, e.g. from a
    Flask route triggering a single on-demand scrape.
    """
    _ensure_dirs()
    mod = REGISTRY.get(vendor_id)
    if mod is None:
        return {"vendor_id": vendor_id, "status": "error", "error": f"unknown vendor '{vendor_id}'"}

    _log(vendor_id, "scrape starting")
    owns_session = session is None
    if owns_session:
        session = PlaywrightSession(headless=True)
        session.__enter__()

    def _progress(done: int, total: int) -> None:
        if done == total or done % 10 == 0:
            _log(vendor_id, f"progress: {done}/{total} products scraped")

    try:
        import inspect
        scrape_accepts_progress = "on_progress" in inspect.signature(mod.scrape).parameters
        if scrape_accepts_progress:
            result = mod.scrape(session.new_page, on_progress=_progress)
        else:
            result = mod.scrape(session.new_page)
    except Exception as e:
        _log(vendor_id, f"FATAL: scraper crashed: {e}\n{traceback.format_exc()}")
        if owns_session:
            session.__exit__(None, None, None)
        return {"vendor_id": vendor_id, "status": "error", "error": str(e)}

    if owns_session:
        session.__exit__(None, None, None)

    catalog = build_catalog_dict(mod.VENDOR_ID, mod.VENDOR_NAME, mod.VENDOR, result)
    _staging_path(vendor_id).write_text(json.dumps(catalog, indent=2))

    status = "ok" if result.products else ("empty" if not result.errors else "failed")
    _log(
        vendor_id,
        f"scrape finished: {len(result.products)} products, {len(result.errors)} errors, status={status}",
    )

    return {
        "vendor_id":     vendor_id,
        "status":        status,
        "product_count": len(result.products),
        "error_count":   len(result.errors),
        "errors":        result.errors[:10],
    }


def run_all(vendor_ids: list[str] | None = None) -> list[dict]:
    """Run several vendor scrapers in one shared browser session."""
    _ensure_dirs()
    targets = vendor_ids or list(REGISTRY.keys())
    summaries = []
    with PlaywrightSession(headless=True) as session:
        for vendor_id in targets:
            summaries.append(run_scraper(vendor_id, session=session))
    return summaries


# ── Staged vs. live comparison ──────────────────────────────────────────────

def get_catalog_status(vendor_id: str) -> dict:
    """
    Compare a vendor's staged catalog (if any) against its live catalog
    (if any) and report whether an update is available.

    Statuses:
      "not_scraped"      no staged catalog exists yet
      "not_ingested"     staged exists, live doesn't (never ingested)
      "up_to_date"       staged and live content hashes match
      "update_available" staged and live differ
      "scrape_failed"    staged catalog exists but has zero products
    """
    mod = REGISTRY.get(vendor_id)
    staged_path = _staging_path(vendor_id)
    live_path = _live_path(vendor_id)

    info = {
        "vendor_id":     vendor_id,
        "vendor_name":   getattr(mod, "VENDOR_NAME", vendor_id),
        "implemented":   bool(getattr(mod, "CATEGORY_URLS", None)) if mod else False,
        "status":        "not_scraped",
        "staged_at":     None,
        "live_at":       None,
        "staged_count":  None,
        "live_count":    None,
        "error_count":   None,
        "errors":        [],
    }

    if not staged_path.exists():
        return info

    staged = json.loads(staged_path.read_text())
    meta = staged.get("scrape_meta", {})
    info["staged_at"]    = meta.get("scraped_at")
    info["staged_count"] = meta.get("product_count", len(staged.get("products", [])))
    info["error_count"]  = meta.get("error_count", 0)
    info["errors"]       = meta.get("errors", [])

    if info["staged_count"] == 0:
        info["status"] = "scrape_failed"
        return info

    if not live_path.exists():
        info["status"] = "not_ingested"
        return info

    live = json.loads(live_path.read_text())
    live_meta = live.get("scrape_meta", {})
    info["live_at"]    = live.get("updated_at")
    info["live_count"] = len(live.get("products", []))

    staged_hash = meta.get("content_hash")
    live_hash   = live_meta.get("content_hash")

    if staged_hash and live_hash and staged_hash == live_hash:
        info["status"] = "up_to_date"
    else:
        info["status"] = "update_available"

    return info


def get_all_catalog_status() -> list[dict]:
    return [get_catalog_status(vid) for vid in REGISTRY.keys()]


# ── Ingest: promote a staged catalog to live ────────────────────────────────

def ingest_catalog(vendor_id: str) -> dict:
    """
    Copy a vendor's staged catalog into catalogs/ (the live, served
    directory). This is the explicit user action that makes newly scraped
    data actually show up in the quote builder — scraping alone never
    touches the live catalog.
    """
    _ensure_dirs()
    staged_path = _staging_path(vendor_id)
    if not staged_path.exists():
        return {"status": "error", "error": f"no staged catalog for '{vendor_id}' — run a scrape first"}

    staged = json.loads(staged_path.read_text())
    if staged.get("scrape_meta", {}).get("product_count", 0) == 0:
        return {"status": "error", "error": f"staged catalog for '{vendor_id}' has zero products — not ingesting"}

    # Preserve an existing live catalog's `active` flag across re-ingests,
    # so re-ingesting an updated catalog doesn't silently re-activate one
    # the user had deliberately deactivated.
    live_path = _live_path(vendor_id)
    if live_path.exists():
        existing = json.loads(live_path.read_text())
        staged["active"] = existing.get("active", True)
        staged["created_at"] = existing.get("created_at", staged.get("created_at"))

    staged["updated_at"] = datetime.now(timezone.utc).isoformat()
    live_path.write_text(json.dumps(staged, indent=2))

    return {
        "status":        "ingested",
        "vendor_id":      vendor_id,
        "product_count":  len(staged.get("products", [])),
    }


# ── CLI / service mode ──────────────────────────────────────────────────────

def _parse_schedule_time(hhmm: str) -> tuple[int, int]:
    hour_str, _, minute_str = hhmm.partition(":")
    return int(hour_str), int(minute_str or "0")


def _seconds_until_next_run(hour: int, minute: int) -> float:
    now = datetime.now()
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


def _serve(vendor_ids: list[str] | None, schedule_str: str) -> None:
    """
    Long-running loop: sleep until the next scheduled time, run all (or
    selected) vendor scrapers, then sleep until the next day's run.
    Intended to be run under a process supervisor (systemd, supervisord,
    a `screen`/`tmux` session, etc.) rather than daemonizing itself.
    """
    hour, minute = _parse_schedule_time(schedule_str)
    print(f"Scraper service starting. Scheduled run time: {hour:02d}:{minute:02d} daily.")
    print(f"Vendors: {', '.join(vendor_ids) if vendor_ids else 'all'}")

    while True:
        wait_s = _seconds_until_next_run(hour, minute)
        next_run = datetime.now() + timedelta(seconds=wait_s)
        print(f"Sleeping until next scheduled run at {next_run.isoformat(timespec='minutes')} "
              f"({wait_s / 3600:.1f}h from now)")
        time.sleep(wait_s)

        print(f"\n=== Scheduled scrape run starting at {datetime.now().isoformat(timespec='seconds')} ===")
        try:
            summaries = run_all(vendor_ids)
            for s in summaries:
                print(f"  {s['vendor_id']}: {s.get('status')} "
                      f"({s.get('product_count', 0)} products, {s.get('error_count', 0)} errors)")
        except Exception as e:
            print(f"  scheduled run failed: {e}\n{traceback.format_exc()}")
        print("=== Scheduled scrape run finished ===\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Vendor catalog scraper orchestrator")
    parser.add_argument("--vendors", type=str, default=None,
                         help="Comma-separated vendor IDs to scrape (default: all registered vendors)")
    parser.add_argument("--serve", action="store_true",
                         help="Run as a long-lived service on a daily schedule instead of one-shot")
    parser.add_argument("--schedule", type=str, default="03:00",
                         help="Daily run time in 24h HH:MM (service mode only), default 03:00")
    parser.add_argument("--ingest", action="store_true",
                         help="After scraping, also ingest (promote to live) any successful results")
    args = parser.parse_args()

    vendor_ids = [v.strip() for v in args.vendors.split(",")] if args.vendors else None
    if vendor_ids:
        unknown = [v for v in vendor_ids if v not in REGISTRY]
        if unknown:
            print(f"Unknown vendor id(s): {', '.join(unknown)}")
            print(f"Known vendors: {', '.join(REGISTRY.keys())}")
            sys.exit(1)

    if args.serve:
        _serve(vendor_ids, args.schedule)
        return

    summaries = run_all(vendor_ids)
    print("\nScrape summary:")
    for s in summaries:
        print(f"  {s['vendor_id']}: {s.get('status')} "
              f"({s.get('product_count', 0)} products, {s.get('error_count', 0)} errors)")
        for err in s.get("errors", [])[:3]:
            print(f"      ! {err}")

    if args.ingest:
        print("\nIngesting successful scrapes:")
        for s in summaries:
            if s.get("status") == "ok":
                result = ingest_catalog(s["vendor_id"])
                print(f"  {s['vendor_id']}: {result.get('status')}")


if __name__ == "__main__":
    main()
