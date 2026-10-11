"""DexScreener primary source: up to 30 pairs per call (documented limit 300 requests/min, no key)."""

from __future__ import annotations

from . import addresses as _addresses
from .http import AnyJsonHttp

DEX_PAIRS_URL = "https://api.dexscreener.com/latest/dex/pairs/solana/{addresses}"
MAX_ADDRESSES = 30


class DexScreenerClient:
    def __init__(self, http: AnyJsonHttp):
        self._http = http
        self.invalid_dropped = 0

    async def pairs(self, addresses: list[str]) -> list[dict]:
        if not 1 <= len(addresses) <= MAX_ADDRESSES:
            raise ValueError("DexScreener takes between 1 and 30 pair addresses per call")
        valid = [address for address in addresses if _addresses.is_valid_address(address)]
        self.invalid_dropped += len(addresses) - len(valid)      # never put an unchecked string into a URL
        if not valid:
            return []
        addresses = valid
        payload = await self._http.get_any(DEX_PAIRS_URL.format(addresses=",".join(addresses)))
        if not isinstance(payload, dict):
            raise ValueError("unexpected DexScreener payload: expected a JSON object")  # noqa: TRY004
        return [item for item in (payload.get("pairs") or []) if isinstance(item, dict)]
