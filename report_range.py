"""
report_range.py
───────────────
Run invoice extraction for a range of months and produce:
  - Individual monthly .xlsx files
  - A combined yearly summary .xlsx

Usage:
    python report_range.py --from-month 1 --from-year 2026 --to-month 3 --to-year 2026
"""

from __future__ import annotations

import argparse
import asyncio
import calendar
import os
from collections import defaultdict
from typing import Any, Dict, List

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from config.settings import settings
from email_handler.email_parser import parse_all
from email_handler.gmail_connector import GmailConnector
from excel_generator.report_writer import write_report
from invoice_processor.agent import run_invoice_agent
from invoice_processor.aggregator import aggregate
from invoice_processor.models import Invoice
from invoice_processor.validator import validate_and_clean
from utils.logger import get_logger

logger = get_logger(__name__)

# ── Style constants (shared with report_writer) ────────────────────────────────
_HEADER_FILL = PatternFill(start_color="2F4F7F", end_color="2F4F7F", fill_type="solid")
_HEADER_FONT = Font(name="Calibri", bold=True, color="FFFFFF", size=11)
_TOTAL_FILL  = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")
_TOTAL_FONT  = Font(name="Calibri", bold=True, size=11)
_BODY_FONT   = Font(name="Calibri", size=10)
_CENTER      = Alignment(horizontal="center", vertical="center")
_RIGHT       = Alignment(horizontal="right",  vertical="center")


def _auto_width(ws) -> None:
    for col in ws.columns:
        max_len = max((len(str(c.value or "")) for c in col), default=10)
        ws.column_dimensions[get_column_letter(col[0].column)].width = min(max_len + 4, 50)


def _write_combined_report(
    all_invoices: List[Invoice],
    monthly_summaries: List[Dict[str, Any]],
    from_month: int,
    from_year: int,
    to_month: int,
    to_year: int,
    output_dir: str,
) -> str:
    """Write a combined multi-month Excel workbook."""

    filename = f"invoices_{from_year}_{from_month:02d}_to_{to_year}_{to_month:02d}_combined.xlsx"
    filepath = os.path.join(os.path.abspath(output_dir), filename)

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    # ── Sheet 1: All Invoices ──────────────────────────────────────────────
    ws1 = wb.create_sheet("All Invoices")
    headers = ["Month", "Invoice Date", "Vendor", "Invoice #", "Amount", "Currency",
               "Description", "Email Subject", "Email From"]

    ws1.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws1.cell(row=1, column=col_idx)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.alignment = _CENTER

    sorted_invoices = sorted(
        all_invoices,
        key=lambda i: (i.invoice_date or "9999-99-99", i.vendor)
    )

    for inv in sorted_invoices:
        month_label = ""
        if inv.invoice_date:
            try:
                parts = inv.invoice_date.split("-")
                month_label = f"{calendar.month_name[int(parts[1])]} {parts[0]}"
            except Exception:
                month_label = inv.invoice_date
        ws1.append([
            month_label,
            inv.invoice_date or "",
            inv.vendor,
            inv.invoice_number or "",
            inv.amount,
            inv.currency,
            inv.description or "",
            inv.email_subject or "",
            inv.email_from or "",
        ])
        row = ws1.max_row
        ws1.cell(row, 5).number_format = "#,##0.00"
        ws1.cell(row, 5).alignment = _RIGHT
        for col in range(1, len(headers) + 1):
            ws1.cell(row, col).font = _BODY_FONT

    _auto_width(ws1)

    # ── Sheet 2: Month-wise Summary ────────────────────────────────────────
    ws2 = wb.create_sheet("Month-wise Summary")
    ws2.append(["Month", "Currency", "Total Spend", "# Invoices"])
    for col_idx in range(1, 5):
        cell = ws2.cell(row=1, column=col_idx)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.alignment = _CENTER

    for summary in monthly_summaries:
        month_label = f"{calendar.month_name[summary['month']]} {summary['year']}"
        currency_count: Dict[str, int] = defaultdict(int)
        for inv in summary["invoices"]:
            currency_count[inv.currency] += 1

        for currency, total in sorted(summary["monthly_totals"].items()):
            ws2.append([month_label, currency, total, currency_count[currency]])
            row = ws2.max_row
            ws2.cell(row, 3).number_format = "#,##0.00"
            ws2.cell(row, 3).alignment = _RIGHT
            ws2.cell(row, 4).alignment = _CENTER
            for col in range(1, 5):
                ws2.cell(row, col).font = _BODY_FONT
                ws2.cell(row, col).fill = _TOTAL_FILL

    _auto_width(ws2)

    # ── Sheet 3: By Vendor (across all months) ─────────────────────────────
    ws3 = wb.create_sheet("By Vendor")
    ws3.append(["Vendor", "Currency", "Total Spend", "# Invoices"])
    for col_idx in range(1, 5):
        cell = ws3.cell(row=1, column=col_idx)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.alignment = _CENTER

    vendor_totals: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    vendor_counts: Dict[str, Dict[str, int]]   = defaultdict(lambda: defaultdict(int))
    for inv in all_invoices:
        vendor_totals[inv.vendor][inv.currency] += inv.amount
        vendor_counts[inv.vendor][inv.currency] += 1

    for vendor in sorted(vendor_totals):
        for currency in sorted(vendor_totals[vendor]):
            ws3.append([
                vendor,
                currency,
                vendor_totals[vendor][currency],
                vendor_counts[vendor][currency],
            ])
            row = ws3.max_row
            ws3.cell(row, 3).number_format = "#,##0.00"
            ws3.cell(row, 3).alignment = _RIGHT
            ws3.cell(row, 4).alignment = _CENTER
            for col in range(1, 5):
                ws3.cell(row, col).font = _BODY_FONT

    _auto_width(ws3)

    # ── Sheet 4: Grand Total ───────────────────────────────────────────────
    ws4 = wb.create_sheet("Grand Total")
    label = (f"Summary: {calendar.month_name[from_month]} {from_year} "
             f"to {calendar.month_name[to_month]} {to_year}")
    ws4.append([label])
    ws4["A1"].font = Font(name="Calibri", bold=True, size=14)
    ws4.append([])

    ws4.append(["Currency", "Grand Total", "# Invoices"])
    for col_idx in range(1, 4):
        cell = ws4.cell(row=3, column=col_idx)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.alignment = _CENTER

    grand: Dict[str, float] = defaultdict(float)
    grand_count: Dict[str, int] = defaultdict(int)
    for inv in all_invoices:
        grand[inv.currency] += inv.amount
        grand_count[inv.currency] += 1

    for currency in sorted(grand):
        ws4.append([currency, grand[currency], grand_count[currency]])
        row = ws4.max_row
        ws4.cell(row, 2).number_format = "#,##0.00"
        ws4.cell(row, 2).alignment = _RIGHT
        ws4.cell(row, 3).alignment = _CENTER
        for col in range(1, 4):
            ws4.cell(row, col).font = _TOTAL_FONT
            ws4.cell(row, col).fill = _TOTAL_FILL

    ws4.append([])
    ws4.append([f"Total invoices: {len(all_invoices)}"])

    _auto_width(ws4)

    wb.save(filepath)
    logger.info("Combined report saved -> %s", filepath)
    return filepath


async def process_month(month: int, year: int, output_dir: str) -> Dict[str, Any] | None:
    """Run the full pipeline for one month. Returns aggregated summary or None."""
    logger.info("=" * 60)
    logger.info("Processing %s %d ...", calendar.month_name[month], year)
    logger.info("=" * 60)

    with GmailConnector() as connector:
        uids = connector.search_by_month(month, year, folder=settings.INVOICE_FOLDER)
        if not uids:
            logger.warning("No emails found for %d/%d — skipping.", month, year)
            return None

        raw_messages = connector.fetch_raw_messages(uids)
        parsed_emails = parse_all(raw_messages, GmailConnector.parse_message)

    logger.info("Parsed %d emails. Running AI agent ...", len(parsed_emails))

    extraction = await run_invoice_agent(email_cache=parsed_emails, month=month, year=year)

    if not extraction.invoices:
        logger.warning("No invoices found for %s %d.", calendar.month_name[month], year)
        return None

    validated  = validate_and_clean(extraction)
    summary    = aggregate(validated, month=month, year=year)

    # Save individual monthly report
    write_report(summary, output_dir=output_dir)

    return summary


async def run_range(
    from_month: int, from_year: int,
    to_month: int,   to_year: int,
    output_dir: str,
) -> None:
    settings.validate()
    os.makedirs(output_dir, exist_ok=True)

    # Build list of (month, year) tuples in range
    periods: List[tuple] = []
    m, y = from_month, from_year
    while (y, m) <= (to_year, to_month):
        periods.append((m, y))
        m += 1
        if m > 12:
            m = 1
            y += 1

    logger.info("Processing %d month(s): %s", len(periods),
                ", ".join(f"{calendar.month_name[m]} {y}" for m, y in periods))

    all_invoices: List[Invoice]    = []
    monthly_summaries: List[Dict]  = []

    for month, year in periods:
        summary = await process_month(month, year, output_dir)
        if summary:
            monthly_summaries.append(summary)
            all_invoices.extend(summary["invoices"])

    if not all_invoices:
        logger.warning("No invoices found across the entire date range.")
        return

    # Combined report
    combined_path = _write_combined_report(
        all_invoices, monthly_summaries,
        from_month, from_year, to_month, to_year,
        output_dir,
    )

    # Console grand total
    logger.info("=" * 60)
    logger.info("GRAND TOTAL — %s %d to %s %d",
                calendar.month_name[from_month], from_year,
                calendar.month_name[to_month],   to_year)
    grand: Dict[str, float] = defaultdict(float)
    grand_count: Dict[str, int] = defaultdict(int)
    for inv in all_invoices:
        grand[inv.currency] += inv.amount
        grand_count[inv.currency] += 1
    for currency, total in sorted(grand.items()):
        logger.info("  %s  %.2f  (%d invoices)", currency, total, grand_count[currency])
    logger.info("Combined report -> %s", combined_path)
    logger.info("=" * 60)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Extract invoices for a month range.")
    parser.add_argument("--from-month", type=int, required=True, help="Start month (1-12)")
    parser.add_argument("--from-year",  type=int, required=True, help="Start year")
    parser.add_argument("--to-month",   type=int, required=True, help="End month (1-12)")
    parser.add_argument("--to-year",    type=int, required=True, help="End year")
    parser.add_argument("--output",     type=str, default="reports", help="Output directory")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    asyncio.run(run_range(
        from_month=args.from_month, from_year=args.from_year,
        to_month=args.to_month,     to_year=args.to_year,
        output_dir=args.output,
    ))
