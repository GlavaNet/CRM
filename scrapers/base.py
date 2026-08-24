"""
scrapers/base.py
────────────────
Shared interface and helpers for vendor scrapers.

Every vendor scraper module (scrapers/<vendor_id>.py) must define:

    VENDOR_ID   = "unifi"                 # slug, matches catalog filename
    VENDOR_NAME = "Ubiquiti UniFi"        # display name
    VENDOR_URL  = "https://store.ui.com"  # base site, for reference

    def scrape(page_factory) -> ScrapeResult:
        ...

`page_factory` is a zero-arg callable that returns a fresh Playwright
`Page` (see PlaywrightSession below) — scrapers call it once per page
they need open concurrently, and are responsible for closing pages
they're done with. The orchestrator owns the browser/context lifecycle
so vendor scrapers don't each need their own Playwright boilerplate.

A scraper should be resilient to individual product-page failures: catch
per-product errors, record them in `ScrapeResult.errors`, and keep going
rather than aborting the whole run over one bad page.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from playwright.sync_api import Browser, Page, sync_playwright


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def slugify(name: str) -> str:
    slug = (name or "").lower().strip()
    slug = re.sub(r"[^\w\s-]", "", slug)
    slug = re.sub(r"[\s_]+", "-", slug)
    return slug.strip("-") or "item"


@dataclass
class ScrapedProduct:
    """One product as pulled from a vendor site. Maps directly onto the
    existing catalog.py product schema (sku/name/cat/price/desc/specs/notes)."""
    sku: str
    name: str
    cat: str = ""
    price: float | None = None
    desc: str = ""
    specs: dict = field(default_factory=dict)
    notes: str = ""
    url: str = ""  # source product page, kept for debugging/re-scraping

    def to_dict(self) -> dict:
        return {
            "sku": self.sku,
            "name": self.name,
            "cat": self.cat,
            "price": self.price,
            "desc": self.desc,
            "specs": self.specs,
            "notes": self.notes,
            "source_url": self.url,
        }


@dataclass
class ScrapeResult:
    """Everything a scraper run produced, ready to be written to a staged catalog file."""
    products: list[ScrapedProduct] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def add_error(self, message: str) -> None:
        self.errors.append(message)


class PlaywrightSession:
    """
    Owns a single Playwright + Browser instance for the duration of an
    orchestrator run. Vendor scrapers get a `page_factory` bound to this
    session's `new_page` method — they never touch Playwright directly.
    """

    def __init__(self, headless: bool = True):
        self._headless = headless
        self._pw = None
        self._browser: Browser | None = None

    def __enter__(self) -> "PlaywrightSession":
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=self._headless)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        with contextlib.suppress(Exception):
            if self._browser:
                self._browser.close()
        with contextlib.suppress(Exception):
            if self._pw:
                self._pw.stop()

    def new_page(self) -> Page:
        assert self._browser is not None, "PlaywrightSession not entered"
        context = self._browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1440, "height": 900},
        )
        return context.new_page()


def build_catalog_dict(
    vendor_id: str,
    vendor_name: str,
    vendor: str,
    result: ScrapeResult,
) -> dict:
    """
    Convert a ScrapeResult into the catalog-file JSON shape used throughout
    catalog.py, plus scraper-specific metadata (scraped_at, source_hash,
    error log) that the orchestrator uses to detect changes and surface
    scrape health in the UI.
    """
    products = [p.to_dict() for p in result.products]
    # Hash over sku+price+specs only — cosmetic description wording
    # changing shouldn't trigger an "update available" flag on its own,
    # but a price, spec, or product-list change should.
    hashable = sorted(
        (p["sku"], p["price"], json.dumps(p["specs"], sort_keys=True))
        for p in products
    )
    content_hash = hashlib.sha256(
        json.dumps(hashable, sort_keys=True).encode("utf-8")
    ).hexdigest()

    return {
        "catalog_id":   vendor_id,
        "name":         vendor_name,
        "vendor":       vendor,
        "active":       True,
        "version":      datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "description":  f"Auto-scraped catalog for {vendor_name}",
        "products":     products,
        "created_at":   now_iso(),
        "updated_at":   now_iso(),
        # Scrape-specific metadata, ignored by catalog.py's schema but used
        # by the orchestrator / catalog-status UI.
        "scrape_meta": {
            "scraped_at":    now_iso(),
            "content_hash":  content_hash,
            "product_count": len(products),
            "error_count":   len(result.errors),
            "errors":        result.errors[:50],  # cap stored error log
        },
    }
