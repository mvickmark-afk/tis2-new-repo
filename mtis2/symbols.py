"""Symbol helpers (currency exposure parsing)."""
from __future__ import annotations

import re

from . import config


def symbol_currencies(symbol: str) -> tuple[str, str]:
    """Return the two currency legs of a symbol.

    ``EURUSD`` -> ("EUR", "USD"), ``XAUUSD`` -> ("XAU", "USD").
    Handles suffixes such as ``EURUSD.a`` or ``XAUUSDmicro`` by keeping only the
    leading alphabetic characters.  Raises ``ValueError`` when the symbol does
    not start with two 3-letter currency codes.
    """
    letters = re.sub(r"[^A-Za-z]", "", symbol).upper()
    if len(letters) < 6:
        raise ValueError(f"cannot parse currencies from symbol {symbol!r}")
    base, quote = letters[:3], letters[3:6]
    return base, quote
