"""
pdf_parser.py
─────────────
Parse bank statement PDFs into List[BankTransaction].

Strategy:
  1. Open PDF (with optional password)
  2. Per page — try table extraction first (pdfplumber)
  3. If no tables found — fall back to line-by-line text parsing
  4. Auto-detect bank format from page text (HDFC / ICICI / SBI / Axis / generic)
  5. Normalise all rows into BankTransaction objects

Handles:
  - Password-protected PDFs (HDFC, ICICI, SBI, Axis, Kotak …)
  - Multi-page statements
  - Tables that span pages
  - Text-only PDFs (no embedded table structure)
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

import pdfplumber

from bank_reconciler.models import BankTransaction
from bank_reconciler.csv_parser import _parse_date, _parse_amount
from utils.logger import get_logger

logger = get_logger(__name__)


# ── Bank signature patterns (detected from page text) ─────────────────────────

_BANK_SIGNATURES: List[Tuple[str, str]] = [
    ("HDFC BANK",           "HDFC"),
    ("HDFC Bank",           "HDFC"),
    ("ICICI BANK",          "ICICI"),
    ("ICICI Bank",          "ICICI"),
    ("STATE BANK OF INDIA", "SBI"),
    ("State Bank of India", "SBI"),
    ("AXIS BANK",           "Axis"),
    ("Axis Bank",           "Axis"),
    ("KOTAK MAHINDRA",      "Kotak"),
    ("Kotak Mahindra",      "Kotak"),
    ("INDUSIND BANK",       "IndusInd"),
    ("IndusInd Bank",       "IndusInd"),
    ("EQUITAS",             "Equitas"),
    ("YES BANK",            "YesBank"),
    ("IDFC FIRST",          "IDFC"),
]

# ── Column name aliases per bank ───────────────────────────────────────────────
# Maps bank_name -> (date_aliases, desc_aliases, debit_aliases, credit_aliases)

_COLUMN_ALIASES: Dict[str, Tuple[list, list, list, list]] = {
    "HDFC": (
        ["date", "value date"],
        ["narration", "description", "particulars"],
        ["withdrawal amt.", "withdrawal amt", "debit", "dr"],
        ["deposit amt.", "deposit amt", "credit", "cr"],
    ),
    "ICICI": (
        ["date", "transaction date", "value date"],
        ["description", "narration", "particulars"],
        ["debit", "withdrawal", "dr"],
        ["credit", "deposit", "cr"],
    ),
    "SBI": (
        ["txn date", "date", "value date"],
        ["description", "narration", "particulars"],
        ["debit", "dr", "withdrawal"],
        ["credit", "cr", "deposit"],
    ),
    "Axis": (
        ["tran date", "date", "transaction date"],
        ["particulars", "narration", "description"],
        ["debit", "dr", "withdrawal"],
        ["credit", "cr", "deposit"],
    ),
    "Kotak": (
        ["date", "transaction date", "value date"],
        ["description", "narration", "particulars"],
        ["debit amount", "debit", "dr"],
        ["credit amount", "credit", "cr"],
    ),
    "IndusInd": (
        ["date", "value date"],
        ["narration", "description", "particulars"],
        ["debit", "dr"],
        ["credit", "cr"],
    ),
    "Equitas": (
        ["value date", "date", "txn date"],
        ["transaction details", "description", "narration"],
        ["dr amount", "debit", "dr"],
        ["cr amount", "credit", "cr"],
    ),
}

_GENERIC_ALIASES = (
    ["date", "txn date", "transaction date", "value date", "posted date"],
    ["description", "narration", "particulars", "details", "transaction details", "remarks"],
    ["debit", "withdrawal", "withdrawal amt.", "dr amount", "debit amount", "dr"],
    ["credit", "deposit", "deposit amt.", "cr amount", "credit amount", "cr"],
)


# ── Helper: detect bank from page text ────────────────────────────────────────

def _detect_bank(full_text: str) -> str:
    for signature, name in _BANK_SIGNATURES:
        if signature in full_text:
            logger.info("Detected bank: %s", name)
            return name
    logger.warning("Could not detect bank — using generic parser.")
    return "Generic"


# ── Helper: match column header to canonical field ────────────────────────────

def _find_col(headers: List[str], aliases: List[str]) -> int:
    """Return index of first header matching any alias, or -1."""
    lower = [h.strip().lower() for h in headers]
    for alias in aliases:
        for i, h in enumerate(lower):
            if alias in h:
                return i
    return -1


def _resolve_columns(
    headers: List[str],
    bank: str,
) -> Tuple[int, int, int, int, int]:
    """
    Return (date_idx, desc_idx, debit_idx, credit_idx, balance_idx).
    Any index may be -1 if not found.
    """
    aliases = _COLUMN_ALIASES.get(bank, None)
    if aliases is None:
        aliases = _GENERIC_ALIASES

    date_idx    = _find_col(headers, aliases[0])
    desc_idx    = _find_col(headers, aliases[1])
    debit_idx   = _find_col(headers, aliases[2])
    credit_idx  = _find_col(headers, aliases[3])
    balance_idx = _find_col(headers, ["balance", "closing balance", "available balance"])

    return date_idx, desc_idx, debit_idx, credit_idx, balance_idx


# ── Table-based parsing ────────────────────────────────────────────────────────

def _parse_table(
    table: List[List[Optional[str]]],
    bank: str,
) -> List[BankTransaction]:
    """Parse a pdfplumber table (list of rows) into BankTransactions."""
    if not table or len(table) < 2:
        return []

    # Find header row — first row with text in most cells
    header_row_idx = 0
    for i, row in enumerate(table[:5]):
        non_empty = sum(1 for c in row if c and str(c).strip())
        if non_empty >= 3:
            header_row_idx = i
            break

    raw_headers = [str(c or "").strip() for c in table[header_row_idx]]
    date_i, desc_i, debit_i, credit_i, bal_i = _resolve_columns(raw_headers, bank)

    if date_i < 0 or desc_i < 0:
        logger.debug("Could not resolve date/desc columns from headers: %s", raw_headers)
        return []

    transactions: List[BankTransaction] = []

    for row in table[header_row_idx + 1:]:
        if not row or all(not c for c in row):
            continue
        cells = [str(c or "").strip() for c in row]

        date_raw = cells[date_i] if date_i < len(cells) else ""
        date_str = _parse_date(date_raw)
        if not date_str:
            continue

        desc  = cells[desc_i]  if desc_i  < len(cells) else ""
        debit = _parse_amount(cells[debit_i])  if debit_i  >= 0 and debit_i  < len(cells) else 0.0
        credit= _parse_amount(cells[credit_i]) if credit_i >= 0 and credit_i < len(cells) else 0.0
        bal   = _parse_amount(cells[bal_i])    if bal_i    >= 0 and bal_i    < len(cells) else None

        transactions.append(BankTransaction(
            date=date_str,
            description=desc,
            debit=debit,
            credit=credit,
            balance=bal or None,
        ))

    return transactions


# ── Text-based fallback parsing ────────────────────────────────────────────────

# Date pattern: DD/MM/YYYY, DD-MM-YYYY, DD MMM YYYY, YYYY-MM-DD
_DATE_RE = re.compile(
    r"\b(\d{1,2}[\/\-]\d{1,2}[\/\-]\d{2,4}"
    r"|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\w*\s+\d{4}"
    r"|\d{4}-\d{2}-\d{2})\b",
    re.IGNORECASE,
)

# Amount pattern: optional currency sign, digits with commas/dots
_AMOUNT_RE = re.compile(r"(?:Rs\.?|INR|₹)?\s*([\d,]+\.?\d*)")


def _parse_text_line(line: str) -> Optional[BankTransaction]:
    """
    Try to extract a transaction from a single text line.
    Heuristic: line must contain a date and at least one amount.
    """
    line = line.strip()
    if len(line) < 15:
        return None

    date_match = _DATE_RE.search(line)
    if not date_match:
        return None

    date_str = _parse_date(date_match.group())
    if not date_str:
        return None

    # Remove the date from the line to parse the rest
    rest = line[date_match.end():].strip()

    # Find all numeric amounts in rest.
    # Use _parse_amount (not raw float()) to safely handle comma-only regex matches
    # like "," or ",," which would cause: ValueError: could not convert string to float: ''
    amounts = [_parse_amount(m) for m in re.findall(r"[\d,]+\.?\d*", rest) if _parse_amount(m) > 0]
    if not amounts:
        return None

    # Heuristic: last amount is often balance, second-last is debit/credit
    # Description is everything before the first amount-like token
    desc_end = re.search(r"\d{3,}", rest)
    description = rest[:desc_end.start()].strip() if desc_end else rest[:40]

    # Try to detect DR/CR marker
    is_debit = bool(re.search(r"\bDR\b|\bDebit\b|\bWithdrawal\b", line, re.IGNORECASE))

    if len(amounts) >= 2:
        amount = amounts[-2]   # second-last is typically the txn amount
        balance = amounts[-1]
    else:
        amount  = amounts[0]
        balance = None

    debit  = amount if is_debit else 0.0
    credit = amount if not is_debit else 0.0

    # If we truly can't tell, assume debit (for reconciliation purposes)
    if debit == 0 and credit == 0:
        debit = amount

    return BankTransaction(
        date=date_str,
        description=description or "Unknown",
        debit=debit,
        credit=credit,
        balance=balance,
    )


# ── Public API ─────────────────────────────────────────────────────────────────

def parse_bank_pdf(filepath: str, password: str = "") -> List[BankTransaction]:
    """
    Parse a bank statement PDF and return a list of BankTransactions.

    Args:
        filepath: Path to the .pdf file
        password: PDF password (many Indian bank statements are password-protected)
                  Common formats: HDFC → first 4 letters of name + DOB (DDMM)
                                  ICICI → account number last 4 digits
                                  SBI   → account number
                                  Axis  → DOB (DDMMYYYY)

    Returns:
        List[BankTransaction]
    """
    if not filepath.lower().endswith(".pdf"):
        raise ValueError(f"Expected a .pdf file, got: {filepath}")

    # ── Check Vision cache before doing any PDF work ───────────────────────
    from bank_reconciler.vision_parser import _load_cache
    cached = _load_cache(filepath)
    if cached is not None:
        return cached

    open_kwargs = {"password": password} if password else {}

    try:
        pdf = pdfplumber.open(filepath, **open_kwargs)
    except Exception as exc:
        if "password" in str(exc).lower() or "encrypted" in str(exc).lower():
            raise ValueError(
                f"PDF is password-protected. Re-run with --pdf-password YOUR_PASSWORD\n"
                f"Common formats:\n"
                f"  HDFC   : first 4 letters of name (uppercase) + DOB as DDMM  e.g. RAVI0112\n"
                f"  ICICI  : first 4 letters of name + DOB DDMMYYYY              e.g. SUGA01121989\n"
                f"  SBI    : account number\n"
                f"  Axis   : DOB as DDMMYYYY                                      e.g. 01121989\n"
                f"  Kotak  : DOB as DDMMYYYY\n"
            ) from exc
        raise

    with pdf:
        # Detect bank from first page text
        first_page_text = pdf.pages[0].extract_text() or "" if pdf.pages else ""
        bank = _detect_bank(first_page_text)

        # ── Check if PDF is image-based (no embedded text at all) ─────────
        total_text = "".join(
            (p.extract_text() or "") for p in pdf.pages
        ).strip()

        if not total_text:
            logger.warning(
                "PDF has no embedded text — this is a scanned/image PDF. "
                "Switching to Claude Vision parser ..."
            )
            pdf.close()
            from bank_reconciler.vision_parser import parse_scanned_pdf_with_vision
            return parse_scanned_pdf_with_vision(filepath, password=password)

        all_transactions: List[BankTransaction] = []
        table_rows_total = 0
        text_rows_total  = 0

        for page_num, page in enumerate(pdf.pages, 1):
            page_transactions: List[BankTransaction] = []

            # ── Try table extraction ───────────────────────────────────────
            tables = page.extract_tables()
            for table in tables:
                parsed = _parse_table(table, bank)
                if parsed:
                    page_transactions.extend(parsed)
                    table_rows_total += len(parsed)

            # ── Fallback: text parsing ─────────────────────────────────────
            if not page_transactions:
                page_text = page.extract_text() or ""
                for line in page_text.splitlines():
                    txn = _parse_text_line(line)
                    if txn:
                        page_transactions.append(txn)
                        text_rows_total += 1

            all_transactions.extend(page_transactions)
            logger.debug(
                "Page %d: %d transaction(s) extracted.", page_num, len(page_transactions)
            )

    # Deduplicate exact same (date, description, amount) rows that span page breaks
    seen = set()
    unique: List[BankTransaction] = []
    for t in all_transactions:
        key = (t.date, t.description[:40], t.debit, t.credit)
        if key not in seen:
            seen.add(key)
            unique.append(t)

    logger.info(
        "PDF parsed: %d transaction(s) from '%s' (%s) — "
        "%d from tables, %d from text, %d duplicates removed.",
        len(unique), filepath, bank,
        table_rows_total, text_rows_total,
        len(all_transactions) - len(unique),
    )
    return unique
