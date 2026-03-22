"""
agent.py
────────
PydanticAI invoice extraction agent.

The agent is given a set of pre-fetched, pre-parsed emails (stored in
AgentDeps.email_cache) and three tools:

  list_emails        → see what emails are available
  get_email_content  → read body + attachment text for one email
  mark_not_invoice   → tell the agent it can skip an email

The agent decides which emails contain invoices, calls get_email_content
on them, and then returns a structured ExtractionResult.

Provider selection (config/settings.py):
  AI_PROVIDER=openrouter  → OpenAI-compatible client pointing at openrouter.ai
  AI_PROVIDER=anthropic   → native Anthropic client (uses pi auth if key is blank)
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, List

from pydantic_ai import Agent, RunContext
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.openai import OpenAIModel
from pydantic_ai.providers.openai import OpenAIProvider

from config.settings import settings
from invoice_processor.models import ExtractionResult, Invoice
from utils.logger import get_logger

logger = get_logger(__name__)


# ── Model factory ──────────────────────────────────────────────────────────────

def _build_model() -> OpenAIModel | AnthropicModel:
    if settings.AI_PROVIDER == "anthropic":
        # If ANTHROPIC_API_KEY is blank, the Anthropic SDK automatically picks
        # up pi's auth token from the environment — no extra config needed.
        logger.info("Using Anthropic provider — model: %s", settings.AI_MODEL)
        return AnthropicModel(settings.AI_MODEL)

    # Default: OpenRouter (OpenAI-compatible endpoint)
    logger.info("Using OpenRouter provider — model: %s", settings.AI_MODEL)
    provider = OpenAIProvider(
        base_url="https://openrouter.ai/api/v1",
        api_key=settings.OPENROUTER_API_KEY,
    )
    return OpenAIModel(settings.AI_MODEL, provider=provider)


# ── Agent dependencies ─────────────────────────────────────────────────────────

@dataclass
class AgentDeps:
    """
    All data the agent tools need — injected via RunContext.

    email_cache: {uid: parsed_email_dict}   (built by email_parser.parse_all)
    month / year: the billing period being processed
    """

    email_cache: Dict[int, Dict[str, Any]] = field(default_factory=dict)
    month: int = 1
    year: int = 2025


# ── Agent definition ──────────────────────────────────────────────────────────

_SYSTEM_PROMPT = """\
You are an invoice extraction agent.

Your task:
1. Call `list_emails` to see the available emails for the billing period.
2. For each email that looks like it might contain invoice / receipt /
   billing information (based on subject and sender), call `get_email_content`
   to read its body and any PDF attachments.
3. From the content, extract every invoice you can find as a structured
   Invoice object:
     - vendor      (company / sender name)
     - amount      (numeric total, no currency symbols)
     - currency    (ISO code: USD, EUR, INR, GBP …  default USD)
     - invoice_date (YYYY-MM-DD if found, else null)
     - invoice_number (if present, else null)
     - description (short summary of what was purchased)
4. If an email clearly has no invoice (newsletters, personal mail, etc.)
   you may skip it — just decrement your processing count mentally.
5. Return a complete ExtractionResult with all found invoices.

Be thorough — check both the email body AND every PDF attachment.
Do NOT hallucinate data; if a field is not present leave it null.
"""

invoice_agent = Agent(
    model=_build_model(),
    deps_type=AgentDeps,
    output_type=ExtractionResult,
    system_prompt=_SYSTEM_PROMPT,
)


# ── Tools ──────────────────────────────────────────────────────────────────────

@invoice_agent.tool
async def list_emails(ctx: RunContext[AgentDeps]) -> List[Dict[str, str]]:
    """
    Return a summary list of all available emails for the billing period.
    Each item contains: uid, subject, from, date.
    Use this first to decide which emails to inspect further.
    """
    summaries = [
        {
            "uid": str(uid),
            "subject": data.get("subject", ""),
            "from": data.get("from", ""),
            "date": data.get("date", ""),
        }
        for uid, data in ctx.deps.email_cache.items()
    ]
    logger.info("[tool] list_emails -> %d emails", len(summaries))
    return summaries


@invoice_agent.tool
async def get_email_content(
    ctx: RunContext[AgentDeps], uid: int
) -> Dict[str, Any]:
    """
    Return the full parsed content of email *uid*:
      - body_text: plain-text email body
      - attachments: list of {filename, content_type, text}
        (PDF text is pre-extracted; other types have empty text)

    Call this for every email that looks invoice-related.
    """
    data = ctx.deps.email_cache.get(uid)
    if data is None:
        logger.warning("[tool] get_email_content: uid %d not found", uid)
        return {"error": f"Email UID {uid} not found in cache"}

    logger.info(
        "[tool] get_email_content uid=%d  attachments=%d",
        uid,
        len(data.get("attachments", [])),
    )
    return {
        "uid": uid,
        "subject": data.get("subject", ""),
        "from": data.get("from", ""),
        "date": data.get("date", ""),
        "body_text": data.get("body_text", ""),
        "attachments": [
            {
                "filename": att["filename"],
                "content_type": att["content_type"],
                "text": att["text"][:8000],  # cap to avoid token overflow
            }
            for att in data.get("attachments", [])
        ],
    }


# ── Runner helper ──────────────────────────────────────────────────────────────

async def run_invoice_agent(
    email_cache: Dict[int, Dict[str, Any]],
    month: int,
    year: int,
    period_label: str = "",
) -> ExtractionResult:
    """
    Kick off the agent for a given billing period.

    Args:
        email_cache:  output of email_parser.parse_all()
        month:        reference month (1-12); used for provenance only
        year:         reference year (e.g. 2025)
        period_label: human-readable period string shown in the prompt
                      (e.g. "March 2025" or "2025-03-01 to 2025-03-15").
                      Defaults to "Month Year" when omitted.

    Returns:
        ExtractionResult with all found invoices.
    """
    import calendar

    if not period_label:
        period_label = f"{calendar.month_name[month]} {year}"

    prompt = (
        f"Please extract all invoices from the {len(email_cache)} emails "
        f"available for {period_label}."
    )

    deps = AgentDeps(email_cache=email_cache, month=month, year=year)

    logger.info("Starting invoice agent for %s …", period_label)
    result = await invoice_agent.run(prompt, deps=deps)

    extraction: ExtractionResult = result.output
    extraction.total_emails_scanned = len(email_cache)

    # Back-fill provenance fields from the email cache
    for inv in extraction.invoices:
        if inv.email_uid and inv.email_uid in email_cache:
            cached = email_cache[inv.email_uid]
            inv.email_subject = inv.email_subject or cached.get("subject")
            inv.email_from = inv.email_from or cached.get("from")

    extraction.emails_with_invoices = len(
        {inv.email_uid for inv in extraction.invoices if inv.email_uid}
    )
    extraction.skipped_emails = (
        extraction.total_emails_scanned - extraction.emails_with_invoices
    )

    logger.info(
        "Agent finished — %d invoice(s) found across %d email(s).",
        len(extraction.invoices),
        extraction.emails_with_invoices,
    )
    return extraction
