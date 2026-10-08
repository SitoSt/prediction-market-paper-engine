# Task 1 implementation report

## Outcome

Implemented the paper-only project shell, typed configuration, CLI, starter documentation, sample TOML, and initial tests.

## What changed

- Added Python 3.12+ package metadata with `httpx`, `websockets`, and `pydantic` runtime dependencies and pytest tooling as development extras.
- Added `AppConfig` with strict extra-field rejection; the only supported mode is `paper`. Defaults cover BTC, ETH, SOL, XRP, DOGE, HYPE, BNB, €50/€100 paper portfolios, conservative feed timeouts/reconnect values, strategy placeholders, risk limits, and latency.
- Added optional `REFERENCE_FEED_API_KEY` environment support using Pydantic `SecretStr`, which redacts credentials in representations.
- Added `record`, `replay --from/--to --speed`, and `report --run-id` parser commands. Until their services land, each produces a clear parser error with exit code 2.
- Added setup/usage and paper-only caveats, `.env.example`, sample configuration, and `data/.gitkeep`. Existing `.gitignore` already covered `.env`, SQLite/WAL files, caches, and build output, so it needed no change.
- Added configuration and CLI tests.

## Verification

- TDD red check: initial config/CLI tests failed collection because `prediction_engine` did not yet exist.
- TDD red check: new environment-credential test failed because the setting was not yet wired.
- Focused and full suite: `python3 -m pytest -q` — 13 passed.
- CLI help and replay help checked using `PYTHONPATH=src python3 -m prediction_engine ...`.
- `git diff --check` passed.
- Reviewed package/config/docs for live-order and wallet dependencies; none are present. The phrase “no live trading mode, order signing, or wallet integration” appears in README as an explicit exclusion.

## Concern / limitation

Editable installation could not be completed in this environment: the default pip build isolation attempted to reach PyPI with network access unavailable, and disabling build isolation then hit a host Python install permission error. The package entry point itself was exercised directly via `PYTHONPATH=src`; this does not indicate a source or CLI failure.

## Round 1 review fixes

- Changed `config/example.toml` to use direct `[feed]`, `[reference_feed]`, `[strategy]`, and `[risk]` tables. Updated `load_config` to map those tables directly into the matching `AppConfig` fields while still rejecting unknown keys. Added a regression test that loads the checked-in example through `load_config` and checks representative feed, strategy, and risk values.
- Added a non-negative argparse type for replay speed. Zero remains valid for instantaneous replay; negative values now fail during parsing with `must be non-negative`. The new CLI test first failed because `-1` reached the unimplemented-service error, then passed after the parser validation change.
- Focused and full verification after review fixes: `python3 -m pytest tests/test_config.py tests/test_cli.py -q` — 15 passed; `python3 -m pytest -q` — 15 passed. `git diff --check` passed.
