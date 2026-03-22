"""
batch_agent.py
──────────────
Token-efficient invoice extraction using batched prompts.

Instead of a tool-calling agent loop (which snowballs the conversation
history on every tool call), this module sends emails in batches of N
to the LLM and gets a structured ExtractionResult back in one shot.

Token savings vs the tool-call agent
─────────────────────────────────────
  ✓ No system-prompt repeated per tool call
  ✓ No list_emails result repeated 57× in growing history
  ✓ Email body truncated to 1 500 chars (footer stripped first)
  ✓ PDF attachment text capped at 2 000 chars
  ✓ Each batch is a fresh, small context window

Typical reduction: ~330 000 tokens → ~55 000 tokens per monthly run.
"""

from __future__ import annotations

import asyncio
import calendar
from typing import Any, Dict, List

from pydantic_ai import Agent

from config.settings import settings
from invoice_processor.agent import _build_model          # reuse model factory
from invoice_processor.models import ExtractionResult, Invoice
from utils.logger import get_logger
from utils.text_cleaner import clean_body

logger = get_logger(__name__)

# ── Tunable constants ──────────────────────────────────────────────────────────
_BODY_CAP       = 1_500   # max chars of email body sent to LLM
_PDF_CAP        = 2_000   # max chars of PDF text sent to LLM
_BATCH_SIZE     = 10      # emails per LLM call
_MAX_CONCURRENT = 5       # max parallel LLM calls (respect rate limits)

# ── System prompt ──────────────────────────────────────────────────────────────
_SYSTEM_PROMPT = """\
You are an invoice extraction assistant.

You will receive a batch of emails. For each email that contains an invoice,
receipt, or payment confirmation extract the following fields:

  vendor         — company / sender name
  amount         — numeric total (no currency symbols)
  currency       — ISO 4217 code (USD, INR, EUR …)  default: USD
  invoice_date   — YYYY-MM-DD  (null if not found)
  invoice_number — (null if not found)
  description    — short description of the product or service
  email_uid      — the uid value shown for that email
  email_subject  — the subject of that email
  email_from     — the sender of that email
  source         — "email_body" or the PDF filename if data came from a PDF

Rules:
  • Skip emails that are clearly not invoices (newsletters, alerts, etc.)
  • Do NOT hallucinate — leave fields null when not present
  • One Invoice object per line item; split if one email has multiple invoices
  • If data came from a PDF attachment use the PDF filename as source
  • CRITICAL — amount must be a real monetary value (e.g. ₹499, $23.60)
    NEVER use an order number, invoice number, or reference ID as the amount
    If the actual amount is not visible in the email, set amount to 0
"""

# ── Agent (no tools — direct structured output) ────────────────────────────────
_batch_agent = Agent(
    model=_build_model(),
    output_type=ExtractionResult,
    system_prompt=_SYSTEM_PROMPT,
)


# ── Prompt builder ─────────────────────────────────────────────────────────────

def _build_batch_prompt(
    batch: Dict[int, Dict[str, Any]],
    period_label: str,
) -> str:
    """Serialise a batch of emails into a single prompt string."""
    lines: List[str] = [
        f"Extract invoices from these {len(batch)} emails for {period_label}.\n"
    ]

    for uid, email in batch.items():
        body = clean_body(email.get("body_text", ""), max_chars=_BODY_CAP)

        lines.append(f"=== EMAIL uid={uid} ===")
        lines.append(f"From:    {email.get('from', '')}")
        lines.append(f"Subject: {email.get('subject', '')}")
        lines.append(f"Date:    {email.get('date', '')}")

        if body:
            lines.append(f"Body:\n{body}")

        for att in email.get("attachments", []):
            pdf_text = (att.get("text") or "")[:_PDF_CAP]
            if pdf_text:
                lines.append(f"PDF [{att['filename']}]:\n{pdf_text}")

        lines.append("")   # blank separator between emails

    lines.append(
        "Return all invoices found. Set email_uid for each invoice. "
        "If an email has no invoice, skip it entirely."
    )
    return "\n".join(lines)


# ── Public runner ──────────────────────────────────────────────────────────────

async def run_batch_invoice_agent(
    email_cache: Dict[int, Dict[str, Any]],
    month: int,
    year: int,
    period_label: str = "",
    batch_size: int = _BATCH_SIZE,
) -> ExtractionResult:
    """
    Extract invoices from *email_cache* using batched LLM prompts.

    Args:
        email_cache:  {uid: parsed_email_dict}  (output of filter_payment_emails)
        month:        reference month (1-12)
        year:         reference year
        period_label: human-readable period string for the prompt
        batch_size:   number of emails per LLM call (default 10)

    Returns:
        ExtractionResult with all found invoices.
    """
    if not period_label:
        period_label = f"{calendar.month_name[month]} {year}"

    items        = list(email_cache.items())
    total        = len(items)
    total_batches = -(-total // batch_size)   # ceiling division

    all_invoices: List[Invoice] = []
    all_notes:    List[str]     = []

    logger.info(
        "Batch agent: %d emails → %d batch(es) of %d  (max %d concurrent)",
        total, total_batches, batch_size, _MAX_CONCURRENT,
    )

    # ── Build all prompts up front ─────────────────────────────────────────
    batches: List[tuple[int, str]] = []   # (batch_num, prompt)
    for i in range(0, total, batch_size):
        batch_num = (i // batch_size) + 1
        batch     = dict(items[i : i + batch_size])
        prompt    = _build_batch_prompt(batch, period_label)
        batches.append((batch_num, prompt))

    # ── Run all batches in parallel (semaphore caps concurrency) ───────────
    semaphore = asyncio.Semaphore(_MAX_CONCURRENT)

    total_input_tokens  = 0
    total_output_tokens = 0

    async def _run_one(batch_num: int, prompt: str) -> tuple:
        async with semaphore:
            logger.info("Batch %d / %d starting …", batch_num, total_batches)
            try:
                run    = await _batch_agent.run(prompt)
                result = run.output
                usage  = run.usage()
                inp    = getattr(usage, "request_tokens",  None) or getattr(usage, "input_tokens",  0)
                out    = getattr(usage, "response_tokens", None) or getattr(usage, "output_tokens", 0)
                logger.info(
                    "Batch %d / %d done — %d invoice(s)  [%d in / %d out tokens]",
                    batch_num, total_batches, len(result.invoices), inp, out,
                )
                return result, inp, out
            except Exception as exc:
                logger.error("Batch %d / %d failed: %s", batch_num, total_batches, exc)
                return None, 0, 0

    raw_results = await asyncio.gather(*[_run_one(n, p) for n, p in batches])

    for batch_num, (result, inp, out) in enumerate(raw_results, start=1):
        total_input_tokens  += inp
        total_output_tokens += out
        if result is None:
            continue
        all_invoices.extend(result.invoices)
        if result.notes:
            all_notes.append(f"[Batch {batch_num}] {result.notes}")

    # ── Back-fill provenance from email cache ──────────────────────────────
    for inv in all_invoices:
        if inv.email_uid and inv.email_uid in email_cache:
            cached = email_cache[inv.email_uid]
            inv.email_subject = inv.email_subject or cached.get("subject")
            inv.email_from    = inv.email_from    or cached.get("from")

    emails_with_invoices = len(
        {inv.email_uid for inv in all_invoices if inv.email_uid}
    )

    total_tokens = total_input_tokens + total_output_tokens
    logger.info(
        "Batch agent complete — %d invoice(s) across %d email(s).",
        len(all_invoices), emails_with_invoices,
    )
    logger.info(
        "Token usage — input: %d  output: %d  total: %d  (est. cost: $%.4f)",
        total_input_tokens,
        total_output_tokens,
        total_tokens,
        (total_input_tokens * 3.0 + total_output_tokens * 15.0) / 1_000_000,
    )

    return ExtractionResult(
        invoices=all_invoices,
        total_emails_scanned=total,
        emails_with_invoices=emails_with_invoices,
        skipped_emails=total - emails_with_invoices,
        notes=" | ".join(all_notes),
    )
