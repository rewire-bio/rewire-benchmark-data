"""Arm: predictions already made elsewhere, read from `dir`/<paper id>.jsonl (adapter output).

For putting earlier harness runs in the ledger beside new arms. A paper with no file is skipped,
not scored as empty. `label` names the run and `models` records the model ids it used.
"""
from __future__ import annotations

import json
from pathlib import Path

NAME = "stored"
MODELS: list[str] = []


def extract(folder: Path, prepass_dir: Path, config: dict) -> list[dict] | None:
    path = Path(config["dir"]) / f"{folder.name}.jsonl"
    if not path.exists():
        return None
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
