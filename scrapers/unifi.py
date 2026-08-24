"""
scrapers/unifi.py
──────────────────
Scraper for the Ubiquiti UniFi store (store.ui.com).

Strategy:
1. Visit each category page in CATEGORY_URLS, collect every product-detail
   URL linked from it (category pages list sibling products in their
   sidebar/grid — confirmed by inspecting store.ui.com's rendered DOM).
2. Visit each product page once, pull name / SKU / price / description /
   spec table from the "Technical" tab.
3. De-dupe by SKU across categories (some products are cross-listed).

This is a real, working scraper against store.ui.com's actual markup as of
this writing. Store front-end changes will break selectors here — that's
expected and exactly what the orchestrator's error reporting is for.
"""

from __future__ import annotations

import re

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from scrapers.base import ScrapedProduct, ScrapeResult

VENDOR_ID   = "unifi"
VENDOR_NAME = "Ubiquiti UniFi"
VENDOR      = "Ubiquiti Inc."
VENDOR_URL  = "https://store.ui.com"

# Top-level category pages to crawl for product links, each paired with a
# display label for the products found there. Keep this list short and
# high-value rather than exhaustive — add more entries as needed.
# (Category slugs confirmed from store.ui.com's nav as of this writing;
# Ubiquiti reorganizes categories occasionally, which is exactly the kind
# of change that shows up as "0 products discovered" and needs a slug
# update here.)
CATEGORY_URLS: dict[str, str] = {
    "https://store.ui.com/us/en/category/all-cloud-gateways": "Cloud Gateways",
    "https://store.ui.com/us/en/category/all-switching":      "Switching",
    "https://store.ui.com/us/en/category/all-wifi":            "WiFi",
    "https://store.ui.com/us/en/category/network-storage":     "Network Storage",
}

PRODUCT_LINK_RE = re.compile(r"/us/en/(?:category/[^/]+/)?products/([a-z0-9-]+)$", re.I)

PAGE_LOAD_TIMEOUT_MS = 20_000


def _collect_product_urls(page: Page, category_url: str, result: ScrapeResult) -> set[str]:
    """Visit a category page and return the set of product-detail URLs linked from it."""
    urls: set[str] = set()
    try:
        page.goto(category_url, timeout=PAGE_LOAD_TIMEOUT_MS, wait_until="domcontentloaded")
        page.wait_for_timeout(1500)  # let client-side render settle
        hrefs = page.eval_on_selector_all("a[href*='/products/']", "els => els.map(e => e.href)")
        for href in hrefs:
            if PRODUCT_LINK_RE.search(href):
                urls.add(href.split("?")[0])
    except PlaywrightTimeoutError:
        result.add_error(f"timeout loading category page: {category_url}")
    except Exception as e:
        result.add_error(f"error loading category page {category_url}: {e}")
    return urls


def _parse_price(raw: str) -> float | None:
    """'$29.00' / 'From $2.49' / '$1,299.00' -> float, or None if unparseable."""
    if not raw:
        return None
    match = re.search(r"[\d,]+\.?\d*", raw.replace(",", ""))
    return float(match.group()) if match else None


SKU_PATTERN_RE = re.compile(r"^[A-Z][A-Z0-9]*(-[A-Za-z0-9]+)+$")


def _find_sku_locator(page: Page):
    """
    Product SKUs on store.ui.com render as their own short div with a
    distinctive ALLCAPS-with-dashes format (e.g. 'UDM-Pro', 'USW-Flex-Mini').
    CSS classes are hashed/generated (styled-components) and not stable
    across deploys, so we match on this text pattern instead and walk up
    the DOM from there to find name/price, which has held up across every
    product page checked (gateways, switches, APs, cameras).
    """
    divs = page.locator("div")
    count = min(divs.count(), 3000)
    for i in range(count):
        el = divs.nth(i)
        txt = (el.text_content() or "").strip()
        if len(txt) < 40 and SKU_PATTERN_RE.match(txt):
            return el, txt
    return None, None


def _scrape_product(page: Page, url: str, category_label: str, result: ScrapeResult) -> ScrapedProduct | None:
    try:
        page.goto(url, timeout=PAGE_LOAD_TIMEOUT_MS, wait_until="domcontentloaded")
        page.wait_for_timeout(1500)

        sku_locator, sku = _find_sku_locator(page)
        if not sku_locator or not sku:
            result.add_error(f"skipped {url}: could not locate a SKU-pattern element")
            return None

        # Level 1 ancestor text is "<Name><SKU>" concatenated with no
        # separator (confirmed against gateway/switch/AP/camera product
        # pages) — strip the known SKU suffix to recover the display name.
        with _ignore_timeout():
            name_block = sku_locator.locator("xpath=../..").inner_text(timeout=5000)
        name = name_block[: -len(sku)].strip() if name_block.endswith(sku) else name_block.strip()

        # Level 3 ancestor adds the price into the same text block.
        price = None
        with _ignore_timeout():
            price_block = sku_locator.locator("xpath=../../..").inner_text(timeout=5000)
            price_match = re.search(r"\$[\d,]+\.?\d*", price_block)
            if price_match:
                price = _parse_price(price_match.group())

        desc = ""
        with _ignore_timeout():
            desc = page.locator('meta[name="description"]').get_attribute("content", timeout=3000) or ""

        cat = category_label

        # Specs: the "Technical" tab renders each spec as a row with exactly
        # two child divs — label, then a value container (confirmed via DOM
        # inspection: <div>Label</div><div><div>Value text</div></div>,
        # sometimes with the value spanning multiple lines, e.g. metric +
        # imperial dimensions). We locate one row by anchoring on the
        # "Dimensions" label (present on nearly every product) to discover
        # the row's CSS class, then query all siblings sharing that class
        # and split each into label/value by its two direct children —
        # this stays correct even when a value wraps multiple lines, unlike
        # a flat-text positional pairing which gets thrown off by exactly
        # that case.
        specs: dict = {}
        try:
            tech_tab = page.get_by_text("Technical", exact=True).first
            if tech_tab.is_visible(timeout=3000):
                tech_tab.click(timeout=3000)
                page.wait_for_timeout(800)

                anchor = page.locator("text=Dimensions").first
                if anchor.count() > 0:
                    row_class = anchor.locator("xpath=..").get_attribute("class") or ""
                    class_parts = row_class.split()
                    if class_parts:
                        row_selector = "div." + ".".join(class_parts)
                        rows = page.locator(row_selector)
                        row_count = rows.count()
                        for i in range(row_count):
                            row = rows.nth(i)
                            child_texts = row.evaluate(
                                "e => Array.from(e.children).map(c => c.textContent.trim())"
                            )
                            if len(child_texts) >= 2 and child_texts[0] and child_texts[1]:
                                specs[child_texts[0]] = child_texts[1]
                            # Rows with only a label and no value (e.g. a
                            # sub-heading like "UniFi Application Suite"
                            # that's followed by its own child rows) are
                            # skipped rather than stored with an empty value.
        except PlaywrightTimeoutError as e:
            result.add_error(f"spec extraction timed out on {url}: {e}")
        except Exception as e:
            result.add_error(f"spec extraction failed on {url}: {e}")

        return ScrapedProduct(
            sku=sku, name=name, cat=cat, price=price,
            desc=desc.strip(), specs=specs, url=url,
        )
    except PlaywrightTimeoutError:
        result.add_error(f"timeout scraping product page: {url}")
        return None
    except Exception as e:
        result.add_error(f"error scraping product page {url}: {e}")
        return None


class _ignore_timeout:
    """Context manager: swallow Playwright timeouts for optional, best-effort
    selectors (e.g. a spec tab that may not exist on every product type)."""
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return exc_type is not None and issubclass(exc_type, PlaywrightTimeoutError)


def scrape(page_factory, on_progress=None) -> ScrapeResult:
    """
    on_progress, if provided, is called as on_progress(done, total) after
    each product is scraped — lets the orchestrator log/report progress
    during long runs instead of going silent until completion.
    """
    result = ScrapeResult()
    page = page_factory()

    # Map each discovered product URL to the category label of the page(s)
    # it was found on. If a product appears under multiple categories, the
    # first one encountered wins — good enough for a catalog "cat" field
    # that's meant for browsing/filtering, not a strict taxonomy.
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
