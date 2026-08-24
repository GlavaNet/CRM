"""
scrapers/_stub_template.py
────────────────────────────
Copy this file to scrapers/<vendor_id>.py and fill in CATEGORY_URLS plus
the selectors in _scrape_product() for the target vendor's actual site
markup. This file is not itself registered as a vendor (see the leading
underscore) — it's a starting point.

Steps to turn a stub into a working scraper:
1. Pick 1-3 category/listing pages on the vendor's site that link out to
   individual product pages.
2. Open one of those category pages and one product page in a real
   browser's dev tools. Find:
     - the CSS selector (or text pattern) that reliably contains product
       links on the category page
     - the selector for product name, SKU/model number, price, and any
       spec table on the product detail page
3. Replace the placeholders below. Keep the "best-effort, log and
   continue" error handling pattern from unifi.py — a scraper that aborts
   entirely because one product page changed is worse than one that
   returns 95% of products plus a logged error for the other 5%.
4. Test standalone: `python -m scrapers.<vendor_id>` (see __main__ block
   pattern in orchestrator.py's manual test mode) before wiring into the
   orchestrator registry.
"""

from __future__ import annotations

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from scrapers.base import ScrapedProduct, ScrapeResult

VENDOR_ID   = "REPLACE_ME"          # slug, becomes catalogs/<this>.json
VENDOR_NAME = "Replace Me Vendor"   # display name shown in the UI
VENDOR      = "Replace Me, Inc."    # manufacturer/vendor field
VENDOR_URL  = "https://example.com"

CATEGORY_URLS: list[str] = [
    # "https://example.com/shop/networking",
]

PAGE_LOAD_TIMEOUT_MS = 20_000


def _collect_product_urls(page: Page, category_url: str, result: ScrapeResult) -> set[str]:
    urls: set[str] = set()
    try:
        page.goto(category_url, timeout=PAGE_LOAD_TIMEOUT_MS, wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        # TODO: replace selector with one that matches this vendor's
        # product-link markup.
        hrefs = page.eval_on_selector_all("a[href*='/product']", "els => els.map(e => e.href)")
        urls.update(hrefs)
    except PlaywrightTimeoutError:
        result.add_error(f"timeout loading category page: {category_url}")
    except Exception as e:
        result.add_error(f"error loading category page {category_url}: {e}")
    return urls


def _scrape_product(page: Page, url: str, result: ScrapeResult) -> ScrapedProduct | None:
    try:
        page.goto(url, timeout=PAGE_LOAD_TIMEOUT_MS, wait_until="domcontentloaded")
        page.wait_for_timeout(1200)
        # TODO: replace with real selectors for this vendor's product page.
        result.add_error(f"stub scraper not implemented for: {url}")
        return None
    except PlaywrightTimeoutError:
        result.add_error(f"timeout scraping product page: {url}")
        return None
    except Exception as e:
        result.add_error(f"error scraping product page {url}: {e}")
        return None


def scrape(page_factory) -> ScrapeResult:
    result = ScrapeResult()
    page = page_factory()

    all_urls: set[str] = set()
    for category_url in CATEGORY_URLS:
        all_urls |= _collect_product_urls(page, category_url, result)

    if not all_urls:
        result.add_error("no category URLs configured or no products discovered — this scraper is a stub")

    for url in sorted(all_urls):
        product = _scrape_product(page, url, result)
        if product:
            result.products.append(product)

    page.close()
    return result
