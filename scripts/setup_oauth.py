"""
scripts/setup_oauth.py
----------------------
One-time OAuth 2.0 setup for Gmail API + Google Drive access.

Run this once to get your refresh token, then add the values to .env.

Usage:
    python scripts/setup_oauth.py

Prerequisites:
    - Download credentials.json from Google Cloud Console and place it in
      the project root (C:\\Source\\mail-excel-validator\\credentials.json)
    - Enable both Gmail API and Google Drive API in your Google Cloud project
    - See README or the instructions printed when you run this script.
"""

from __future__ import annotations

import json
import os
import sys

# ── Check for credentials.json ─────────────────────────────────────────────────
CREDS_FILE = os.path.join(os.path.dirname(__file__), "..", "credentials.json")
CREDS_FILE = os.path.abspath(CREDS_FILE)

if not os.path.exists(CREDS_FILE):
    print("""
+------------------------------------------------------------------+
|              credentials.json not found!                         |
+------------------------------------------------------------------+

Please follow these steps first:

  1. Go to https://console.cloud.google.com
  2. Create / select a project
  3. Search "Gmail API"  -> Enable it
  4. Search "Drive API"  -> Enable it
  5. Go to "APIs & Services" -> "Credentials"
  6. Click "Create Credentials" -> "OAuth 2.0 Client ID"
  7. Application type: Desktop app  ->  Name it anything  ->  Create
  8. Click the download icon next to your new credential
  9. Save the file as:
        C:\\Source\\mail-excel-validator\\credentials.json

Then re-run this script.
""")
    sys.exit(1)

try:
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.oauth2.credentials import Credentials
except ImportError:
    print("Missing library. Run:  pip install google-auth-oauthlib")
    sys.exit(1)

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/drive.file",   # upload PDFs to Drive
]

print("""
+------------------------------------------------------------------+
|              Gmail + Google Drive OAuth 2.0 Setup               |
+------------------------------------------------------------------+

Permissions being requested:
  - Gmail (read-only)   : read your emails to extract invoices
  - Google Drive (file) : upload PDF attachments to your Drive
                          (only files THIS app creates -- nothing else)

A browser window will open. Sign in with your Gmail account and
click "Allow" when asked for permission.

If the browser does not open automatically, copy the URL printed
and paste it into your browser.
""")

flow = InstalledAppFlow.from_client_secrets_file(CREDS_FILE, SCOPES)
creds: Credentials = flow.run_local_server(port=0, prompt="consent")

print("""
+------------------------------------------------------------------+
|  OK  Authorization successful!                                   |
+------------------------------------------------------------------+

Add these three lines to your .env file
(replace any existing OAUTH_* lines):
""")

print(f"OAUTH_CLIENT_ID={creds.client_id}")
print(f"OAUTH_CLIENT_SECRET={creds.client_secret}")
print(f"OAUTH_REFRESH_TOKEN={creds.refresh_token}")

print("""
------------------------------------------------------------------
You can delete credentials.json after this step -- the refresh
token in .env is all you need going forward.
""")
