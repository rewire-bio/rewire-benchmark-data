"""The stage interface: input, output, version fingerprint and eval.

A stage turns the outputs of the stages before it into one output per paper, and scores that output
with its own eval. Its version is a hash of the files that shape its output, so a change to any of
them gives a new version and a new folder, `derived/<stage>/<version>/`, and the old outputs stay.
"""

from __future__ import annotations

import hashlib
import json
import threading
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel

from kb.pipeline.contracts import EvalResult, Work

ROOT = Path(__file__).resolve().parents[2]


class Skip(Exception):
    """A stage has nothing to do for this paper (no full text, files not in the cache)."""


class Stop(Exception):
    """The run must stop: the spend cap was reached."""


def out_of_credit(error: Exception) -> bool:
    """The API refused a call because the account's own spend limit is reached. No later paid call
    can succeed, so a stage turns this into Stop, as at the run's cap, and finished papers keep their
    outputs."""
    text = str(error)
    return any(sign in text for sign in ("usage limits", "credit balance", "Insufficient credits", "Payment Required"))


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fingerprint(files: Iterable[Path], settings: dict[str, Any] | None = None) -> str:
    """First 12 hex of a hash over each file's path (from the repo root) and bytes, and the settings."""
    h = hashlib.sha256()
    for path in sorted({Path(p).resolve() for p in files}):
        h.update(path.relative_to(ROOT).as_posix().encode() if path.is_relative_to(ROOT) else path.name.encode())
        h.update(sha256(path.read_bytes()).encode())
    h.update(json.dumps(settings or {}, sort_keys=True).encode())
    return h.hexdigest()[:12]


@dataclass
class Budget:
    """The spend allowed in one run, shared by every paid stage. When papers run at once, `shares`
    is how many: a stage is offered its share of what is left, so the stages running together
    cannot spend more than the cap between them."""

    cap_usd: float = 0.0
    spent_usd: float = 0.0
    shares: int = 1
    held_usd: float = 0.0  # the worst case of the calls running now (`take`)
    _lock: threading.Condition = field(default_factory=threading.Condition, repr=False, compare=False)
    _mine: threading.local = field(default_factory=threading.local, repr=False, compare=False)

    @property
    def left(self) -> float:
        return max(0.0, self.cap_usd - self.spent_usd - self.held_usd) / max(self.shares, 1)

    @property
    def mine(self) -> float:
        """What the calling thread has charged: one paper's spend when papers run at once."""
        return getattr(self._mine, "usd", 0.0)

    def charge(self, usd: float) -> None:
        with self._lock:
            self.spent_usd = round(self.spent_usd + usd, 6)
        self.own(usd)

    def own(self, usd: float) -> None:
        """Count spend already taken from the budget (`settle`) as the calling thread's."""
        self._mine.usd = round(self.mine + usd, 6)

    # A step that makes many paid calls at once (the metric agent) draws on the whole budget call by
    # call instead of a share fixed when its stage began: a large paper may then use what small
    # papers leave, and the calls of every paper together still cannot pass the cap.

    def take(self, worst: float) -> float | None:
        """Hold `worst`, the most one call can cost, and return what the call may spend. It waits
        while calls now running hold the room it needs, and returns None when it cannot fit alone."""
        with self._lock:
            while self.spent_usd + self.held_usd + worst >= self.cap_usd:
                if not self.held_usd:
                    return None
                self._lock.wait()
            self.held_usd += worst
            return self.cap_usd - self.spent_usd - self.held_usd + worst

    def settle(self, worst: float, usd: float) -> None:
        """Give back what `take` held and charge what the call cost."""
        with self._lock:
            self.held_usd = max(0.0, self.held_usd - worst)
            self.spent_usd = round(self.spent_usd + usd, 6)
            self._lock.notify_all()


@dataclass
class Context:
    """What every stage may use: the run's budget, a scratch folder and shared settings."""

    workdir: Path
    budget: Budget = field(default_factory=Budget)
    settings: dict[str, Any] = field(default_factory=dict)


class Stage(ABC):
    name: ClassVar[str]
    folder: ClassVar[str]  # derived/<folder>/<version>/
    output: ClassVar[type[BaseModel]]
    needs: ClassVar[tuple[str, ...]] = ()

    def ready(self) -> str | None:
        """None when the stage can run; else why not (it then runs as a stub)."""
        return None

    @abstractmethod
    def code_files(self) -> list[Path]:
        """The files whose bytes shape this stage's output."""

    def settings(self) -> dict[str, Any]:
        return {}

    def version(self) -> str:
        files = self.code_files()
        return fingerprint(files, self.settings()) if files else "stub"

    def contract(self) -> str:
        """12 hex of the sha256 of the output model's JSON Schema: changes when the contract does."""
        return sha256(json.dumps(self.output.model_json_schema(), sort_keys=True).encode())[:12]

    def describe(self) -> dict[str, Any]:
        """What makes this version, for the version folder's _version.json."""
        files = []
        for path in sorted({Path(p).resolve() for p in self.code_files()}):
            name = path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.name
            files.append({"path": name, "sha256": sha256(path.read_bytes())})
        return {
            "stage": self.name,
            "version": self.version(),
            "contract": self.contract(),
            "output": self.output.__name__,
            "code_files": files,
            "settings": self.settings(),
        }

    @abstractmethod
    def run(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> BaseModel:
        """This stage's output for one paper. Raises Skip or Stop."""

    @abstractmethod
    def evaluate(self, work: Work, output: BaseModel, inputs: dict[str, BaseModel], ctx: Context) -> EvalResult:
        """Score this stage's output for one paper. Free: an eval never makes a paid call."""

    def cost(self, output: BaseModel) -> float:
        return 0.0

    @staticmethod
    def summarise(evals: list[EvalResult]) -> dict[str, Any]:
        """The eval over every paper of a run: status counts and the mean of each metric."""
        out: dict[str, Any] = {"papers": len(evals), "status": {}}
        sums: dict[str, list[float]] = {}
        for e in evals:
            out["status"][e.status] = out["status"].get(e.status, 0) + 1
            for k, v in e.metrics.items():
                if v is not None:
                    sums.setdefault(k, []).append(float(v))
        out["mean"] = {k: round(sum(v) / len(v), 4) for k, v in sorted(sums.items())}
        return out
