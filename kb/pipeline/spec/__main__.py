"""Check the bucket's files against the specification, or rewrite its schemas.

    python -m kb.pipeline.spec schemas            rewrite docs/spec/schemas/ after a contract change
    python -m kb.pipeline.spec index <folder>     works.jsonl and files.jsonl
    python -m kb.pipeline.spec crates <folder>    every ro-crate-metadata.json under a folder
    python -m kb.pipeline.spec upload <file>      an upload.json, before it is sent

A check prints what is wrong and exits 1. It needs only pydantic.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from pydantic import BaseModel

from kb.pipeline import contracts
from kb.pipeline.spec import formats

SCHEMAS = Path(__file__).resolve().parents[3] / "docs/spec/schemas"
SHOWN = 40


def schemas() -> dict[str, str]:
    """File name to text, for every format that has no schema file beside its own code."""
    named: dict[str, type[BaseModel]] = {
        "upload": formats.Upload,
        "index-work": formats.IndexWork,
        "index-file": formats.IndexFile,
        "crate-work": formats.CrateWork,
        "crate-file": formats.CrateFile,
        **{f"stage-{m.__name__.lower()}": m for m in contracts.MODELS},
    }
    return {f"{k}.schema.json": json.dumps(m.model_json_schema(), indent=1) + "\n" for k, m in named.items()}


def lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def main(argv: list[str]) -> int:
    match argv:
        case ["schemas"]:
            SCHEMAS.mkdir(parents=True, exist_ok=True)
            for name, text in schemas().items():
                (SCHEMAS / name).write_text(text)
            print(f"{len(schemas())} schemas written")
            return 0
        case ["index", folder]:
            works, files = lines(Path(folder) / "works.jsonl"), lines(Path(folder) / "files.jsonl")
            what, found = f"{len(works)} works and {len(files)} files", formats.check_index(works, files)
        case ["crates", folder]:
            paths = sorted(Path(folder).rglob("ro-crate-metadata.json"))
            what = f"{len(paths)} metadata files"
            found = [x for p in paths for x in formats.check_crate(json.loads(p.read_text()), str(p.parent))]
        case ["upload", path]:
            what, found = path, formats.faults(formats.Upload, json.loads(Path(path).read_text()), path)
        case _:
            print(__doc__)
            return 2
    print("\n".join(found[:SHOWN]))
    print(f"{what} checked: {len(found)} faults" if found else f"{what} checked: all follow the specification")
    return 1 if found else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
