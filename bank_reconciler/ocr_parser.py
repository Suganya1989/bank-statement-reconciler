"""
ocr_parser.py
─────────────
OCR-based parser for scanned/image bank statement PDFs.

Pipeline:
  1. Open PDF with PyMuPDF (fitz)
  2. Render each page to a high-DPI image
  3. Run EasyOCR to extract text
  4. Parse extracted text lines into BankTransaction objects

Used automatically when pdfplumber finds no text in the PDF.
"""

from __future__ import annotations

import re
from typing import List, Optional

import fitz                     # PyMuPDF
import easyocr
import numpy as np

from bank_reconciler.models import BankTransaction
from bank_reconciler.csv_parser import _parse_date, _parse_amount
from utils.logger import get_logger

logger = get_logger(__name__)

# EasyOCR reader — initialised once (slow on first call, fast after)
_reader: Optional[easyocr.Reader] = None


def _get_reader() -> easyocr.Reader:
    global _reader
    if _reader is None:
        logger.info("Initialising EasyOCR (first run may take a moment) ...")
        _reader = easyocr.Reader(["en"], gpu=False, verbose=False)
        logger.info("EasyOCR ready.")
    return _reader


# ── Date / amount patterns ─────────────────────────────────────────────────────

_DATE_RE = re.compile(
    r"\b(\d{1,2}[\/\-]\d{1,2}[\/\-]\d{2,4}"
    r"|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\w*\s+\d{4}"
    r"|\d{4}-\d{2}-\d{2})\b",
    re.IGNORECASE,
)

_AMOUNT_RE   = re.compile(r"[\d,]+\.\d{2}")   # e.g. 1,234.56
_DR_CR_RE    = re.compile(r"\b(DR|CR|Debit|Credit)\b", re.IGNORECASE)
_BALANCE_RE  = re.compile(r"\b(\d[\d,]*\.\d{2})\s*(?:Dr|Cr)?\s*$", re.IGNORECASE)


def _ocr_page(page: fitz.Page, dpi: int = 250) -> str:
    """Render a PDF page to image and OCR it. Returns raw text string."""
    mat    = fitz.Matrix(dpi / 72, dpi / 72)
    pix    = page.get_pixmap(matrix=mat, colorspace=fitz.csGRAY)
    img_np = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)

    reader  = _get_reader()
    results = reader.readtext(img_np, detail=0, paragraph=False)
    return "\n".join(results)


def _parse_ocr_text(text: str) -> List[BankTransaction]:
    """
    Parse raw OCR text into BankTransaction objects.

    Heuristic:
      - A transaction line must contain a date + at least one amount.
      - DR/CR marker (or column position) determines debit vs credit.
      - Balance is typically the last amount on the line.
    """
    transactions: List[BankTransaction] = []
    lines = text.splitlines()

    # Try to detect header line to understand column order
    header_line = ""
    for line in lines[:20]:
        lw = line.lower()
        if ("date" in lw or "narration" in lw) and ("debit" in lw or "withdrawal" in lw):
            header_line = lw
            break

    # Determine if debit comes before credit from header
    debit_first = True
    if header_line:
        di = header_line.find("debit") if "debit" in header_line else header_line.find("withdrawal")
        ci = header_line.find("credit") if "credit" in header_line else header_line.find("deposit")
        if ci >= 0 and di >= 0:
            debit_first = di < ci

    for line in lines:
        line = line.strip()
        if len(line) < 10:
            continue

        date_match = _DATE_RE.search(line)
        if not date_match:
            continue

        date_str = _parse_date(date_match.group())
        if not date_str:
            continue

        # Extract all decimal amounts from the line
        amounts = [float(a.replace(",", "")) for a in _AMOUNT_RE.findall(line)]
        if not amounts:
            continue

        # Description: text between date and first amount
        rest = line[date_match.end():]
        first_amt_match = _AMOUNT_RE.search(rest)
        description = rest[:first_amt_match.start()].strip() if first_amt_match else rest[:50].strip()
        description = re.sub(r"\s+", " ", description)

        # Balance: last amount on line (heuristic)
        balance = amounts[-1] if len(amounts) >= 2 else None
        txn_amounts = amounts[:-1] if balance else amounts

        if not txn_amounts:
            continue

        txn_amount = txn_amounts[0]

        # Detect DR/CR
        dr_cr = _DR_CR_RE.search(line)
        is_debit: Optional[bool] = None
        if dr_cr:
            is_debit = dr_cr.group().upper() in ("DR", "DEBIT")

        # If no DR/CR marker, use position heuristic (which column amount falls in)
        if is_debit is None:
            # Default: treat as debit (conservative for expense matching)
            is_debit = debit_first if len(txn_amounts) == 1 else True

        if len(txn_amounts) >= 2:
            # Two amounts: first is debit, second is credit (or vice versa based on header)
            debit  = txn_amounts[0] if debit_first else txn_amounts[1]
            credit = txn_amounts[1] if debit_first else txn_amounts[0]
            # If one is 0 OCR often leaves it blank — trust the DR/CR marker
            if dr_cr:
                if is_debit:
                    debit, credit = max(txn_amounts[0], txn_amounts[1]), 0.0
                else:
                    debit, credit = 0.0, max(txn_amounts[0], txn_amounts[1])
        else:
            debit  = txn_amount if is_debit else 0.0
            credit = txn_amount if not is_debit else 0.0

        transactions.append(BankTransaction(
            date=date_str,
            description=description or "Unknown",
            debit=debit,
            credit=credit,
            balance=balance,
        ))

    return transactions


# ── Public API ─────────────────────────────────────────────────────────────────

def parse_scanned_pdf(filepath: str, password: str = "", dpi: int = 250) -> List[BankTransaction]:
    """
    OCR-parse a scanned bank statement PDF.

    Args:
        filepath: Path to the PDF
        password: PDF password if encrypted
        dpi:      Render resolution (higher = better OCR, slower). 250 is a good default.

    Returns:
        List[BankTransaction]
    """
    open_kwargs = {"password": password} if password else {}

    try:
        doc = fitz.open(filepath, **open_kwargs)
    except Exception as exc:
        raise ValueError(f"Could not open PDF '{filepath}': {exc}") from exc

    logger.info(
        "OCR parsing %d page(s) of '%s' at %d DPI ...", len(doc), filepath, dpi
    )

    all_transactions: List[BankTransaction] = []

    for page_num in range(len(doc)):
        page      = doc[page_num]
        page_text = _ocr_page(page, dpi=dpi)
        page_txns = _parse_ocr_text(page_text)

        logger.info("  Page %d/%d -> %d transaction(s)", page_num + 1, len(doc), len(page_txns))
        all_transactions.extend(page_txns)

    doc.close()

    # Deduplicate
    seen   = set()
    unique = []
    for t in all_transactions:
        key = (t.date, t.description[:40], t.debit, t.credit)
        if key not in seen:
            seen.add(key)
            unique.append(t)

    logger.info(
        "OCR complete — %d transaction(s) extracted (%d duplicates removed).",
        len(unique), len(all_transactions) - len(unique),
    )
    return unique
