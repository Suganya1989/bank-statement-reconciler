import io
import logging
import re
import sys


def mask_email(address: str) -> str:
    """
    Redact an e-mail address (or RFC-5322 "Display Name <addr>" string)
    so it is safe to write to logs.

    Examples
    --------
    >>> mask_email("alice@example.com")
    'a***@example.com'
    >>> mask_email("Alice Smith <alice.smith@corp.io>")
    'Alice Smith <a***@corp.io>'
    >>> mask_email("")
    ''
    """
    if not address:
        return address

    def _redact(addr: str) -> str:
        """Mask the local part of a bare e-mail address."""
        m = re.match(r'^([^@\s]{1})([^@\s]*)(@.+)$', addr.strip())
        if m:
            return f"{m.group(1)}***{m.group(3)}"
        # Fallback: not a recognisable e-mail — keep first char only
        return addr[:1] + "***" if addr else addr

    # Handle "Display Name <addr@domain>" format
    angle = re.match(r'^(.*?)<([^>]+)>\s*$', address)
    if angle:
        display, addr = angle.group(1), angle.group(2)
        return f"{display}<{_redact(addr)}>"

    return _redact(address)


def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)

    if not logger.handlers:
        logger.setLevel(logging.INFO)

        # Force UTF-8 output so Unicode characters work on Windows (CP1252)
        utf8_stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
        handler = logging.StreamHandler(utf8_stdout)
        handler.setLevel(logging.INFO)

        fmt = logging.Formatter(
            "[%(asctime)s] %(levelname)-8s %(name)s - %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(fmt)
        logger.addHandler(handler)

    return logger
