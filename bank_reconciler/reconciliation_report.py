"""
reconciliation_report.py
────────────────────────
Write a multi-sheet Excel reconciliation workbook.

Sheets:
  1. Summary           — scorecard + totals
  2. Matched           — invoice ↔ bank transaction pairs
  3. Unmatched Invoices   — invoices with no bank debit found
  4. Unmatched Bank Debits — bank debits with no invoice
"""

from __future__ import annotations

import os
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from bank_reconciler.matcher import ReconciliationResult
from utils.logger import get_logger

logger = get_logger(__name__)

# ── Palette ────────────────────────────────────────────────────────────────────
_H_FILL   = PatternFill(start_color="2F4F7F", end_color="2F4F7F", fill_type="solid")
_H_FONT   = Font(name="Calibri", bold=True, color="FFFFFF", size=11)
_BODY     = Font(name="Calibri", size=10)
_BOLD     = Font(name="Calibri", bold=True, size=10)
_CENTER   = Alignment(horizontal="center", vertical="center")
_RIGHT    = Alignment(horizontal="right",  vertical="center")
_LEFT     = Alignment(horizontal="left",   vertical="center")

_GREEN_FILL  = PatternFill(start_color="E2EFDA", end_color="E2EFDA", fill_type="solid")
_YELLOW_FILL = PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid")
_RED_FILL    = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
_BLUE_FILL   = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")

_CONF_COLOR = {
    "HIGH":   "70AD47",
    "MEDIUM": "FFC000",
    "LOW":    "FF7043",
}


def _header_row(ws, headers: list[str]) -> None:
    ws.append(headers)
    for col, _ in enumerate(headers, 1):
        c = ws.cell(ws.max_row, col)
        c.font = _H_FONT
        c.fill = _H_FILL
        c.alignment = _CENTER


def _auto_width(ws, max_width: int = 45) -> None:
    for col in ws.columns:
        width = max((len(str(c.value or "")) for c in col), default=10)
        ws.column_dimensions[get_column_letter(col[0].column)].width = min(width + 3, max_width)


def _fmt_amount(ws, row: int, col: int) -> None:
    ws.cell(row, col).number_format = "#,##0.00"
    ws.cell(row, col).alignment = _RIGHT


# ── Sheet 1: Summary ───────────────────────────────────────────────────────────

def _sheet_summary(wb: openpyxl.Workbook, result: ReconciliationResult, period: str) -> None:
    ws = wb.create_sheet("Summary")

    ws["A1"] = f"Bank Reconciliation Report — {period}"
    ws["A1"].font = Font(name="Calibri", bold=True, size=14)
    ws.append([])

    rows = [
        ("Total invoices",              result.total_invoices),
        ("Total bank debits",           result.total_bank_debits),
        ("Matched pairs",               len(result.matched)),
        ("Unmatched invoices",          len(result.unmatched_invoices)),
        ("Unmatched bank debits",       len(result.unmatched_bank_debits)),
        ("Match rate",                  f"{result.match_rate:.1f}%"),
        (None, None),
        ("Matched amount (INR)",        result.matched_amount),
        ("Unmatched invoice amount (INR)", result.unmatched_invoice_amount),
        ("Unmatched bank debit amount (INR)", result.unmatched_bank_amount),
    ]

    fills = {
        "Matched pairs":               _GREEN_FILL,
        "Unmatched invoices":          _YELLOW_FILL,
        "Unmatched bank debits":       _RED_FILL,
        "Match rate":                  _BLUE_FILL,
    }

    for label, value in rows:
        if label is None:
            ws.append([])
            continue
        ws.append([label, value])
        r = ws.max_row
        ws.cell(r, 1).font = _BOLD
        ws.cell(r, 2).font = _BODY
        if isinstance(value, float):
            _fmt_amount(ws, r, 2)
        if label in fills:
            ws.cell(r, 1).fill = fills[label]
            ws.cell(r, 2).fill = fills[label]

    ws.column_dimensions["A"].width = 38
    ws.column_dimensions["B"].width = 20


# ── Sheet 2: Matched ───────────────────────────────────────────────────────────

def _sheet_matched(wb: openpyxl.Workbook, result: ReconciliationResult) -> None:
    ws = wb.create_sheet("Matched")
    headers = [
        # Invoice side
        "Invoice Date", "Vendor", "Invoice Amount",
        # Bank side
        "Bank Date", "Bank Description", "Bank Debit",
        # Match metadata
        "Confidence", "Score", "Match Reason",
        # PDF link
        "PDF",
    ]
    _header_row(ws, headers)

    pdf_col_idx = len(headers)   # 1-based column index for "PDF"

    for pair in result.matched:
        inv = pair.invoice
        txn = pair.transaction
        ws.append([
            inv.invoice_date or "",
            inv.vendor,
            inv.amount,
            txn.date,
            txn.description,
            txn.debit,
            pair.confidence,
            round(pair.score, 3),
            pair.match_reason,
            "",          # PDF cell — filled below with hyperlink
        ])
        r = ws.max_row
        _fmt_amount(ws, r, 3)
        _fmt_amount(ws, r, 6)

        # Confidence colour
        conf_hex  = _CONF_COLOR.get(pair.confidence, "FFFFFF")
        conf_fill = PatternFill(start_color=conf_hex, end_color=conf_hex, fill_type="solid")
        ws.cell(r, 7).fill      = conf_fill
        ws.cell(r, 7).alignment = _CENTER
        ws.cell(r, 7).font      = _BOLD

        # PDF hyperlink
        if inv.pdf_link:
            cell = ws.cell(r, pdf_col_idx)
            cell.value     = "📎 Open PDF"
            cell.hyperlink = inv.pdf_link
            cell.font      = Font(name="Calibri", size=10, color="0563C1", underline="single")
            cell.alignment = _CENTER
        else:
            ws.cell(r, pdf_col_idx).value = "—"
            ws.cell(r, pdf_col_idx).alignment = _CENTER

        for col in range(1, pdf_col_idx):     # all cols except PDF
            ws.cell(r, col).font = _BODY

    _auto_width(ws)


# ── Sheet 3: Unmatched Invoices ────────────────────────────────────────────────

def _sheet_unmatched_invoices(wb: openpyxl.Workbook, result: ReconciliationResult) -> None:
    ws = wb.create_sheet("Unmatched Invoices")
    headers = [
        "Invoice Date", "Vendor", "Amount", "Currency",
        "Invoice #", "Description", "Email Subject", "Possible Reason",
    ]
    _header_row(ws, headers)

    for inv in result.unmatched_invoices:
        reason = ""
        if not inv.invoice_date:
            reason = "No invoice date — hard to match by date"
        elif inv.amount == 0:
            reason = "Amount is 0 — skipped during matching"
        else:
            reason = "No bank debit found with matching amount/date"

        ws.append([
            inv.invoice_date or "",
            inv.vendor,
            inv.amount,
            inv.currency,
            inv.invoice_number or "",
            inv.description or "",
            inv.email_subject or "",
            reason,
        ])
        r = ws.max_row
        _fmt_amount(ws, r, 3)
        for col in range(1, len(headers) + 1):
            ws.cell(r, col).font = _BODY
            ws.cell(r, col).fill = _YELLOW_FILL

    _auto_width(ws)


# ── Sheet 4: Unmatched Bank Debits ─────────────────────────────────────────────

def _sheet_unmatched_bank(wb: openpyxl.Workbook, result: ReconciliationResult) -> None:
    ws = wb.create_sheet("Unmatched Bank Debits")
    headers = [
        "Bank Date", "Description", "Debit Amount",
        "Ref Number", "Possible Reason",
    ]
    _header_row(ws, headers)

    for txn in result.unmatched_bank_debits:
        reason = "No matching invoice found — may be cash withdrawal, fee, or missing invoice"
        ws.append([
            txn.date,
            txn.description,
            txn.debit,
            txn.ref_number or "",
            reason,
        ])
        r = ws.max_row
        _fmt_amount(ws, r, 3)
        for col in range(1, len(headers) + 1):
            ws.cell(r, col).font = _BODY
            ws.cell(r, col).fill = _RED_FILL

    _auto_width(ws)


# ── Public entry point ─────────────────────────────────────────────────────────

def write_reconciliation_report(
    result: ReconciliationResult,
    period: str,
    output_dir: str = ".",
) -> str:
    """
    Write the reconciliation Excel file and return the filepath.

    Args:
        result:     ReconciliationResult from matcher.reconcile()
        period:     Human label e.g. "August 2025"
        output_dir: Directory to save into

    Returns:
        Absolute path to saved .xlsx file
    """
    from datetime import datetime
    safe_period = period.replace(" ", "_")
    timestamp   = datetime.now().strftime("%H%M%S")
    filename    = f"reconciliation_{safe_period}.xlsx"
    filepath    = os.path.join(os.path.abspath(output_dir), filename)

    # If file is locked (open in Excel), save with timestamp suffix instead
    if os.path.exists(filepath):
        try:
            with open(filepath, 'a'):
                pass
        except PermissionError:
            filename = f"reconciliation_{safe_period}_{timestamp}.xlsx"
            filepath = os.path.join(os.path.abspath(output_dir), filename)
            logger.warning("Original file locked — saving as: %s", filename)

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    _sheet_summary(wb, result, period)
    _sheet_matched(wb, result)
    _sheet_unmatched_invoices(wb, result)
    _sheet_unmatched_bank(wb, result)

    wb.save(filepath)
    logger.info("Reconciliation report saved -> %s", filepath)
    return filepath
