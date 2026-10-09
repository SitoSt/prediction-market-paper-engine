# ruff: noqa: RUF059  (tests unpack the shared `build` tuple and use different parts of it)
import asyncio
from datetime import timedelta

import pytest
from memecoin_helpers import NOW, raw_item

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.collector import GT_BASE, Collector
from prediction_engine.memecoin.http import RateLimitedError
from prediction_engine.memecoin.storage import SnapshotRepository
from prediction_engine.storage import Database


class FakeHttp:
    def __init__(self, responses):
        self.responses = responses            # url -> payload | Exception | list of those (consumed in order)
        self.calls: list[str] = []

    async def get_json(self, url):
        self.calls.append(url)
        value = self.responses[url]
        if isinstance(value, list):
            value = value.pop(0) if len(value) > 1 else value[0]
        if isinstance(value, Exception):
            raise value
        return value


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


def new_pools_url(network):
    return f"{GT_BASE}/networks/{network}/new_pools?page=1"


def multi_url(network, *addresses):
    return f"{GT_BASE}/networks/{network}/pools/multi/{','.join(addresses)}"


def build(tmp_path, responses, **overrides):
    fields = {"networks": ["solana"], "new_pools_poll_seconds": 60, "dense_sample_seconds": 60, "batch_size": 30}
    fields.update(overrides)
    settings = MemecoinSettings(**fields)
    database = Database.open(tmp_path / "m.db")
    repo = SnapshotRepository(database)
    http = FakeHttp(responses)
    clock = Clock()
    collector = Collector(settings, http, repo, clock=clock)
    return collector, http, repo, clock, database


def stored(repo, network="solana"):
    return list(repo.iter_range(NOW - timedelta(days=1), NOW + timedelta(days=1)))


@pytest.mark.asyncio
async def test_discovery_stores_raw_items_and_tracks_liquid_pools(tmp_path):
    payload = {"data": [raw_item("a", liquidity="9000"), raw_item("b", liquidity="10")]}   # b is below the tracking floor
    collector, http, repo, clock, db = build(tmp_path, {new_pools_url("solana"): payload})

    await collector.cycle()

    assert http.calls == [new_pools_url("solana")]
    assert [s.pool_address for s in stored(repo)] == ["a", "b"], "every item is stored raw, tracked or not"
    assert stored(repo)[0].raw == payload["data"][0]
    assert collector.stats["snapshots"] == 2
    assert list(collector._tracked) == [("solana", "a")]
    db.close()


@pytest.mark.asyncio
async def test_each_cycle_makes_at_most_one_request_and_samples_when_due(tmp_path):
    responses = {
        new_pools_url("solana"): {"data": [raw_item("a", liquidity="9000"), raw_item("b", liquidity="9000")]},
        multi_url("solana", "a", "b"): {"data": [raw_item("a", price="0.02", liquidity="9000"), raw_item("b", price="0.03", liquidity="9000")]},
    }
    collector, http, repo, clock, db = build(tmp_path, responses)
    await collector.cycle()                                  # discovery
    await collector.cycle()                                  # nothing is due yet: no request at all
    assert http.calls == [new_pools_url("solana")]

    responses[new_pools_url("solana")] = {"data": []}        # the next discovery lists no pools
    clock.advance(61)
    await collector.cycle()                                  # discovery is due again before sampling
    assert http.calls[-1] == new_pools_url("solana") and len(http.calls) == 2
    await collector.cycle()                                  # now the tracked pools are due
    assert http.calls[-1] == multi_url("solana", "a", "b") and len(http.calls) == 3

    prices = sorted(s.raw["attributes"]["base_token_price_usd"] for s in stored(repo))
    assert prices == ["0.01", "0.01", "0.02", "0.03"]
    db.close()


@pytest.mark.asyncio
async def test_sampling_batches_oldest_first_and_respects_the_batch_size(tmp_path):
    items = [raw_item(f"p{i}", liquidity="9000") for i in range(5)]
    responses = {new_pools_url("solana"): {"data": items}}
    collector, http, repo, clock, db = build(tmp_path, responses, batch_size=2, new_pools_poll_seconds=3600)
    await collector.cycle()
    clock.advance(61)
    responses[multi_url("solana", "p0", "p1")] = {"data": [raw_item("p0", liquidity="9000"), raw_item("p1", liquidity="9000")]}
    await collector.cycle()
    assert http.calls[-1] == multi_url("solana", "p0", "p1")
    db.close()


@pytest.mark.asyncio
async def test_networks_are_visited_round_robin(tmp_path):
    responses = {new_pools_url("solana"): {"data": []}, new_pools_url("base"): {"data": []}}
    collector, http, repo, clock, db = build(tmp_path, responses, networks=["solana", "base"])
    await collector.cycle()
    await collector.cycle()
    assert http.calls == [new_pools_url("solana"), new_pools_url("base")]
    db.close()


@pytest.mark.asyncio
async def test_malformed_items_are_stored_raw_counted_and_not_tracked(tmp_path):
    bad = raw_item("bad")
    bad["attributes"]["base_token_price_usd"] = "0"
    payload = {"data": [bad, "garbage", {"no": "attributes"}, raw_item("ok", liquidity="9000")]}
    collector, http, repo, clock, db = build(tmp_path, {new_pools_url("solana"): payload})
    await collector.cycle()
    assert [s.pool_address for s in stored(repo)] == ["bad", "ok"]
    assert collector.stats["malformed_item"] >= 3
    assert list(collector._tracked) == [("solana", "ok")]
    db.close()


@pytest.mark.asyncio
async def test_non_list_payload_is_counted_not_fatal(tmp_path):
    collector, http, repo, clock, db = build(tmp_path, {new_pools_url("solana"): {"data": "nope"}})
    await collector.cycle()
    assert collector.stats["malformed_payload"] == 1 and stored(repo) == []
    db.close()


@pytest.mark.asyncio
async def test_tracking_is_capped_and_old_pools_expire(tmp_path):
    items = [raw_item(f"p{i}", liquidity="9000") for i in range(4)]
    collector, http, repo, clock, db = build(
        tmp_path, {new_pools_url("solana"): {"data": items}}, max_tracked_pools=2, track_max_age_seconds=3600,
        new_pools_poll_seconds=3600,
    )
    await collector.cycle()
    assert len(collector._tracked) == 2
    clock.advance(10_000)                              # the pools are now older than track_max_age_seconds
    collector._due_batch("solana", clock())
    assert collector._tracked == {}
    db.close()


@pytest.mark.asyncio
async def test_missing_pools_in_a_batch_do_not_cause_hammering(tmp_path):
    responses = {
        new_pools_url("solana"): {"data": [raw_item("a", liquidity="9000")]},
        multi_url("solana", "a"): {"data": []},
    }
    collector, http, repo, clock, db = build(tmp_path, responses, new_pools_poll_seconds=3600)
    await collector.cycle()
    clock.advance(61)
    await collector.cycle()
    assert collector.stats["pool_missing"] == 1
    before = len(http.calls)
    await collector.cycle()                           # not due again until the interval passes
    assert len(http.calls) == before
    db.close()


@pytest.mark.asyncio
async def test_run_survives_rate_limits_and_errors_and_stops_on_request(tmp_path):
    responses = {new_pools_url("solana"): [RateLimitedError(30), ConnectionError("down"), ValueError("bad json"),
                                           {"data": [raw_item("a", liquidity="9000")]}]}
    collector, http, repo, clock, db = build(tmp_path, responses)
    stop = asyncio.Event()
    waits: list[float] = []

    async def fake_wait(event, seconds):
        waits.append(seconds)
        clock.advance(61)                             # discovery is due again on the next cycle
        if len(waits) >= 4:
            event.set()

    collector._wait = fake_wait
    await collector.run(stop)

    assert collector.stats["rate_limited"] == 1 and collector.stats["errors"] == 2
    assert waits[0] == 30, "a 429 waits at least its retry-after"
    assert waits[1] <= waits[2], "errors back off"
    assert [s.pool_address for s in stored(repo)] == ["a"]
    db.close()


@pytest.mark.asyncio
async def test_run_returns_immediately_when_already_stopped(tmp_path):
    collector, http, repo, clock, db = build(tmp_path, {})
    stop = asyncio.Event()
    stop.set()
    await collector.run(stop)
    assert http.calls == []
    db.close()


@pytest.mark.asyncio
async def test_a_rate_limit_with_a_zero_retry_after_still_cools_down(tmp_path):
    # Measured live: GeckoTerminal answers 429 with `retry-after: 0`; retrying at the request interval kept hitting the limit.
    collector, http, repo, clock, db = build(tmp_path, {new_pools_url("solana"): [RateLimitedError(0), {"data": []}]})
    stop = asyncio.Event()
    waits: list[float] = []

    async def fake_wait(event, seconds):
        waits.append(seconds)
        if len(waits) >= 2:
            event.set()

    collector._wait = fake_wait
    await collector.run(stop)
    assert waits[0] >= 15
    db.close()
