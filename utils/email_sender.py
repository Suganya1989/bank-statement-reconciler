"""
email_sender.py
───────────────
Send a report email via Gmail SMTP with a PDF attachment.

Uses the same GMAIL_USER / GMAIL_APP_PASSWORD from .env — no extra setup.
"""

from __future__ import annotations

import os
import smtplib
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import List, Optional

from config.settings import settings
from utils.logger import get_logger

logger = get_logger(__name__)


def send_report_email(
    to: str | List[str],
    subject: str,
    body_text: str,
    pdf_paths: List[str],
    cc: Optional[List[str]] = None,
) -> None:
    """
    Send an email with one or more PDF attachments via Gmail SMTP.

    Args:
        to:         Recipient address(es)
        subject:    Email subject
        body_text:  Plain-text body
        pdf_paths:  List of PDF file paths to attach
        cc:         Optional CC list
    """
    if isinstance(to, str):
        to = [to]

    msg = MIMEMultipart()
    msg["From"]    = settings.GMAIL_USER
    msg["To"]      = ", ".join(to)
    msg["Subject"] = subject
    if cc:
        msg["Cc"] = ", ".join(cc)

    # ── Body ───────────────────────────────────────────────────────────────
    msg.attach(MIMEText(body_text, "plain", "utf-8"))

    # ── PDF attachments ────────────────────────────────────────────────────
    for pdf_path in pdf_paths:
        if not os.path.exists(pdf_path):
            logger.warning("PDF not found, skipping attachment: %s", pdf_path)
            continue
        filename = os.path.basename(pdf_path)
        with open(pdf_path, "rb") as f:
            part = MIMEApplication(f.read(), _subtype="pdf")
        part.add_header("Content-Disposition", "attachment", filename=filename)
        msg.attach(part)
        logger.info("Attaching: %s (%d KB)", filename, os.path.getsize(pdf_path) // 1024)

    # ── Send ───────────────────────────────────────────────────────────────
    all_recipients = to + (cc or [])
    logger.info("Sending email to: %s", ", ".join(all_recipients))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(settings.GMAIL_USER, settings.GMAIL_APP_PASSWORD)
        smtp.sendmail(settings.GMAIL_USER, all_recipients, msg.as_bytes())

    logger.info("Email sent successfully.")


# ── Body builders ──────────────────────────────────────────────────────────────

def invoice_email_body(summary: dict, period_label: str) -> str:
    lines = [
        f"Invoice Report — {period_label}",
        "=" * 45,
        "",
        f"  Total invoices : {len(summary['invoices'])}",
        f"  Unique vendors : {len(summary['by_vendor'])}",
        "",
        "Monthly Totals:",
    ]
    for currency, total in summary["monthly_totals"].items():
        count = sum(1 for i in summary["invoices"] if i.currency == currency)
        lines.append(f"  {currency}  {total:,.2f}  ({count} invoices)")
    lines += ["", "Top vendors:"]
    for vendor, currencies in sorted(
        summary["by_vendor"].items(),
        key=lambda x: sum(x[1].values()), reverse=True
    )[:10]:
        total = sum(currencies.values())
        lines.append(f"  {vendor[:40]:<40}  {list(currencies.keys())[0]}  {total:,.2f}")
    lines += ["", "Please find the full invoice report attached as a PDF.", "", "— Invoice Extractor"]
    return "\n".join(lines)


def reconciliation_email_body(result, period_label: str) -> str:
    lines = [
        f"Bank Reconciliation Report — {period_label}",
        "=" * 45,
        "",
        f"  Invoices total       : {result.total_invoices}",
        f"  Bank debits total    : {result.total_bank_debits}",
        f"  Matched              : {len(result.matched)}  ({result.match_rate:.1f}%)",
        f"  Unmatched invoices   : {len(result.unmatched_invoices)}  (INR {result.unmatched_invoice_amount:,.2f})",
        f"  Unmatched bank debits: {len(result.unmatched_bank_debits)}  (INR {result.unmatched_bank_amount:,.2f})",
        f"  Matched amount       : INR {result.matched_amount:,.2f}",
        "",
        "Matched Invoices:",
    ]
    for pair in result.matched[:15]:
        lines.append(
            f"  {pair.invoice.invoice_date or '':12}  "
            f"{pair.invoice.vendor[:35]:<35}  "
            f"INR {pair.invoice.amount:>10,.2f}  [{pair.confidence}]"
        )
    if len(result.matched) > 15:
        lines.append(f"  ... and {len(result.matched) - 15} more (see attached PDF)")
    lines += ["", "Please find the full reconciliation report attached.", "", "— Invoice Extractor"]
    return "\n".join(lines)
