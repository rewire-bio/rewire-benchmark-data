"""What the model steps of a run were asked and what they answered, kept beside the run's events.

The events file (`events.py`) holds names, counts and seconds. This file, `<run>.trace.jsonl` in
the same folder, holds the words: one JSON line per thing a stage did that a person tuning the
pipeline has to read.

    stage_start, stage_end, stage_error   the same rows as the events file, so one file reads in order
    model_call      one question: system text, content, the answer, stop reason, stored or asked
    agent_task      one agent session as it starts: the stored answer's key, system text, prompt, tools
    agent_pass      each pass of a session: the prompt (the nudge on a second pass) and the tools allowed
    agent_message   each message of a session as it arrives: the agent's text, each tool call with its
                    input, each tool result whole, with whether it was an error (a denied call is one)
    agent_result    how the session ended: stop, turns, answers, and the calls kept with a stored answer
    reader_call     one page sent to the PDF table reader: the prompt, the reply text or the error
    reader_page     what the reader made of a page: the file, the page number, tables or no answer

Every row has `n` (its order in the run), `at`, and the paper and stage it belongs to. A text longer
than LONG characters is written once, in a `text` row, and named by its hash wherever it is used:
a paper's text is sent with many questions. A long string with no space in it (an image) is not kept,
only its hash and length.

`pipeline trace --paper <id>` prints one paper's rows in order.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

SUFFIX = ".trace.jsonl"
LONG = 400  # characters: a longer text is written once and named by its hash
SHOWN = 300  # characters of a long text that `render` prints unless asked for all of it


class Trace:
    def __init__(self, path: Path, now: Callable[[], str]):
        self.path, self.now = path, now
        self.seen: set[str] = set()
        self.n = 0
        self._lock = threading.Lock()
        self._file: TextIO | None = None

    def _write(self, row: dict) -> None:
        if self._file is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._file = self.path.open("a")
        self._file.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        self._file.flush()

    def packed(self, value: Any) -> Any:
        """`value` with each long text replaced by its hash; the text is written the first time."""
        if isinstance(value, str) and len(value) > LONG:
            sha = hashlib.sha256(value.encode()).hexdigest()[:16]
            if not any(c.isspace() for c in value[:LONG]):
                return {"blob": sha, "chars": len(value)}
            if sha not in self.seen:
                self.seen.add(sha)
                self._write({"kind": "text", "sha": sha, "text": value})
            return {"text": sha, "chars": len(value)}
        if isinstance(value, bytes):
            return {"blob": hashlib.sha256(value).hexdigest()[:16], "bytes": len(value)}
        if isinstance(value, dict):
            return {str(k): self.packed(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [self.packed(v) for v in value]
        return value

    def keep(self, kind: str, work: str | None, stage: str | None, **fields: Any) -> None:
        with self._lock:
            body = self.packed(fields)
            self.n += 1
            self._write({"n": self.n, "at": self.now(), "kind": kind, "work": work, "stage": stage, **body})

    def close(self) -> None:
        with self._lock:
            if self._file is not None:
                self._file.close()
                self._file = None


def blocks(content: Any) -> list[dict]:
    """The parts of an agent message, by what they carry: the SDK's block classes are not imported."""
    out: list[dict] = []
    for block in content if isinstance(content, list) else []:
        if isinstance(getattr(block, "name", None), str) and hasattr(block, "input"):
            out.append(
                {"tool_use": block.name.rsplit("__", 1)[-1], "id": getattr(block, "id", None), "input": block.input}
            )
        elif hasattr(block, "tool_use_id"):
            out.append(
                {
                    "tool_result": block.tool_use_id,
                    "is_error": bool(getattr(block, "is_error", False)),
                    "content": getattr(block, "content", None),
                }
            )
        elif isinstance(getattr(block, "text", None), str):
            out.append({"text": block.text})
        elif isinstance(getattr(block, "thinking", None), str):
            out.append({"thinking": block.thinking})
    return out


def latest(root: Path) -> Path | None:
    files = sorted((root / "derived" / "runs").glob(f"*{SUFFIX}"), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def read(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text().splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:  # a line still being written
            continue
    return rows


def shown(value: Any, texts: dict[str, str], full: bool) -> Any:
    """`value` with each named text put back: whole, or its first SHOWN characters."""
    if isinstance(value, dict):
        if set(value) == {"text", "chars"} and value["text"] in texts:
            text = texts[value["text"]]
            return text if full else f"{text[:SHOWN]} ... ({value['chars']} characters, text {value['text']})"
        return {k: shown(v, texts, full) for k, v in value.items()}
    if isinstance(value, list):
        return [shown(v, texts, full) for v in value]
    return value


def render(rows: list[dict], work: str, stage: str | None = None, full: bool = False) -> str:
    """One paper's rows in the order they were written: a line per row, then its longer fields."""
    texts = {r["sha"]: r["text"] for r in rows if r.get("kind") == "text"}
    lines: list[str] = []
    for r in rows:
        if r.get("kind") == "text" or (r.get("work") or "").lower() != work.lower():
            continue
        if stage and r.get("stage") != stage:
            continue
        short, long = [], []
        for key, value in r.items():
            if key in ("n", "at", "kind", "work", "stage") or value is None:
                continue
            value = shown(value, texts, full)
            if isinstance(value, str | int | float | bool) and len(str(value)) <= 80 and "\n" not in str(value):
                short.append(f"{key}={value}")
            else:
                text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1)
                long.append(f"  {key}:\n" + "\n".join("    " + line for line in text.splitlines()))
        lines.append(f"{r['n']} {r['at']} {r['stage']} {r['kind']} {' '.join(short)}".rstrip())
        lines += long
    return "\n".join(lines)
