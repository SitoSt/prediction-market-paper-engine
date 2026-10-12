"""Structural guarantees of the read-only web package. They fail if someone later adds a way to write."""

import ast
import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "src" / "prediction_engine" / "web"
ALLOWED_ENGINE_IMPORTS = {"prediction_engine.config", "prediction_engine.memecoin.normalize"}
WRITE_SQL = re.compile(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|VACUUM|ATTACH)\b|PRAGMA\s+(?!query_only)")


def sources():
    return sorted(WEB.glob("*.py"))


def engine_imports(path):
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names if alias.name.startswith("prediction_engine")}
        elif isinstance(node, ast.ImportFrom):
            if node.level == 1:
                continue  # inside the web package
            module = node.module or ""
            if node.level >= 2:
                module = f"prediction_engine.{module}".rstrip(".")
            if module.startswith("prediction_engine"):
                found.add(module)
    return found


def test_web_package_only_imports_the_allowed_engine_modules():
    assert sources(), "web package not found"
    for path in sources():
        extra = engine_imports(path) - ALLOWED_ENGINE_IMPORTS
        assert not extra, f"{path.name} imports engine modules that can write or trade: {sorted(extra)}"


def test_web_package_contains_no_write_sql():
    for path in sources():
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not WRITE_SQL.search(node.value), f"{path.name}: {node.value[:70]!r}"


def test_only_readers_opens_databases():
    for path in sources():
        if path.name != "readers.py":
            assert "sqlite3.connect" not in path.read_text(), path.name


def test_web_package_does_not_start_collectors_or_network_clients():
    for path in sources():
        text = path.read_text()
        for forbidden in ("httpx", "websockets.asyncio.client", "RecordService", "collector"):
            assert forbidden not in text, f"{path.name} mentions {forbidden}"
