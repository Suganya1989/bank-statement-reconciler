"""
gmail_api_connector.py
──────────────────────
Gmail REST API connector — replaces the IMAP connector.

Advantages over IMAP
─────────────────────
  ✓ Server-side search   — only invoice emails are downloaded (not all 900+)
  ✓ Parallel fetch       — messages fetched concurrently via ThreadPoolExecutor
  ✓ Higher rate limits   — no socket timeouts or reconnection issues
  ✓ Structured JSON      — no raw MIME byte wrangling

Prerequisites
─────────────
  Run scripts/setup_oauth.py once, then add to .env:
    OAUTH_CLIENT_ID, OAUTH_CLIENT_SECRET, OAUTH_REFRESH_TOKEN
"""

from __future__ import annotations

import base64
import concurrent.futures
import datetime
import io
import threading
from typing import Any, Dict, List, Optional

import pdfplumber
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials


from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from config.settings import settings
from utils.logger import get_logger, mask_email

logger = get_logger(__name__)

_SCOPES      = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/drive.file",
]
_MAX_WORKERS = 10   # parallel fetch threads

# ── Server-side Gmail search query ─────────────────────────────────────────────
# This replaces the local email_filter keyword pass — filtering happens on
# Google's servers so we never download irrelevant emails.
_PAYMENT_QUERY = (
    "subject:(invoice OR receipt OR payment OR bill OR billing OR order OR "
    "subscription OR charge OR transaction OR statement OR renewal OR refund) OR "
    "from:(billing OR invoice OR payments OR receipts OR "
    "stripe.com OR paypal.com OR razorpay.com OR anthropic.com OR "
    "amazon.in OR zomato.com OR swiggy.in OR chargebee.com)"
)


_thread_local = threading.local()   # per-thread service instances


class GmailAPIConnector:
    """Gmail REST API connector — context-manager friendly."""

    def __init__(self) -> None:
        self._service    = None
        # Store raw credential values so each thread can build its own service
        self._client_id       = settings.OAUTH_CLIENT_ID
        self._client_secret   = settings.OAUTH_CLIENT_SECRET
        self._refresh_token   = settings.OAUTH_REFRESH_TOKEN

    # ── Connection ──────────────────────────────────────────────────────────

    def _build_service(self):
        """Build a fresh Gmail service with a fresh credentials object.
        Called once on the main thread and once per worker thread."""
        creds = Credentials(
            token=None,
            refresh_token=self._refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=self._client_id,
            client_secret=self._client_secret,
            scopes=_SCOPES,
        )
        creds.refresh(Request())
        return build("gmail", "v1", credentials=creds, cache_discovery=False)

    def _thread_service(self):
        """Return a thread-local service — creates one on first call per thread."""
        if not hasattr(_thread_local, "service"):
            _thread_local.service = self._build_service()
        return _thread_local.service

    def connect(self) -> "GmailAPIConnector":
        logger.info("Connecting to Gmail API as %s …", mask_email(settings.GMAIL_USER))
        self._service = self._build_service()
        logger.info("Gmail API connected.")
        return self

    def disconnect(self) -> None:
        self._service = None
        _thread_local.__dict__.clear()   # clear any thread-local services
        logger.info("Gmail API disconnected.")

    def __enter__(self) -> "GmailAPIConnector":
        return self.connect()

    def __exit__(self, *_: Any) -> None:
        self.disconnect()

    # ── Search ──────────────────────────────────────────────────────────────

    def search_payment_emails(
        self,
        since: datetime.date,
        before: datetime.date,
        max_results: int = 200,
    ) -> List[str]:
        """
        Search Gmail **on the server** for payment-related emails.
        Returns a list of Gmail message ID strings.

        Only matching emails are returned — no need to download everything
        and filter locally.
        """
        date_filter = (
            f"after:{since.strftime('%Y/%m/%d')} "
            f"before:{before.strftime('%Y/%m/%d')}"
        )
        query = f"({_PAYMENT_QUERY}) {date_filter}"
        logger.info("Gmail API query: %s", query)

        msg_ids: List[str] = []
        page_token: Optional[str] = None

        while len(msg_ids) < max_results:
            remaining = max_results - len(msg_ids)
            kwargs: Dict[str, Any] = {
                "userId": "me",
                "q": query,
                "maxResults": min(100, remaining),   # API page limit
            }
            if page_token:
                kwargs["pageToken"] = page_token

            try:
                resp = self._service.users().messages().list(**kwargs).execute()
            except HttpError as exc:
                logger.error("Gmail API search failed: %s", exc)
                break

            msgs = resp.get("messages", [])
            msg_ids.extend(m["id"] for m in msgs)
            page_token = resp.get("nextPageToken")

            if not page_token:
                break

        logger.info(
            "Gmail API: %d payment-related email(s) found (%s → %s).",
            len(msg_ids), since, before,
        )
        return msg_ids[:max_results]

    def search_by_month(
        self,
        month: int,
        year: int,
        folder: str = "INBOX",   # ignored — kept for API compatibility
    ) -> List[str]:
        """Compatibility shim used by report_range.py"""
        since = datetime.date(year, month, 1)
        before = (
            datetime.date(year + 1, 1, 1) if month == 12
            else datetime.date(year, month + 1, 1)
        )
        return self.search_payment_emails(since, before, max_results=settings.MAX_EMAILS)

    # ── Fetch & Parse ────────────────────────────────────────────────────────

    def fetch_and_parse(
        self,
        msg_ids: List[str],
        max_workers: int = _MAX_WORKERS,
    ) -> Dict[int, Dict[str, Any]]:
        """
        Fetch and parse *msg_ids* in parallel using a thread pool.

        Returns {sequential_uid: parsed_email_dict}.

        UIDs are sequential integers (1, 2, 3 …) for compatibility with
        the rest of the pipeline. The original Gmail message ID is stored
        in parsed_email['gmail_id'].
        """
        logger.info(
            "Fetching %d messages in parallel (%d workers) …",
            len(msg_ids), max_workers,
        )

        uid_map = {gid: i for i, gid in enumerate(msg_ids, start=1)}
        results: Dict[int, Dict[str, Any]] = {}
        fetched_count = 0
        lock = threading.Lock()

        def _fetch_one(gmail_id: str) -> tuple[int, Optional[Dict[str, Any]]]:
            try:
                # Each thread gets its own service — avoids SSL sharing errors
                svc = self._thread_service()
                msg = svc.users().messages().get(
                    userId="me", id=gmail_id, format="full"
                ).execute()
                parsed = self._parse_message(msg)
                parsed["gmail_id"] = gmail_id
                return uid_map[gmail_id], parsed
            except Exception as exc:
                logger.warning("Failed to fetch %s: %s", gmail_id, exc)
                return uid_map[gmail_id], None

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
            futures = {ex.submit(_fetch_one, gid): gid for gid in msg_ids}
            for future in concurrent.futures.as_completed(futures):
                uid, parsed = future.result()
                with lock:
                    fetched_count += 1
                    if parsed is not None:
                        results[uid] = parsed
                    if fetched_count % 20 == 0 or fetched_count == len(msg_ids):
                        logger.info(
                            "Fetched %d / %d messages …",
                            fetched_count, len(msg_ids),
                        )

        logger.info("Parsed %d / %d messages successfully.", len(results), len(msg_ids))
        return results

    # ── Internal message parsing ─────────────────────────────────────────────

    def _parse_message(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        """Convert a Gmail API message dict → our standard parsed_email format."""
        payload  = msg.get("payload", {})
        hdr_list = payload.get("headers", [])
        headers  = {h["name"].lower(): h["value"] for h in hdr_list}

        body_parts: list[str]      = []
        html_parts: list[str]      = []
        attachments: list[dict]    = []
        self._walk_parts(msg["id"], payload, body_parts, html_parts, attachments)

        text_body = "\n".join(body_parts).strip()
        html_body = "\n".join(html_parts).strip()

        # ── If no PDF attachment, render the email body as a PDF ───────────
        # Order confirmations (Amazon, Zomato, Swiggy …) come as HTML-only
        # emails.  We convert the body so it can serve as the invoice PDF.
        if not attachments:
            body_pdf = self._body_to_pdf(
                html_body or text_body,
                is_html=bool(html_body),
                subject=headers.get("subject", ""),
            )
            if body_pdf:
                attachments.append(body_pdf)

        return {
            "uid":         msg["id"],
            "subject":     headers.get("subject", ""),
            "from":        headers.get("from", ""),
            "date":        headers.get("date", ""),
            "body_text":   text_body,
            "html_body":   html_body,   # kept for post-AI link extraction
            "attachments": attachments,
        }

    # ── Body-to-PDF helper ───────────────────────────────────────────────────

    @staticmethod
    def _body_to_pdf(body: str, *, is_html: bool, subject: str) -> Optional[dict]:
        """
        Convert the email body (HTML or plain text) to a PDF attachment dict.
        Returns None if conversion fails or body is too short to be useful.
        """
        if not body or len(body.strip()) < 80:
            return None   # too short — likely a tracking pixel or empty template

        try:
            from utils.html_to_pdf import html_to_pdf_bytes, text_to_pdf_bytes
            raw = html_to_pdf_bytes(body) if is_html else text_to_pdf_bytes(body)
            if not raw:
                return None

            # Build a safe filename from the subject
            safe = "".join(c if c.isalnum() or c in " -_" else "_" for c in subject)
            safe = safe.strip()[:60] or "email_body"
            filename = f"{safe}.pdf"

            # Extract text for the AI agent to read
            import io
            import pdfplumber
            text_parts: list[str] = []
            try:
                with pdfplumber.open(io.BytesIO(raw)) as pdf:
                    for page in pdf.pages:
                        t = page.extract_text()
                        if t:
                            text_parts.append(t)
            except Exception:
                pass   # text extraction is best-effort

            logger.debug("Generated body PDF: %s (%d KB)", filename, len(raw) // 1024)
            return {
                "filename":     filename,
                "content_type": "application/pdf",
                "text":         "\n".join(text_parts),
                "raw_bytes":    raw,
                "from_body":    True,   # flag: this PDF came from the email body
            }
        except Exception as exc:
            logger.warning("Body-to-PDF conversion failed: %s", exc)
            return None

    def _walk_parts(
        self,
        msg_id: str,
        payload: Dict[str, Any],
        body_parts: list,
        html_parts: list,
        attachments: list,
    ) -> None:
        """Recursively walk MIME parts and collect text, HTML + PDF attachments."""
        mime     = payload.get("mimeType", "")
        parts    = payload.get("parts", [])
        filename = payload.get("filename", "")

        if parts:
            for part in parts:
                self._walk_parts(msg_id, part, body_parts, html_parts, attachments)
            return

        body   = payload.get("body", {})
        data   = body.get("data", "")
        att_id = body.get("attachmentId")

        if mime == "text/plain" and not filename:
            text = self._decode_str(data)
            if text:
                body_parts.append(text)

        elif mime == "text/html" and not filename:
            html = self._decode_str(data)
            if html:
                html_parts.append(html)

        elif mime == "application/pdf" or (filename and filename.lower().endswith(".pdf")):
            raw = (
                self._fetch_attachment(msg_id, att_id)
                if att_id else
                self._decode_bytes(data)
            )
            pdf_text = self._pdf_to_text(raw)
            attachments.append({
                "filename":     filename or "attachment.pdf",
                "content_type": mime,
                "text":         pdf_text,
                "raw_bytes":    raw,
            })

    def _fetch_attachment(self, msg_id: str, att_id: str) -> bytes:
        """Download a large attachment by its attachment ID."""
        try:
            svc = self._thread_service()
            att = svc.users().messages().attachments().get(
                userId="me", messageId=msg_id, id=att_id
            ).execute()
            return self._decode_bytes(att.get("data", ""))
        except Exception as exc:
            logger.warning("Attachment fetch failed (%s): %s", att_id, exc)
            return b""

    # ── Static helpers ───────────────────────────────────────────────────────

    @staticmethod
    def _decode_str(data: str) -> str:
        """base64url → UTF-8 string."""
        if not data:
            return ""
        try:
            padded = data + "=" * (-len(data) % 4)
            return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")
        except Exception:
            return ""

    @staticmethod
    def _decode_bytes(data: str) -> bytes:
        """base64url → raw bytes."""
        if not data:
            return b""
        try:
            padded = data + "=" * (-len(data) % 4)
            return base64.urlsafe_b64decode(padded)
        except Exception:
            return b""

    @staticmethod
    def _pdf_to_text(raw: bytes) -> str:
        """Extract plain text from PDF bytes."""
        if not raw:
            return ""
        parts: list[str] = []
        try:
            with pdfplumber.open(io.BytesIO(raw)) as pdf:
                for page in pdf.pages:
                    t = page.extract_text()
                    if t:
                        parts.append(t)
        except Exception as exc:
            logger.warning("pdfplumber failed: %s", exc)
        return "\n".join(parts)
