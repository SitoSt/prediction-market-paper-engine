"""Solana addresses (mints and pool addresses) are base58, 32 to 44 characters. Anything else never enters a URL."""

from __future__ import annotations

import re

_BASE58 = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")


def is_valid_address(value: object) -> bool:
    return isinstance(value, str) and _BASE58.fullmatch(value) is not None
