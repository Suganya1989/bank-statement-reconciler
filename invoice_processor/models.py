"""
models.py
─────────
Pydantic models shared across the invoice pipeline.
"""

from typing import List, Optional

from pydantic import BaseModel, Field


class Invoice(BaseModel):
    """A single extracted invoice."""

    vendor: str = Field(description="Vendor / supplier name")
    amount: float = Field(description="Total invoice amount (numeric, no currency symbol)")
    currency: str = Field(default="USD", description="ISO 4217 currency code, e.g. USD, EUR, INR")
    invoice_date: Optional[str] = Field(
        default=None, description="Invoice date in YYYY-MM-DD format"
    )
    invoice_number: Optional[str] = Field(default=None, description="Invoice / receipt number")
    description: Optional[str] = Field(
        default=None, description="Brief description of the product or service"
    )
    # Provenance — filled by the agent tools, not the LLM extraction
    email_uid: Optional[int] = Field(default=None, description="Source email UID")
    email_subject: Optional[str] = Field(default=None, description="Source email subject")
    email_from: Optional[str] = Field(default=None, description="Source email sender")
    source: Optional[str] = Field(
        default=None,
        description="Where the data came from: 'email_body' or the PDF filename",
    )
    pdf_link: Optional[str] = Field(
        default=None,
        description="Hyperlink to the source PDF (local path or Google Drive URL)",
    )


class ExtractionResult(BaseModel):
    """Final result returned by the PydanticAI invoice agent."""

    invoices: List[Invoice] = Field(default_factory=list)
    total_emails_scanned: int = Field(default=0)
    emails_with_invoices: int = Field(default=0)
    skipped_emails: int = Field(default=0)
    notes: str = Field(default="")
