"""
pdf_unlocker.py
───────────────
Unlock (remove password from) a PDF and save an unlocked copy.

Usage as a standalone script:
    python utils/pdf_unlocker.py statement.pdf --password SUGA0112
    python utils/pdf_unlocker.py statement.pdf --password SUGA0112 --output unlocked.pdf

Usage in code:
    from utils.pdf_unlocker import unlock_pdf
    unlocked_path = unlock_pdf("statement.pdf", password="SUGA0112")
"""

from __future__ import annotations

import argparse
import os

import pikepdf

from utils.logger import get_logger

logger = get_logger(__name__)


def unlock_pdf(input_path: str, password: str, output_path: str = "") -> str:
    """
    Remove password protection from a PDF and save the unlocked copy.

    Args:
        input_path:  Path to the password-protected PDF
        password:    PDF password
        output_path: Where to save the unlocked PDF.
                     Defaults to same folder as input with '_unlocked' suffix.

    Returns:
        Path to the unlocked PDF file.

    Raises:
        ValueError: If the password is wrong or file is not a valid PDF.
    """
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"File not found: {input_path}")

    if not output_path:
        base, ext = os.path.splitext(input_path)
        output_path = f"{base}_unlocked{ext}"

    try:
        with pikepdf.open(input_path, password=password) as pdf:
            pdf.save(output_path)
    except pikepdf.PasswordError:
        raise ValueError(
            f"Wrong password for '{input_path}'.\n"
            f"Common formats:\n"
            f"  HDFC   : first 4 letters of name (UPPER) + DOB DDMM   e.g. SUGA0112\n"
            f"  ICICI  : first 4 letters of name + DOB DDMMYYYY        e.g. SUGA01121989\n"
            f"  SBI    : account number\n"
            f"  Axis   : DOB as DDMMYYYY                                e.g. 01121989\n"
            f"  Kotak  : DOB as DDMMYYYY\n"
        )
    except Exception as exc:
        raise ValueError(f"Could not unlock PDF: {exc}") from exc

    size_kb = os.path.getsize(output_path) // 1024
    logger.info("Unlocked PDF saved -> %s  (%d KB)", output_path, size_kb)
    return output_path


# ── Standalone CLI ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Remove password from a PDF bank statement.")
    parser.add_argument("input",        help="Path to the password-protected PDF")
    parser.add_argument("--password",   required=True, help="PDF password")
    parser.add_argument("--output",     default="",    help="Output path (optional)")
    args = parser.parse_args()

    try:
        out = unlock_pdf(args.input, password=args.password, output_path=args.output)
        print(f"Done! Unlocked PDF saved to: {out}")
    except (ValueError, FileNotFoundError) as e:
        print(f"ERROR: {e}")
