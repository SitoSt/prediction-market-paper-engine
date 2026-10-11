import httpx
import pytest
from pydantic import SecretStr

from prediction_engine.memecoin.dexscreener import DEX_PAIRS_URL, DexScreenerClient
from prediction_engine.memecoin.http import HttpxJsonClient, RateLimitedError
from prediction_engine.memecoin.jupiter import JUPITER_VERIFIED_URL, JupiterClient


class FakeAny:
    def __init__(self, payload):
        self.payload, self.calls = payload, []

    async def get_any(self, url, *, headers=None):
        self.calls.append((url, headers))
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


@pytest.mark.asyncio
async def test_get_any_returns_arrays_sends_headers_and_a_user_agent():
    seen = {}

    def handler(request):
        seen["key"] = request.headers.get("x-api-key")
        seen["agent"] = request.headers.get("user-agent")
        return httpx.Response(200, json=[{"id": "a"}])

    client = HttpxJsonClient(min_interval_seconds=0, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert await client.get_any("https://x.test/a", headers={"x-api-key": "k"}) == [{"id": "a"}]
    assert seen["key"] == "k" and seen["agent"] and "python-httpx" not in seen["agent"]
    with pytest.raises(ValueError):
        await client.get_json("https://x.test/a")           # get_json is still object-only


@pytest.mark.asyncio
async def test_get_any_maps_429_to_rate_limited():
    client = HttpxJsonClient(
        min_interval_seconds=0,
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(429, headers={"retry-after": "0"}))),
    )
    with pytest.raises(RateLimitedError):
        await client.get_any("https://x.test/a")


@pytest.mark.asyncio
async def test_jupiter_sends_the_key_header_and_returns_dict_tokens_only():
    http = FakeAny([{"id": "m1"}, "junk", {"id": "m2"}])
    tokens = await JupiterClient(http, SecretStr("the-key")).verified_tokens()
    assert [t["id"] for t in tokens] == ["m1", "m2"]
    assert http.calls == [(JUPITER_VERIFIED_URL, {"x-api-key": "the-key"})]


@pytest.mark.asyncio
async def test_jupiter_without_a_key_sends_no_header_and_rejects_non_arrays():
    http = FakeAny({"error": "x"})
    with pytest.raises(ValueError) as error:
        await JupiterClient(http, None).verified_tokens()
    assert http.calls[0][1] is None and "the-key" not in str(error.value)


@pytest.mark.asyncio
async def test_dexscreener_returns_the_pair_items_for_up_to_30_addresses():
    http = FakeAny({"schemaVersion": "1.0.0", "pairs": [{"pairAddress": "A"}, "junk", {"pairAddress": "B"}]})
    items = await DexScreenerClient(http).pairs(["A", "B"])
    assert [item["pairAddress"] for item in items] == ["A", "B"]
    assert http.calls == [(DEX_PAIRS_URL.format(addresses="A,B"), None)]


@pytest.mark.asyncio
async def test_dexscreener_null_pairs_is_an_empty_list_and_bad_inputs_are_errors():
    assert await DexScreenerClient(FakeAny({"pairs": None, "pair": None})).pairs(["A"]) == []
    with pytest.raises(ValueError):
        await DexScreenerClient(FakeAny({})).pairs([])
    with pytest.raises(ValueError):
        await DexScreenerClient(FakeAny({})).pairs([f"P{i}" for i in range(31)])
    with pytest.raises(ValueError):
        await DexScreenerClient(FakeAny(["not", "an", "object"])).pairs(["A"])


@pytest.mark.asyncio
async def test_dexscreener_lets_transport_errors_and_429_propagate():
    with pytest.raises(RateLimitedError):
        await DexScreenerClient(FakeAny(RateLimitedError(0))).pairs(["A"])
    with pytest.raises(OSError):
        await DexScreenerClient(FakeAny(OSError("down"))).pairs(["A"])


VALID = "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2"


@pytest.mark.asyncio
@pytest.mark.strict_addresses
async def test_dexscreener_never_sends_an_invalid_address_and_counts_it():
    http = FakeAny({"pairs": []})
    client = DexScreenerClient(http)
    await client.pairs([VALID, "bad/../x", "short"])
    assert http.calls == [(DEX_PAIRS_URL.format(addresses=VALID), None)] and client.invalid_dropped == 2
    assert await client.pairs(["short"]) == [] and len(http.calls) == 1             # nothing valid: no request at all
