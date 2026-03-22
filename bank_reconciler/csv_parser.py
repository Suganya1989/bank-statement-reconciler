"""
csv_parser.py
─────────────
Auto-detect and parse common Indian bank statement CSV formats.

Supported banks (auto-detected by column headers):
  - HDFC Bank
  - ICICI Bank
  - SBI
  - Axis Bank
  - Kotak Mahindra Bank
  - IndusInd Bank
  - Generic fallback (tries to infer columns)

All formats are normalised into List[BankTransaction].
"""

from __future__ import annotations

import csv
import io
import re
from typing import Dict, List, Optional, Tuple

from dateutil import parser as dateutil_parser

from bank_reconciler.models import BankTransaction
from utils.logger import get_logger

logger = get_logger(__name__)


# ── Date normaliser ────────────────────────────────────────────────────────────

def _parse_date(raw: str) -> str:
    """Parse any date string into YYYY-MM-DD. Returns raw string on failure."""
    raw = raw.strip()
    if not raw:
        return ""
    try:
        return dateutil_parser.parse(raw, dayfirst=True).strftime("%Y-%m-%d")
    except Exception:
        return raw


def _parse_amount(raw: str) -> float:
    """Strip currency symbols, commas, spaces and return float."""
    raw = re.sub(r"[^\d.]", "", str(raw).strip())
    try:
        return float(raw) if raw else 0.0
    except ValueError:
        return 0.0


# ── Bank format definitions ────────────────────────────────────────────────────

class _BankFormat:
    """Column mapping for a specific bank."""

    def __init__(
        self,
        name: str,
        date_col: str,
        desc_col: str,
        debit_col: str,
        credit_col: str,
        balance_col: Optional[str] = None,
        ref_col: Optional[str] = None,
        amount_col: Optional[str] = None,    # single amount column (some formats)
        debit_flag_col: Optional[str] = None,  # col that says DR/CR
        skip_rows: int = 0,
    ):
        self.name          = name
        self.date_col      = date_col.lower()
        self.desc_col      = desc_col.lower()
        self.debit_col     = debit_col.lower()
        self.credit_col    = credit_col.lower()
        self.balance_col   = balance_col.lower() if balance_col else None
        self.ref_col       = ref_col.lower()     if ref_col     else None
        self.amount_col    = amount_col.lower()  if amount_col  else None
        self.debit_flag_col = debit_flag_col.lower() if debit_flag_col else None
        self.skip_rows     = skip_rows


_FORMATS: List[_BankFormat] = [
    _BankFormat(
        name="HDFC",
        date_col="date",
        desc_col="narration",
        debit_col="withdrawal amt.",
        credit_col="deposit amt.",
        balance_col="closing balance",
        ref_col="chq./ref.no.",
    ),
    _BankFormat(
        name="ICICI",
        date_col="transaction date",
        desc_col="description",
        debit_col="debit",
        credit_col="credit",
        balance_col="balance",
        ref_col="ref no./cheque no.",
    ),
    _BankFormat(
        name="SBI",
        date_col="txn date",
        desc_col="description",
        debit_col="debit",
        credit_col="credit",
        balance_col="balance",
        ref_col="ref no./cheque no.",
    ),
    _BankFormat(
        name="Axis",
        date_col="tran date",
        desc_col="particulars",
        debit_col="debit",
        credit_col="credit",
        balance_col="balance",
        ref_col="chq no",
    ),
    _BankFormat(
        name="Kotak",
        date_col="date",
        desc_col="description",
        debit_col="debit amount",
        credit_col="credit amount",
        balance_col="balance",
    ),
    _BankFormat(
        name="IndusInd",
        date_col="date",
        desc_col="narration",
        debit_col="debit",
        credit_col="credit",
        balance_col="balance",
    ),
    _BankFormat(
        name="Equitas",
        date_col="value date",
        desc_col="transaction details",
        debit_col="dr amount",
        credit_col="cr amount",
        balance_col="balance",
    ),
]


def _detect_format(headers: List[str]) -> Optional[_BankFormat]:
    """Return the matching _BankFormat or None if not recognised."""
    lower_headers = {h.strip().lower() for h in headers}
    for fmt in _FORMATS:
        required = {fmt.date_col, fmt.desc_col}
        # At least date + desc must match
        if required.issubset(lower_headers):
            # Check at least one of debit/credit col is present
            if fmt.debit_col in lower_headers or fmt.credit_col in lower_headers:
                logger.info("Detected bank format: %s", fmt.name)
                return fmt
    return None


def _generic_format(headers: List[str]) -> _BankFormat:
    """
    Best-effort generic mapping when no known bank is detected.
    Tries common column name patterns.
    """
    lower = [h.strip().lower() for h in headers]

    def pick(*candidates: str) -> str:
        for c in candidates:
            if c in lower:
                return c
        return ""

    date_col   = pick("date", "txn date", "transaction date", "value date", "posted date")
    desc_col   = pick("description", "narration", "particulars", "details",
                      "transaction details", "remarks")
    debit_col  = pick("debit", "withdrawal", "withdrawal amt.", "dr amount",
                      "debit amount", "amount (dr)")
    credit_col = pick("credit", "deposit", "deposit amt.", "cr amount",
                      "credit amount", "amount (cr)")
    bal_col    = pick("balance", "closing balance", "available balance")

    logger.warning(
        "Unknown bank format — using generic mapping: "
        "date='%s', desc='%s', debit='%s', credit='%s'",
        date_col, desc_col, debit_col, credit_col,
    )

    return _BankFormat(
        name="Generic",
        date_col=date_col or headers[0],
        desc_col=desc_col or (headers[1] if len(headers) > 1 else headers[0]),
        debit_col=debit_col  or "",
        credit_col=credit_col or "",
        balance_col=bal_col  or None,
    )


# ── Row parser ─────────────────────────────────────────────────────────────────

def _parse_row(row: Dict[str, str], fmt: _BankFormat) -> Optional[BankTransaction]:
    """Convert a CSV row dict into a BankTransaction. Returns None to skip."""
    # Normalise keys to lowercase
    row_lower = {k.strip().lower(): v for k, v in row.items()}

    date_raw = row_lower.get(fmt.date_col, "").strip()
    if not date_raw:
        return None   # skip empty / header-repeat rows

    date_str = _parse_date(date_raw)
    if not date_str:
        return None

    desc = row_lower.get(fmt.desc_col, "").strip()

    debit  = _parse_amount(row_lower.get(fmt.debit_col,  "") if fmt.debit_col  else "")
    credit = _parse_amount(row_lower.get(fmt.credit_col, "") if fmt.credit_col else "")

    # Some banks put a single "Amount" + "DR/CR" column
    if fmt.amount_col and fmt.debit_flag_col:
        amt   = _parse_amount(row_lower.get(fmt.amount_col, ""))
        flag  = row_lower.get(fmt.debit_flag_col, "").strip().upper()
        if "DR" in flag or "DEBIT" in flag:
            debit, credit = amt, 0.0
        else:
            debit, credit = 0.0, amt

    balance = None
    if fmt.balance_col:
        balance = _parse_amount(row_lower.get(fmt.balance_col, "")) or None

    ref = None
    if fmt.ref_col:
        ref = row_lower.get(fmt.ref_col, "").strip() or None

    return BankTransaction(
        date=date_str,
        description=desc,
        debit=debit,
        credit=credit,
        balance=balance,
        ref_number=ref,
        raw_row=dict(row),
    )


# ── Public API ─────────────────────────────────────────────────────────────────

def parse_bank_csv(filepath: str, encoding: str = "utf-8-sig") -> List[BankTransaction]:
    """
    Parse a bank statement CSV file and return a list of BankTransactions.

    Args:
        filepath: Path to the .csv file
        encoding: File encoding (utf-8-sig handles BOM from Excel exports)

    Returns:
        List[BankTransaction] — only rows with a parseable date are included.
    """
    transactions: List[BankTransaction] = []

    # Try multiple encodings
    for enc in [encoding, "utf-8", "cp1252", "latin-1"]:
        try:
            with open(filepath, newline="", encoding=enc) as f:
                raw_content = f.read()
            break
        except (UnicodeDecodeError, FileNotFoundError):
            continue
    else:
        raise ValueError(f"Could not read '{filepath}' with any known encoding.")

    # Strip leading lines that aren't the header (some banks add account info rows)
    lines = raw_content.splitlines()
    header_idx = 0
    for i, line in enumerate(lines):
        # Heuristic: header row has multiple comma-separated fields and no digit-only cells
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 3 and not all(p.replace(".", "").isdigit() for p in parts if p):
            header_idx = i
            break

    csv_content = "\n".join(lines[header_idx:])

    reader = csv.DictReader(io.StringIO(csv_content))
    if not reader.fieldnames:
        raise ValueError("Could not find CSV headers in the bank statement file.")

    headers = list(reader.fieldnames)
    fmt = _detect_format(headers) or _generic_format(headers)

    skipped = 0
    for row in reader:
        txn = _parse_row(row, fmt)
        if txn is None:
            skipped += 1
            continue
        transactions.append(txn)

    logger.info(
        "Parsed %d transaction(s) from '%s' (%s format). Skipped %d row(s).",
        len(transactions), filepath, fmt.name, skipped,
    )
    return transactions
