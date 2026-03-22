"""
email_filter.py
───────────────
Lightweight heuristic filter that discards emails that are clearly
NOT related to payments before they reach the AI agent.

Filtering is done on subject line and sender address only — no body
content is read — so it is fast and free (no LLM calls).

An email is kept if ANY of the PAYMENT_KEYWORDS appear in its
subject or sender, OR if ANY of the PAYMENT_DOMAINS appear in the
sender's e-mail address.

Emails that match ANY of the EXCLUDE_KEYWORDS in their subject are
dropped even if they matched a payment keyword (e.g. "payment
reminder newsletter").
"""

from __future__ import annotations

import re
from typing import Any, Dict, Tuple

from utils.logger import get_logger, mask_email

logger = get_logger(__name__)

# ── Keyword lists ──────────────────────────────────────────────────────────────

# A match on ANY of these (case-insensitive) in subject OR sender keeps the email.
PAYMENT_KEYWORDS: Tuple[str, ...] = (
    "invoice",
    "receipt",
    "payment",
    "bill",
    "billing",
    "order",
    "subscription",
    "charge",
    "transaction",
    "purchase",
    "statement",
    "renewal",
    "renew",
    "due",
    "overdue",
    "paid",
    "refund",
    "credit note",
    "debit note",
    "tax invoice",
    "pro forma",
    "proforma",
    "quotation",
    "quote",
    "amount due",
    "auto-pay",
    "autopay",
    "direct debit",
    "wire transfer",
    "your order",
    "order confirmation",
    "payment confirmation",
    "payment received",
    "payment failed",
    "payment declined",
)

# Well-known billing / payment sender domains — emails from these are always kept.
PAYMENT_DOMAINS: Tuple[str, ...] = (
    "billing.",
    "invoice.",
    "noreply@",
    "no-reply@",
    "payments@",
    "accounts@",
    "finance@",
    "invoices@",
    "receipts@",
    "orders@",
    "stripe.com",
    "paypal.com",
    "razorpay.com",
    "paddle.com",
    "chargebee.com",
    "zuora.com",
    "bill.com",
    "quickbooks.com",
    "xero.com",
    "freshbooks.com",
    "wave.com",
    "zoho.com",
    "aws.amazon.com",
    "azure.microsoft.com",
    "cloud.google.com",
    "digitalocean.com",
    "linode.com",
    "vultr.com",
    "shopify.com",
    "woocommerce.com",
    "squarespace.com",
    "github.com",
    "atlassian.com",
    "slack.com",
    "notion.so",
    "dropbox.com",
    "docusign.com",
)

# If the subject matches any of these it is excluded even if a payment keyword hit.
EXCLUDE_KEYWORDS: Tuple[str, ...] = (
    "unsubscribe",
    "newsletter",
    "weekly digest",
    "monthly digest",
    "digest",
    "survey",
    "feedback",
    "webinar",
    "meetup",
    "social",
    "follow us",
    "you have been invited",
    "invitation",
    "happy birthday",
    "holiday",
)

# Pre-compile patterns once at import time.
_PAYMENT_RE = re.compile(
    "|".join(re.escape(kw) for kw in PAYMENT_KEYWORDS),
    re.IGNORECASE,
)
_EXCLUDE_RE = re.compile(
    "|".join(re.escape(kw) for kw in EXCLUDE_KEYWORDS),
    re.IGNORECASE,
)
_DOMAIN_RE = re.compile(
    "|".join(re.escape(d) for d in PAYMENT_DOMAINS),
    re.IGNORECASE,
)


# ── Public API ─────────────────────────────────────────────────────────────────

def is_payment_email(parsed: Dict[str, Any]) -> bool:
    """
    Return True if *parsed* (a dict from email_parser.parse_email) looks
    like it is related to a payment / invoice.
    """
    subject: str = parsed.get("subject", "") or ""
    sender: str = parsed.get("from", "") or ""
    haystack = f"{subject} {sender}"

    # Hard exclusions win first.
    if _EXCLUDE_RE.search(subject):
        return False

    # Known billing domains → always keep.
    if _DOMAIN_RE.search(sender):
        return True

    # Payment keyword anywhere in subject or sender.
    if _PAYMENT_RE.search(haystack):
        return True

    return False


def filter_payment_emails(
    email_cache: Dict[int, Dict[str, Any]],
) -> Dict[int, Dict[str, Any]]:
    """
    Filter *email_cache* to only emails that appear payment-related.

    Args:
        email_cache: {uid: parsed_email_dict}  (output of parse_all)

    Returns:
        Filtered subset of *email_cache*.
    """
    kept: Dict[int, Dict[str, Any]] = {}
    dropped: int = 0

    for uid, parsed in email_cache.items():
        if is_payment_email(parsed):
            kept[uid] = parsed
        else:
            dropped += 1
            logger.debug(
                "UID %d filtered out (not payment-related): subject=%r  from=%r",
                uid,
                parsed.get("subject", ""),
                mask_email(parsed.get("from", "")),
            )

    logger.info(
        "Payment filter: kept %d / %d emails  (%d dropped as non-payment).",
        len(kept),
        len(email_cache),
        dropped,
    )
    return kept
