"""
gmail_connector.py
──────────────────
Low-level IMAP wrapper around imapclient.
Handles connection, login, search and raw message fetch.
"""

import datetime
import email
from email import policy
from typing import Any, Dict, List

import imapclient

from config.settings import settings
from utils.logger import get_logger, mask_email

logger = get_logger(__name__)


class GmailConnector:
    """Context-manager-friendly Gmail IMAP client."""

    def __init__(self) -> None:
        self._client: imapclient.IMAPClient | None = None

    # ── Connection ─────────────────────────────────────────────────────────

    def connect(self) -> "GmailConnector":
        logger.info("Connecting to Gmail IMAP as %s …", mask_email(settings.GMAIL_USER))
        self._client = imapclient.IMAPClient(
            settings.IMAP_HOST, port=settings.IMAP_PORT, ssl=True
        )
        self._client.login(settings.GMAIL_USER, settings.GMAIL_APP_PASSWORD)
        logger.info("Gmail IMAP connected.")
        return self

    def disconnect(self) -> None:
        if self._client:
            try:
                self._client.logout()
            except Exception:
                pass
            logger.info("Gmail IMAP disconnected.")

    def __enter__(self) -> "GmailConnector":
        return self.connect()

    def __exit__(self, *_: Any) -> None:
        self.disconnect()

    # ── Search ─────────────────────────────────────────────────────────────

    def search_by_month(
        self,
        month: int,
        year: int,
        folder: str = "INBOX",
    ) -> List[int]:
        """
        Return UIDs of every email in *folder* that arrived in *month/year*.
        The IMAP SINCE/BEFORE filter is date-based (not time-based), so we
        bracket the full calendar month.
        """
        since = datetime.date(year, month, 1)
        # First day of next month
        if month == 12:
            before = datetime.date(year + 1, 1, 1)
        else:
            before = datetime.date(year, month + 1, 1)

        return self.search_by_date_range(since, before, folder=folder)

    def search_by_date_range(
        self,
        since: datetime.date,
        before: datetime.date,
        folder: str = "INBOX",
    ) -> List[int]:
        """
        Return UIDs of every email in *folder* that arrived in [since, before).
        *before* is exclusive (IMAP BEFORE semantics).
        """
        self._client.select_folder(folder, readonly=True)
        uids = self._client.search(["SINCE", since, "BEFORE", before])

        logger.info(
            "Found %d total emails from %s to %s (excl.) in '%s'.",
            len(uids), since, before, folder,
        )
        return list(uids)

    # ── Fetch ──────────────────────────────────────────────────────────────

    def fetch_raw_messages(self, uids: List[int]) -> Dict[int, bytes]:
        """
        Fetch RFC822 bytes for a list of UIDs.
        Returns {uid: raw_bytes}.
        Reconnects automatically if the socket drops mid-fetch.
        """
        if not uids:
            return {}

        batch_size = 25          # 25 is safe for Gmail and cuts round-trips by 60%
        result: Dict[int, bytes] = {}

        for i in range(0, len(uids), batch_size):
            chunk = uids[i : i + batch_size]
            fetched = self._fetch_with_retry(chunk)
            result.update(fetched)
            logger.info(
                "Fetched %d / %d messages …", len(result), len(uids)
            )

        logger.info("Fetched %d raw messages total.", len(result))
        return result

    def _fetch_with_retry(self, uids: List[int], retries: int = 3) -> Dict[int, bytes]:
        """Fetch a small batch with automatic reconnect on socket error."""
        for attempt in range(1, retries + 1):
            try:
                # Send NOOP to keep connection alive before each batch
                self._client.noop()
                data = self._client.fetch(uids, ["RFC822"])
                return {uid: msg[b"RFC822"] for uid, msg in data.items()}
            except Exception as exc:
                logger.warning(
                    "Fetch attempt %d/%d failed (%s). Reconnecting …",
                    attempt, retries, exc,
                )
                if attempt < retries:
                    try:
                        self.disconnect()
                    except Exception:
                        pass
                    self.connect()
                    self._client.select_folder(settings.INVOICE_FOLDER, readonly=True)
                else:
                    logger.error("Giving up on UIDs %s after %d attempts.", uids, retries)
                    return {}

    # ── Parse ──────────────────────────────────────────────────────────────

    @staticmethod
    def parse_message(raw: bytes) -> email.message.EmailMessage:
        """Parse raw RFC822 bytes into an EmailMessage object."""
        return email.message_from_bytes(raw, policy=policy.default)
