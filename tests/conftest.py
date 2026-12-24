"""Shared test setup.

Most feed tests use readable ids such as "poolA" or "mintA". The production validator (base58, 32..44 characters)
would reject them, so by default it is relaxed to "printable and safe inside a URL". Tests that exercise the real
rule carry `@pytest.mark.strict_addresses`.
"""

import pytest

from prediction_engine.memecoin import addresses


def _relaxed(value: object) -> bool:
    return isinstance(value, str) and bool(value) and value.isprintable() and not any(c in value for c in "/,?# ")


@pytest.fixture(autouse=True)
def _relaxed_addresses(request, monkeypatch):
    if request.node.get_closest_marker("strict_addresses") is None:
        monkeypatch.setattr(addresses, "is_valid_address", _relaxed)


@pytest.fixture(scope="module")
def feed_world(tmp_path_factory):
    """Plan D end-to-end tests: a feed backup with two real signals and an operator run (built once per module)."""
    from edge_run_helpers import build_world

    return build_world(tmp_path_factory.mktemp("feed_world"))
