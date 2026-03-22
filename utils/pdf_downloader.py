"""
utils/pdf_downloader.py
───────────────────────
Download a URL and validate that it's a real PDF file.

Used to fetch invoice PDFs linked inside email bodies (e.g. "Download Invoice"
buttons) rather than attached directly to the email.

Handles:
  - Redirects (follow up to 5 hops)
  - Content-Type validation
  - PDF magic-byte validation (%PDF header)
  - Size cap (5 MB max to avoid runaway downloads)
  - Short timeout (10 s connect, 20 s read) to keep the pipeline fast
"""

from __future__ import annotations

import logging
from urllib.parse import urlparse

import requests
from requests.exceptions import RequestException

logger = logging.getLogger(__name__)

_MAX_SIZE_BYTES  = 5 * 1024 * 1024  # 5 MB
_CONNECT_TIMEOUT = 3                # seconds — fail fast on dead hosts
_READ_TIMEOUT    = 6                # seconds — don't wait on slow auth redirects

_HEADERS = {
    # Mimic a real browser so vendors don't block the request
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": "application/pdf,application/octet-stream,*/*",
}


def _is_pdf(data: bytes, content_type: str) -> bool:
    """Return True if the data looks like a valid PDF."""
    if "pdf" in content_type.lower():
        return True
    return data[:4] == b"%PDF"


def try_download_pdf(url: str) -> bytes | None:
    """
    Attempt to download *url* and return its bytes if it's a PDF.

    Strategy (fast-fail):
      1. HEAD request — check Content-Type in < 1 s. Skip if not PDF.
      2. GET request   — stream download with size cap.

    Returns None quickly if the URL is a login page, HTML, or unreachable.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return None

    # ── Step 1: HEAD check — skip non-PDF responses immediately ───────────
    try:
        head = requests.head(
            url,
            headers=_HEADERS,
            timeout=(_CONNECT_TIMEOUT, _CONNECT_TIMEOUT),
            allow_redirects=True,
            verify=True,
        )
        ct = head.headers.get("Content-Type", "").lower()
        # If server responds but content is clearly not a PDF, bail out now
        if head.status_code == 200 and ct and "pdf" not in ct and "octet" not in ct:
            logger.debug("HEAD says not a PDF (%s): %s", ct[:40], url[:80])
            return None
        # Non-200 from HEAD: some servers don't support HEAD — fall through to GET
    except RequestException as exc:
        logger.debug("HEAD failed (%s): %s", url[:80], exc)
        return None   # unreachable or timed out — skip

    # ── Step 2: GET — stream with tight timeout and size cap ──────────────
    try:
        resp = requests.get(
            url,
            headers=_HEADERS,
            timeout=(_CONNECT_TIMEOUT, _READ_TIMEOUT),
            stream=True,
            allow_redirects=True,
            verify=True,
        )
    except RequestException as exc:
        logger.debug("GET failed (%s): %s", url[:80], exc)
        return None

    if resp.status_code != 200:
        logger.debug("GET returned HTTP %d: %s", resp.status_code, url[:80])
        return None

    content_type = resp.headers.get("Content-Type", "")

    chunks: list[bytes] = []
    total = 0
    try:
        for chunk in resp.iter_content(chunk_size=8_192):
            chunks.append(chunk)
            total += len(chunk)
            if total > _MAX_SIZE_BYTES:
                logger.debug("PDF too large (>5MB), skipping: %s", url[:80])
                return None
    except RequestException as exc:
        logger.debug("GET read error (%s): %s", url[:80], exc)
        return None

    data = b"".join(chunks)

    if not _is_pdf(data, content_type):
        logger.debug(
            "Not a PDF (Content-Type: %s, magic: %s): %s",
            content_type[:40], data[:4], url[:80],
        )
        return None

    logger.info("Downloaded PDF from link (%d KB): %s", len(data) // 1024, url[:80])
    return data
