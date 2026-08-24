"""
scrapers/apc.py
─────────────────
Scraper for APC (Schneider Electric) product pages at se.com.

IMPORTANT — two real limitations, confirmed by inspecting the live site
rather than assumed:

1. NO PRICING. Like Synology, APC/Schneider Electric does not publish
   direct pricing anywhere on se.com's product pages. (shop.se.com, which
   might have had transactional pricing, returns a hard "Access Denied"
   from what looks like Akamai bot detection — not something a headless
   browser can route around, and not attempted here.) Every product from
   this scraper has price=None; source pricing from a distributor.

2. NO CRAWLABLE PRODUCT INDEX. Unlike UniFi/MikroTik/Synology, se.com's
   category and product-range pages (e.g. .../product-range/61915-apc-smartups/)
   are marketing landing pages with no links to individual product/SKU
   pages — there is no page on the site that lists "all Smart-UPS models"
   with clickable links. Individual product pages
   (se.com/us/en/product/<SKU>/<slug>/) do exist and have real content,
   but nothing on the site links a category to its full member list in a
   scrapable way.

   Given that, this scraper works from a curated seed list of known
   product URLs (SEED_PRODUCT_URLS below) rather than category-page
   discovery. This means the catalog only ever contains what's in the
   seed list — it will NOT automatically pick up new APC models. Extend
   SEED_PRODUCT_URLS as new models are needed; each entry just needs the
   product's se.com URL, findable by searching "<model> site:se.com".

Specs on these pages are thin compared to UniFi/MikroTik/Synology — no
formal spec table, just marketing feature bullets (e.g. "AVR corrects
voltage variations") and occasionally environmental/carbon-footprint
data. Real detailed specs live in a PDF datasheet linked from the page,
which this scraper does not download or parse.
"""

from __future__ import annotations

import re

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from scrapers.base import ScrapedProduct, ScrapeResult

VENDOR_ID   = "apc"
VENDOR_NAME = "APC by Schneider Electric"
VENDOR      = "Schneider Electric"
VENDOR_URL  = "https://www.apc.com"

# No crawlable category page exists on se.com (see module docstring) — this
# is a curated seed list of product URLs, grouped under a single pseudo
# "category" key so it fits the same CATEGORY_URLS shape the orchestrator
# and other scrapers use. Extend this list to add more models.
SEED_PRODUCT_URLS: dict[str, str] = {
    "https://www.se.com/us/en/product/SMT1500RM2U/apc-smartups-line-interactive-1500va-rackmount-2u-120v-6x-nema-515r-outlets-smartslot-avr-lcd/": "Smart-UPS",
    "https://www.se.com/us/en/product/SMT1500/apc-smartups-line-interactive-1500va-tower-120v-8x-nema-515r-outlets-smartslot-avr-lcd/": "Smart-UPS",
    "https://www.se.com/us/en/product/SMT1500RM1U/apc-smartups-line-interactive-1500va-rackmount-1u-120v-4x-nema-515r-outlets-smartslot-avr-lcd/": "Smart-UPS",
    "https://www.se.com/us/en/product/BR1500MS/apc-backups-pro-1500s-1500va-sinewave-10-outlets-2-usb-charging-ports-avr-lcd-interface/": "Back-UPS",
    "https://www.se.com/us/en/product/BE850G2/apc-backups-850va-120v-2-usb-charging-ports-9-nema-outlets-3-surge/": "Back-UPS",
    "https://www.se.com/us/en/product/BE600M1/apc-backups-600va-120v-1-usb-charging-port-7-nema-outlets-2-surge/": "Back-UPS",
    "https://www.se.com/us/en/product/BX1000M/apc-backups-1000-compact-tower-1000va-120v-avr-lcd-8-nema-outlets-4-surge/": "Back-UPS",
    "https://www.se.com/us/en/product/BE500G3/apc-backups-500va-300w-floor-wall-mount-120v-6x-nema-515r-outlets-usb-type-a-+-c-ports-battery-is-not-user-replaceable/": "Back-UPS",
}

# Kept for interface compatibility with the orchestrator/other scrapers,
# which iterate CATEGORY_URLS -> category label. Not actually used to
# discover products (see SEED_PRODUCT_URLS above and _collect_product_urls
# below, which ignores the URL argument entirely for this vendor).
CATEGORY_URLS: dict[str, str] = {"seed-list": "UPS"}

PAGE_LOAD_TIMEOUT_MS = 20_000
FEATURE_BULLET_SELECTOR = "div.bullet-item__label"


def _collect_product_urls(page: Page, category_url: str, result: ScrapeResult) -> set[str]:
    """
    Ignores category_url — se.com has no crawlable index page (see module
    docstring), so this just returns the curated seed list every time.
    Kept with this signature so scrape() below can stay identical in
    shape to the other vendor scrapers.
    """
    return set(SEED_PRODUCT_URLS.keys())


def _scrape_product(page: Page, url: str, category_label: str, result: ScrapeResult) -> ScrapedProduct | None:
    try:
        page.goto(url, timeout=PAGE_LOAD_TIMEOUT_MS, wait_until="domcontentloaded")
        page.wait_for_timeout(1500)

        h1 = page.locator("h1").first
        if h1.count() == 0:
            result.add_error(f"skipped {url}: no <h1> found")
            return None
        name = (h1.text_content(timeout=5000) or "").strip()
        if not name:
            result.add_error(f"skipped {url}: empty product name")
            return None

        # SKU isn't rendered as a distinct element on the page (confirmed
        # via DOM inspection) — but it's always the URL's /product/<SKU>/
        # segment, which se.com uses consistently as the canonical model
        # number.
        match = re.search(r"/product/([^/]+)/", url)
        sku = match.group(1) if match else url.rstrip("/").split("/")[-1]

        # "Specs": feature marketing bullets, not a formal spec table (see
        # module docstring — real specs are PDF-only on this site). Stored
        # under sequential keys since these are prose sentences, not
        # label/value pairs.
        specs: dict = {}
        try:
            bullets = page.locator(FEATURE_BULLET_SELECTOR)
            bullet_count = bullets.count()
            for i in range(bullet_count):
                text = (bullets.nth(i).text_content() or "").strip()
                if text:
                    specs[f"Feature {i + 1}"] = text
        except PlaywrightTimeoutError as e:
            result.add_error(f"feature extraction timed out on {url}: {e}")
        except Exception as e:
            result.add_error(f"feature extraction failed on {url}: {e}")

        # Environmental/carbon data, when present, is genuinely structured
        # (label immediately followed by a value line) — worth capturing
        # separately from the prose bullets above.
        try:
            body_text = page.inner_text("body")
            carbon_match = re.search(r"Total lifecycle Carbon footprint\s*\n?\s*([\d,]+ kg CO2 eq\.?)", body_text)
            if carbon_match:
                specs["Total lifecycle Carbon footprint"] = carbon_match.group(1)
        except Exception:
            pass

        if not specs:
            result.add_error(f"no feature/spec content found for {url}")

        return ScrapedProduct(
            sku=sku, name=name, cat=category_label, price=None,
            desc="", specs=specs, url=url,
            notes=(
                "No first-party price available — see distributor pricing. "
                "Specs shown are marketing feature bullets, not a full spec "
                "sheet; see the product's PDF datasheet on se.com for complete specs."
            ),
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

    url_to_category = {url: SEED_PRODUCT_URLS[url] for url in SEED_PRODUCT_URLS}

    if not url_to_category:
        result.add_error("SEED_PRODUCT_URLS is empty — nothing to scrape")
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
