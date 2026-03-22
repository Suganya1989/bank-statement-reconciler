"""
matcher.py
──────────
Match extracted Invoice objects against BankTransaction rows.

Matching strategy (in order of confidence):
  1. EXACT   — same amount (within tolerance) + date within DATE_WINDOW days
  2. FUZZY   — same amount + fuzzy vendor-name match against bank description
  3. AMOUNT  — amount-only match when no date/name signal is available

Each invoice is matched to at most ONE bank transaction (greedy, best-score first).
Each bank transaction is matched to at most ONE invoice.

Returns a ReconciliationResult with three buckets:
  - matched          : List[(Invoice, BankTransaction, confidence, score)]
  - unmatched_invoices   : List[Invoice]
  - unmatched_bank_debits: List[BankTransaction]
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import List, Optional, Tuple

from bank_reconciler.models import BankTransaction
from invoice_processor.models import Invoice
from utils.logger import get_logger

logger = get_logger(__name__)

# ── Tuning knobs ───────────────────────────────────────────────────────────────
AMOUNT_TOLERANCE  = 0.04   # 4% — handles delivery charges, GST rounding
DATE_WINDOW       = 7      # days either side of invoice date to look for bank txn
NAME_SCORE_CUTOFF = 0.30   # minimum difflib ratio to consider a name match

# ── UPI merchant handle → vendor keyword mapping ───────────────────────────────
# Bank narrations often contain UPI handles; map them to invoice vendor keywords
_UPI_VENDOR_MAP = [
    ("zomato",          ["zomato", "eternal", "chulha", "mad over", "kanti", "baskin",
                         "himesh", "truecakes", "anand sweets", "iyengars"]),
    ("swiggy",          ["swiggy", "kwickbox", "instamart"]),
    ("amazon",          ["amazon"]),
    ("cycle pure",      ["cycle.in", "cycle pure"]),
    ("decathlon",       ["decathlon"]),
    ("blinkit",         ["blinkit", "grofers"]),
    ("razorpay",        ["razorpay"]),
    ("uber",            ["uber"]),
    ("google play",     ["google", "openai", "chatgpt"]),
    ("playstore",       ["google", "openai", "chatgpt"]),
    ("mygate",          ["brigade", "society", "maintenance"]),
    ("banayantre",      ["et money", "banayantree", "nps", "kfintech"]),
    ("zfwhospitality",  ["zfw", "aashirvaad"]),
    ("sweetkaramcoffee",["sweet karam"]),
    ("chalasani",       ["chalasani", "ntt data"]),
    ("ketto",           ["ketto"]),
]


def _upi_vendor_boost(bank_desc: str, invoice_vendor: str) -> float:
    """Return 0.4 bonus score if bank UPI handle maps to the invoice vendor."""
    desc_lower   = bank_desc.lower()
    vendor_lower = invoice_vendor.lower()
    for upi_keyword, vendor_keywords in _UPI_VENDOR_MAP:
        if upi_keyword in desc_lower:
            if any(kw in vendor_lower for kw in vendor_keywords):
                return 0.4
    return 0.0


# ── Helpers ────────────────────────────────────────────────────────────────────

def _normalise(text: str) -> str:
    """Lowercase, strip punctuation/extra spaces for fuzzy comparison."""
    text = text.lower()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _amounts_match(a: float, b: float) -> bool:
    if a == 0 or b == 0:
        return False
    return abs(a - b) / max(a, b) <= AMOUNT_TOLERANCE


def _date_distance(inv_date: Optional[str], txn_date: str) -> Optional[int]:
    """Return absolute day difference, or None if either date is missing/invalid."""
    if not inv_date or not txn_date:
        return None
    try:
        d1 = date.fromisoformat(inv_date)
        d2 = date.fromisoformat(txn_date)
        return abs((d1 - d2).days)
    except ValueError:
        return None


def _name_score(vendor: str, description: str) -> float:
    """Fuzzy similarity between invoice vendor and bank narration."""
    v = _normalise(vendor)
    d = _normalise(description)
    if not v or not d:
        return 0.0

    # SequenceMatcher ratio
    ratio = difflib.SequenceMatcher(None, v, d).ratio()

    # Bonus: if any significant word from vendor appears in description
    vendor_words = [w for w in v.split() if len(w) > 3]
    for word in vendor_words:
        if word in d:
            ratio = min(1.0, ratio + 0.2)
            break

    return ratio


# ── Match result ───────────────────────────────────────────────────────────────

@dataclass
class MatchedPair:
    invoice: Invoice
    transaction: BankTransaction
    confidence: str          # "HIGH", "MEDIUM", "LOW"
    score: float             # composite 0-1 score
    match_reason: str        # human-readable explanation


@dataclass
class ReconciliationResult:
    matched: List[MatchedPair]                 = field(default_factory=list)
    unmatched_invoices: List[Invoice]          = field(default_factory=list)
    unmatched_bank_debits: List[BankTransaction] = field(default_factory=list)

    # Stats
    @property
    def total_invoices(self) -> int:
        return len(self.matched) + len(self.unmatched_invoices)

    @property
    def total_bank_debits(self) -> int:
        return len(self.matched) + len(self.unmatched_bank_debits)

    @property
    def match_rate(self) -> float:
        if self.total_invoices == 0:
            return 0.0
        return len(self.matched) / self.total_invoices * 100

    @property
    def matched_amount(self) -> float:
        return sum(p.invoice.amount for p in self.matched)

    @property
    def unmatched_invoice_amount(self) -> float:
        return sum(i.amount for i in self.unmatched_invoices)

    @property
    def unmatched_bank_amount(self) -> float:
        return sum(t.debit for t in self.unmatched_bank_debits)


# ── Core matching logic ────────────────────────────────────────────────────────

def _score_pair(inv: Invoice, txn: BankTransaction) -> Tuple[float, str, str]:
    """
    Return (score, confidence, reason) for an invoice-transaction candidate pair.
    Score is 0-1; pairs below a useful threshold should be discarded.
    """
    if not _amounts_match(inv.amount, txn.debit):
        return 0.0, "NONE", "amount mismatch"

    date_dist = _date_distance(inv.invoice_date, txn.date)
    name_sim  = _name_score(inv.vendor, txn.description)

    # Base score from amount match
    score = 0.4

    # Date component (up to +0.4)
    if date_dist is not None:
        if date_dist == 0:
            score += 0.4
        elif date_dist <= DATE_WINDOW:
            score += 0.4 * (1 - date_dist / DATE_WINDOW)
        else:
            # Date too far — reject unless name is very strong
            if name_sim < 0.6:
                return 0.0, "NONE", f"date too far ({date_dist} days)"
            score += 0.05  # small residual

    # Name component (up to +0.2)
    score += name_sim * 0.2

    # UPI vendor mapping bonus (up to +0.4)
    upi_boost = _upi_vendor_boost(txn.description, inv.vendor)
    score = min(1.0, score + upi_boost)

    # Determine confidence
    if score >= 0.75:
        confidence = "HIGH"
    elif score >= 0.55:
        confidence = "MEDIUM"
    else:
        confidence = "LOW"

    reason_parts = []
    reason_parts.append(f"amount match ({inv.amount:.2f}~{txn.debit:.2f})")
    if date_dist is not None:
        reason_parts.append(f"{date_dist}d apart")
    if name_sim >= NAME_SCORE_CUTOFF:
        reason_parts.append(f"name similarity {name_sim:.0%}")

    return score, confidence, " | ".join(reason_parts)


def _group_split_invoices(invoices: List[Invoice]) -> List[Invoice]:
    """
    Zomato splits one payment into: restaurant invoice + platform fee invoice.
    The bank pays a single combined amount. Merge these so matching works.
    Returns a new invoice list with split pairs replaced by a combined invoice.
    """
    from copy import deepcopy

    # Find Zomato platform fee invoices (Eternal Limited, ~14-15 INR)
    fee_invoices  = [i for i in invoices
                     if "eternal" in i.vendor.lower() and i.amount < 20]
    other_invoices = [i for i in invoices if i not in fee_invoices]

    merged = list(other_invoices)
    used_fees = set()

    for fee_inv in fee_invoices:
        if id(fee_inv) in used_fees:
            continue
        # Find a restaurant invoice on the same date from same order
        partner = None
        for inv in other_invoices:
            if (inv.invoice_date == fee_inv.invoice_date
                    and "zomato" in (inv.email_subject or "").lower()
                    and inv not in [p for p in merged if p in other_invoices]):
                partner = inv
                break
        if partner:
            # Create a combined invoice
            combined          = deepcopy(partner)
            combined.amount   = round(partner.amount + fee_inv.amount, 2)
            combined.description = f"{partner.description or ''} + platform fee"
            combined.invoice_number = None
            merged.append(combined)
            merged.remove(partner)
            used_fees.add(id(fee_inv))
            logger.debug(
                "Merged split invoice: %s %.2f + %.2f = %.2f",
                partner.vendor, partner.amount, fee_inv.amount, combined.amount,
            )
        else:
            merged.append(fee_inv)

    return merged


def reconcile(
    invoices: List[Invoice],
    transactions: List[BankTransaction],
    debit_only: bool = True,
) -> ReconciliationResult:
    """
    Match invoices against bank transactions.

    Args:
        invoices:     Extracted Invoice objects (from invoice agent)
        transactions: Parsed BankTransaction rows
        debit_only:   If True, only consider debit transactions for matching

    Returns:
        ReconciliationResult
    """
    bank_pool = [t for t in transactions if (t.is_debit if debit_only else True)]

    # Merge Zomato split invoices before matching
    invoices = _group_split_invoices(invoices)

    logger.info(
        "Reconciling %d invoice(s) against %d bank debit(s) ...",
        len(invoices), len(bank_pool),
    )

    # Build candidate matrix: (score, inv_idx, txn_idx, confidence, reason)
    candidates: List[Tuple[float, int, int, str, str]] = []

    for i, inv in enumerate(invoices):
        if inv.amount <= 0:
            continue
        for j, txn in enumerate(bank_pool):
            score, confidence, reason = _score_pair(inv, txn)
            if score > 0:
                candidates.append((score, i, j, confidence, reason))

    # Sort by score descending — greedy best-first matching
    candidates.sort(key=lambda x: x[0], reverse=True)

    matched_inv_idx:  set = set()
    matched_txn_idx:  set = set()
    matched_pairs: List[MatchedPair] = []

    for score, i, j, confidence, reason in candidates:
        if i in matched_inv_idx or j in matched_txn_idx:
            continue
        matched_inv_idx.add(i)
        matched_txn_idx.add(j)
        matched_pairs.append(MatchedPair(
            invoice=invoices[i],
            transaction=bank_pool[j],
            confidence=confidence,
            score=score,
            match_reason=reason,
        ))

    unmatched_invoices    = [inv for i, inv in enumerate(invoices) if i not in matched_inv_idx]
    unmatched_bank_debits = [txn for j, txn in enumerate(bank_pool) if j not in matched_txn_idx]

    # Sort outputs by date
    matched_pairs.sort(key=lambda p: p.invoice.invoice_date or "")
    unmatched_invoices.sort(key=lambda i: i.invoice_date or "")
    unmatched_bank_debits.sort(key=lambda t: t.date)

    result = ReconciliationResult(
        matched=matched_pairs,
        unmatched_invoices=unmatched_invoices,
        unmatched_bank_debits=unmatched_bank_debits,
    )

    logger.info(
        "Reconciliation complete — %d matched | %d unmatched invoices | %d unmatched bank debits",
        len(matched_pairs), len(unmatched_invoices), len(unmatched_bank_debits),
    )
    logger.info(
        "Match rate: %.1f%%  |  Matched: INR %.2f  |  Unmatched invoices: INR %.2f  |  Unmatched bank: INR %.2f",
        result.match_rate,
        result.matched_amount,
        result.unmatched_invoice_amount,
        result.unmatched_bank_amount,
    )

    return result
