"""
scrapers/synology.py
──────────────────────
Scraper for Synology's own product pages at synology.com.

IMPORTANT — pricing: Synology does not publish direct pricing for its core
DiskStation/RackStation/FlashStation NAS lineup on synology.com. Their own
"/store" only sells accessories, Bee-series drives, and surveillance gear
directly — the actual NAS hardware is sold exclusively through third-party
retailers (Amazon, B&H, Newegg, CDW, etc.) at prices that vary by
retailer. Confirmed by checking synology.com/en-us/products/<model> pages
directly: no price appears anywhere on them.

Given that, every product from this scraper has price=None. Specs and
descriptions ARE first-party and accurate. Set pricing manually per
product after ingest, or treat this catalog as a specs reference and
source pricing from a distributor scraper/catalog separately.

Strategy:
1. Visit https://www.synology.com/en-us/products (the main hardware
   listing), collect every /products/<model> link.
2. Visit each product page's #specs anchor directly (not by clicking the
   tab — a cookie-consent banner and a custom <s-hero-tabs> web component
   intercept clicks reliably enough that direct hash navigation is more
   robust), and read the specs out of the rendered <table>.
"""

from __future__ import annotations

import re

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from scrapers.base import ScrapedProduct, ScrapeResult

VENDOR_ID   = "synology"
VENDOR_NAME = "Synology"
VENDOR      = "Synology Inc."
VENDOR_URL  = "https://www.synology.com"

# Synology's site doesn't split hardware into separate category-listing
# pages the way UniFi/MikroTik do — /en-us/products lists (most of) the
# current hardware lineup in one place, with product-family filtering done
# client-side. One listing page is enough to discover the product set.
CATEGORY_URLS: dict[str, str] = {
    "https://www.synology.com/en-us/products": "NAS & Storage",
}

PRODUCT_LINK_RE = re.compile(r"/en-us/products/([A-Za-z0-9_+.\-]+)$")
PAGE_LOAD_TIMEOUT_MS = 20_000

# Product families worth keeping — the /products page also links to
# software/license SKUs (e.g. Device_License_Pack, ActiveProtectAppliance)
# that aren't physical NAS/storage hardware. Filtered out by requiring the
# model slug look like an actual hardware model number (starts with 2-3
# letters then digits: DS925+, RS1221+, FS3410, HD6500, DVA1622, ...).
HARDWARE_MODEL_RE = re.compile(r"^[A-Z]{2,3}\d")


def _collect_product_urls(page: Page, category_url: str, result: ScrapeResult) -> set[str]:
    urls: set[str] = set()
    try:
        page.goto(category_url, timeout=PAGE_LOAD_TIMEOUT_MS, wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        hrefs = page.eval_on_selector_all("a[href*='/products/']", "els => els.map(e => e.href)")
        for href in hrefs:
            match = PRODUCT_LINK_RE.search(href)
            if match and HARDWARE_MODEL_RE.match(match.group(1)):
                urls.add(href.split("?")[0].split("#")[0])
    except PlaywrightTimeoutError:
        result.add_error(f"timeout loading category page: {category_url}")
    except Exception as e:
        result.add_error(f"error loading category page {category_url}: {e}")
    return urls


def _clean_spec_value(text: str) -> str:
    """
    A handful of spec rows leak inline <style> text from an icon-bullet
    component (".it::before{content:'• '..."). Strip anything that looks
    like a CSS rule rather than product data.
    """
    text = re.sub(r"\.[a-zA-Z0-9_-]+\{[^}]*\}", "", text)
    return text.strip()


def _scrape_product(page: Page, url: str, category_label: str, result: ScrapeResult) -> ScrapedProduct | None:
    try:
        page.goto(f"{url}#specs", timeout=PAGE_LOAD_TIMEOUT_MS, wait_until="domcontentloaded")
        page.wait_for_timeout(1500)

        # Product name comes from <title>: "DiskStation® DS925+ | Synology Inc."
        title = page.title() or ""
        name = title.split("|")[0].strip()
        if not name:
            result.add_error(f"skipped {url}: could not read page title for product name")
            return None

        # SKU: the model number is the URL's last path segment (matches
        # what Synology itself calls the product elsewhere on the site).
        sku = url.rstrip("/").split("/")[-1]

        desc = ""
        try:
            body_text = page.inner_text("body")
            # The tagline directly follows the product name on the page
            # (no separating whitespace in the flattened text) — e.g.
            # "DiskStation® DS925+Flexible storage for everything from
            # home office to edge". Recover it by finding the FULL name
            # (registered-trademark symbol and all) and taking a bounded
            # chunk of text right after it, stopping at the tab-bar labels
            # that always follow.
            search_name = name.replace("®", "\u00ae")
            idx = body_text.find(search_name)
            start = idx + len(search_name) if idx != -1 else -1
            if start == -1:
                idx = body_text.find(sku)
                start = idx + len(sku) if idx != -1 else -1
            if start != -1:
                chunk = body_text[start: start + 200]
                stop_phrases = ("FeaturesSpecsAccessories", "FeaturesSpecs",
                                 "See why Synology drives are ideal", "\n")
                # Cut at whichever stop phrase appears EARLIEST in the
                # chunk, not the first one that happens to match in list
                # order — otherwise a later-occurring phrase (like the tab
                # bar) gets matched first and a closer one (the marketing
                # blurb) never gets the chance to trim tighter.
                earliest = min(
                    (chunk.find(s) for s in stop_phrases if s in chunk),
                    default=-1,
                )
                if earliest != -1:
                    chunk = chunk[:earliest]
                desc = chunk.strip()
        except Exception:
            pass

        specs: dict = {}
        try:
            rows = page.locator("table tr")
            row_count = rows.count()
            for i in range(row_count):
                cells = rows.nth(i).evaluate(
                    "e => Array.from(e.querySelectorAll('td,th')).map(c => c.textContent.trim())"
                )
                cells = [c for c in cells if c]
                if len(cells) >= 2:
                    label, value = cells[-2], _clean_spec_value(cells[-1])
                    if label and value:
                        specs[label] = value
        except PlaywrightTimeoutError as e:
            result.add_error(f"spec extraction timed out on {url}: {e}")
        except Exception as e:
            result.add_error(f"spec extraction failed on {url}: {e}")

        if not specs:
            result.add_error(f"no specs found for {url} — page structure may differ for this product type")

        # No price: see module docstring. Synology doesn't publish direct
        # NAS pricing on synology.com; this is a specs-only catalog.
        return ScrapedProduct(
            sku=sku, name=name, cat=category_label, price=None,
            desc=desc, specs=specs, url=url,
            notes="No first-party price available — Synology sells this model through third-party retailers only.",
        )
    except PlaywrightTimeoutError:
        result.add_error(f"timeout scraping product page: {url}")
        return None
    except Exception as e:
        result.add_error(f"error scraping product page {url}: {e}")
        return None


def scrape(page_factory, on_progress=None) -> ScrapeResult:
    result = ScrapeResult()
    page = page_factory()

    url_to_category: dict[str, str] = {}
    for category_url, category_label in CATEGORY_URLS.items():
        for url in _collect_product_urls(page, category_url, result):
            url_to_category.setdefault(url, category_label)

    if not url_to_category:
        result.add_error("no product URLs discovered — site structure may have changed")
        page.close()
        return result

    seen_skus: set[str] = set()
    total = len(url_to_category)
    for i, url in enumerate(sorted(url_to_category), start=1):
        category_label = url_to_category[url]
        product = _scrape_product(page, url, category_label, result)
        if product and product.sku not in seen_skus:
            seen_skus.add(product.sku)
            result.products.append(product)
        if on_progress:
            on_progress(i, total)

    page.close()
    return result
