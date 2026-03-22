"""
vision_parser.py
────────────────
Extract bank transactions from a scanned PDF using Claude Vision.

Pipeline:
  1. Render each PDF page to a base64 image (via PyMuPDF)
  2. Send to Claude with a structured extraction prompt
  3. Parse the JSON response into BankTransaction objects
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
from typing import Any, List

import fitz  # PyMuPDF
import openai

from bank_reconciler.models import BankTransaction
from bank_reconciler.csv_parser import _parse_date, _parse_amount
from config.settings import settings
from utils.logger import get_logger

logger = get_logger(__name__)

_EXTRACTION_PROMPT = """\
This is a page from a bank account statement.

Extract ALL transactions visible on this page and return them as a JSON array.
Each transaction object must have these fields:
  - date        : transaction date as YYYY-MM-DD. IMPORTANT: bank statements use DD/MM/YYYY format.
                  So "04/10/2025" means 4th October 2025 → return "2025-10-04" NOT "2025-04-10".
  - description : narration / particulars / description text
  - debit       : amount debited (number, 0 if not a debit)
  - credit      : amount credited (number, 0 if not a credit)
  - balance     : closing balance after this transaction (number, null if not visible)

Rules:
- Return ONLY the raw JSON array — no explanation, no markdown, no code fences.
- If a row is a header, footer, opening balance, or summary — skip it.
- If the page has no transactions, return an empty array: []
- Amounts should be plain numbers (no commas, no currency symbols). E.g. 1234.56
- If debit/credit column is blank for a row, use 0.

Example output:
[
  {"date": "2025-10-03", "description": "UPI/ZOMATO/Payment", "debit": 450.00, "credit": 0, "balance": 12345.67},
  {"date": "2025-10-05", "description": "NEFT/SALARY", "debit": 0, "credit": 50000.00, "balance": 62345.67}
]
"""


def _page_to_base64(page: fitz.Page, dpi: int = 150) -> str:
    """Render a PDF page to a base64-encoded PNG."""
    mat = fitz.Matrix(dpi / 72, dpi / 72)
    pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB)
    return base64.b64encode(pix.tobytes("png")).decode("utf-8")


def _build_client() -> openai.OpenAI:
    """Return an OpenAI-compatible client pointed at OpenRouter."""
    return openai.OpenAI(
        api_key=settings.OPENROUTER_API_KEY,
        base_url="https://openrouter.ai/api/v1",
    )


def _cache_path(filepath: str) -> str:
    """Return path to the JSON cache file for a given PDF."""
    base = os.path.splitext(filepath)[0]
    return f"{base}_transactions_cache.json"


def _save_cache(filepath: str, transactions: List[BankTransaction]) -> None:
    path = _cache_path(filepath)
    data = [
        {"date": t.date, "description": t.description,
         "debit": t.debit, "credit": t.credit, "balance": t.balance}
        for t in transactions
    ]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    logger.info("Cached %d transaction(s) -> %s", len(data), path)


def _load_cache(filepath: str) -> List[BankTransaction] | None:
    path = _cache_path(filepath)
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        transactions = [
            BankTransaction(
                date=r["date"], description=r["description"],
                debit=r["debit"], credit=r["credit"], balance=r.get("balance"),
            )
            for r in data
        ]
        logger.info("Loaded %d transaction(s) from cache: %s", len(transactions), path)
        return transactions
    except Exception as exc:
        logger.warning("Cache load failed (%s) — will re-parse.", exc)
        return None


def _extract_transactions_from_image(
    client: openai.OpenAI,
    b64_image: str,
    page_num: int,
) -> List[BankTransaction]:
    """Send one page image to Claude and parse the returned JSON."""
    try:
        response = client.chat.completions.create(
            model=settings.AI_MODEL,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/png;base64,{b64_image}",
                            },
                        },
                        {
                            "type": "text",
                            "text": _EXTRACTION_PROMPT,
                        },
                    ],
                }
            ],
            max_tokens=2000,
            temperature=0,
        )
    except Exception as exc:
        logger.error("Claude API call failed for page %d: %s", page_num, exc)
        return []

    raw = response.choices[0].message.content.strip()

    # Strip markdown code fences if model wraps the JSON
    raw = re.sub(r"^```[a-z]*\n?", "", raw, flags=re.MULTILINE)
    raw = re.sub(r"\n?```$",        "", raw, flags=re.MULTILINE)
    raw = raw.strip()

    try:
        rows: List[Any] = json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.warning("Page %d: could not parse JSON response — %s\nRaw: %s", page_num, exc, raw[:300])
        return []

    transactions: List[BankTransaction] = []
    for row in rows:
        try:
            date_str = _parse_date(str(row.get("date", "")))
            if not date_str:
                continue
            transactions.append(BankTransaction(
                date=date_str,
                description=str(row.get("description", "")).strip(),
                debit=float(row.get("debit") or 0),
                credit=float(row.get("credit") or 0),
                balance=float(row["balance"]) if row.get("balance") else None,
            ))
        except Exception as exc:
            logger.debug("Skipping malformed row %s: %s", row, exc)

    return transactions


# ── Public API ─────────────────────────────────────────────────────────────────

def parse_scanned_pdf_with_vision(filepath: str, password: str = "", dpi: int = 150) -> List[BankTransaction]:
    """
    Extract bank transactions from a scanned PDF using Claude Vision.

    Args:
        filepath: Path to the PDF (scanned / image-based)
        password: PDF password if encrypted
        dpi:      Render resolution — 150 is enough for Claude Vision

    Returns:
        List[BankTransaction]
    """
    # ── Return from cache if available ────────────────────────────────────
    cached = _load_cache(filepath)
    if cached is not None:
        return cached

    # PyMuPDF does not accept a password kwarg in fitz.open().
    # The correct approach is to open first, then call doc.authenticate().
    try:
        doc = fitz.open(filepath)
        if doc.is_encrypted:
            if not password:
                raise ValueError(
                    "PDF is password-protected. Please provide the PDF password."
                )
            if not doc.authenticate(password):
                raise ValueError(
                    f"Wrong PDF password for '{filepath}'.\n"
                    f"Common formats:\n"
                    f"  HDFC   : first 4 letters of name (UPPER) + DOB DDMM   e.g. RAVI0112\n"
                    f"  ICICI  : first 4 letters of name + DOB DDMMYYYY        e.g. SUGA01121989\n"
                    f"  SBI    : account number\n"
                    f"  Axis   : DOB as DDMMYYYY                                e.g. 01121989\n"
                    f"  Kotak  : DOB as DDMMYYYY\n"
                )
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Could not open PDF: {exc}") from exc

    client = _build_client()
    logger.info(
        "Vision parsing %d page(s) of '%s' using Claude (%s) ...",
        len(doc), filepath, settings.AI_MODEL,
    )

    all_transactions: List[BankTransaction] = []

    for page_num in range(len(doc)):
        page = doc[page_num]
        b64  = _page_to_base64(page, dpi=dpi)

        # Retry up to 3 times on transient API errors
        for attempt in range(3):
            txns = _extract_transactions_from_image(client, b64, page_num + 1)
            if txns or attempt == 2:
                break
            logger.warning("  Page %d: retrying in 5s (attempt %d/3) ...", page_num + 1, attempt + 1)
            time.sleep(5)

        logger.info("  Page %d/%d -> %d transaction(s)", page_num + 1, len(doc), len(txns))
        all_transactions.extend(txns)

    doc.close()

    # Deduplicate
    seen, unique = set(), []
    for t in all_transactions:
        key = (t.date, t.description[:40], t.debit, t.credit)
        if key not in seen:
            seen.add(key)
            unique.append(t)

    logger.info(
        "Vision parsing complete — %d transaction(s) extracted (%d duplicates removed).",
        len(unique), len(all_transactions) - len(unique),
    )

    # Save cache so future runs skip Vision API entirely
    if unique:
        _save_cache(filepath, unique)

    return unique
