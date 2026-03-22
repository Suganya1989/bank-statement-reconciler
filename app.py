"""
app.py — Streamlit UI for Invoice & Bank Reconciliation
Run with:  streamlit run app.py
"""

from __future__ import annotations

import calendar
import io
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

import asyncio
import datetime as _dt
import logging
import queue
import threading

import streamlit as st

# ── Page config (must be first Streamlit call) ─────────────────────────────────
st.set_page_config(
    page_title="Invoice Reconciler",
    page_icon="🧾",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Project root on sys.path ───────────────────────────────────────────────────
ROOT = Path(__file__).parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ── CSS ────────────────────────────────────────────────────────────────────────
st.markdown("""
<style>
    .metric-card {
        background: #f8f9fa;
        border-radius: 8px;
        padding: 16px 20px;
        border-left: 4px solid #4e79a7;
        margin-bottom: 8px;
    }
    .metric-card.green  { border-left-color: #59a14f; background: #f0faf0; }
    .metric-card.yellow { border-left-color: #f28e2b; background: #fffbf0; }
    .metric-card.red    { border-left-color: #e15759; background: #fff5f5; }
    .metric-label { font-size: 12px; color: #666; margin-bottom: 2px; }
    .metric-value { font-size: 22px; font-weight: 700; color: #222; }
    .metric-sub   { font-size: 12px; color: #888; margin-top: 2px; }
    .section-title { font-size: 16px; font-weight: 600; color: #333;
                     border-bottom: 2px solid #e0e0e0; padding-bottom: 6px;
                     margin: 20px 0 12px; }
    .stAlert { border-radius: 6px; }
</style>
""", unsafe_allow_html=True)


# ══════════════════════════════════════════════════════════════════════════════
# Helpers
# ══════════════════════════════════════════════════════════════════════════════

def _available_invoice_files() -> list[str]:
    """List invoice Excel files in reports/."""
    reports = ROOT / "reports"
    if not reports.exists():
        return []
    return sorted(
        str(p.relative_to(ROOT))
        for p in reports.glob("invoices_*.xlsx")
        if not p.name.startswith("~$")
    )


def _metric(label: str, value: str, sub: str = "", colour: str = "") -> None:
    cls = f"metric-card {colour}".strip()
    st.markdown(
        f'<div class="{cls}">'
        f'<div class="metric-label">{label}</div>'
        f'<div class="metric-value">{value}</div>'
        f'{"<div class=metric-sub>" + sub + "</div>" if sub else ""}'
        f'</div>',
        unsafe_allow_html=True,
    )


@st.cache_data(show_spinner=False)
def _run_reconciliation(
    bank_bytes: bytes,
    bank_filename: str,
    invoice_path: str,
    month: int,
    year: int,
    pdf_password: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> dict:
    """
    Run the full reconciliation pipeline and return a results dict.
    Cached so re-renders don't re-run the heavy work.

    When *start_date* / *end_date* (YYYY-MM-DD strings) are provided they take
    priority over *month* / *year* for invoice filtering and the period label.
    """
    from bank_reconciler.pdf_parser import parse_bank_pdf
    from bank_reconciler.csv_parser import parse_bank_csv
    from bank_reconciler.matcher import reconcile
    from bank_reconciler.reconciliation_report import write_reconciliation_report
    from utils.pdf_report import generate_reconciliation_pdf
    import datetime

    # ── Save bank file to a temp file ──────────────────────────────────────
    suffix = Path(bank_filename).suffix.lower()
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(bank_bytes)
        tmp_path = tmp.name

    try:
        # ── Parse bank statement ───────────────────────────────────────────
        if suffix == ".pdf":
            transactions = parse_bank_pdf(tmp_path, password=pdf_password or None)
        else:
            transactions = parse_bank_csv(tmp_path)

        debits  = [t for t in transactions if t.is_debit]
        credits = [t for t in transactions if not t.is_debit]

        # ── Load invoices ──────────────────────────────────────────────────
        from reconcile import _load_invoices_from_xlsx as _load_invoices_from_excel
        all_invoices = _load_invoices_from_excel(invoice_path)

        # ── Resolve filter range ───────────────────────────────────────────
        # Priority: explicit date range > month/year > no filter
        if start_date and end_date:
            start = datetime.date.fromisoformat(start_date)
            end   = datetime.date.fromisoformat(end_date)
            period = f"{start} to {end}"
        elif month and year:
            import calendar as _cal
            last_day = _cal.monthrange(year, month)[1]
            start = datetime.date(year, month, 1)
            end   = datetime.date(year, month, last_day)
            period = f"{calendar.month_name[month]} {year}"
        else:
            start = end = None
            period = Path(invoice_path).stem.replace("invoices_", "").replace("_", " ")

        if start and end:
            invoices = [
                i for i in all_invoices
                if i.invoice_date and start <= datetime.date.fromisoformat(str(i.invoice_date)) <= end
            ]
            if not invoices:
                invoices = all_invoices   # fallback: all if filter yields nothing
        else:
            invoices = all_invoices

        # ── Match ──────────────────────────────────────────────────────────
        result = reconcile(invoices, transactions, debit_only=True)

        # ── Build period label (already set above) ─────────────────────────

        # ── Save Excel report ──────────────────────────────────────────────
        reports_dir = str(ROOT / "reports")
        os.makedirs(reports_dir, exist_ok=True)
        xlsx_path = write_reconciliation_report(result, period, reports_dir)

        # ── Save PDF report ────────────────────────────────────────────────
        pdf_path = generate_reconciliation_pdf(
            result, period,
            output_path=str(ROOT / "reports" / f"reconciliation_{period.replace(' ', '_')}.pdf"),
        )

        # ── Read both files into bytes for download ────────────────────────
        with open(xlsx_path, "rb") as f:
            xlsx_bytes = f.read()
        with open(pdf_path, "rb") as f:
            pdf_bytes = f.read()

        return {
            "ok":              True,
            "period":          period,
            "total_invoices":  result.total_invoices,
            "total_bank":      result.total_bank_debits,
            "matched":         len(result.matched),
            "match_rate":      result.match_rate,
            "unmatched_inv":   len(result.unmatched_invoices),
            "unmatched_inv_amt": result.unmatched_invoice_amount,
            "unmatched_bank":  len(result.unmatched_bank_debits),
            "unmatched_bank_amt": result.unmatched_bank_amount,
            "matched_amount":  result.matched_amount,
            "matched_rows":    [
                {
                    "date":        p.invoice.invoice_date or "",
                    "vendor":      p.invoice.vendor,
                    "inv_amount":  p.invoice.amount,
                    "bank_date":   p.transaction.date,
                    "bank_desc":   p.transaction.description,
                    "bank_debit":  p.transaction.debit,
                    "confidence":  p.confidence,
                }
                for p in result.matched
            ],
            "unmatched_inv_rows": [
                {
                    "date":    i.invoice_date or "",
                    "vendor":  i.vendor,
                    "amount":  i.amount,
                    "desc":    i.description or "",
                }
                for i in result.unmatched_invoices
            ],
            "unmatched_bank_rows": [
                {
                    "date":   t.date,
                    "desc":   t.description,
                    "debit":  t.debit,
                }
                for t in result.unmatched_bank_debits
            ],
            "xlsx_bytes":  xlsx_bytes,
            "pdf_bytes":   pdf_bytes,
            "xlsx_name":   Path(xlsx_path).name,
            "pdf_name":    Path(pdf_path).name,
            "bank_total":  sum(t.debit for t in debits),
            "bank_credits": len(credits),
            "bank_debits":  len(debits),
        }

    except Exception as exc:
        import traceback
        return {"ok": False, "error": str(exc), "trace": traceback.format_exc()}

    finally:
        os.unlink(tmp_path)


# ══════════════════════════════════════════════════════════════════════════════
# Gmail fetch pipeline
# ══════════════════════════════════════════════════════════════════════════════

class _QueueHandler(logging.Handler):
    """Logging handler that pushes formatted records into a queue."""
    def __init__(self, q: queue.Queue):
        super().__init__()
        self.q = q

    def emit(self, record: logging.LogRecord) -> None:
        self.q.put(self.format(record))


def _fetch_invoices_sync(
    since: _dt.date,
    before: _dt.date,
    period_label: str,
    output_dir: str,
    log_q: queue.Queue,
) -> dict:
    """
    Run the full Gmail → AI agent → Excel pipeline synchronously.
    All log output is forwarded to *log_q* so the UI can display it.
    Returns {"ok": True, "filepath": ..., "invoice_count": ...}
    or       {"ok": False, "error": ..., "trace": ...}.
    """
    import traceback

    # Attach a queue-based handler to the root logger for this run
    handler = _QueueHandler(log_q)
    handler.setFormatter(logging.Formatter("%(levelname)s  %(message)s"))
    root_logger = logging.getLogger()
    root_logger.addHandler(handler)

    try:
        from config.settings import settings as _settings
        from email_handler.gmail_api_connector import GmailAPIConnector
        from excel_generator.report_writer import write_report
        from invoice_processor.batch_agent import run_batch_invoice_agent
        from invoice_processor.aggregator import aggregate
        from invoice_processor.validator import validate_and_clean
        from utils.link_extractor import extract_invoice_links
        from utils.pdf_downloader import try_download_pdf

        _settings.validate()

        # ── 1. Fetch emails ────────────────────────────────────────────────
        with GmailAPIConnector() as connector:
            msg_ids = connector.search_payment_emails(
                since, before, max_results=_settings.MAX_EMAILS
            )
            if not msg_ids:
                return {"ok": False, "error": f"No payment emails found for {period_label}."}
            payment_emails = connector.fetch_and_parse(msg_ids)

        if not payment_emails:
            return {"ok": False, "error": "Emails found but none could be parsed."}

        log_q.put(f"INFO  {len(payment_emails)} emails fetched — running AI extraction…")

        # ── 2. AI extraction ───────────────────────────────────────────────
        extraction_result = asyncio.run(
            run_batch_invoice_agent(
                email_cache=payment_emails,
                month=since.month,
                year=since.year,
                period_label=period_label,
            )
        )

        if not extraction_result.invoices:
            return {"ok": False, "error": "AI agent found no invoices in the emails."}

        # ── 3. Validate & aggregate ────────────────────────────────────────
        validated = validate_and_clean(extraction_result)
        summary   = aggregate(validated, month=since.month, year=since.year)

        # ── 4. Download linked PDFs ────────────────────────────────────────
        invoice_uids = {inv.email_uid for inv in validated.invoices if inv.email_uid}
        for uid in invoice_uids:
            parsed   = payment_emails.get(uid)
            if not parsed:
                continue
            urls     = extract_invoice_links(
                html_body=parsed.get("html_body", ""),
                text_body=parsed.get("body_text", ""),
            )
            existing = {a["filename"] for a in parsed.get("attachments", [])}
            for idx, url in enumerate(urls[:3]):
                raw = try_download_pdf(url)
                if not raw:
                    continue
                fname = os.path.basename(url.split("?")[0].rstrip("/")) or f"linked_{idx+1}.pdf"
                if not fname.lower().endswith(".pdf"):
                    fname += ".pdf"
                if fname in existing:
                    fname = f"linked_{idx+1}_{fname}"
                existing.add(fname)
                pdf_text = GmailAPIConnector._pdf_to_text(raw)
                parsed.setdefault("attachments", []).append({
                    "filename": fname, "content_type": "application/pdf",
                    "text": pdf_text, "raw_bytes": raw, "source": "email_link",
                })

        # ── 5. Build PDF store & write Excel ──────────────────────────────
        pdf_store = {
            uid: [a for a in p.get("attachments", []) if a.get("raw_bytes")]
            for uid, p in payment_emails.items()
            if any(a.get("raw_bytes") for a in p.get("attachments", []))
        }

        os.makedirs(output_dir, exist_ok=True)
        filepath = write_report(
            summary,
            output_dir=output_dir,
            pdf_store=pdf_store or None,
            period_label=period_label,
            drive_urls=None,
        )

        log_q.put(f"INFO  ✓ Report written → {filepath}")
        return {
            "ok":            True,
            "filepath":      filepath,
            "invoice_count": len(validated.invoices),
            "period_label":  period_label,
        }

    except Exception as exc:
        log_q.put(f"ERROR  {exc}")
        return {"ok": False, "error": str(exc), "trace": traceback.format_exc()}

    finally:
        root_logger.removeHandler(handler)
        log_q.put(None)   # sentinel — signals completion


# ══════════════════════════════════════════════════════════════════════════════
# Sidebar
# ══════════════════════════════════════════════════════════════════════════════

with st.sidebar:
    st.image("https://img.icons8.com/color/96/bank-building.png", width=56)
    st.title("Reconciler")
    st.caption("Match invoices against bank statement")

    st.divider()

    st.subheader("📅 Period")
    period_mode = st.radio(
        "Period mode",
        ["Full Month", "Date Range"],
        horizontal=True,
        label_visibility="collapsed",
    )

    # ── Full Month ─────────────────────────────────────────────────────────
    month: int = 0
    year: int  = 0
    range_start: Optional[str] = None
    range_end:   Optional[str] = None

    if period_mode == "Full Month":
        col1, col2 = st.columns(2)
        with col1:
            month = st.selectbox(
                "Month",
                options=list(range(1, 13)),
                index=_dt.date.today().month - 1,   # current month
                format_func=lambda m: calendar.month_abbr[m],
            )
        with col2:
            _years = list(range(2023, _dt.date.today().year + 1))
            year = st.selectbox("Year", options=_years, index=len(_years) - 1)

    # ── Date Range ─────────────────────────────────────────────────────────
    else:
        import datetime as _dt
        today = _dt.date.today()
        default_start = today.replace(day=1)          # first of current month

        date_range = st.date_input(
            "Select date range",
            value=(default_start, today),
            min_value=_dt.date(2020, 1, 1),
            max_value=today,
            format="YYYY-MM-DD",
        )
        if isinstance(date_range, (list, tuple)) and len(date_range) == 2:
            range_start = str(date_range[0])
            range_end   = str(date_range[1])
            if date_range[0] > date_range[1]:
                st.error("⚠️ Start date must be before end date.")
                range_start = range_end = None
        else:
            st.caption("Pick both a start and end date.")

    st.divider()

    st.subheader("📄 Invoice Report")
    invoice_files = _available_invoice_files()
    invoice_source = st.radio(
        "Source",
        ["Choose existing", "Upload file"],
        label_visibility="collapsed",
    )

    invoice_path: Optional[str] = None
    if invoice_source == "Choose existing":
        if invoice_files:
            # Auto-select the freshly fetched file if available
            _fetched = st.session_state.get("fetched_invoice_path")
            _fetched_rel = (
                str(Path(_fetched).relative_to(ROOT))
                if _fetched and Path(_fetched).exists()
                else None
            )
            _default_idx = 0
            if _fetched_rel and _fetched_rel in invoice_files:
                _default_idx = invoice_files.index(_fetched_rel)
            chosen = st.selectbox(
                "Select report",
                invoice_files,
                index=_default_idx,
                format_func=lambda p: (
                    f"⭐ {Path(p).name}"
                    if _fetched_rel and p == _fetched_rel
                    else Path(p).name
                ),
            )
            invoice_path = str(ROOT / chosen)
        else:
            st.warning("No invoice reports found in reports/")
    else:
        up = st.file_uploader("Upload invoices Excel", type=["xlsx"], key="inv_upload")
        if up:
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx")
            tmp.write(up.read())
            tmp.close()
            invoice_path = tmp.name

    st.divider()
    st.caption(f"Reports folder: `{ROOT / 'reports'}`")


# ══════════════════════════════════════════════════════════════════════════════
# Resolve sidebar period → since / before / period_label
# ══════════════════════════════════════════════════════════════════════════════

def _resolve_period_from_sidebar() -> tuple[_dt.date, _dt.date, str] | None:
    """Return (since, before_exclusive, label) from the current sidebar state."""
    if period_mode == "Date Range":
        if not (range_start and range_end):
            return None
        since         = _dt.date.fromisoformat(range_start)
        end_inclusive = _dt.date.fromisoformat(range_end)
        before        = end_inclusive + _dt.timedelta(days=1)
        label         = f"{since} to {end_inclusive}"
    else:
        import calendar as _cal
        since  = _dt.date(year, month, 1)
        before = (
            _dt.date(year + 1, 1, 1) if month == 12
            else _dt.date(year, month + 1, 1)
        )
        label = f"{_cal.month_name[month]} {year}"
    return since, before, label


period_info = _resolve_period_from_sidebar()

# ══════════════════════════════════════════════════════════════════════════════
# Main area
# ══════════════════════════════════════════════════════════════════════════════

st.title("🧾 Invoice Reconciler")
st.caption("Step 1 — pull invoices straight from Gmail.  Step 2 — reconcile against your bank statement.")

# ══════════════════════════════════════════════════════════════════════════════
# STEP 1 — Fetch invoices from Gmail
# ══════════════════════════════════════════════════════════════════════════════

st.markdown('<div class="section-title">1 · Fetch Invoices from Gmail</div>', unsafe_allow_html=True)

if period_info is None:
    st.warning("⚠️ Pick a valid date range in the sidebar to enable fetching.")
else:
    _since, _before, _label = period_info
    st.info(f"📅 Will fetch emails from **{_since}** to **{_before - _dt.timedelta(days=1)}**  ({_label})", icon="📬")

fetch_btn = st.button(
    "📬  Fetch Invoices from Gmail",
    disabled=period_info is None,
    type="primary",
    use_container_width=True,
    key="fetch_btn",
)

if fetch_btn and period_info is not None:
    _since, _before, _label = period_info
    _output_dir = str(ROOT / "reports")

    log_q: queue.Queue = queue.Queue()
    log_lines: list[str] = []

    # Run pipeline in a background thread so we can drain the log queue
    result_holder: list[dict] = []
    def _worker():
        result_holder.append(
            _fetch_invoices_sync(_since, _before, _label, _output_dir, log_q)
        )

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()

    with st.status(f"Fetching invoices for **{_label}**…", expanded=True) as status:
        while True:
            try:
                msg = log_q.get(timeout=0.2)
                if msg is None:      # sentinel
                    break
                log_lines.append(msg)
                level = msg.split()[0] if msg else ""
                if "ERROR" in level:
                    st.error(msg)
                elif "WARNING" in level:
                    st.warning(msg)
                else:
                    st.write(msg)
            except queue.Empty:
                if not thread.is_alive():
                    break

        thread.join()
        fetch_result = result_holder[0] if result_holder else {"ok": False, "error": "Thread error"}

        if fetch_result.get("ok"):
            status.update(
                label=f"✅ Done — {fetch_result['invoice_count']} invoice(s) extracted for {_label}",
                state="complete",
            )
            st.session_state["fetched_invoice_path"]  = fetch_result["filepath"]
            st.session_state["fetched_invoice_label"] = _label
        else:
            status.update(label="❌ Fetch failed", state="error")

    if not fetch_result.get("ok"):
        st.error(f"❌ {fetch_result['error']}")
        with st.expander("Stack trace"):
            st.code(fetch_result.get("trace", ""))

# Show download for the last fetched file (persists across reruns)
if st.session_state.get("fetched_invoice_path"):
    fetched_path  = st.session_state["fetched_invoice_path"]
    fetched_label = st.session_state.get("fetched_invoice_label", "")
    if Path(fetched_path).exists():
        with open(fetched_path, "rb") as _f:
            _xlsx_bytes = _f.read()
        dl_col, info_col = st.columns([1, 2])
        with dl_col:
            st.download_button(
                label="⬇️  Download Invoice Excel",
                data=_xlsx_bytes,
                file_name=Path(fetched_path).name,
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
            )
        with info_col:
            st.success(
                f"**{Path(fetched_path).name}** saved to `reports/` "
                f"and pre-selected below for reconciliation.",
                icon="✅",
            )

st.divider()

# ══════════════════════════════════════════════════════════════════════════════
# STEP 2 — Bank reconciliation
# ══════════════════════════════════════════════════════════════════════════════

st.markdown('<div class="section-title">2 · Upload Bank Statement</div>', unsafe_allow_html=True)

upload_col, hint_col = st.columns([2, 1])
with upload_col:
    bank_file = st.file_uploader(
        "Drop your bank statement here",
        type=["csv", "pdf"],
        help="Supported: HDFC / ICICI / SBI / Axis / Kotak / Equitas CSV  •  Any image or text bank PDF",
        label_visibility="collapsed",
    )

with hint_col:
    st.info(
        "**Supported formats**\n\n"
        "🗂 **CSV** — HDFC, ICICI, SBI, Axis, Kotak, Equitas\n\n"
        "📄 **PDF** — text or scanned (Vision AI used for scanned)",
        icon="ℹ️",
    )

pdf_password = ""
if bank_file and bank_file.name.lower().endswith(".pdf"):
    pdf_password = st.text_input(
        "PDF password (leave blank if none)",
        type="password",
        placeholder="Enter password if the PDF is protected",
    )

# ── Run button ─────────────────────────────────────────────────────────────────
st.markdown('<div class="section-title">3 · Run Reconciliation</div>', unsafe_allow_html=True)

run_ready = bank_file is not None and invoice_path is not None
if not run_ready:
    missing = []
    if bank_file is None:
        missing.append("bank statement")
    if invoice_path is None:
        missing.append("invoice report")
    st.warning(f"⚠️ Please provide: {' and '.join(missing)}")

run_btn = st.button(
    "▶  Run Reconciliation",
    disabled=not run_ready,
    type="primary",
    use_container_width=True,
)

# ── Results ────────────────────────────────────────────────────────────────────
if run_btn and run_ready:
    with st.spinner("Parsing bank statement and matching invoices…"):
        bank_bytes = bank_file.read()
        result = _run_reconciliation(
            bank_bytes   = bank_bytes,
            bank_filename= bank_file.name,
            invoice_path = invoice_path,
            month        = month,
            year         = year,
            pdf_password = pdf_password,
            start_date   = range_start,
            end_date     = range_end,
        )

    if not result.get("ok"):
        st.error(f"❌ Reconciliation failed: {result['error']}")
        with st.expander("Stack trace"):
            st.code(result.get("trace", ""))
        st.stop()

    # Cache result in session state so it survives rerenders
    st.session_state["result"] = result

# Pull from session state (persists after button press)
result = st.session_state.get("result")

if result and result.get("ok"):
    st.markdown('<div class="section-title">3 · Results — ' + result["period"] + '</div>',
                unsafe_allow_html=True)

    # ── Scorecard ──────────────────────────────────────────────────────────
    c1, c2, c3, c4, c5 = st.columns(5)
    with c1:
        _metric("Total Invoices",    str(result["total_invoices"]))
    with c2:
        _metric("Bank Debits",       str(result["bank_debits"]),
                f"₹{result['bank_total']:,.2f} total")
    with c3:
        _metric("Matched",
                f"{result['matched']}  ({result['match_rate']:.1f}%)",
                f"₹{result['matched_amount']:,.2f}",
                colour="green")
    with c4:
        _metric("Unmatched Invoices",
                str(result["unmatched_inv"]),
                f"₹{result['unmatched_inv_amt']:,.2f}",
                colour="yellow")
    with c5:
        _metric("Unmatched Bank Debits",
                str(result["unmatched_bank"]),
                f"₹{result['unmatched_bank_amt']:,.2f}",
                colour="red")

    st.divider()

    # ── Downloads ──────────────────────────────────────────────────────────
    dl1, dl2, _ = st.columns([1, 1, 2])
    with dl1:
        st.download_button(
            label="⬇️  Download Excel Report",
            data=result["xlsx_bytes"],
            file_name=result["xlsx_name"],
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
        )
    with dl2:
        st.download_button(
            label="⬇️  Download PDF Report",
            data=result["pdf_bytes"],
            file_name=result["pdf_name"],
            mime="application/pdf",
            use_container_width=True,
        )

    st.divider()

    # ── Tabs: Matched / Unmatched Invoices / Unmatched Bank ────────────────
    tab_matched, tab_unmatched_inv, tab_unmatched_bank = st.tabs([
        f"✅ Matched ({result['matched']})",
        f"⚠️ Unmatched Invoices ({result['unmatched_inv']})",
        f"❓ Unmatched Bank Debits ({result['unmatched_bank']})",
    ])

    import pandas as pd

    with tab_matched:
        if result["matched_rows"]:
            df = pd.DataFrame(result["matched_rows"])
            df.columns = ["Invoice Date", "Vendor", "Invoice Amt (₹)",
                          "Bank Date", "Bank Description", "Bank Debit (₹)", "Confidence"]

            # Colour-code confidence
            def _conf_colour(val):
                colours = {"HIGH": "background-color:#e6f4ea",
                           "MEDIUM": "background-color:#fff8e1",
                           "LOW": "background-color:#fdecea"}
                return colours.get(val, "")

            st.dataframe(
                df.style
                  .applymap(_conf_colour, subset=["Confidence"])
                  .format({"Invoice Amt (₹)": "{:,.2f}", "Bank Debit (₹)": "{:,.2f}"}),
                use_container_width=True,
                height=min(40 + 36 * len(df), 500),
            )
        else:
            st.info("No matched pairs.")

    with tab_unmatched_inv:
        if result["unmatched_inv_rows"]:
            df = pd.DataFrame(result["unmatched_inv_rows"])
            df.columns = ["Date", "Vendor", "Amount (₹)", "Description"]
            st.dataframe(
                df.style.format({"Amount (₹)": "{:,.2f}"}),
                use_container_width=True,
                height=min(40 + 36 * len(df), 500),
            )
            st.caption(
                f"Total unmatched: ₹{result['unmatched_inv_amt']:,.2f} across {result['unmatched_inv']} invoices"
            )
        else:
            st.success("All invoices matched! 🎉")

    with tab_unmatched_bank:
        if result["unmatched_bank_rows"]:
            df = pd.DataFrame(result["unmatched_bank_rows"])
            df.columns = ["Date", "Description", "Debit (₹)"]
            st.dataframe(
                df.style.format({"Debit (₹)": "{:,.2f}"}),
                use_container_width=True,
                height=min(40 + 36 * len(df), 500),
            )
            st.caption(
                f"Total unmatched bank debits: ₹{result['unmatched_bank_amt']:,.2f}"
            )
        else:
            st.success("All bank debits matched! 🎉")
