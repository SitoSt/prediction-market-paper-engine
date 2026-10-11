"""Tiny `.env` reader (stdlib only). Real environment variables always win; values are never logged or returned."""

from __future__ import annotations

import os
from collections.abc import MutableMapping
from pathlib import Path


def load_env_file(path: Path, environ: MutableMapping[str, str] | None = None) -> list[str]:
    target = os.environ if environ is None else environ
    try:
        text = path.read_text(encoding="utf-8-sig")        # a BOM must not hide the first key
    except FileNotFoundError:
        return []
    loaded: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if not name or not value or name in target:
            continue
        target[name] = value
        loaded.append(name)
    return loaded
