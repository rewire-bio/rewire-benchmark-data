"""Shared types and helpers for knowledge-base content audits."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


def clean_col(value: Any) -> Any:
    """Decode a NUL-prefixed JSON-encoded value produced by kb/migrate.py."""
    if isinstance(value, str) and value.startswith("\x00"):
        return json.loads(value[1:])
    return value


def existing_tables(db: sqlite3.Connection) -> set[str]:
    """Return the set of table and view names present in the SQLite database."""
    rows = db.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')").fetchall()
    return {row[0] for row in rows}


def finding_id(audit_id: str, record_ids: list[str] | tuple[str, ...] | set[str]) -> str:
    """Stable finding identifier derived from the audit id and sorted record ids."""
    canonical = json.dumps([audit_id, sorted(set(record_ids))], separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f"{audit_id}-{digest}"


@dataclass(frozen=True)
class Finding:
    """One fault surfaced by an audit."""

    audit_id: str
    rule: str
    record_ids: list[str]
    values: dict[str, Any]
    action: str
    finding_id: str = ""

    def __post_init__(self) -> None:
        sorted_ids = sorted(set(self.record_ids))
        object.__setattr__(self, "record_ids", sorted_ids)
        if not self.finding_id:
            object.__setattr__(self, "finding_id", finding_id(self.audit_id, sorted_ids))

    def to_dict(self) -> dict[str, Any]:
        return {
            "finding_id": self.finding_id,
            "audit_id": self.audit_id,
            "rule": self.rule,
            "record_ids": self.record_ids,
            "values": self.values,
            "action": self.action,
        }


@dataclass
class AuditResult:
    """Outcome of running a single audit."""

    audit_id: str
    statement: str
    status: str  # "checked" or "not checked"
    needs: list[str]
    findings: list[Finding] = field(default_factory=list)
    reason: str | None = None
    advisory: bool = False
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "audit_id": self.audit_id,
            "statement": self.statement,
            "status": self.status,
            "advisory": self.advisory,
            "needs": self.needs,
            "finding_count": len(self.findings),
            "findings": [f.to_dict() for f in self.findings],
        }
        if self.reason is not None:
            out["reason"] = self.reason
        if self.summary:
            out["summary"] = self.summary
        return out


@dataclass
class AuditContext:
    """Inputs made available to each audit by the runner."""

    db: sqlite3.Connection
    root: Path
    boards_path: Path | None = None
    discrepancies_path: Path | None = None
    archive_cache: Path | None = None


@dataclass(frozen=True)
class Audit:
    """Definition of one content audit."""

    id: str
    statement: str
    needs: list[str]
    run: Callable[[AuditContext], AuditResult]
    advisory: bool = False
    needs_archived_files: str | None = None
