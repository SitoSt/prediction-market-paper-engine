import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from memecoin_helpers import dex_item
from pydantic import SecretStr

from prediction_engine.memecoin.feed_storage import FeedRepository
from prediction_engine.memecoin.gecko import (
    KEYED_BASE,
    KEYLESS_BASE,
    CapReached,
    CoinGeckoClient,
    DailyCallCounter,
    MonthlyCallCounter,
    _decimal,
)
from prediction_engine.memecoin.pins import pin_tokens
from prediction_engine.memecoin.secondary import SecondaryStatus
from prediction_engine.storage import Database

NOW = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)


def tokens_payload(*entries):
    """entries: (mint, pool, base_mint, reserve) -> a tokens/multi?include=top_pools response."""
    data, included = [], []
    for mint, pool, base, reserve in entries:
        data.append({"id": f"solana_{mint}", "type": "token", "attributes": {"address": mint},
                     "relationships": {"top_pools": {"data": [{"id": f"solana_{pool}", "type": "pool"}]}}})
        included.append({"id": f"solana_{pool}", "type": "pool", "attributes": {"address": pool, "reserve_in_usd": reserve},
                         "relationships": {"base_token": {"data": {"id": f"solana_{base}", "type": "token"}}}})
    return {"data": data, "included": included}


def pool_payload(pool, reserve, price="1.5"):
    return {"data": [{"id": f"solana_{pool}", "type": "pool", "attributes": {
        "address": pool, "reserve_in_usd": reserve, "base_token_price_usd": price}}]}


class FakeAny:
    def __init__(self, payload):
        self.payload, self.calls = payload, []

    async def get_any(self, url, *, headers=None):
        self.calls.append((url, headers))
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class FakeDex:
    def __init__(self, items):
        self.items, self.requests = items, []

    async def pairs(self, addresses):
        self.requests.append(list(addresses))
        return [item for item in self.items if item["pairAddress"] in addresses]


def make_gecko(db, payload, *, cap=100, key="demo-key", daily_cap=None):
    repo = FeedRepository(db)
    http = FakeAny(payload)
    counter = MonthlyCallCounter(repo, cap)
    daily = DailyCallCounter(repo, daily_cap) if daily_cap is not None else None
    return CoinGeckoClient(http, SecretStr(key) if key else None, counter, dead_liquidity_usd=100, clock=lambda: NOW,
                           daily_counter=daily), http, counter, repo


@pytest.mark.asyncio
async def test_top_pools_reads_liquidity_and_orientation_with_the_keyed_base(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, http, counter, _ = make_gecko(db, tokens_payload(("A", "PA", "A", "90000.5"), ("B", "PB", "SOL", "70000")))
    found = await gecko.top_pools(["A", "B", "C"])
    url, headers = http.calls[0]
    assert url.startswith(KEYED_BASE) and url.endswith("/networks/solana/tokens/multi/A,B,C?include=top_pools")
    assert headers == {"x-cg-demo-api-key": "demo-key"}
    assert found["A"].pool_address == "PA" and found["A"].base_is_token and found["A"].liquidity_usd == Decimal("90000.5")
    assert not found["B"].base_is_token and "C" not in found
    assert counter.used(NOW) == 1
    db.close()


@pytest.mark.asyncio
async def test_without_a_key_the_keyless_base_is_used_and_no_header_is_sent(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, http, _, _ = make_gecko(db, tokens_payload(), key=None)
    await gecko.top_pools(["A"])
    assert http.calls[0][0].startswith(KEYLESS_BASE) and http.calls[0][1] is None
    db.close()


@pytest.mark.asyncio
async def test_the_real_sample_parses(tmp_path):
    db = Database.open(tmp_path / "m.db")
    sample = json.loads(Path("tests/fixtures/gecko_tokens_multi_sample.json").read_text())
    mints = [item["attributes"]["address"] for item in sample["data"]]
    gecko, _, _, _ = make_gecko(db, sample)
    found = await gecko.top_pools(mints)
    assert found and all(choice.pool_address for choice in found.values())
    db.close()


@pytest.mark.asyncio
async def test_the_monthly_cap_stops_calls_and_the_month_rolls_over(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, http, counter, _ = make_gecko(db, tokens_payload(("A", "PA", "A", "9")), cap=2)
    await gecko.top_pools(["A"])
    await gecko.top_pools(["A"])
    with pytest.raises(CapReached):
        await gecko.top_pools(["A"])
    assert len(http.calls) == 2 and counter.used(NOW) == 2
    assert counter.allow(datetime(2026, 11, 1, tzinfo=UTC))             # a new UTC month starts from zero
    db.close()


@pytest.mark.asyncio
async def test_the_counter_survives_reopening_the_database(tmp_path):
    db = Database.open(tmp_path / "m.db")
    MonthlyCallCounter(FeedRepository(db), 10).record(NOW)
    db.close()
    reopened = Database.open(tmp_path / "m.db")
    assert MonthlyCallCounter(FeedRepository(reopened), 10).used(NOW) == 1
    reopened.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("payload, status", [
    ({"data": []}, SecondaryStatus.DEAD),                                  # unknown pools are omitted
    (pool_payload("P", "5"), SecondaryStatus.DEAD),
    (pool_payload("P", "250000"), SecondaryStatus.ALIVE),
    (pool_payload("P", None), SecondaryStatus.UNAVAILABLE),                # liquidity unknown
    (["not", "an", "object"], SecondaryStatus.UNAVAILABLE),
    (OSError("down"), SecondaryStatus.UNAVAILABLE),
])
async def test_check_pool_classifies_and_never_raises(tmp_path, payload, status):
    db = Database.open(tmp_path / "m.db")
    gecko, _, _, _ = make_gecko(db, payload)
    assert (await gecko.check_pool("P")).status is status
    db.close()


@pytest.mark.asyncio
async def test_check_pool_is_unavailable_at_the_cap_and_makes_no_request(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, http, _, _ = make_gecko(db, pool_payload("P", "250000"), cap=0)
    assert (await gecko.check_pool("P")).status is SecondaryStatus.UNAVAILABLE and http.calls == []
    db.close()


@pytest.mark.asyncio
async def test_a_good_token_is_pinned_and_each_failure_has_its_reason(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, _, _, repo = make_gecko(db, tokens_payload(
        ("A", "PA", "A", "90000"), ("B", "PB", "SOL", "90000"), ("D", "PD", "D", "10"), ("E", "PE", "E", "90000")))
    dex = FakeDex([dex_item("PA", base="A"), dex_item("PD", base="D"), dex_item("PE", base="E", price=None)])
    report = await pin_tokens(gecko, dex, repo, ["A", "B", "C", "D", "E"], photo_id=1, now=NOW,
                              min_liquidity_usd=50000, received=NOW)
    assert report.pinned == ["A"]
    assert report.unpinnable == {"B": "token_not_base", "C": "no_top_pool", "D": "low_pool_liquidity", "E": "dex_unusable"}
    assert repo.pins()["A"].pool_address == "PA" and set(repo.pins()) == {"A"}
    assert len(dex.requests) == 1                                              # one DexScreener request for all candidates
    db.close()


@pytest.mark.asyncio
async def test_a_dex_pair_whose_base_is_another_token_is_unusable(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, _, _, repo = make_gecko(db, tokens_payload(("A", "PA", "A", "90000")))
    report = await pin_tokens(gecko, FakeDex([dex_item("PA", base="OTHER")]), repo, ["A"], photo_id=1, now=NOW,
                              min_liquidity_usd=1, received=NOW)
    assert report.unpinnable == {"A": "dex_unusable"} and repo.pins() == {}
    db.close()


@pytest.mark.asyncio
async def test_a_pin_never_changes_but_a_new_top_pool_is_recorded(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, http, _, repo = make_gecko(db, tokens_payload(("A", "PA", "A", "90000")))
    dex = FakeDex([dex_item("PA", base="A"), dex_item("PZ", base="A")])
    await pin_tokens(gecko, dex, repo, ["A"], photo_id=1, now=NOW, min_liquidity_usd=1, received=NOW)
    http.payload = tokens_payload(("A", "PZ", "A", "99000"))
    report = await pin_tokens(gecko, dex, repo, ["A"], photo_id=2, now=NOW, min_liquidity_usd=1, received=NOW)
    assert repo.pins()["A"].pool_address == "PA" and report.pinned == [] and report.changed == {"A": ("PA", "PZ")}
    events = db.connection.execute("SELECT mint, event FROM universe_pin_events").fetchall()
    assert [(e["mint"], e["event"]) for e in events] == [("A", "pool_changed")]
    db.close()


@pytest.mark.asyncio
async def test_a_reached_cap_skips_pinning_without_crashing(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, _, _, repo = make_gecko(db, tokens_payload(("A", "PA", "A", "90000")), cap=0)
    report = await pin_tokens(gecko, FakeDex([dex_item("PA", base="A")]), repo, ["A"], photo_id=1, now=NOW,
                              min_liquidity_usd=1, received=NOW)
    assert report.skipped_cap and report.pinned == [] and repo.pins() == {}
    db.close()


@pytest.mark.asyncio
async def test_a_pin_survives_reopening_the_database(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, _, _, repo = make_gecko(db, tokens_payload(("A", "PA", "A", "90000")))
    await pin_tokens(gecko, FakeDex([dex_item("PA", base="A")]), repo, ["A"], photo_id=1, now=NOW, min_liquidity_usd=1, received=NOW)
    db.close()
    reopened = Database.open(tmp_path / "m.db")
    assert FeedRepository(reopened).pins()["A"].pool_address == "PA"
    reopened.close()

def _malformed_payload():
    good_pool = {"id": "solana_PG", "type": "pool", "attributes": {"address": "PG", "reserve_in_usd": "9"},
                 "relationships": {"base_token": {"data": {"id": "solana_G"}}}}
    return {
        "data": [
            "a string", 7, None, [],
            {"id": "solana_R1", "relationships": ["x"]},
            {"id": "solana_R2", "relationships": {"top_pools": ["x"]}},
            {"id": "solana_R3", "relationships": {"top_pools": {"data": {"id": "solana_PG"}}}},
            {"id": "solana_R4", "relationships": {"top_pools": {"data": ["str", 5]}}},
            {"id": "solana_R5", "relationships": {"top_pools": {"data": [{"id": ["unhashable"]}]}}},
            {"id": 12, "relationships": {"top_pools": {"data": [{"id": "solana_PG"}]}}},
            {"id": "solana_R6", "relationships": {"top_pools": {"data": [{"id": "solana_PBAD"}]}}},
            {"id": "solana_R7", "relationships": {"top_pools": {"data": [{"id": "solana_PNUM"}]}}},
            {"id": "solana_R8", "relationships": {"top_pools": {"data": [{"id": "solana_PNAN"}]}}},
            {"id": "solana_R9", "relationships": {"top_pools": {"data": [{"id": "solana_PHUGE"}]}}},
            {"id": "solana_G", "relationships": {"top_pools": {"data": [{"id": "solana_PG"}]}}},
        ],
        "included": [
            "str", None, 3, [],
            {"id": "solana_PBAD", "attributes": "oops", "relationships": "oops"},
            {"id": "solana_PNUM", "attributes": {"address": 5}},
            {"id": "solana_PNAN", "attributes": {"address": "PNAN", "reserve_in_usd": "NaN"}, "relationships": {"base_token": []}},
            {"id": "solana_PHUGE", "attributes": {"address": "PHUGE", "reserve_in_usd": 10**400},
             "relationships": {"base_token": {"data": "solana_R9"}}},
            good_pool,
        ],
    }


@pytest.mark.asyncio
async def test_top_pools_skips_malformed_items_without_raising(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, _, _, _ = make_gecko(db, _malformed_payload())
    found = await gecko.top_pools(["G"])
    assert found["G"].pool_address == "PG" and found["G"].base_is_token
    assert set(found) <= {"G", "R8", "R9"}
    assert found.get("R8") is None or (found["R8"].liquidity_usd is None and not found["R8"].base_is_token)
    assert found.get("R9") is None or (found["R9"].liquidity_usd is None and not found["R9"].base_is_token)
    db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [{"data": "x", "included": "y"}, {"data": {"a": 1}, "included": {"b": 2}},
                                     {"data": None, "included": None}, {}])
async def test_top_pools_tolerates_wrong_container_types(tmp_path, payload):
    db = Database.open(tmp_path / "m.db")
    gecko, _, _, _ = make_gecko(db, payload)
    assert await gecko.top_pools(["A"]) == {}
    db.close()


@pytest.mark.asyncio
async def test_top_pools_rejects_a_non_object_payload_and_bad_batch_sizes(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, _, _, _ = make_gecko(db, ["not", "object"])
    with pytest.raises(ValueError):
        await gecko.top_pools(["A"])
    with pytest.raises(ValueError):
        await gecko.top_pools([])
    with pytest.raises(ValueError):
        await gecko.top_pools([f"M{i}" for i in range(31)])
    db.close()


@pytest.mark.parametrize("value", [None, "NaN", "inf", "-Infinity", 10**400, float("nan"), float("inf"), "abc", [], {}, "1e999999999"])
def test_decimal_returns_none_for_unusable_values(value):
    assert _decimal(value) is None


def test_decimal_keeps_finite_values():
    assert _decimal("12.5") == Decimal("12.5") and _decimal(3) == Decimal(3)


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    {"data": "x"}, {"data": [None, "s", 4, [], {"attributes": "x"}, {"attributes": {"address": "P", "reserve_in_usd": "NaN"}}]},
    {"data": [{"attributes": {"address": "P", "reserve_in_usd": "inf"}}]},
    {"data": [{"attributes": {"address": "P", "reserve_in_usd": 10**400}}]},
    {"data": [{"attributes": {"address": "P", "reserve_in_usd": "500", "base_token_price_usd": "NaN"}}]},
])
async def test_check_pool_never_raises_on_malformed_payloads(tmp_path, payload):
    db = Database.open(tmp_path / "m.db")
    gecko, _, _, _ = make_gecko(db, payload)
    result = await gecko.check_pool("P")
    assert result.status in set(SecondaryStatus)
    db.close()


@pytest.mark.asyncio
async def test_pin_tokens_survives_malformed_dexscreener_items(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, _, _, repo = make_gecko(db, tokens_payload(("A", "PA", "A", "90000"), ("B", "PB", "B", "90000")))

    class JunkDex:
        async def pairs(self, addresses):
            return ["str", 5, None, [], {"pairAddress": "PA", "baseToken": "x", "liquidity": []},
                    {"pairAddress": ["unhashable"]}, {"pairAddress": "PB", "chainId": "solana", "baseToken": 3}]

    report = await pin_tokens(gecko, JunkDex(), repo, ["A", "B"], photo_id=1, now=NOW, min_liquidity_usd=1, received=NOW)
    assert report.pinned == [] and report.unpinnable == {"A": "dex_unusable", "B": "dex_unusable"}
    db.close()


def multi_payload(*entries):
    """entries: (pool, reserve, price) -> a pools/multi response."""
    return {"data": [{"id": f"solana_{p}", "type": "pool", "attributes": {
        "address": p, "reserve_in_usd": r, "base_token_price_usd": price}} for p, r, price in entries]}


@pytest.mark.asyncio
async def test_check_pools_uses_one_request_and_classifies_every_pool(tmp_path):
    db = Database.open(tmp_path / "m.db")
    payload = multi_payload(("P1", "250000", "1.5"), ("P2", "5", "0.1"), ("P3", None, "2"))
    gecko, http, counter, _ = make_gecko(db, payload)
    results = await gecko.check_pools(["P1", "P2", "P3", "P4"])
    assert len(http.calls) == 1 and http.calls[0][0].endswith("/networks/solana/pools/multi/P1,P2,P3,P4")
    assert results["P1"].status is SecondaryStatus.ALIVE and results["P1"].price_usd == Decimal("1.5")
    assert results["P1"].liquidity_usd == 250000.0
    assert results["P2"].status is SecondaryStatus.DEAD                    # reserve below the dead floor
    assert results["P3"].status is SecondaryStatus.UNAVAILABLE             # reserve unknown
    assert results["P4"].status is SecondaryStatus.DEAD                    # omitted from a valid response
    assert set(results) == {"P1", "P2", "P3", "P4"} and counter.used(NOW) == 1
    db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [["not", "an", "object"], OSError("down")])
async def test_check_pools_marks_every_pool_unavailable_on_a_bad_answer(tmp_path, payload):
    db = Database.open(tmp_path / "m.db")
    gecko, _, _, _ = make_gecko(db, payload)
    results = await gecko.check_pools(["P1", "P2"])
    assert {a: r.status for a, r in results.items()} == {"P1": SecondaryStatus.UNAVAILABLE, "P2": SecondaryStatus.UNAVAILABLE}
    db.close()


@pytest.mark.asyncio
async def test_check_pools_takes_between_one_and_thirty_addresses(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, http, _, _ = make_gecko(db, {"data": []})
    for bad in ([], [f"P{i}" for i in range(31)]):
        with pytest.raises(ValueError):
            await gecko.check_pools(bad)
    assert len(await gecko.check_pools([f"P{i}" for i in range(30)])) == 30 and len(http.calls) == 1
    db.close()


@pytest.mark.asyncio
async def test_check_pools_reports_unavailable_when_the_cap_is_reached(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, http, _, _ = make_gecko(db, {"data": []}, cap=0)
    results = await gecko.check_pools(["P1", "P2"])
    assert all(r.status is SecondaryStatus.UNAVAILABLE for r in results.values()) and http.calls == []
    db.close()


@pytest.mark.asyncio
async def test_the_daily_cap_stops_calls_and_the_day_rolls_over(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, http, counter, repo = make_gecko(db, tokens_payload(("A", "PA", "A", "9")), daily_cap=2)
    await gecko.top_pools(["A"])
    await gecko.top_pools(["A"])
    with pytest.raises(CapReached):
        await gecko.top_pools(["A"])
    assert len(http.calls) == 2
    assert counter.used(NOW) == 2                                          # the monthly counter is recorded too
    assert repo.counter_get("2026-10-11", "coingecko_day") == 2
    daily = DailyCallCounter(repo, 2)
    assert daily.used(NOW) == 2 and not daily.allow(NOW)
    assert daily.allow(datetime(2026, 10, 12, tzinfo=UTC))                 # a new UTC day starts from zero
    db.close()


@pytest.mark.asyncio
async def test_both_counters_must_allow_and_both_are_recorded_before_the_request(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, _, _, repo = make_gecko(db, OSError("down"), cap=100, daily_cap=100)
    await gecko.check_pools(["P1"])                                        # the request failed, the calls still count
    assert repo.counter_get("2026-10", "coingecko") == 1 and repo.counter_get("2026-10-11", "coingecko_day") == 1
    full, http2, _, _ = make_gecko(db, {"data": []}, cap=1, daily_cap=100)
    assert (await full.check_pools(["P1"]))["P1"].status is SecondaryStatus.UNAVAILABLE and http2.calls == []
    db.close()


VALID_A = "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2"
VALID_B = "So11111111111111111111111111111111111111112"


@pytest.mark.asyncio
@pytest.mark.strict_addresses
async def test_gecko_never_sends_an_invalid_address(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, http, _, _ = make_gecko(db, {"data": []})
    await gecko.check_pools([VALID_A, "bad/x", VALID_B])
    assert http.calls[0][0].endswith(f"/pools/multi/{VALID_A},{VALID_B}")
    assert (await gecko.check_pools(["bad/x"])) == {} and len(http.calls) == 1
    await gecko.top_pools([VALID_A, "a,b"])
    assert http.calls[1][0].endswith(f"/tokens/multi/{VALID_A}?include=top_pools")
    assert await gecko.top_pools(["bad"]) == {} and len(http.calls) == 2
    assert gecko.invalid_dropped == 4
    db.close()


@pytest.mark.asyncio
@pytest.mark.strict_addresses
async def test_pin_tokens_drops_invalid_mints_and_invalid_candidate_pools(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, http, _, repo = make_gecko(db, tokens_payload((VALID_A, "bad/pool", VALID_A, "90000")))
    dex = FakeDex([])
    report = await pin_tokens(gecko, dex, repo, [VALID_A, "short-mint"], photo_id=1, now=NOW,
                              min_liquidity_usd=1, received=NOW)
    assert report.unpinnable == {"short-mint": "invalid_address", VALID_A: "invalid_address"} and report.invalid == 2
    assert dex.requests == [] and repo.pins() == {}
    assert http.calls[0][0].endswith(f"/tokens/multi/{VALID_A}?include=top_pools")
    db.close()


@pytest.mark.asyncio
@pytest.mark.strict_addresses
async def test_check_pool_returns_unavailable_for_an_invalid_address_and_makes_no_request(tmp_path):
    db = Database.open(tmp_path / "m.db")
    gecko, http, _, _ = make_gecko(db, {"data": []})
    assert (await gecko.check_pool("bad/x")).status is SecondaryStatus.UNAVAILABLE and http.calls == []
    db.close()
