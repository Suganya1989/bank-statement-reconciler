"""
reconcile.py
────────────
Match a bank statement CSV against extracted invoices for a given month.

Usage:
    python reconcile.py --bank statement.csv --month 8 --year 2025
    python reconcile.py --bank hdfc_aug.csv  --month 8 --year 2025 --output ./reports
    python reconcile.py --bank stmt.csv      --invoices ./reports/invoices_August_2025.xlsx

Flow:
    1. Parse bank statement CSV  (auto-detect bank format)
    2. Load invoices — either re-run the Gmail agent OR load from an existing xlsx
    3. Run reconciliation matcher
    4. Write reconciliation Excel report
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import os
import sys
from typing import List

from bank_reconciler.csv_parser import parse_bank_csv
from bank_reconciler.pdf_parser import parse_bank_pdf
from bank_reconciler.matcher import reconcile
from utils.pdf_unlocker import unlock_pdf
from bank_reconciler.reconciliation_report import write_reconciliation_report
from config.settings import settings
from invoice_processor.models import Invoice
from utils.logger import get_logger

logger = get_logger(__name__)


# ── Load invoices ──────────────────────────────────────────────────────────────

def _load_invoices_from_xlsx(xlsx_path: str) -> List[Invoice]:
    """Re-hydrate Invoice objects from a previously generated invoices_*.xlsx."""
    import openpyxl

    wb = openpyxl.load_workbook(xlsx_path)
    if "Invoices" not in wb.sheetnames:
        raise ValueError(f"'{xlsx_path}' has no 'Invoices' sheet.")

    ws = wb["Invoices"]
    all_rows = list(ws.iter_rows())          # keep cell objects to read hyperlinks
    if not all_rows:
        return []

    headers = [str(c.value).strip().lower() if c.value else "" for c in all_rows[0]]

    def col(name: str) -> int:
        try:
            return headers.index(name)
        except ValueError:
            return -1

    pdf_col = col("pdf")

    invoices: List[Invoice] = []
    for cells in all_rows[1:]:
        row = [c.value for c in cells]
        if not any(row):
            continue
        try:
            amount_raw = row[col("amount")] if col("amount") >= 0 else 0
            # Guard against comma-formatted strings like "1,234.56" from Excel text cells
            if isinstance(amount_raw, str):
                amount_raw = amount_raw.replace(",", "").strip()
            amount = float(amount_raw) if amount_raw else 0.0

            # Extract PDF hyperlink (Drive URL or local path)
            pdf_link: Optional[str] = None
            if pdf_col >= 0 and pdf_col < len(cells):
                cell = cells[pdf_col]
                if cell.hyperlink:
                    pdf_link = cell.hyperlink.target

            invoices.append(Invoice(
                vendor         = str(row[col("vendor")] or ""),
                amount         = amount,
                currency       = str(row[col("currency")] or "INR"),
                invoice_date   = str(row[col("invoice date")] or "") or None,
                invoice_number = str(row[col("invoice #")] or "") or None,
                description    = str(row[col("description")] or "") or None,
                email_subject  = str(row[col("email subject")] or "") or None,
                email_from     = str(row[col("email from")] or "") or None,
                pdf_link       = pdf_link,
            ))
        except Exception as exc:
            logger.debug("Skipping row %s: %s", row, exc)

    loaded = len(invoices)
    with_links = sum(1 for i in invoices if i.pdf_link)
    logger.info(
        "Loaded %d invoice(s) from '%s' (%d with PDF links).",
        loaded, xlsx_path, with_links,
    )
    return invoices


async def _load_invoices_from_gmail(month: int, year: int) -> List[Invoice]:
    """Run the full Gmail + AI pipeline and return extracted invoices."""
    from email_handler.gmail_api_connector import GmailAPIConnector
    from invoice_processor.batch_agent import run_batch_invoice_agent
    from invoice_processor.validator import validate_and_clean
    import calendar

    settings.validate()

    since  = datetime.date(year, month, 1)
    before = datetime.date(year, month + 1, 1) if month < 12 else datetime.date(year + 1, 1, 1)
    period = f"{calendar.month_name[month]} {year}"

    with GmailAPIConnector() as connector:
        msg_ids = connector.search_payment_emails(since, before, max_results=settings.MAX_EMAILS)
        if not msg_ids:
            logger.warning("No payment emails found for %s.", period)
            return []
        payment_emails = connector.fetch_and_parse(msg_ids)

    extraction = await run_batch_invoice_agent(
        email_cache=payment_emails, month=month, year=year, period_label=period
    )
    validated = validate_and_clean(extraction)
    return validated.invoices


# ── CLI ────────────────────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    today = datetime.date.today()
    parser = argparse.ArgumentParser(
        description="Match a bank statement CSV against extracted invoices.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Re-run Gmail extraction then reconcile
  python reconcile.py --bank hdfc_aug.csv --month 8 --year 2025

  # Use an already-generated invoices xlsx (faster)
  python reconcile.py --bank hdfc_aug.csv --invoices reports/invoices_August_2025.xlsx

  # Custom output directory
  python reconcile.py --bank stmt.csv --month 8 --year 2025 --output ./reports
        """,
    )
    parser.add_argument("--bank",         required=True,
                        help="Path to bank statement — CSV or PDF")
    parser.add_argument("--pdf-password", type=str, default="",
                        help="Password for encrypted PDF bank statements\n"
                             "  HDFC  : first 4 letters of name (upper) + DOB DDMM  e.g. RAVI0112\n"
                             "  ICICI : first 4 letters of name + DOB DDMMYYYY       e.g. SUGA01121989\n"
                             "  SBI   : account number\n"
                             "  Axis  : DOB as DDMMYYYY                               e.g. 01121989")
    parser.add_argument("--month",        type=int, default=today.month, help="Month (1-12)")
    parser.add_argument("--year",         type=int, default=today.year,  help="Year")
    parser.add_argument("--invoices",     type=str, default=None,
                        help="Path to existing invoices xlsx (skips Gmail re-extraction)")
    parser.add_argument("--output",       type=str, default="reports",   help="Output directory")
    parser.add_argument("--all-txns",     action="store_true",
                        help="Match against all transactions (not just debits)")
    parser.add_argument("--email",        type=str, default=None, metavar="ADDRESS",
                        help="Send the reconciliation report as a PDF to this email address.")
    return parser.parse_args()


async def run(args: argparse.Namespace) -> None:
    import calendar
    period = f"{calendar.month_name[args.month]} {args.year}"

    # ── 1. Parse bank statement (CSV or PDF) ──────────────────────────────
    if not os.path.exists(args.bank):
        print(f"ERROR: Bank statement file not found: {args.bank}", file=sys.stderr)
        sys.exit(1)

    ext = os.path.splitext(args.bank)[1].lower()
    logger.info("Parsing bank statement: %s", args.bank)

    if ext == ".pdf":
        try:
            pdf_path = args.bank
            # Auto-unlock if password provided — saves a clean copy first
            if args.pdf_password:
                logger.info("Unlocking password-protected PDF ...")
                pdf_path = unlock_pdf(args.bank, password=args.pdf_password)
            transactions = parse_bank_pdf(pdf_path, password="")
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            sys.exit(1)
    elif ext == ".csv":
        transactions = parse_bank_csv(args.bank)
    else:
        print(f"ERROR: Unsupported file type '{ext}'. Please provide a .csv or .pdf file.",
              file=sys.stderr)
        sys.exit(1)

    if not transactions:
        logger.error("No transactions could be parsed from '%s'. Exiting.", args.bank)
        sys.exit(1)

    debit_count = sum(1 for t in transactions if t.is_debit)
    logger.info(
        "Bank statement: %d total rows | %d debit(s) | %d credit(s)",
        len(transactions), debit_count, len(transactions) - debit_count,
    )

    # ── 2. Load invoices ───────────────────────────────────────────────────
    if args.invoices:
        if not os.path.exists(args.invoices):
            print(f"ERROR: Invoices file not found: {args.invoices}", file=sys.stderr)
            sys.exit(1)
        invoices = _load_invoices_from_xlsx(args.invoices)
    else:
        logger.info("No --invoices file provided — re-running Gmail extraction ...")
        invoices = await _load_invoices_from_gmail(args.month, args.year)

    if not invoices:
        logger.warning("No invoices available. Cannot reconcile.")
        sys.exit(0)

    logger.info("Loaded %d invoice(s) for %s.", len(invoices), period)

    # ── 3. Reconcile ───────────────────────────────────────────────────────
    result = reconcile(
        invoices=invoices,
        transactions=transactions,
        debit_only=not args.all_txns,
    )

    # ── 4. Console summary ─────────────────────────────────────────────────
    logger.info("=" * 60)
    logger.info("RECONCILIATION SUMMARY — %s", period)
    logger.info("  Invoices total       : %d", result.total_invoices)
    logger.info("  Bank debits total    : %d", result.total_bank_debits)
    logger.info("  Matched              : %d  (%.1f%%)", len(result.matched), result.match_rate)
    logger.info("  Unmatched invoices   : %d  (INR %.2f)", len(result.unmatched_invoices),
                result.unmatched_invoice_amount)
    logger.info("  Unmatched bank debits: %d  (INR %.2f)", len(result.unmatched_bank_debits),
                result.unmatched_bank_amount)
    logger.info("=" * 60)

    # ── 5. Write Excel report ──────────────────────────────────────────────
    os.makedirs(args.output, exist_ok=True)
    filepath = write_reconciliation_report(result, period=period, output_dir=args.output)
    logger.info("Done! Reconciliation report saved to: %s", filepath)

    # ── Optional: email the report as PDF ──────────────────────────────────
    if args.email:
        from utils.pdf_report import generate_reconciliation_pdf
        from utils.email_sender import send_report_email, reconciliation_email_body
        pdf_path = generate_reconciliation_pdf(result, period_label=period, output_path="")
        send_report_email(
            to=args.email,
            subject=f"Reconciliation Report — {period}",
            body_text=reconciliation_email_body(result, period),
            pdf_paths=[pdf_path],
        )
        logger.info("Report emailed to: %s", args.email)


def main() -> None:
    args = parse_args()
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
