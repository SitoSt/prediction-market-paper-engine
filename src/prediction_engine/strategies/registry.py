"""Name-indexed strategy registry: built-ins plus user strategies loaded from local files.

SECURITY NOTE: loading a user strategy IMPORTS AND EXECUTES that Python file
with the privileges of the current user. Only load files you wrote or have
read. The registry adds no sandbox; its guarantees are structural (the class
must satisfy the ``Strategy`` protocol, names cannot shadow built-ins) and the
paper-only pipeline keeps a strategy's output to bounded ``OrderIntent``
objects that still pass through the risk gate. No live endpoint, signing, or
key exists in this codebase for a strategy to reach.

User classes are constructed as ``cls(settings=StrategySettings)`` when their
``__init__`` accepts a ``settings`` argument, otherwise as ``cls()``.
"""

from __future__ import annotations

import importlib.util
import inspect
import re
import sys
from collections.abc import Callable
from pathlib import Path

from prediction_engine.config import StrategySettings

from .base import Strategy
from .complete_set import COMPLETE_SET_STRATEGY_NAME, CompleteSetStrategy
from .momentum import MOMENTUM_STRATEGY_NAME, MomentumStrategy

StrategyFactory = Callable[[StrategySettings], Strategy]
_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
DEFAULT_USER_DIRECTORY = Path("strategies_user")


class RegistryError(ValueError):
    """A strategy could not be found, loaded, or registered."""


def _is_strategy_class(candidate: object) -> bool:
    return (
        inspect.isclass(candidate)
        and isinstance(getattr(candidate, "name", None), str)
        and isinstance(getattr(candidate, "version", None), str)
        and callable(getattr(candidate, "on_event", None))
        and "config_identity" in dir(candidate)
    )


def _factory_for(cls: type) -> StrategyFactory:
    try:
        takes_settings = "settings" in inspect.signature(cls).parameters
    except (TypeError, ValueError):
        takes_settings = False

    def build(settings: StrategySettings) -> Strategy:
        return cls(settings=settings) if takes_settings else cls()

    return build


def _import_file(path: Path):
    path = Path(path)
    if not path.is_file() or path.suffix != ".py":
        raise RegistryError(f"strategy module must be an existing .py file: {path}")
    module_name = f"prediction_engine_user_{re.sub(r'[^0-9a-zA-Z_]', '_', path.stem)}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RegistryError(f"cannot load strategy module: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        sys.modules.pop(module_name, None)
        raise RegistryError(f"failed to import {path}: {type(exc).__name__}: {exc}") from exc
    return module


class StrategyRegistry:
    """Maps strategy names to factories; registration order is listing order."""

    def __init__(self) -> None:
        self._entries: dict[str, tuple[StrategyFactory, str]] = {}

    def register(self, name: str, factory: StrategyFactory, *, source: str) -> None:
        if not _NAME_PATTERN.match(name):
            raise RegistryError(f"invalid strategy name {name!r}: use lowercase letters, digits, '_' or '-'")
        if name in self._entries:
            raise RegistryError(f"strategy name {name!r} is already registered ({self._entries[name][1]})")
        self._entries[name] = (factory, source)

    def names(self) -> list[str]:
        return list(self._entries)

    def source(self, name: str) -> str:
        return self._entries[name][1]

    def create(self, name: str, settings: StrategySettings) -> Strategy:
        if name not in self._entries:
            raise RegistryError(f"unknown strategy {name!r}; available: {', '.join(self._entries) or 'none'}")
        strategy = self._entries[name][0](settings)
        if not isinstance(strategy, Strategy) or strategy.name != name:
            raise RegistryError(f"strategy {name!r} did not build a Strategy named {name!r}")
        return strategy

    def load_module(self, spec: str) -> str:
        """Register the class in ``path.py:ClassName`` under the class's ``name``; returns that name."""
        path_text, separator, class_name = spec.rpartition(":")
        if not separator or not path_text or not class_name:
            raise RegistryError(f"expected PATH.py:ClassName, got {spec!r}")
        module = _import_file(Path(path_text))
        cls = getattr(module, class_name, None)
        if not _is_strategy_class(cls):
            raise RegistryError(f"{class_name} in {path_text} is not a Strategy (needs name, version, config_identity, on_event)")
        self.register(cls.name, _factory_for(cls), source=f"{path_text}:{class_name}")
        return cls.name

    def load_directory(self, directory: Path) -> list[str]:
        """Register every Strategy class defined in ``directory/*.py`` (files starting with ``_`` are skipped)."""
        directory = Path(directory)
        if not directory.is_dir():
            return []
        loaded: list[str] = []
        for path in sorted(directory.glob("*.py")):
            if path.name.startswith("_"):
                continue
            module = _import_file(path)
            for class_name, cls in sorted(vars(module).items()):
                if _is_strategy_class(cls) and cls.__module__ == module.__name__:
                    self.register(cls.name, _factory_for(cls), source=f"{path}:{class_name}")
                    loaded.append(cls.name)
        return loaded


def build_registry(
    user_directory: Path | None = DEFAULT_USER_DIRECTORY, modules: tuple[str, ...] | list[str] = (),
) -> StrategyRegistry:
    """Built-ins, then ``user_directory`` strategies, then each explicit ``path.py:Class`` module."""
    registry = StrategyRegistry()
    registry.register(COMPLETE_SET_STRATEGY_NAME, lambda s: CompleteSetStrategy(settings=s), source="built-in (benchmark)")
    registry.register(MOMENTUM_STRATEGY_NAME, lambda s: MomentumStrategy(settings=s), source="built-in (benchmark)")
    if user_directory is not None:
        registry.load_directory(user_directory)
    for spec in modules:
        registry.load_module(spec)
    return registry
