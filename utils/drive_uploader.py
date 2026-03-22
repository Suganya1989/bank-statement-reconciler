"""
utils/drive_uploader.py
───────────────────────
Uploads invoice PDF attachments to Google Drive under a structured folder:

    Invoice Reports/
        February 2026/
            12_Zomato_Order_Invoice.pdf
            12_Zomato_User_Charge_Invoice.pdf
            ...

Returns shareable "anyone with link can view" URLs for embedding in Excel.

Requires the OAuth token to have been issued with the `drive.file` scope
(re-run scripts/setup_oauth.py if you added this scope after initial setup).
"""

from __future__ import annotations

import io
import logging
from typing import Dict, List, Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

from config.settings import settings

logger = logging.getLogger(__name__)

_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/drive.file",
]

_ROOT_FOLDER = "Invoice Reports"


class DriveUploader:
    """
    Uploads PDFs to Google Drive and returns permanent shareable links.

    Usage:
        uploader = DriveUploader()
        drive_urls = uploader.upload_all(pdf_store, period_label="February 2026")
        # drive_urls → {"12::Zomato_Invoice.pdf": "https://drive.google.com/file/d/.../view", ...}
    """

    def __init__(self) -> None:
        creds = Credentials(
            token=None,
            refresh_token=settings.OAUTH_REFRESH_TOKEN,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=settings.OAUTH_CLIENT_ID,
            client_secret=settings.OAUTH_CLIENT_SECRET,
            scopes=_SCOPES,
        )
        creds.refresh(Request())
        self._service   = build("drive", "v3", credentials=creds, cache_discovery=False)
        self._root_id:  Optional[str] = None   # cached "Invoice Reports" folder ID
        self._month_ids: Dict[str, str] = {}   # period_label → folder ID

    # ── Folder helpers ─────────────────────────────────────────────────────

    def _get_or_create_folder(self, name: str, parent_id: Optional[str] = None) -> str:
        """Return the Drive folder ID, creating it if it doesn't exist."""
        q = (
            f"name='{name}' "
            f"and mimeType='application/vnd.google-apps.folder' "
            f"and trashed=false"
        )
        if parent_id:
            q += f" and '{parent_id}' in parents"

        results = self._service.files().list(
            q=q, spaces="drive", fields="files(id)", pageSize=1
        ).execute()
        files = results.get("files", [])
        if files:
            return files[0]["id"]

        # Create folder
        metadata: dict = {
            "name": name,
            "mimeType": "application/vnd.google-apps.folder",
        }
        if parent_id:
            metadata["parents"] = [parent_id]
        folder = self._service.files().create(body=metadata, fields="id").execute()
        logger.info("Drive: created folder '%s'", name)
        return folder["id"]

    def _ensure_month_folder(self, period_label: str) -> str:
        """Return (creating if needed) the period sub-folder ID."""
        if period_label not in self._month_ids:
            if self._root_id is None:
                self._root_id = self._get_or_create_folder(_ROOT_FOLDER)
            self._month_ids[period_label] = self._get_or_create_folder(
                period_label, self._root_id
            )
        return self._month_ids[period_label]

    # ── Upload single PDF ──────────────────────────────────────────────────

    def upload_pdf(self, filename: str, pdf_bytes: bytes, period_label: str) -> str:
        """
        Upload one PDF to Drive (skip if already present) and return its
        permanent shareable view URL.
        """
        folder_id = self._ensure_month_folder(period_label)

        # Check for existing file to avoid duplicates on re-runs
        q = f"name='{filename}' and '{folder_id}' in parents and trashed=false"
        existing = (
            self._service.files()
            .list(q=q, fields="files(id)", pageSize=1)
            .execute()
            .get("files", [])
        )
        if existing:
            file_id = existing[0]["id"]
            logger.debug("Drive: '%s' already uploaded — reusing.", filename)
        else:
            metadata = {"name": filename, "parents": [folder_id]}
            media    = MediaIoBaseUpload(io.BytesIO(pdf_bytes), mimetype="application/pdf")
            file     = self._service.files().create(
                body=metadata, media_body=media, fields="id"
            ).execute()
            file_id  = file["id"]

            # Grant "anyone with link → viewer" access
            self._service.permissions().create(
                fileId=file_id,
                body={"type": "anyone", "role": "reader"},
            ).execute()
            logger.info("Drive: uploaded '%s'", filename)

        return f"https://drive.google.com/file/d/{file_id}/view"

    # ── Bulk upload ────────────────────────────────────────────────────────

    def upload_all(
        self,
        pdf_store: Dict[int, List[Dict]],
        period_label: str,
        max_workers: int = 5,
    ) -> Dict[str, str]:
        """
        Upload every PDF in *pdf_store* to Drive in parallel.

        Returns:
            drive_urls: {"{uid}::{filename}": "https://drive.google.com/..."  }
            — same key format used by report_writer for hyperlink lookup.
        """
        import concurrent.futures

        # Flatten to a list of (uid, pdf_dict) tasks
        tasks: List[tuple] = [
            (uid, pdf)
            for uid, pdfs in pdf_store.items()
            for pdf in pdfs
            if pdf.get("raw_bytes")
        ]
        total = len(tasks)
        if not total:
            return {}

        logger.info(
            "Uploading %d PDF(s) to Google Drive (%s) with %d workers …",
            total, period_label, max_workers,
        )

        drive_urls: Dict[str, str] = {}
        uploaded = 0
        skipped  = 0

        def _upload_one(uid_pdf: tuple) -> tuple[str, str | None]:
            uid, pdf = uid_pdf
            filename  = pdf.get("filename", f"attachment_{uid}.pdf")
            raw_bytes = pdf.get("raw_bytes", b"")
            key = f"{uid}::{filename}"
            try:
                url = self.upload_pdf(filename, raw_bytes, period_label)
                return key, url
            except Exception as exc:
                logger.warning("Drive upload failed for '%s': %s", filename, exc)
                return key, None

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
            for key, url in ex.map(_upload_one, tasks):
                if url:
                    drive_urls[key] = url
                    uploaded += 1
                else:
                    skipped += 1

        logger.info(
            "Drive upload complete — %d uploaded, %d skipped.", uploaded, skipped
        )
        return drive_urls
