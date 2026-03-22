"""
models.py
─────────
BankTransaction — a single debit/credit row from a bank statement CSV.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class BankTransaction:
    """One row from a bank statement CSV."""

    date: str                          # normalised YYYY-MM-DD
    description: str                   # narration / particulars
    debit: float                       # 0.0 if credit row
    credit: float                      # 0.0 if debit row
    balance: Optional[float] = None
    ref_number: Optional[str] = None
    raw_row: dict = field(default_factory=dict, repr=False)

    @property
    def is_debit(self) -> bool:
        return self.debit > 0

    @property
    def amount(self) -> float:
        """Absolute transaction amount (debit or credit)."""
        return self.debit if self.is_debit else self.credit
