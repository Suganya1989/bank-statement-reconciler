"""
html_to_pdf.py
──────────────
Convert an HTML string (e-mail body) to PDF bytes using Playwright + Chromium.

This lets us treat "order confirmation" email bodies as invoices even when
the sender did not attach a separate PDF.

Usage:
    from utils.html_to_pdf import html_to_pdf_bytes
    pdf_bytes = html_to_pdf_bytes(html_string)
"""

from __future__ import annotations

import base64
import textwrap
from typing import Optional

from utils.logger import get_logger

logger = get_logger(__name__)

# ── Minimal CSS injected around every email body ───────────────────────────────
_WRAP_CSS = (
    "<!DOCTYPE html><html><head><meta charset='utf-8'>"
    "<style>"
    "body{{font-family:Arial,Helvetica,sans-serif;font-size:13px;"
    "line-height:1.5;color:#222;margin:0;padding:24px 32px;max-width:900px;}}"
    "table{{border-collapse:collapse;width:100%;margin:8px 0;}}"
    "td,th{{padding:4px 8px;border:1px solid #ddd;font-size:12px;}}"
    "th{{background:#f5f5f5;font-weight:bold;}}"
    "a{{color:#0066cc;}}"
    "img{{max-width:100%;height:auto;}}"
    "h1,h2,h3{{color:#333;margin:12px 0 6px;}}"
    "</style></head><body>{content}</body></html>"
)


def html_to_pdf_bytes(html: str, page_width_mm: int = 210, margin_mm: int = 10) -> Optional[bytes]:
    """
    Render *html* to PDF bytes via Playwright Chromium.

    Args:
        html:         Full HTML string (or just a fragment — will be wrapped).
        page_width_mm: Page width in mm (default A4 210).
        margin_mm:     Page margin in mm (default 10).

    Returns:
        PDF bytes, or None on failure.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        logger.warning("playwright not installed — cannot render email body to PDF")
        return None

    # Wrap bare fragments in a complete HTML document
    lower = html.lower().strip()
    if not lower.startswith("<!doctype") and not lower.startswith("<html"):
        html = _WRAP_CSS.format(content=html)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page    = browser.new_page()
            page.set_content(html, wait_until="networkidle")
            pdf_bytes = page.pdf(
                format="A4",
                margin={
                    "top":    f"{margin_mm}mm",
                    "bottom": f"{margin_mm}mm",
                    "left":   f"{margin_mm}mm",
                    "right":  f"{margin_mm}mm",
                },
                print_background=True,
            )
            browser.close()
        logger.debug("html_to_pdf: generated %d KB", len(pdf_bytes) // 1024)
        return pdf_bytes
    except Exception as exc:
        logger.warning("html_to_pdf failed: %s", exc)
        return None


def text_to_pdf_bytes(text: str) -> Optional[bytes]:
    """
    Fallback: wrap plain text in basic HTML and call html_to_pdf_bytes.
    Used when the email has no HTML body (plain-text only).
    """
    escaped = (
        text
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\n", "<br>")
    )
    html = f"<pre style='white-space:pre-wrap;font-size:12px;'>{escaped}</pre>"
    return html_to_pdf_bytes(html)
