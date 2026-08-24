"""
scrapers/dell_poweredge.py
────────────────────────────
NOT SCRAPABLE with the current approach — confirmed, not assumed.

dell.com blocks essentially all automated/headless-browser traffic with a
domain-wide Akamai WAF "Access Denied" response. This isn't limited to
the shop/checkout path (which would be an understandable anti-bot measure
on a transactional page) — it blocks the plain marketing homepage
(dell.com/en-us), the shop category pages, and the support/manuals
technical-specification pages alike. There is no product-listing page,
product-detail page, or spec page on dell.com itself that a headless
browser can currently reach.

One thing that DOES work: PDF spec sheets hosted on the separate
i.dell.com asset subdomain (not behind the same WAF) can be downloaded
directly, e.g.:
    https://i.dell.com/sites/csdocuments/Product_Docs/en/r750xs-spec-sheet.pdf
This was confirmed working via Playwright's page.expect_download(). But
turning that into a real scraper needs two things this module doesn't
have yet:
  1. A reliable way to discover spec-sheet PDF URLs per PowerEdge model —
     these don't follow a guessable pattern from the model name alone,
     and the pages that would normally link to them (dell.com's own
     product/support pages) are exactly what's blocked.
  2. PDF text extraction (e.g. pdfplumber or similar), which none of the
     other scrapers in this project need — they're all HTML/DOM based.

Given that, this is left as an honest "not implemented" rather than a
half-working scraper. If this becomes worth pursuing:
  - A curated seed list of spec-sheet PDF URLs (found via web search, one
    per model, similar to how scrapers/apc.py works around se.com's lack
    of a crawlable index) would sidestep problem #1.
  - PDF parsing would need to be added as a new dependency and a new
    extraction pattern, not reused from any existing scraper here.
  - There's still no path to real pricing this way — Dell's actual
    pricing API exists (confirmed during initial vendor research) but
    requires a Dell Premier B2B account, not a public scrape target.
"""

from __future__ import annotations

from scrapers.base import ScrapeResult

VENDOR_ID   = "dell_poweredge"
VENDOR_NAME = "Dell PowerEdge"
VENDOR      = "Dell Technologies"
VENDOR_URL  = "https://www.dell.com"

CATEGORY_URLS: list[str] = []


def scrape(page_factory) -> ScrapeResult:
    result = ScrapeResult()
    result.add_error(
        "dell.com blocks headless browser traffic domain-wide (confirmed — "
        "not a selector issue). See scrapers/dell_poweredge.py docstring "
        "for what was checked and what a real fix would need."
    )
    return result
