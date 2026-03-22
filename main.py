"""
main.py
───────
CLI entry point for the invoice extraction pipeline.

Usage examples
──────────────
  # Full current month (default)
  python main.py

  # Specific full month
  python main.py --month 3 --year 2025

  # Explicit date range (any span, e.g. 15 days)
  python main.py --start-date 2025-03-01 --end-date 2025-03-15

  # Last N days from today
  python main.py --days 15

  # With custom output directory
  python main.py --days 15 --output ./reports
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import os
import sys

from config.settings import settings
from email_handler.gmail_api_connector import GmailAPIConnector
from excel_generator.report_writer import write_report
from invoice_processor.batch_agent import run_batch_invoice_agent
from invoice_processor.aggregator import aggregate
from invoice_processor.validator import validate_and_clean
from utils.drive_uploader import DriveUploader
from utils.link_extractor import extract_invoice_links
from utils.pdf_downloader import try_download_pdf
from utils.logger import get_logger

logger = get_logger(__name__)


# ── Argument parsing ───────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    today = datetime.date.today()
    parser = argparse.ArgumentParser(
        description="Extract invoices from Gmail and export to Excel.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Date selection (mutually exclusive — pick one mode):
  --month / --year          Full calendar month          (default: current month)
  --start-date / --end-date Explicit date range          (YYYY-MM-DD, end is inclusive)
  --days N                  Last N days from today
        """,
    )

    # ── Full-month mode ────────────────────────────────────────────────────
    parser.add_argument(
        "--month", type=int, default=None,
        help=f"Month to process (1-12). Default: {today.month}",
    )
    parser.add_argument(
        "--year", type=int, default=None,
        help=f"Year to process. Default: {today.year}",
    )

    # ── Date-range mode ────────────────────────────────────────────────────
    parser.add_argument(
        "--start-date", type=str, default=None,
        metavar="YYYY-MM-DD",
        help="Start date of the range (inclusive).",
    )
    parser.add_argument(
        "--end-date", type=str, default=None,
        metavar="YYYY-MM-DD",
        help="End date of the range (inclusive). Defaults to today.",
    )

    # ── Last-N-days mode ───────────────────────────────────────────────────
    parser.add_argument(
        "--days", type=int, default=None,
        metavar="N",
        help="Process the last N days (counting today). E.g. --days 15",
    )

    # ── Output ─────────────────────────────────────────────────────────────
    parser.add_argument(
        "--output", type=str, default=".",
        help="Output directory for the Excel report. Default: current directory",
    )
    parser.add_argument(
        "--email", type=str, default=None, metavar="ADDRESS",
        help="Send the report as a PDF to this email address after generation.",
    )

    return parser.parse_args()


def _resolve_dates(args: argparse.Namespace) -> tuple[datetime.date, datetime.date, str]:
    """
    Return (since, before_exclusive, period_label) based on the CLI flags.

    *before_exclusive* follows IMAP BEFORE semantics — i.e. the day AFTER
    the last day you want included.
    """
    today = datetime.date.today()

    modes = [
        args.days is not None,
        args.start_date is not None,
        args.month is not None or args.year is not None,
    ]
    if sum(modes) > 1:
        print(
            "ERROR: --days, --start-date/--end-date, and --month/--year "
            "are mutually exclusive. Use only one.",
            file=sys.stderr,
        )
        sys.exit(1)

    # ── --days N ───────────────────────────────────────────────────────────
    if args.days is not None:
        if args.days < 1:
            print("ERROR: --days must be at least 1.", file=sys.stderr)
            sys.exit(1)
        since = today - datetime.timedelta(days=args.days - 1)
        before = today + datetime.timedelta(days=1)  # exclusive
        label = f"{since} to {today} (last {args.days} days)"
        return since, before, label

    # ── --start-date / --end-date ──────────────────────────────────────────
    if args.start_date is not None:
        try:
            since = datetime.date.fromisoformat(args.start_date)
        except ValueError:
            print(f"ERROR: --start-date '{args.start_date}' is not a valid YYYY-MM-DD date.", file=sys.stderr)
            sys.exit(1)
        if args.end_date:
            try:
                end_inclusive = datetime.date.fromisoformat(args.end_date)
            except ValueError:
                print(f"ERROR: --end-date '{args.end_date}' is not a valid YYYY-MM-DD date.", file=sys.stderr)
                sys.exit(1)
        else:
            end_inclusive = today
        if since > end_inclusive:
            print("ERROR: --start-date must be on or before --end-date.", file=sys.stderr)
            sys.exit(1)
        before = end_inclusive + datetime.timedelta(days=1)  # exclusive
        label = f"{since} to {end_inclusive}"
        return since, before, label

    # ── --month / --year  (default) ────────────────────────────────────────
    import calendar
    month = args.month if args.month is not None else today.month
    year  = args.year  if args.year  is not None else today.year
    if not (1 <= month <= 12):
        print("ERROR: --month must be between 1 and 12.", file=sys.stderr)
        sys.exit(1)
    since = datetime.date(year, month, 1)
    if month == 12:
        before = datetime.date(year + 1, 1, 1)
    else:
        before = datetime.date(year, month + 1, 1)
    label = f"{calendar.month_name[month]} {year}"
    return since, before, label


# ── Main pipeline ──────────────────────────────────────────────────────────────

async def run(
    since: datetime.date,
    before: datetime.date,
    period_label: str,
    output_dir: str,
) -> None:
    # ── 0. Validate config ─────────────────────────────────────────────────
    settings.validate()

    logger.info("=" * 60)
    logger.info("Invoice Extractor  |  %s", period_label)
    logger.info("=" * 60)

    # ── 1. Fetch emails from Gmail API ─────────────────────────────────────
    with GmailAPIConnector() as connector:
        msg_ids = connector.search_payment_emails(
            since, before, max_results=settings.MAX_EMAILS
        )
        if not msg_ids:
            logger.warning("No payment emails found for %s. Exiting.", period_label)
            return

        payment_emails = connector.fetch_and_parse(msg_ids)

    if not payment_emails:
        logger.warning("No payment emails could be parsed for %s. Exiting.", period_label)
        return

    logger.info(
        "%d payment-related emails fetched — handing off to AI agent …",
        len(payment_emails),
    )

    # ── 3. Run the batch invoice agent (token-efficient) ───────────────────
    extraction_result = await run_batch_invoice_agent(
        email_cache=payment_emails,
        month=since.month,
        year=since.year,
        period_label=period_label,
    )

    if not extraction_result.invoices:
        logger.warning("Agent found no invoices in the emails. Nothing to report.")
        return

    # ── 4. Validate & clean ────────────────────────────────────────────────
    validated = validate_and_clean(extraction_result)

    # ── 5. Aggregate ───────────────────────────────────────────────────────
    summary = aggregate(validated, month=since.month, year=since.year)

    # ── 6. Print console summary ───────────────────────────────────────────
    logger.info("-" * 60)
    logger.info("TOTALS for %s:", period_label)
    for currency, total in summary["monthly_totals"].items():
        logger.info("  %s  %.2f  (%d invoices)", currency, total,
                    sum(1 for i in summary["invoices"] if i.currency == currency))
    if validated.notes:
        logger.info("NOTES: %s", validated.notes)
    logger.info("-" * 60)

    # ── 7. Fetch linked PDFs from invoice emails only ──────────────────────
    invoice_uids = {inv.email_uid for inv in validated.invoices if inv.email_uid}
    logger.info(
        "Scanning %d invoice email(s) for downloadable PDF links …", len(invoice_uids)
    )
    linked_count  = 0
    url_attempted = 0
    for uid in invoice_uids:
        parsed = payment_emails.get(uid)
        if not parsed:
            continue
        html_body = parsed.get("html_body", "")
        text_body = parsed.get("body_text", "")
        existing  = {a["filename"] for a in parsed.get("attachments", [])}
        urls      = extract_invoice_links(html_body=html_body, text_body=text_body)
        if not urls:
            continue
        logger.info(
            "  uid=%-4s | %d candidate link(s) — %s",
            uid, len(urls), parsed.get("subject", "")[:55],
        )
        for idx, url in enumerate(urls[:3]):        # max 3 links per email
            url_attempted += 1
            logger.debug("    Trying: %s", url[:100])
            raw = try_download_pdf(url)
            if not raw:
                continue
            url_path = url.split("?")[0].rstrip("/")
            fname = os.path.basename(url_path) or f"linked_{idx + 1}.pdf"
            if not fname.lower().endswith(".pdf"):
                fname += ".pdf"
            if fname in existing:
                fname = f"linked_{idx + 1}_{fname}"
            existing.add(fname)
            pdf_text = GmailAPIConnector._pdf_to_text(raw)
            parsed.setdefault("attachments", []).append({
                "filename":     fname,
                "content_type": "application/pdf",
                "text":         pdf_text,
                "raw_bytes":    raw,
                "source":       "email_link",
            })
            linked_count += 1
            logger.info(
                "    ✓ Downloaded: '%s' (%d KB)", fname, len(raw) // 1024,
            )
    logger.info(
        "Link scan complete — %d URL(s) tried, %d PDF(s) downloaded.",
        url_attempted, linked_count,
    )

    # ── 8. Build PDF store (uid → list of attachment dicts with raw bytes) ──
    pdf_store: dict = {
        uid: [
            att for att in parsed.get("attachments", [])
            if att.get("raw_bytes")
        ]
        for uid, parsed in payment_emails.items()
        if any(att.get("raw_bytes") for att in parsed.get("attachments", []))
    }

    # ── 9. Export to Excel (save first — before any optional Drive upload) ──
    filepath = write_report(
        summary,
        output_dir=output_dir,
        pdf_store=pdf_store or None,
        period_label=period_label,
        drive_urls=None,
    )
    logger.info("Report saved to: %s", filepath)

    # ── 10. Upload PDFs to Google Drive (optional — skipped on any error) ──
    drive_urls: dict = {}
    if settings.OAUTH_CLIENT_ID and settings.OAUTH_REFRESH_TOKEN and pdf_store:
        try:
            uploader   = DriveUploader()
            drive_urls = uploader.upload_all(pdf_store, period_label=period_label)
            if drive_urls:
                # Re-save report with Drive links enriched
                filepath = write_report(
                    summary,
                    output_dir=output_dir,
                    pdf_store=pdf_store or None,
                    period_label=period_label,
                    drive_urls=drive_urls,
                )
                logger.info("Report updated with Drive links -> %s", filepath)
        except Exception as exc:
            logger.warning(
                "Google Drive upload skipped — report already saved without Drive links. (%s)", exc
            )

    logger.info("Done! Report saved to: %s", filepath)

    # ── Optional: email the report as PDF ──────────────────────────────────
    if args.email if hasattr(args, "email") else False:
        from utils.pdf_report import generate_invoice_pdf
        from utils.email_sender import send_report_email, invoice_email_body
        pdf_path = generate_invoice_pdf(summary, period_label=period_label, output_path="")
        send_report_email(
            to=args.email,
            subject=f"Invoice Report — {period_label}",
            body_text=invoice_email_body(summary, period_label),
            pdf_paths=[pdf_path],
        )
        logger.info("Report emailed to: %s", args.email)


def main() -> None:
    args = parse_args()
    since, before, period_label = _resolve_dates(args)
    asyncio.run(run(since=since, before=before, period_label=period_label, output_dir=args.output))


if __name__ == "__main__":
    main()
