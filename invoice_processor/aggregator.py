"""
aggregator.py
─────────────
Group invoices by vendor and by currency, compute totals.

Output structure used by the Excel report writer:

{
  "invoices":  [Invoice, ...],          ← cleaned list (sorted by date)
  "by_vendor": {
      "Vendor Name": {
          "USD": 123.45,
          "EUR": 67.89,
      },
      ...
  },
  "monthly_totals": {
      "USD": 999.00,
      "EUR": 67.89,
  },
  "month": 3,
  "year": 2025,
}
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List

from invoice_processor.models import ExtractionResult, Invoice
from utils.logger import get_logger

logger = get_logger(__name__)


def aggregate(result: ExtractionResult, month: int, year: int) -> Dict[str, Any]:
    invoices: List[Invoice] = sorted(
        result.invoices,
        key=lambda i: (i.invoice_date or "9999-99-99", i.vendor),
    )

    by_vendor: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    monthly_totals: Dict[str, float] = defaultdict(float)

    for inv in invoices:
        currency = inv.currency or "USD"
        by_vendor[inv.vendor][currency] += inv.amount
        monthly_totals[currency] += inv.amount

    logger.info(
        "Aggregation: %d invoices, %d vendors, currencies: %s",
        len(invoices),
        len(by_vendor),
        list(monthly_totals.keys()),
    )

    return {
        "invoices": invoices,
        "by_vendor": {k: dict(v) for k, v in by_vendor.items()},
        "monthly_totals": dict(monthly_totals),
        "month": month,
        "year": year,
    }
