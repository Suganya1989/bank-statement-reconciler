"""
pdf_report.py
─────────────
Generate a clean PDF summary report from invoice or reconciliation data.
Uses fpdf2 (pure Python, no native deps).

Exports:
    generate_invoice_pdf(summary, period_label, output_path) -> str
    generate_reconciliation_pdf(result, period_label, output_path) -> str
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

from fpdf import FPDF, XPos, YPos

from utils.logger import get_logger

logger = get_logger(__name__)

# ── Palette ────────────────────────────────────────────────────────────────────
_HDR_R, _HDR_G, _HDR_B       = 47,  79,  127   # dark blue
_SUB_R, _SUB_G, _SUB_B       = 217, 225, 242   # light blue
_GREEN_R, _GREEN_G, _GREEN_B  = 112, 173,  71
_YELLOW_R, _YELLOW_G, _YELLOW_B = 255, 192,   0
_RED_R,   _RED_G,   _RED_B   = 255,  99,  71
_WHITE                        = (255, 255, 255)


def _s(text: str) -> str:
    """Sanitise text to latin-1 safe characters for Helvetica."""
    return text.encode("latin-1", errors="replace").decode("latin-1")


class _PDF(FPDF):
    """Custom FPDF subclass with shared header/footer helpers."""

    def __init__(self, title: str, period: str):
        super().__init__(orientation="L", unit="mm", format="A4")
        self._title  = title
        self._period = period
        self.set_auto_page_break(auto=True, margin=12)
        self.add_page()
        self._draw_title()

    def _draw_title(self):
        self.set_fill_color(_HDR_R, _HDR_G, _HDR_B)
        self.set_text_color(*_WHITE)
        self.set_font("Helvetica", "B", 16)
        self.cell(0, 12, self._title, new_x=XPos.LMARGIN, new_y=YPos.NEXT, fill=True, align="C")
        self.set_font("Helvetica", "", 11)
        self.set_text_color(80, 80, 80)
        self.cell(0, 7, self._period, new_x=XPos.LMARGIN, new_y=YPos.NEXT, align="C")
        self.ln(4)

    def section_header(self, text: str):
        self.set_fill_color(_HDR_R, _HDR_G, _HDR_B)
        self.set_text_color(*_WHITE)
        self.set_font("Helvetica", "B", 11)
        self.cell(0, 8, _s(f"  {text}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT, fill=True)
        self.set_text_color(0, 0, 0)
        self.ln(1)

    def table_header(self, cols: list[tuple[str, float]]):
        self.set_fill_color(_HDR_R, _HDR_G, _HDR_B)
        self.set_text_color(*_WHITE)
        self.set_font("Helvetica", "B", 9)
        for label, w in cols:
            self.cell(w, 7, _s(label), border=1, fill=True, align="C")
        self.ln()
        self.set_text_color(0, 0, 0)

    def table_row(self, values: list[tuple[str, float]], fill: tuple = None, align_map: dict = None):
        self.set_font("Helvetica", "", 8)
        if fill:
            self.set_fill_color(*fill)
        for i, (text, w) in enumerate(values):
            align = (align_map or {}).get(i, "L")
            self.cell(w, 6, _s(str(text)[:55]), border=1, fill=bool(fill), align=align)
        self.ln()
        if fill:
            self.set_fill_color(255, 255, 255)

    def kv_row(self, label: str, value: str, fill: tuple = None):
        self.set_font("Helvetica", "B", 10)
        if fill:
            self.set_fill_color(*fill)
        self.cell(90, 7, _s(f"  {label}"), border=1, fill=bool(fill))
        self.set_font("Helvetica", "", 10)
        self.cell(80, 7, _s(f"  {value}"), border=1, fill=bool(fill))
        self.ln()
        if fill:
            self.set_fill_color(255, 255, 255)


# ── Invoice PDF ────────────────────────────────────────────────────────────────

def generate_invoice_pdf(
    summary: Dict[str, Any],
    period_label: str,
    output_path: str = "",
) -> str:
    """
    Generate a PDF invoice summary from aggregator output.

    Args:
        summary:      Output of invoice_processor.aggregator.aggregate()
        period_label: e.g. "October 2025"
        output_path:  Where to save; defaults to cwd/invoices_{period}.pdf
    """
    if not output_path:
        safe = period_label.replace(" ", "_")
        output_path = os.path.join(os.getcwd(), f"invoices_{safe}.pdf")

    pdf = _PDF(f"Invoice Report", period_label)

    # ── Summary block ──────────────────────────────────────────────────────
    pdf.section_header("Monthly Summary")
    pdf.kv_row("Total Invoices",  str(len(summary["invoices"])))
    pdf.kv_row("Unique Vendors",  str(len(summary["by_vendor"])))
    for currency, total in summary["monthly_totals"].items():
        count = sum(1 for i in summary["invoices"] if i.currency == currency)
        pdf.kv_row(f"Total Spend ({currency})", f"{total:,.2f}  ({count} invoices)",
                   fill=(_SUB_R, _SUB_G, _SUB_B))
    pdf.ln(4)

    # ── Invoice detail table ───────────────────────────────────────────────
    pdf.section_header("Invoice Detail")
    cols = [
        ("Date",        28), ("Vendor",        70), ("Invoice #",    35),
        ("Amount",      24), ("Currency",      18), ("Description",  95),
    ]
    pdf.table_header(cols)

    for inv in summary["invoices"]:
        pdf.table_row([
            (inv.invoice_date or "",    28),
            (inv.vendor[:40],            70),
            (inv.invoice_number or "",  35),
            (f"{inv.amount:,.2f}",       24),
            (inv.currency,               18),
            (inv.description or "",      95),
        ], align_map={3: "R"})

    # ── By Vendor table ────────────────────────────────────────────────────
    pdf.add_page()
    pdf.section_header("Spend by Vendor")
    vcols = [("Vendor", 120), ("Currency", 25), ("Total Spend", 35), ("# Invoices", 30)]
    pdf.table_header(vcols)

    for vendor, currencies in sorted(summary["by_vendor"].items()):
        for currency, total in currencies.items():
            count = sum(1 for i in summary["invoices"]
                        if i.vendor == vendor and i.currency == currency)
            pdf.table_row([
                (vendor[:60], 120), (currency, 25),
                (f"{total:,.2f}", 35), (str(count), 30),
            ], align_map={2: "R", 3: "C"})

    pdf.output(output_path)
    logger.info("Invoice PDF saved -> %s", output_path)
    return output_path


# ── Reconciliation PDF ─────────────────────────────────────────────────────────

def generate_reconciliation_pdf(
    result,                    # ReconciliationResult
    period_label: str,
    output_path: str = "",
) -> str:
    """
    Generate a PDF reconciliation report.

    Args:
        result:       bank_reconciler.matcher.ReconciliationResult
        period_label: e.g. "October 2025"
        output_path:  Where to save
    """
    if not output_path:
        safe = period_label.replace(" ", "_")
        output_path = os.path.join(os.getcwd(), f"reconciliation_{safe}.pdf")

    pdf = _PDF("Bank Reconciliation Report", period_label)

    # ── Scorecard ──────────────────────────────────────────────────────────
    pdf.section_header("Summary")
    pdf.kv_row("Total Invoices",           str(result.total_invoices))
    pdf.kv_row("Total Bank Debits",        str(result.total_bank_debits))
    pdf.kv_row("Matched Pairs",            f"{len(result.matched)}  ({result.match_rate:.1f}%)",
               fill=(_GREEN_R, _GREEN_G, _GREEN_B))
    pdf.kv_row("Unmatched Invoices",       f"{len(result.unmatched_invoices)}  (INR {result.unmatched_invoice_amount:,.2f})",
               fill=(_YELLOW_R, _YELLOW_G, _YELLOW_B))
    pdf.kv_row("Unmatched Bank Debits",    f"{len(result.unmatched_bank_debits)}  (INR {result.unmatched_bank_amount:,.2f})",
               fill=(_RED_R, _RED_G, _RED_B))
    pdf.kv_row("Matched Amount (INR)",     f"{result.matched_amount:,.2f}")
    pdf.ln(5)

    # ── Matched table ──────────────────────────────────────────────────────
    pdf.section_header(f"Matched ({len(result.matched)})")
    mcols = [
        ("Inv Date", 24), ("Vendor", 60), ("Inv Amt", 22),
        ("Bank Date", 24), ("Bank Description", 80), ("Bank Debit", 22),
        ("Confidence", 22),
    ]
    pdf.table_header(mcols)

    conf_fills = {
        "HIGH":   (_GREEN_R,  _GREEN_G,  _GREEN_B),
        "MEDIUM": (_YELLOW_R, _YELLOW_G, _YELLOW_B),
        "LOW":    (_RED_R,    _RED_G,    _RED_B),
    }
    for pair in result.matched:
        fill = conf_fills.get(pair.confidence)
        pdf.table_row([
            (pair.invoice.invoice_date or "",      24),
            (pair.invoice.vendor[:35],              60),
            (f"{pair.invoice.amount:,.2f}",         22),
            (pair.transaction.date,                 24),
            (pair.transaction.description[:45],     80),
            (f"{pair.transaction.debit:,.2f}",      22),
            (pair.confidence,                       22),
        ], fill=fill, align_map={2: "R", 5: "R", 6: "C"})

    # ── Unmatched invoices ─────────────────────────────────────────────────
    if result.unmatched_invoices:
        pdf.add_page()
        pdf.section_header(f"Unmatched Invoices ({len(result.unmatched_invoices)}) - no bank debit found")
        ucols = [("Date", 24), ("Vendor", 80), ("Amount", 24), ("Description", 142)]
        pdf.table_header(ucols)
        for inv in result.unmatched_invoices:
            pdf.table_row([
                (inv.invoice_date or "",  24),
                (inv.vendor[:45],         80),
                (f"{inv.amount:,.2f}",    24),
                (inv.description or "",  142),
            ], fill=(_YELLOW_R, _YELLOW_G, _YELLOW_B), align_map={2: "R"})

    # ── Unmatched bank debits ──────────────────────────────────────────────
    if result.unmatched_bank_debits:
        pdf.add_page()
        pdf.section_header(f"Unmatched Bank Debits ({len(result.unmatched_bank_debits)}) - no invoice found")
        bcols = [("Date", 28), ("Description", 180), ("Debit Amount", 30), ("Ref #", 32)]
        pdf.table_header(bcols)
        for txn in result.unmatched_bank_debits:
            pdf.table_row([
                (txn.date,                 28),
                (txn.description[:90],    180),
                (f"{txn.debit:,.2f}",      30),
                (txn.ref_number or "",     32),
            ], fill=(_RED_R, _RED_G, _RED_B), align_map={2: "R"})

    pdf.output(output_path)
    logger.info("Reconciliation PDF saved -> %s", output_path)
    return output_path
