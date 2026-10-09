"""Registry, single-strategy replay, compare, and the user strategy template."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_service import (
    ScriptedConnection,
    build_service,
    crossing_messages,
    run_service,
)
from test_strategies import make_context, make_event, make_settings

from prediction_engine.cli import main
from prediction_engine.strategies import Strategy
from prediction_engine.strategies.registry import RegistryError, build_registry

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "strategies_user" / "_template.py"
SPEC = f"{TEMPLATE}:TopOfBookUnderround"
RANGE = ["--from", "2000-01-01T00:00:00Z", "--to", "2100-01-01T00:00:00Z"]

NOOP = '''
class Noop:
    name = "noop"
    version = "1"
    config_identity = "noop"
    def on_event(self, event, context):
        return []
'''


def record(tmp_path):
    return asyncio.run(run_service(build_service(tmp_path, connections=[ScriptedConnection(crossing_messages())])))


def test_builtins_listed_first_and_user_directory_discovered(tmp_path):
    (tmp_path / "noop.py").write_text(NOOP)
    (tmp_path / "_skipped.py").write_text(NOOP.replace("noop", "skipped"))
    registry = build_registry(tmp_path)
    assert registry.names() == ["complete_set", "momentum", "noop"]
    assert registry.source("complete_set").startswith("built-in")
    assert isinstance(registry.create("noop", make_settings()), Strategy)


def test_registry_rejects_shadowing_unknown_and_bad_modules(tmp_path):
    shadow = tmp_path / "shadow.py"
    shadow.write_text(NOOP.replace('"noop"', '"complete_set"'))
    with pytest.raises(RegistryError, match="already registered"):
        build_registry(None, [f"{shadow}:Noop"])
    with pytest.raises(RegistryError, match="unknown strategy"):
        build_registry(None).create("nope", make_settings())
    with pytest.raises(RegistryError, match="not a Strategy"):
        build_registry(None, [f"{shadow}:Missing"])
    broken = tmp_path / "broken.py"
    broken.write_text("raise RuntimeError('boom')")
    with pytest.raises(RegistryError, match="failed to import"):
        build_registry(None, [f"{broken}:X"])


def test_strategies_command_lists_registry(tmp_path, capsys):
    main(["strategies", "--strategies-dir", str(tmp_path), "--strategy-module", SPEC, "--json"])
    names = [row["name"] for row in json.loads(capsys.readouterr().out)]
    assert names == ["complete_set", "momentum", "example-underround"]


def test_template_example_emits_content_derived_intents_with_net_edge():
    now = datetime(2026, 10, 8, 12, tzinfo=UTC)
    strategy = build_registry(None, [SPEC]).create("example-underround", make_settings())
    context = make_context(now)  # asks 0.40 + 0.40 -> cost 0.80
    first = strategy.on_event(make_event(now), context)
    again = strategy.on_event(make_event(now), context)
    assert [i.intent_id for i in first] == [i.intent_id for i in again]
    assert len(first) == 2 and all(i.risk_constraints["net_edge"] > 0 for i in first)
    assert first[0].risk_constraints["pair_id"] == first[1].risk_constraints["pair_id"]
    assert strategy.on_event(make_event(now, event_type="trade"), context) == []


def zero_latency_config(tmp_path):
    # The recording uses the real clock; with latency a deferred intent never sees a later event.
    path = tmp_path / "zero-latency.toml"
    path.write_text('[app]\nmode = "paper"\nassets = ["BTC"]\nlatency_ms = 0\n')
    return str(path)


def test_replay_runs_one_strategy_in_isolation(tmp_path, capsys):
    record(tmp_path)
    main(["replay", "--config", zero_latency_config(tmp_path), *RANGE, "--data-dir", str(tmp_path), "--strategy", "momentum", "--run-id", "only-momentum"])
    assert json.loads(capsys.readouterr().out)["fills"] == 0
    main(["replay", "--config", zero_latency_config(tmp_path), *RANGE, "--data-dir", str(tmp_path), "--strategy", "complete_set", "--run-id", "only-cs"])
    assert json.loads(capsys.readouterr().out)["fills"] > 0
    with pytest.raises(SystemExit):
        main(["replay", "--config", zero_latency_config(tmp_path), *RANGE, "--data-dir", str(tmp_path), "--strategy", "nope"])
    with pytest.raises(SystemExit):
        main(["replay", "--config", zero_latency_config(tmp_path), *RANGE, "--data-dir", str(tmp_path), "--strategy-module", SPEC, "--run-id", "x"])


def test_compare_lists_strategies_in_requested_order_without_a_best(tmp_path, capsys):
    record(tmp_path)
    main(["compare", "--config", zero_latency_config(tmp_path), "--strategies", "momentum,complete_set", *RANGE, "--data-dir", str(tmp_path),
          "--strategies-dir", str(tmp_path / "none")])
    payload = json.loads(capsys.readouterr().out)
    assert [entry["strategy"] for entry in payload["strategies"]] == ["momentum", "complete_set"]
    momentum, complete_set = payload["strategies"]
    assert momentum["fills"] == 0 and complete_set["fills"] > 0
    for key in ("fees", "realized_pnl", "marked_pnl", "rejected_by_reason", "caveats"):
        assert key in complete_set
    assert "best" not in json.dumps(payload).replace("none is selected as best", "")
    assert not list(tmp_path.glob("compare-*.db")), "default compare leaves no databases behind"


def test_compare_keeps_databases_on_request_and_rejects_duplicates(tmp_path, capsys):
    record(tmp_path)
    out = tmp_path / "kept"
    main(["compare", "--config", zero_latency_config(tmp_path), "--strategies", "complete_set", *RANGE, "--data-dir", str(tmp_path), "--output-dir", str(out)])
    assert list(out.glob("compare-complete_set-*.db"))
    capsys.readouterr()
    with pytest.raises(SystemExit):
        main(["compare", "--config", zero_latency_config(tmp_path), "--strategies", "complete_set,complete_set", *RANGE, "--data-dir", str(tmp_path)])
