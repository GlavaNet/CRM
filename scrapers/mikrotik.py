"""
scrapers/mikrotik.py
─────────────────────
Scraper for MikroTik's own product catalog at mikrotik.com.

MikroTik doesn't sell direct — mikrotik.com/buy routes to distributors —
but every product page lists a "Suggested price" (MSRP) in its spec table,
which is what this scraper captures. Treat it as a reference/MSRP price
for quoting purposes, not a guaranteed purchase price from any specific
distributor.

Strategy:
1. Visit each category page in CATEGORY_URLS (mikrotik.com/products/group/<slug>),
   collect every /product/<id> link.
2. Visit each product page once, pull name (=model/SKU, MikroTik doesn't
   distinguish the two), price, description, and the full spec list.

Verified against mikrotik.com's actual rendered markup as of this writing:
- Product name/SKU: page's <h1>
- Description: the element immediately following the <h1>
- Specs (including "Product code" and "Suggested price"): a flat list of
  <li class="flex gap-2 mtk-text-sm"> rows, each with two <span> children
  (label, value) — this is Tailwind utility-class markup, not a hashed
  styled-components build like UniFi's store, so it's expected to be more
  stable across MikroTik site deploys.
"""

from __future__ import annotations

import re

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from scrapers.base import ScrapedProduct, ScrapeResult

VENDOR_ID   = "mikrotik"
VENDOR_NAME = "MikroTik"
VENDOR      = "MikroTik"
VENDOR_URL  = "https://mikrotik.com"

# Category pages to crawl, each paired with a display label for products
# found there. (Slugs confirmed against mikrotik.com/hardware's nav as of
# this writing.)
CATEGORY_URLS: dict[str, str] = {
    "https://mikrotik.com/products/group/ethernet-routers":  "Ethernet Routers",
    "https://mikrotik.com/products/group/switches":          "Switches",
    "https://mikrotik.com/products/group/wireless-systems":  "Wireless Systems",
    "https://mikrotik.com/products/group/indoor-wireless":   "Indoor Wireless",
}

PRODUCT_LINK_RE = re.compile(r"/product/([A-Za-z0-9_+.\-]+)$")
SPEC_ROW_SELECTOR = "li.flex.gap-2.mtk-text-sm"

PAGE_LOAD_TIMEOUT_MS = 20_000


def _collect_product_urls(page: Page, category_url: str, result: ScrapeResult) -> set[str]:
    urls: set[str] = set()
    try:
        page.goto(category_url, timeout=PAGE_LOAD_TIMEOUT_MS, wait_until="domcontentloaded")
        page.wait_for_timeout(1000)
        hrefs = page.eval_on_selector_all("a[href*='/product/']", "els => els.map(e => e.href)")
        for href in hrefs:
            if PRODUCT_LINK_RE.search(href):
                urls.add(href.split("?")[0])
    except PlaywrightTimeoutError:
        result.add_error(f"timeout loading category page: {category_url}")
    except Exception as e:
        result.add_error(f"error loading category page {category_url}: {e}")
    return urls


def _parse_price(raw: str) -> float | None:
    if not raw:
        return None
    match = re.search(r"[\d,]+\.?\d*", raw.replace(",", ""))
    return float(match.group()) if match else None


def _scrape_product(page: Page, url: str, category_label: str, result: ScrapeResult) -> ScrapedProduct | None:
    try:
        page.goto(url, timeout=PAGE_LOAD_TIMEOUT_MS, wait_until="domcontentloaded")
        page.wait_for_timeout(1000)

        h1 = page.locator("h1").first
        if h1.count() == 0:
            result.add_error(f"skipped {url}: no <h1> found")
            return None
        name = (h1.text_content(timeout=5000) or "").strip()
        if not name:
            result.add_error(f"skipped {url}: empty product name")
            return None

        # MikroTik uses the model number as both name and SKU — there's no
        # separate SKU field distinct from the product title.
        sku = name

        desc = ""
        try:
            desc = (h1.evaluate("e => e.nextElementSibling ? e.nextElementSibling.textContent : ''") or "").strip()
        except Exception:
            pass

        specs: dict = {}
        price: float | None = None
        try:
            rows = page.locator(SPEC_ROW_SELECTOR)
            row_count = rows.count()
            for i in range(row_count):
                child_texts = rows.nth(i).evaluate(
                    "e => Array.from(e.children).map(c => c.textContent.trim())"
                )
                if len(child_texts) >= 2 and child_texts[0] and child_texts[1]:
                    label, value = child_texts[0], child_texts[1]
                    specs[label] = value
                    if label.strip().lower() == "suggested price":
                        price = _parse_price(value)
        except PlaywrightTimeoutError as e:
            result.add_error(f"spec extraction timed out on {url}: {e}")
        except Exception as e:
            result.add_error(f"spec extraction failed on {url}: {e}")

        if price is None:
            result.add_error(f"no price found for {url} (product kept, price will show as None)")

        return ScrapedProduct(
            sku=sku, name=name, cat=category_label, price=price,
            desc=desc, specs=specs, url=url,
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
        result.add_error("no product URLs discovered across any category page — site structure may have changed")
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
