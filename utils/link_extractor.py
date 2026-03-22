"""
utils/link_extractor.py
───────────────────────
Extract URLs from email bodies that are likely to point to invoice/receipt PDFs.

Checks both:
  - <a href="..."> links in HTML body (uses link text as a signal)
  - Bare URLs in plain-text body

Returns a deduplicated, ordered list of candidate URLs.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

# ── Keywords that make a URL look like an invoice link ────────────────────────

# Matched against the URL itself
_URL_KEYWORDS = [
    "invoice", "receipt", "bill", "tax", "gst", "challan",
    "statement", "voucher", "payment", "pdf", "download",
    "e-bill", "ebill", "einvoice", "e-invoice",
]

# Matched against the visible link text (anchor text)
_TEXT_KEYWORDS = [
    "invoice", "receipt", "bill", "download", "view invoice",
    "tax invoice", "get invoice", "download pdf", "view receipt",
    "download invoice", "click here to download", "get bill",
    "view bill", "download bill", "download statement",
]

# URL patterns to always skip — tracking links, social, auth-walled portals
_SKIP_RE = re.compile(
    r"(unsubscribe|click\.email|track\.|tracking\.|marketing|campaign|"
    r"utm_source|utm_medium|utm_campaign|"
    r"twitter\.com|facebook\.com|instagram\.com|linkedin\.com|youtube\.com|"
    r"t\.co|bit\.ly|ow\.ly|goo\.gl|mailto:|tel:|"
    # known auth-walled invoice portals — these never return a direct PDF
    r"amazon\.in|amazon\.com|uber\.com|zomato\.com|swiggy\.in|"
    r"razorpay\.com|phonepe\.com|paytm\.com|hdfcbank\.com|"
    r"icicibank\.com|sbicard\.com|axisbank\.com|kotak\.com|"
    r"groww\.in|zerodha\.com|etmoney\.com|fundsindia\.com)",
    re.IGNORECASE,
)

# URLs that MUST end in .pdf or contain a very strong signal to be tried
# (avoids making HEAD requests to generic "view" pages)
_STRONG_SIGNAL_RE = re.compile(
    r"(\.pdf(\?|$)|/pdf/|/invoice\.pdf|/receipt\.pdf|"
    r"download.*invoice|invoice.*download|"
    r"bill.*download|download.*bill|"
    r"generateinvoice|generate_invoice|getinvoice|get_invoice|"
    r"downloadinvoice|download_invoice|taxinvoice|tax_invoice)",
    re.IGNORECASE,
)


# ── HTML link parser ───────────────────────────────────────────────────────────

class _AnchorParser(HTMLParser):
    """Minimal HTML parser that collects (href, link_text) pairs."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href: str       = ""
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag == "a":
            self._href = dict(attrs).get("href", "") or ""
            self._text = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href:
            text = " ".join(self._text).strip()
            self.links.append((self._href, text))
            self._href = ""
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._href:
            stripped = data.strip()
            if stripped:
                self._text.append(stripped)


# ── Helpers ────────────────────────────────────────────────────────────────────

def _is_invoice_url(url: str, link_text: str) -> bool:
    """
    Return True if this (url, link_text) pair is worth attempting to download.

    Two-tier check:
      1. Skip known auth-walled domains immediately (no network request).
      2. Require either a strong URL signal (.pdf extension / direct download path)
         OR a clear link-text match AND a weaker URL keyword match.
    """
    if not url or not url.startswith("http"):
        return False
    if _SKIP_RE.search(url):
        return False

    # Strong signal: URL itself screams "direct PDF download"
    if _STRONG_SIGNAL_RE.search(url):
        return True

    # Weaker signal: link text says "invoice/download" AND URL has a keyword
    url_l  = url.lower()
    text_l = link_text.lower()
    text_match = any(kw in text_l for kw in _TEXT_KEYWORDS)
    url_match  = any(kw in url_l  for kw in _URL_KEYWORDS)

    return text_match and url_match   # both must match for weaker signals


# ── Public API ─────────────────────────────────────────────────────────────────

def extract_invoice_links(html_body: str = "", text_body: str = "") -> list[str]:
    """
    Extract URLs that likely point to invoice/receipt PDFs.

    Args:
        html_body:  Raw HTML content of the email.
        text_body:  Plain-text content of the email.

    Returns:
        Deduplicated list of candidate URLs (HTML links first, then plain-text).
    """
    seen: dict[str, None] = {}   # preserves insertion order, deduplicates

    # ── HTML body: parse <a href> tags ─────────────────────────────────────
    if html_body:
        parser = _AnchorParser()
        try:
            parser.feed(html_body)
        except Exception:
            pass
        for href, text in parser.links:
            if _is_invoice_url(href, text):
                seen[href] = None

    # ── Plain-text body: regex for bare URLs ───────────────────────────────
    if text_body:
        for url in re.findall(r"https?://[^\s\"'<>]+", text_body):
            url = url.rstrip(".,;)>\"'")   # strip trailing punctuation
            if _is_invoice_url(url, ""):
                seen[url] = None

    return list(seen.keys())
