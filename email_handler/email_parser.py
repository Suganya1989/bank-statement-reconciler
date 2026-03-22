"""
email_parser.py
───────────────
Parses an EmailMessage into a structured dict that the invoice agent
tools can consume without touching raw MIME objects.

For each email we expose:
  - subject, from, date (as string)
  - body_text  (plain-text body, decoded)
  - attachments: list of {filename, content_type, text} dicts
    → PDF attachments are extracted to plain text via pdfplumber
    → other attachment types are skipped (binary)
"""

import io
from email.message import EmailMessage
from typing import Any, Dict, List

import pdfplumber

from utils.logger import get_logger

logger = get_logger(__name__)


def _pdf_to_text(raw: bytes) -> str:
    """Extract all text from a PDF binary blob."""
    text_parts: List[str] = []
    try:
        with pdfplumber.open(io.BytesIO(raw)) as pdf:
            for page in pdf.pages:
                page_text = page.extract_text()
                if page_text:
                    text_parts.append(page_text)
    except Exception as exc:
        logger.warning("pdfplumber failed: %s", exc)
    return "\n".join(text_parts)


def parse_email(uid: int, msg: EmailMessage) -> Dict[str, Any]:
    """
    Convert an EmailMessage into a plain dict ready for the agent tools.

    Returns:
    {
        "uid":         int,
        "subject":     str,
        "from":        str,
        "date":        str,
        "body_text":   str,
        "attachments": [{"filename": str, "content_type": str, "text": str}]
    }
    """
    subject = str(msg.get("Subject", "")).strip()
    from_addr = str(msg.get("From", "")).strip()
    date_str = str(msg.get("Date", "")).strip()

    # ── Body text ──────────────────────────────────────────────────────────
    body_parts: List[str] = []
    attachments: List[Dict[str, str]] = []

    for part in msg.walk():
        content_type = part.get_content_type()
        disposition = str(part.get("Content-Disposition", ""))

        # Skip multipart containers
        if part.get_content_maintype() == "multipart":
            continue

        filename = part.get_filename() or ""

        # ── Plain-text body ────────────────────────────────────────────────
        if content_type == "text/plain" and "attachment" not in disposition:
            try:
                text = part.get_content()
                if text:
                    body_parts.append(text)
            except Exception as exc:
                logger.debug("Could not decode text/plain part: %s", exc)

        # ── PDF attachment ─────────────────────────────────────────────────
        elif content_type == "application/pdf" or filename.lower().endswith(".pdf"):
            try:
                raw_bytes = part.get_payload(decode=True)
                pdf_text = _pdf_to_text(raw_bytes)
                attachments.append(
                    {
                        "filename": filename or "attachment.pdf",
                        "content_type": content_type,
                        "text": pdf_text,
                        "raw_bytes": raw_bytes,   # kept for PDF export
                    }
                )
                logger.debug(
                    "UID %d: extracted %d chars from PDF '%s'",
                    uid,
                    len(pdf_text),
                    filename,
                )
            except Exception as exc:
                logger.warning("UID %d: PDF extraction failed — %s", uid, exc)

        # ── Other attachments (skip binary) ────────────────────────────────
        elif "attachment" in disposition and filename:
            attachments.append(
                {
                    "filename": filename,
                    "content_type": content_type,
                    "text": "",  # not extractable
                }
            )

    return {
        "uid": uid,
        "subject": subject,
        "from": from_addr,
        "date": date_str,
        "body_text": "\n".join(body_parts).strip(),
        "attachments": attachments,
    }


def parse_all(raw_messages: Dict[int, bytes], connector_parse_fn) -> Dict[int, Dict]:
    """
    Parse all raw RFC822 messages into structured dicts.

    Args:
        raw_messages: {uid: raw_bytes}
        connector_parse_fn: GmailConnector.parse_message static method

    Returns:
        {uid: parsed_dict}
    """
    parsed: Dict[int, Dict] = {}
    for uid, raw in raw_messages.items():
        try:
            msg = connector_parse_fn(raw)
            parsed[uid] = parse_email(uid, msg)
        except Exception as exc:
            logger.warning("UID %d: failed to parse email — %s", uid, exc)
    return parsed
