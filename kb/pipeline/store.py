"""Where stage outputs live: `<root>/derived/<folder>/<version>/<paper>.json`, one envelope each.

The same layout is used on a laptop, in a GitHub Actions runner and in the R2 bucket, so a run can
pull a stage's folder from the bucket, add to it and push it back.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from kb.pipeline.contracts import Envelope, RunReport


def slug(work_id: str) -> str:
    """The file name of a paper (the same rule as kb/extractor/run.py)."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", work_id)


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)

    def path(self, folder: str, version: str, work_id: str) -> Path:
        return self.root / "derived" / folder / version / f"{slug(work_id)}.json"

    def read(self, folder: str, version: str, work_id: str) -> Envelope | None:
        path = self.path(folder, version, work_id)
        if not path.is_file():
            return None
        return Envelope.model_validate_json(path.read_text())

    def write(self, folder: str, env: Envelope) -> Path:
        path = self.path(folder, env.version, env.work_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(env.model_dump_json() + "\n")
        tmp.replace(path)
        return path

    def write_report(self, report: RunReport) -> Path:
        path = self.root / "derived" / "runs" / f"{report.run_id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report.model_dump(), indent=1) + "\n")
        return path
