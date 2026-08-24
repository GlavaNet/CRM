"""
scrapers/__init__.py
─────────────────────
Vendor scraper registry. Add a new vendor by:
  1. Creating scrapers/<vendor_id>.py implementing VENDOR_ID, VENDOR_NAME,
     VENDOR, VENDOR_URL, and scrape(page_factory) -> ScrapeResult
     (see scrapers/unifi.py for a working example, or copy
     scrapers/_stub_template.py to start a new one).
  2. Importing it below and adding it to REGISTRY.

Nothing outside this file needs to change to add a vendor — the
orchestrator and Flask routes both iterate REGISTRY.
"""

from . import apc, dell_poweredge, mikrotik, synology, unifi

REGISTRY = {
    unifi.VENDOR_ID:          unifi,
    mikrotik.VENDOR_ID:       mikrotik,
    synology.VENDOR_ID:       synology,
    apc.VENDOR_ID:            apc,
    dell_poweredge.VENDOR_ID: dell_poweredge,
}


def vendor_info() -> list[dict]:
    """Summary of every registered vendor, for the catalog-status UI."""
    return [
        {
            "vendor_id":   mod.VENDOR_ID,
            "vendor_name": mod.VENDOR_NAME,
            "vendor_url":  mod.VENDOR_URL,
            "implemented": bool(getattr(mod, "CATEGORY_URLS", None)),
        }
        for mod in REGISTRY.values()
    ]
