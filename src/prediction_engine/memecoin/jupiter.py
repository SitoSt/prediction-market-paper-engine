"""Jupiter Token API client: the verified-token list (a JSON array, ~5 MB). Free key, read only."""

from __future__ import annotations

from pydantic import SecretStr

from .http import AnyJsonHttp

JUPITER_VERIFIED_URL = "https://api.jup.ag/tokens/v2/tag?query=verified"


class JupiterClient:
    def __init__(self, http: AnyJsonHttp, api_key: SecretStr | None):
        self._http = http
        self._api_key = api_key

    async def verified_tokens(self) -> list[dict]:
        headers = {"x-api-key": self._api_key.get_secret_value()} if self._api_key else None
        payload = await self._http.get_any(JUPITER_VERIFIED_URL, headers=headers)
        if not isinstance(payload, list):
            raise ValueError("unexpected Jupiter payload: expected a JSON array")  # noqa: TRY004
        return [item for item in payload if isinstance(item, dict)]
