"""Loads the stage code the pipeline wraps, which predates packaging.

The modules in kb/experiments, kb/gold, kb/linking and kb/works import each other by bare name and
put their own folders on sys.path. This file is the one place the pipeline does the same, so the
rest of kb/pipeline imports normally. Each wrapped module is loaded from its path under a name of
its own to avoid collisions with stage module names in kb/pipeline/stages/.
"""

from __future__ import annotations

import functools
import hashlib
import importlib
import importlib.util
import sys
import threading
from pathlib import Path
from types import ModuleType

KB = Path(__file__).resolve().parents[1]
FOLDERS = ("experiments", "gold", "benchmark", "linking", "works", "intake", "compare")
_LOCK = threading.RLock()


def _paths() -> None:
    for name in FOLDERS:
        p = str(KB / name)
        if p not in sys.path:
            sys.path.append(p)


def module(name: str) -> ModuleType:
    """A wrapped module by its bare name, e.g. `link_match`, `ledger`, `check_bytes`."""
    with _LOCK:
        _paths()
        return importlib.import_module(name)


def file(relative: str, as_name: str) -> ModuleType:
    """A wrapped module by its path under kb/, loaded once under `as_name`."""
    with _LOCK:
        if as_name in sys.modules:
            return sys.modules[as_name]
        path = KB / relative
        if not path.is_file():
            raise ModuleNotFoundError(f"kb/{relative} is not in this checkout")
        _paths()
        spec = importlib.util.spec_from_file_location(as_name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[as_name] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            del sys.modules[as_name]
            raise
        return mod


def exists(relative: str) -> bool:
    return (KB / relative).is_file()


def entities_sha(folder: Path) -> str:
    """One hash of the entity files of a record store: the names, kinds and links a stage that
    matches against the store reads."""
    files = sorted(folder.glob("*.jsonl"))
    return hashlib.sha256(
        "|".join(f"{f.name}:{hashlib.sha256(f.read_bytes()).hexdigest()}" for f in files).encode()
    ).hexdigest()[:16]


@functools.cache
def entities() -> str:  # pragma: no cover - reads the whole store; tests pass their own
    return entities_sha(KB.parent / "data/entities")
