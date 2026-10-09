import json
from datetime import timedelta

import httpx
import pytest
from memecoin_helpers import NOW, raw_item

from prediction_engine.cli import main
from prediction_engine.memecoin.http import HttpxJsonClient, RateLimitedError
from prediction_engine.memecoin.storage import SnapshotRepository
from prediction_engine.storage import Database

RANGE = ["--from", "2026-10-09T00:00:00Z", "--to", "2026-10-10T00:00:00Z"]


def seed(data_dir):
    database = Database.open(data_dir / "memecoin.db")
    repo = SnapshotRepository(database)
    for pool in ("p1", "p2"):
        for seconds, price in [(0, "0.01"), (10, "0.01"), (30, "0.02"), (60, "0.02"), (90, "0.02")]:
            repo.append("solana", pool, "geckoterminal", NOW + timedelta(seconds=seconds), raw_item(pool, price=price))
    database.close()


def toml(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text("[memecoin]\nrug_rate = 0\nmax_slippage = 0.5\nmax_open_positions = 5\n")
    return str(path)


def test_replay_writes_a_run_and_prints_the_report(tmp_path, capsys):
    seed(tmp_path)
    main(["memecoin", "replay", "--strategy", "new_pool_momentum", *RANGE, "--data-dir", str(tmp_path),
          "--config", toml(tmp_path), "--run-id", "meme-cli"])
    payload = json.loads(capsys.readouterr().out)
    assert payload["run_id"] == "meme-cli" and payload["status"] == "completed"
    assert payload["positions"]["opened"] == 2 and payload["database"].endswith("meme-cli.db")
    assert (tmp_path / "meme-cli.db").exists()
    with pytest.raises(SystemExit) as error:
        main(["memecoin", "replay", "--strategy", "new_pool_momentum", *RANGE, "--data-dir", str(tmp_path),
              "--config", toml(tmp_path), "--run-id", "meme-cli"])
    assert error.value.code == 2 and "already exists" in capsys.readouterr().err


def test_replay_requires_a_recording_and_valid_times(tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        main(["memecoin", "replay", *RANGE, "--data-dir", str(tmp_path)])
    assert error.value.code == 2 and "no paper database" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["memecoin", "replay", "--from", "2026-10-09", "--to", "2026-10-10", "--data-dir", str(tmp_path)])
    assert "must include a timezone" in capsys.readouterr().err


def test_report_finds_a_replay_run_and_adds_rug_sensitivity(tmp_path, capsys):
    seed(tmp_path)
    main(["memecoin", "replay", "--strategy", "new_pool_momentum", *RANGE, "--data-dir", str(tmp_path),
          "--config", toml(tmp_path), "--run-id", "meme-cli"])
    capsys.readouterr()
    main(["memecoin", "report", "--run-id", "meme-cli", "--data-dir", str(tmp_path), "--config", toml(tmp_path),
          "--rug-rates", "0,0.5,1", *RANGE])
    payload = json.loads(capsys.readouterr().out)
    assert [row["rug_rate"] for row in payload["rug_sensitivity"]] == [0.0, 0.5, 1.0]
    main(["memecoin", "report", "--run-id", "nope", "--data-dir", str(tmp_path)])
    assert "unknown run" in json.loads(capsys.readouterr().out)["error"]


def test_report_rug_rates_need_a_range(tmp_path, capsys):
    seed(tmp_path)
    main(["memecoin", "replay", "--strategy", "no_trade", *RANGE, "--data-dir", str(tmp_path), "--run-id", "r"])
    capsys.readouterr()
    with pytest.raises(SystemExit):
        main(["memecoin", "report", "--run-id", "r", "--data-dir", str(tmp_path), "--rug-rates", "0,1"])
    assert "requires --from and --to" in capsys.readouterr().err


def test_compare_lists_strategies_in_request_order_without_a_best(tmp_path, capsys):
    seed(tmp_path)
    main(["memecoin", "compare", "--strategies", "random_eligible,new_pool_momentum,no_trade", *RANGE,
          "--data-dir", str(tmp_path), "--config", toml(tmp_path)])
    payload = json.loads(capsys.readouterr().out)
    assert [row["strategy"] for row in payload["strategies"]] == ["random_eligible", "new_pool_momentum", "no_trade"]
    assert "best" not in {key for row in payload["strategies"] for key in row}
    assert "no strategy is selected as best" in payload["note"]
    assert len(list(tmp_path.glob("*.db"))) == 1, "compare writes no databases besides the recording"
    with pytest.raises(SystemExit):
        main(["memecoin", "compare", "--strategies", "moon", *RANGE, "--data-dir", str(tmp_path)])


def test_collect_uses_the_memecoin_database_and_closes_the_client(tmp_path, monkeypatch):
    created = {}

    class StubClient:
        def __init__(self, **kwargs):
            created["interval"] = kwargs["min_interval_seconds"]
            created["closed"] = False

        async def aclose(self):
            created["closed"] = True

    class StubCollector:
        def __init__(self, settings, http, snapshots, **kwargs):
            created["collector"] = True

        async def run(self, stop_event):
            created["ran"] = True

    monkeypatch.setattr("prediction_engine.memecoin.cli.HttpxJsonClient", StubClient)
    monkeypatch.setattr("prediction_engine.memecoin.cli.Collector", StubCollector)

    main(["memecoin", "collect", "--data-dir", str(tmp_path), "--log-level", "ERROR"])

    assert created == {"interval": 3.0, "closed": True, "collector": True, "ran": True}
    assert (tmp_path / "memecoin.db").exists()


@pytest.mark.asyncio
async def test_http_client_spaces_requests_and_maps_429():
    sleeps = []
    clock = {"now": 100.0}

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        clock["now"] += seconds

    def handler(request):
        if request.url.path.endswith("limited"):
            return httpx.Response(429, headers={"retry-after": "12"}, json={})
        if request.url.path.endswith("list"):
            return httpx.Response(200, json=[1])
        return httpx.Response(200, json={"data": []})

    client = HttpxJsonClient(
        min_interval_seconds=3, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        monotonic=lambda: clock["now"], sleep=fake_sleep,
    )
    assert await client.get_json("https://x.test/a") == {"data": []}
    assert await client.get_json("https://x.test/b") == {"data": []}
    assert sleeps and abs(sleeps[0] - 3) < 1e-9, "the second request waits out the minimum interval"
    with pytest.raises(RateLimitedError) as limited:
        await client.get_json("https://x.test/limited")
    assert limited.value.retry_after == 12
    with pytest.raises(ValueError):
        await client.get_json("https://x.test/list")
    await client.aclose()
