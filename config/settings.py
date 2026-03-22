import os
from dotenv import load_dotenv

load_dotenv()


class Settings:
    # ── Gmail ──────────────────────────────────────────────────────────────
    GMAIL_USER: str = os.getenv("GMAIL_USER", "")
    IMAP_HOST: str = "imap.gmail.com"
    IMAP_PORT: int = 993

    # ── Gmail App Password (IMAP — kept as fallback) ──────────────────────
    GMAIL_APP_PASSWORD: str = os.getenv("GMAIL_APP_PASSWORD", "")

    # ── Gmail OAuth 2.0 (Gmail API) ────────────────────────────────────────
    OAUTH_CLIENT_ID: str     = os.getenv("OAUTH_CLIENT_ID", "")
    OAUTH_CLIENT_SECRET: str = os.getenv("OAUTH_CLIENT_SECRET", "")
    OAUTH_REFRESH_TOKEN: str = os.getenv("OAUTH_REFRESH_TOKEN", "")

    # ── AI Provider ────────────────────────────────────────────────────────
    # "openrouter" → uses OPENROUTER_API_KEY with OpenAI-compatible client
    # "anthropic"  → uses ANTHROPIC_API_KEY (or pi's auth if key is blank)
    AI_PROVIDER: str = os.getenv("AI_PROVIDER", "openrouter")
    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "")
    ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "")
    AI_MODEL: str = os.getenv("AI_MODEL", "anthropic/claude-3-5-sonnet")

    # ── Processing ─────────────────────────────────────────────────────────
    INVOICE_FOLDER: str = os.getenv("INVOICE_FOLDER", "INBOX")
    MAX_EMAILS: int = int(os.getenv("MAX_EMAILS", "200"))

    def validate(self) -> None:
        """Raise early if critical config is missing."""
        if not self.GMAIL_USER:
            raise ValueError("GMAIL_USER must be set in .env")

        # Require OAuth if set, otherwise fall back to App Password
        using_oauth = all([self.OAUTH_CLIENT_ID, self.OAUTH_CLIENT_SECRET, self.OAUTH_REFRESH_TOKEN])
        using_imap  = bool(self.GMAIL_APP_PASSWORD)

        if not using_oauth and not using_imap:
            raise ValueError(
                "Gmail credentials missing. Either:\n"
                "  Option A (Gmail API — recommended): set OAUTH_CLIENT_ID, "
                "OAUTH_CLIENT_SECRET, OAUTH_REFRESH_TOKEN in .env\n"
                "             Run: python scripts/setup_oauth.py\n"
                "  Option B (IMAP): set GMAIL_APP_PASSWORD in .env"
            )

        if self.AI_PROVIDER == "openrouter" and not self.OPENROUTER_API_KEY:
            raise ValueError("OPENROUTER_API_KEY must be set when AI_PROVIDER=openrouter")


settings = Settings()
