"""
report_writer.py
────────────────
Generate a multi-sheet Excel workbook from aggregated invoice data.

Sheets:
  1. "Invoices"       — full detail, one row per invoice
  2. "By Vendor"      — vendor totals (one row per vendor × currency)
  3. "Monthly Summary"— grand totals per currency
"""

from __future__ import annotations

import calendar
import os
import re
from typing import Any, Dict, List, Optional

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from utils.logger import get_logger

logger = get_logger(__name__)

# ── Style constants ────────────────────────────────────────────────────────────
_HEADER_FILL = PatternFill(start_color="2F4F7F", end_color="2F4F7F", fill_type="solid")
_HEADER_FONT = Font(name="Calibri", bold=True, color="FFFFFF", size=11)
_TOTAL_FILL  = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")
_TOTAL_FONT  = Font(name="Calibri", bold=True, size=11)
_BODY_FONT   = Font(name="Calibri", size=10)
_CENTER      = Alignment(horizontal="center", vertical="center")
_LEFT        = Alignment(horizontal="left",   vertical="center")
_RIGHT       = Alignment(horizontal="right",  vertical="center")


def _write_headers(ws, headers: list[str]) -> None:
    ws.append(headers)
    for col_idx, _ in enumerate(headers, start=1):
        cell = ws.cell(row=ws.max_row, column=col_idx)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.alignment = _CENTER


def _auto_width(ws) -> None:
    for col in ws.columns:
        max_len = max((len(str(c.value or "")) for c in col), default=10)
        ws.column_dimensions[get_column_letter(col[0].column)].width = min(max_len + 4, 50)


# ── PDF helpers ────────────────────────────────────────────────────────────────

def _safe_filename(name: str) -> str:
    """Strip characters that are invalid in file-system paths."""
    return re.sub(r'[\\/*?:"<>|]', "_", name)


def _save_pdfs(
    invoices: list,
    pdf_store: Dict[int, List[Dict]],
    attachments_dir: str,
) -> Dict[str, str]:
    """
    Save PDF raw bytes to *attachments_dir* and return a mapping
    {invoice_key → relative_path} for use as Excel hyperlinks.

    invoice_key = f"{inv.email_uid}::{inv.source}"
    """
    os.makedirs(attachments_dir, exist_ok=True)
    links: Dict[str, str] = {}

    for inv in invoices:
        uid = inv.email_uid
        src = inv.source or ""

        if not uid:
            continue

        pdfs = pdf_store.get(uid, [])
        if not pdfs:
            continue

        # --- Locate the right PDF for this invoice ---
        if src == "email_body" or not src:
            # Body PDF generated from email HTML — pick the from_body one
            match = next((p for p in pdfs if p.get("from_body")), None)
            if match is None:
                match = next(iter(pdfs), None)
        else:
            # Explicit PDF filename from attachment
            match = next((p for p in pdfs if p["filename"] == src), None)
            if match is None:
                # Fallback: take the first PDF in the email
                match = next(iter(pdfs), None)

        if match is None or not match.get("raw_bytes"):
            continue

        safe_name = _safe_filename(f"{uid}_{match['filename']}")
        if not safe_name.lower().endswith(".pdf"):
            safe_name += ".pdf"

        dest = os.path.join(attachments_dir, safe_name)
        if not os.path.exists(dest):          # don't overwrite on re-run
            with open(dest, "wb") as fh:
                fh.write(match["raw_bytes"])
            logger.debug("Saved PDF → %s", dest)

        # Relative path from the Excel file's directory
        rel = os.path.join("attachments", safe_name)
        key = f"{uid}::{src}"
        links[key] = rel

    return links


# ── Sheet 1: Invoices ──────────────────────────────────────────────────────────

def _sheet_invoices(
    wb: openpyxl.Workbook,
    data: Dict[str, Any],
    pdf_links: Optional[Dict[str, str]] = None,
    drive_urls: Optional[Dict[str, str]] = None,
) -> None:
    ws = wb.create_sheet("Invoices")

    has_pdfs = bool(pdf_links) or bool(drive_urls)
    headers = [
        "Invoice Date", "Vendor", "Invoice #", "Amount", "Currency",
        "Description", "Email Subject", "Email From", "Source",
    ]
    if has_pdfs:
        headers.append("PDF")

    _write_headers(ws, headers)

    _LINK_FONT  = Font(name="Calibri", size=10, color="0563C1", underline="single")
    _DRIVE_FONT = Font(name="Calibri", size=10, color="1155CC", underline="single")

    for inv in data["invoices"]:
        ws.append([
            inv.invoice_date or "",
            inv.vendor,
            inv.invoice_number or "",
            inv.amount,
            inv.currency,
            inv.description or "",
            inv.email_subject or "",
            inv.email_from or "",
            inv.source or "",
        ])
        row = ws.max_row
        # Amount column (D = 4) → number format
        ws.cell(row, 4).number_format = "#,##0.00"
        ws.cell(row, 4).alignment = _RIGHT
        for col in range(1, len(headers) + 1):
            ws.cell(row, col).font = _BODY_FONT

        # PDF hyperlink column — prefer Drive URL over local path
        if has_pdfs:
            key     = f"{inv.email_uid}::{inv.source or ''}"
            pdf_col = len(headers)

            drive_url = (drive_urls or {}).get(key)
            rel_path  = (pdf_links  or {}).get(key)

            if drive_url:
                # Cloud link — opens in browser, works for anyone
                cell = ws.cell(row, pdf_col)
                cell.value     = "☁️ Open in Drive"
                cell.hyperlink = drive_url
                cell.font      = _DRIVE_FONT
                cell.alignment = _CENTER
            elif rel_path:
                # Local fallback
                cell = ws.cell(row, pdf_col)
                cell.value     = "📎 Open PDF"
                cell.hyperlink = rel_path
                cell.font      = _LINK_FONT
                cell.alignment = _CENTER

    _auto_width(ws)


# ── Sheet 2: By Vendor ─────────────────────────────────────────────────────────

def _sheet_by_vendor(wb: openpyxl.Workbook, data: Dict[str, Any]) -> None:
    ws = wb.create_sheet("By Vendor")
    headers = ["Vendor", "Currency", "Total Amount"]
    _write_headers(ws, headers)

    for vendor, currencies in sorted(data["by_vendor"].items()):
        for currency, total in sorted(currencies.items()):
            ws.append([vendor, currency, total])
            row = ws.max_row
            ws.cell(row, 3).number_format = "#,##0.00"
            ws.cell(row, 3).alignment = _RIGHT
            for col in range(1, 4):
                ws.cell(row, col).font = _BODY_FONT

    _auto_width(ws)


# ── Sheet 3: Monthly Summary ───────────────────────────────────────────────────

def _sheet_monthly_summary(wb: openpyxl.Workbook, data: Dict[str, Any]) -> None:
    ws = wb.create_sheet("Monthly Summary")
    month_name = calendar.month_name[data["month"]]
    year = data["year"]

    ws.append([f"Invoice Summary — {month_name} {year}"])
    title_cell = ws["A1"]
    title_cell.font = Font(name="Calibri", bold=True, size=14)
    ws.append([])  # blank row

    headers = ["Currency", "Total Spend", "# Invoices"]
    _write_headers(ws, headers)

    # Build per-currency invoice count
    currency_count: Dict[str, int] = {}
    for inv in data["invoices"]:
        currency_count[inv.currency] = currency_count.get(inv.currency, 0) + 1

    for currency, total in sorted(data["monthly_totals"].items()):
        ws.append([currency, total, currency_count.get(currency, 0)])
        row = ws.max_row
        ws.cell(row, 2).number_format = "#,##0.00"
        ws.cell(row, 2).alignment = _RIGHT
        ws.cell(row, 3).alignment = _CENTER
        for col in range(1, 4):
            ws.cell(row, col).font = _BODY_FONT
            ws.cell(row, col).fill = _TOTAL_FILL

    ws.append([])
    ws.append([f"Total invoices processed: {len(data['invoices'])}"])

    _auto_width(ws)


# ── Public entry point ─────────────────────────────────────────────────────────

def write_report(
    data: Dict[str, Any],
    output_dir: str = ".",
    pdf_store: Optional[Dict[int, List[Dict]]] = None,
    period_label: Optional[str] = None,
    drive_urls: Optional[Dict[str, str]] = None,
) -> str:
    """
    Write the Excel report and return the file path.

    Args:
        data:        Output of aggregator.aggregate()
        output_dir:  Directory to save the file in (default: cwd)
        pdf_store:   {uid: [{filename, raw_bytes, ...}]} from payment_emails.
                     When provided, PDFs are saved to output_dir/attachments/
                     and linked from the Invoices sheet.
        period_label: Human-readable label used in the filename.
        drive_urls:  {"{uid}::{filename}": "https://drive.google.com/..."}
                     When provided, Drive cloud links are used in Excel instead
                     of local file paths — links work for anyone you share with.

    Returns:
        Absolute path to the generated .xlsx file.
    """
    abs_output = os.path.abspath(output_dir)
    if period_label:
        safe     = re.sub(r"[^\w\-]", "_", period_label).strip("_")
        filename = f"invoices_{safe}.xlsx"
    else:
        month_name = calendar.month_name[data["month"]]
        filename   = f"invoices_{data['year']}_{data['month']:02d}_{month_name}.xlsx"
    filepath = os.path.join(abs_output, filename)

    # Save PDFs locally (always — acts as offline backup even when Drive is used)
    pdf_links: Optional[Dict[str, str]] = None
    if pdf_store:
        attachments_dir = os.path.join(abs_output, "attachments")
        pdf_links = _save_pdfs(data["invoices"], pdf_store, attachments_dir)
        if pdf_links:
            logger.info("Saved %d PDF attachment(s) → %s", len(pdf_links), attachments_dir)

    if drive_urls:
        logger.info("Excel will use %d Google Drive link(s) for PDF column.", len(drive_urls))

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    _sheet_invoices(wb, data, pdf_links=pdf_links, drive_urls=drive_urls)
    _sheet_by_vendor(wb, data)
    _sheet_monthly_summary(wb, data)

    wb.save(filepath)
    logger.info("Excel report saved → %s", filepath)
    return filepath
