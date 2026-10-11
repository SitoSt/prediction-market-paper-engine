import json
import logging
import os
import signal
import sqlite3

import pytest
from memecoin_helpers import dex_item

from prediction_engine.cli import build_parser, main
from prediction_engine.memecoin import cli as meme_cli
from prediction_engine.memecoin.feed import Feed

MINTS = ("mintA", "mintB", "mintC")
OLD = "2026-01-01T00:00:00Z"


def jup(mint):
    return {"id": mint, "symbol": mint.upper(), "liquidity": 500000, "firstPool": {"createdAt": OLD},
            "stats24h": {"buyVolume": 200000, "sellVolume": 200000},
            "audit": {"mintAuthorityDisabled": True, "freezeAuthorityDisabled": True}, "tags": []}


def gecko_payload(pools):
    """pools: mint -> pool address (a mint missing here has no top pool)."""
    data, included = [], []
    for mint, pool in pools.items():
        data.append({"id": f"solana_{mint}", "relationships": {"top_pools": {"data": [{"id": f"solana_{pool}"}]}}})
        included.append({"id": f"solana_{pool}", "attributes": {"address": pool, "reserve_in_usd": "900000"},
                         "relationships": {"base_token": {"data": {"id": f"solana_{mint}"}}}})
    return {"data": data, "included": included}


class FakeHttp:
    """Stands in for HttpxJsonClient; answers by URL and remembers the headers it was given."""

    def __init__(self, kind, tokens=MINTS, on_call=None):
        self.kind, self.tokens, self.on_call = kind, list(tokens), on_call
        self.headers, self.urls, self.closed = [], [], False

    async def get_any(self, url, *, headers=None):
        self.urls.append(url)
        self.headers.append(headers)
        if self.on_call:
            self.on_call()
        if self.kind == "jupiter":
            return [jup(mint) for mint in self.tokens]
        if self.kind == "gecko":
            return gecko_payload({mint: "pool" + mint[-1] for mint in self.tokens[:2]})   # the third has no top pool
        reference = meme_cli.load_config(None).memecoin.reference_sol_pool
        pairs = [dex_item("pool" + mint[-1], base=mint) for mint in self.tokens[:2]]
        return {"pairs": pairs + [dex_item(reference, base="So11111111111111111111111111111111111111112")]}

    async def aclose(self):
        self.closed = True


@pytest.fixture
def fakes(monkeypatch):
    """Patch the three client factories; returns the dict of created fakes (kinds can be overridden before main)."""
    created = {"overrides": {}}

    def factory(kind):
        def make(*args, **kwargs):
            fake = created["overrides"].get(kind) or FakeHttp(kind)
            created[kind] = fake
            return fake
        return make

    monkeypatch.setattr(meme_cli, "_make_dex_http", factory("dex"))
    monkeypatch.setattr(meme_cli, "_make_jupiter_http", factory("jupiter"))
    monkeypatch.setattr(meme_cli, "_make_gecko_http", factory("gecko"))
    monkeypatch.setattr(os, "environ", dict(os.environ))          # load_env_file edits are undone after the test
    for name in ("JUPITER_API_KEY", "COINGECKO_DEMO_API_KEY"):
        os.environ.pop(name, None)
    return created


def common(tmp_path, env_text=""):
    env = tmp_path / "test.env"
    env.write_text(env_text)
    return ["--data-dir", str(tmp_path), "--env-file", str(env)]


def test_the_parser_accepts_both_commands_and_the_env_file(tmp_path):
    parser = build_parser()
    feed = parser.parse_args(["memecoin", "feed", "--env-file", str(tmp_path / "e"), "--log-level", "ERROR"])
    assert feed.memecoin_command == "feed" and feed.env_file == tmp_path / "e" and feed.log_level == "ERROR"
    photo = parser.parse_args(["memecoin", "universe-photo"])
    assert photo.memecoin_command == "universe-photo" and str(photo.env_file) == ".env"


def test_universe_photo_prints_one_json_object_with_all_six_fields(tmp_path, capsys, fakes):
    main(["memecoin", "universe-photo", *common(tmp_path)])
    payload = json.loads(capsys.readouterr().out)
    assert set(payload) == {"photo_id", "tokens_seen", "tokens_passed", "pinned", "unpinnable", "gecko_calls_this_month"}
    assert payload["tokens_seen"] == 3 and payload["tokens_passed"] == 3
    assert payload["pinned"] == 2 and payload["unpinnable"] == {"no_top_pool": 1}
    assert payload["gecko_calls_this_month"] == 1
    assert all(fakes[kind].closed for kind in ("jupiter", "gecko", "dex"))


def test_universe_photo_reports_an_outage_and_exits_1(tmp_path, capsys, fakes):
    fakes["overrides"]["jupiter"] = FakeHttp("jupiter", tokens=())
    with pytest.raises(SystemExit) as exit_info:
        main(["memecoin", "universe-photo", *common(tmp_path)])
    assert exit_info.value.code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "universe_refresh_failed" and payload["stats"]["universe_errors"] == 1
    assert fakes["jupiter"].closed


def test_feed_stops_on_a_signal_exits_cleanly_and_leaves_the_photo_table(tmp_path, monkeypatch, fakes):
    import asyncio

    handlers = {}
    probe = asyncio.new_event_loop()
    loop_class = type(probe)
    probe.close()
    original = loop_class.add_signal_handler

    def record(self, number, callback, *args):
        handlers[number] = (callback, args)
        return original(self, number, callback, *args)

    monkeypatch.setattr(loop_class, "add_signal_handler", record)

    def deliver():
        callback, args = handlers[signal.SIGINT]               # what the OS would call; no real signal is sent
        callback(*args)

    fakes["overrides"]["jupiter"] = FakeHttp("jupiter", on_call=deliver)
    main(["memecoin", "feed", *common(tmp_path), "--log-level", "ERROR"])
    database = sqlite3.connect(tmp_path / "memecoin.db")
    try:
        assert database.execute("SELECT COUNT(*) FROM universe_photos").fetchone()[0] == 1
    finally:
        database.close()
    assert fakes["jupiter"].closed and fakes["gecko"].closed and fakes["dex"].closed


def test_a_sqlite_error_from_the_feed_is_not_swallowed(tmp_path, monkeypatch, fakes):
    async def broken(self, stop_event, wait=None):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(Feed, "run", broken)
    with pytest.raises(sqlite3.OperationalError):
        main(["memecoin", "feed", *common(tmp_path), "--log-level", "ERROR"])
    assert fakes["jupiter"].closed and fakes["dex"].closed


def test_keys_reach_the_clients_from_the_env_file_and_never_the_output(tmp_path, capsys, fakes):
    records = []

    class Collect(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = Collect()
    logging.getLogger("prediction_engine").addHandler(handler)
    try:
        main(["memecoin", "universe-photo", *common(tmp_path, "JUPITER_API_KEY=abc-test\nCOINGECKO_DEMO_API_KEY=xyz-test\n")])
    finally:
        logging.getLogger("prediction_engine").removeHandler(handler)
    assert fakes["jupiter"].headers == [{"x-api-key": "abc-test"}]
    assert fakes["gecko"].headers and all(h == {"x-cg-demo-api-key": "xyz-test"} for h in fakes["gecko"].headers)
    captured = capsys.readouterr()
    for secret in ("abc-test", "xyz-test"):
        assert secret not in captured.out and secret not in captured.err
        assert not any(secret in message for message in records)
