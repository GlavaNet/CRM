"""
scraper_routes.py
──────────────────
Flask routes for the vendor-catalog scraping system: trigger scrapes,
check staged-vs-live status per vendor, and ingest (promote) a staged
catalog into the live catalogs/ directory that catalog.py serves.

Registered separately from catalog.py's routes since this is a distinct
concern (data acquisition) from catalog.py's concern (serving/editing the
live catalog) — but both operate on the same catalogs/ directory, and
scraper_orchestrator.ingest_catalog() is the only writer this module uses
to touch it, so there's a single well-defined seam between the two.

Scrapes run synchronously in the request thread for the on-demand "scrape
this vendor now" route, which means that request blocks until the scrape
finishes (multiple minutes for a full vendor catalog) — acceptable for an
explicit, user-initiated action clicked from the catalog management UI,
but callers should expect a long-lived request. A future improvement would
run scrapes in a background thread/task queue and let the UI poll status
instead; the get_all_catalog_status() polling endpoint already exists and
would support that without changes.
"""

from __future__ import annotations

from flask import jsonify, request

from scraper_orchestrator import (
    get_all_catalog_status,
    get_catalog_status,
    ingest_catalog,
    run_scraper,
)
from scrapers import REGISTRY, vendor_info


def register_scraper_routes(app) -> None:
    """Register all /api/scrapers/* routes on the provided Flask app."""

    @app.route("/api/scrapers/vendors", methods=["GET"])
    def list_scraper_vendors():
        """
        List every registered vendor scraper (implemented or stub) with its
        current staged/live status. This is the main data source for a
        catalog-management UI: shows what's available to scrape, whether a
        scrape has been run, and whether the live catalog is current.
        """
        return jsonify({"vendors": get_all_catalog_status()})


    @app.route("/api/scrapers/vendors/<vendor_id>", methods=["GET"])
    def get_scraper_vendor_status(vendor_id):
        """Status for a single vendor (staged/live/error state)."""
        if vendor_id not in REGISTRY:
            return jsonify({"error": f"unknown vendor '{vendor_id}'"}), 404
        return jsonify(get_catalog_status(vendor_id))


    @app.route("/api/scrapers/vendors/<vendor_id>/scrape", methods=["POST"])
    def trigger_scrape(vendor_id):
        """
        Run this vendor's scraper now and write its staged catalog.
        Does NOT touch the live catalog — see /ingest for that.

        This blocks for the duration of the scrape (can be several minutes
        for a vendor with many products). The frontend should show a
        pending/in-progress state and poll /api/scrapers/vendors/<id> or
        just await this request's response.
        """
        if vendor_id not in REGISTRY:
            return jsonify({"error": f"unknown vendor '{vendor_id}'"}), 404

        mod = REGISTRY[vendor_id]
        if not getattr(mod, "CATEGORY_URLS", None):
            return jsonify({
                "error": f"'{vendor_id}' scraper is not yet implemented (no CATEGORY_URLS configured)",
            }), 400

        summary = run_scraper(vendor_id)
        status_code = 200 if summary.get("status") in ("ok", "empty") else 502
        return jsonify(summary), status_code


    @app.route("/api/scrapers/vendors/<vendor_id>/ingest", methods=["POST"])
    def trigger_ingest(vendor_id):
        """
        Promote a vendor's most recent staged catalog to live — this is
        the explicit action that makes newly scraped data show up in the
        quote builder. Scraping alone never does this automatically, so
        the person always chooses when (and whether) to adopt new data.
        """
        if vendor_id not in REGISTRY:
            return jsonify({"error": f"unknown vendor '{vendor_id}'"}), 404

        result = ingest_catalog(vendor_id)
        if result.get("status") != "ingested":
            return jsonify(result), 400
        return jsonify(result)


    @app.route("/api/scrapers/scrape-all", methods=["POST"])
    def trigger_scrape_all():
        """
        Run every implemented vendor scraper in one shared browser session.
        Body (optional): { "vendors": ["unifi", "mikrotik"] } to limit to
        specific vendors; omit to scrape all implemented vendors.

        Like the single-vendor scrape route, this blocks until every
        requested scraper finishes — for the full registry that can be a
        long request. Intended for a "refresh all catalogs" button, used
        deliberately rather than on a page load.
        """
        from scraper_orchestrator import run_all

        body = request.get_json(silent=True) or {}
        requested = body.get("vendors")

        if requested:
            unknown = [v for v in requested if v not in REGISTRY]
            if unknown:
                return jsonify({"error": f"unknown vendor(s): {', '.join(unknown)}"}), 400
            targets = requested
        else:
            # Default to only implemented scrapers — running the stubs
            # just produces "not implemented" errors for no benefit.
            targets = [
                vid for vid, mod in REGISTRY.items()
                if getattr(mod, "CATEGORY_URLS", None)
            ]

        summaries = run_all(targets)
        return jsonify({"results": summaries})
