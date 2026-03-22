"""
validator.py
────────────
Post-process the raw ExtractionResult:
  - Normalize currency codes to uppercase
  - Detect & flag potential duplicate invoices
  - Validate amounts are positive
  - Parse / normalize invoice_date to YYYY-MM-DD
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import List, Set, Tuple

from dateutil import parser as dateutil_parser

from invoice_processor.models import ExtractionResult, Invoice
from utils.logger import get_logger

logger = get_logger(__name__)

# Common currency symbols → ISO codes
_SYMBOL_MAP = {
    "$": "USD",
    "€": "EUR",
    "£": "GBP",
    "₹": "INR",
    "¥": "JPY",
    "₩": "KRW",
    "₣": "CHF",
    "A$": "AUD",
    "C$": "CAD",
}


def _normalize_currency(raw: str) -> str:
    raw = raw.strip()
    if raw in _SYMBOL_MAP:
        return _SYMBOL_MAP[raw]
    return raw.upper()


def _normalize_date(raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        dt = dateutil_parser.parse(raw, fuzzy=True)
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return raw  # leave as-is if we can't parse


def _duplicate_key(inv: Invoice) -> Tuple:
    """A tuple that uniquely identifies a potential duplicate."""
    return (inv.vendor.lower().strip(), inv.amount, inv.currency.upper())


def validate_and_clean(result: ExtractionResult) -> ExtractionResult:
    """
    Mutate the ExtractionResult in-place and return it.

    Actions:
      1. Remove invoices with amount <= 0
      2. Normalize currency
      3. Normalize date
      4. Flag duplicates (same vendor + amount + currency)
    """
    cleaned: List[Invoice] = []
    seen: Set[Tuple] = set()
    duplicate_count = 0

    for inv in result.invoices:
        # 1. Amount check — drop zero/negative
        if inv.amount <= 0:
            logger.warning(
                "Dropping invoice from '%s' — invalid amount: %s",
                inv.vendor,
                inv.amount,
            )
            continue

        # 1b. Detect amount == invoice/order number (AI hallucination pattern)
        #     e.g. order #551106 mistakenly set as amount 551106
        if inv.invoice_number:
            try:
                numeric_ref = float(re.sub(r"[^0-9.]", "", inv.invoice_number))
                if numeric_ref > 0 and abs(inv.amount - numeric_ref) < 0.01:
                    logger.warning(
                        "Dropping invoice from '%s' — amount %.2f looks like "
                        "the invoice/order number '%s', not a real amount.",
                        inv.vendor, inv.amount, inv.invoice_number,
                    )
                    continue
            except (ValueError, TypeError):
                pass

        # 2. Normalize currency
        inv.currency = _normalize_currency(inv.currency)

        # 3. Normalize date
        inv.invoice_date = _normalize_date(inv.invoice_date)

        # 4. Duplicate detection
        key = _duplicate_key(inv)
        if key in seen:
            duplicate_count += 1
            logger.warning(
                "Possible duplicate detected: %s %.2f %s",
                inv.vendor,
                inv.amount,
                inv.currency,
            )
            if inv.description:
                inv.description = f"[POSSIBLE DUPLICATE] {inv.description}"
            else:
                inv.description = "[POSSIBLE DUPLICATE]"
        else:
            seen.add(key)

        cleaned.append(inv)

    if duplicate_count:
        note = f" {duplicate_count} possible duplicate(s) flagged."
        result.notes = (result.notes or "") + note

    result.invoices = cleaned
    logger.info(
        "Validation complete — %d valid invoice(s), %d duplicate(s) flagged.",
        len(cleaned),
        duplicate_count,
    )
    return result
