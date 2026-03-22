"""
text_cleaner.py
───────────────
Clean and truncate email body text before sending to the AI.
Strips common footers/signatures/legal boilerplate so the model
only sees the relevant invoice content.
"""

from __future__ import annotations

import re

# ── Footer trigger phrases ─────────────────────────────────────────────────────
# Once any of these appear in a line the rest of the email is discarded.
_FOOTER_TRIGGERS: tuple[str, ...] = (
    "unsubscribe",
    "to stop receiving",
    "to opt out",
    "you received this email",
    "you are receiving this",
    "this email was sent to",
    "this message was sent to",
    "if you no longer wish",
    "manage your preferences",
    "email preferences",
    "update your preferences",
    "privacy policy",
    "terms of service",
    "terms & conditions",
    "all rights reserved",
    "copyright ©",
    "view in browser",
    "view this email in",
    "add us to your address book",
    "sent from my iphone",
    "sent from my samsung",
    "sent from my android",
    "get outlook for",
    "this email and any attachments",
    "if you are not the intended recipient",
    "confidential and may be privileged",
    "________________________________",
    "----original message----",
    "on wrote:",
)


def clean_body(text: str, max_chars: int = 1_500) -> str:
    """
    Strip footers / signatures from *text* then truncate to *max_chars*.

    Strategy
    ────────
    Scan lines top-to-bottom. The moment a footer trigger is matched,
    discard that line and everything below it.  Then collapse whitespace
    and truncate.
    """
    if not text:
        return ""

    lines = text.splitlines()
    clean: list[str] = []

    for line in lines:
        lower = line.lower().strip()
        if any(trigger in lower for trigger in _FOOTER_TRIGGERS):
            break          # footer starts here — stop
        clean.append(line)

    joined = "\n".join(clean)

    # Collapse 3+ blank lines → 1 blank line
    joined = re.sub(r"\n{3,}", "\n\n", joined)
    # Collapse multiple spaces / tabs on one line
    joined = re.sub(r"[ \t]{2,}", " ", joined)

    return joined.strip()[:max_chars]
