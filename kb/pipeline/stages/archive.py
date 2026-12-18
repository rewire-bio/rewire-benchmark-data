"""Stage archive: the paper's manifest, and whether each article file in the bucket is an article.

Input: one work manifest (kb/works/build.py). Output: the manifest and a byte check of each article
file (kb/works/check_bytes.py). Eval: the paper passes when at least one article file is a real full
text; a landing page, an abstract or a missing object fails it.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from kb.pipeline import legacy
from kb.pipeline.contracts import Archived, EvalResult, FileCheck, Work
from kb.pipeline.stage import Context, Skip, Stage

ARTICLE_ROLES = ("article-xml", "article-pdf", "article-html")


def release_object(sha: str) -> bytes | None:  # pragma: no cover - network
    return legacy.module("sources").release_object(sha)


class ArchiveStage(Stage):
    name = "archive"
    folder = "archive-checks"
    output = Archived

    def code_files(self) -> list[Path]:
        return [Path(__file__), legacy.KB / "works/check_bytes.py"]

    def run(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> Archived:
        articles = [f for f in work.files if f.role in ARTICLE_ROLES]
        if work.kind != "paper" or not articles:
            raise Skip("no full text in the archive")
        checks_by_role = legacy.module("check_bytes").CHECKS
        read = ctx.settings.get("read_object", release_object)
        checks = []
        for f in sorted(articles, key=lambda f: (f.role, f.sha256)):
            raw = read(f.sha256)
            verdict, words = ("not-available", 0) if raw is None else checks_by_role[f.role](raw)
            checks.append(FileCheck(sha256=f.sha256, role=f.role, verdict=verdict, words=words))
        return Archived(work=work, checks=checks)

    def evaluate(self, work: Work, output: BaseModel, inputs: dict[str, BaseModel], ctx: Context) -> EvalResult:
        assert isinstance(output, Archived)
        ok = sum(c.verdict == "ok" for c in output.checks)
        missing = sum(c.verdict == "not-available" for c in output.checks)
        notes = [f"{c.role} {c.sha256[:12]} is {c.verdict}" for c in output.checks if c.verdict != "ok"]
        return EvalResult(
            status="pass" if ok else "fail",
            metrics={
                "article_files": len(output.checks),
                "article_ok": ok,
                "not_available": missing,
                "full_text": int(ok > 0),
            },
            notes=notes,
        )
