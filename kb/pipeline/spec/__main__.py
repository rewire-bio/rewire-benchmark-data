"""Check the bucket's files against the specification, or rewrite its schemas.

    python -m kb.pipeline.spec schemas            rewrite docs/spec/schemas/ after a contract change
    python -m kb.pipeline.spec index <folder>     works.jsonl and files.jsonl
    python -m kb.pipeline.spec crates <folder>..  the current metadata of every work in an archive
                                                  folder; a later folder adds to the ones before it
    python -m kb.pipeline.spec conform <folder> <n>   up to n of a folder's metadata files, spread
                                                  evenly, against RO-Crate 1.2 with rocrate-validator
    python -m kb.pipeline.spec upload <file>      an upload.json, before it is sent

A check prints what is wrong and exits 1. It needs only pydantic, and
`conform` also roc-validator (about 3 seconds a file on each core).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from pydantic import BaseModel

from kb.pipeline import contracts
from kb.pipeline.spec import formats, ro_crate

SCHEMAS = Path(__file__).resolve().parents[3] / "docs/spec/schemas"
SHOWN = 40
METADATA = "ro-crate-metadata.json"


def schemas() -> dict[str, str]:
    """File name to text, for every format that has no schema file beside its own code."""
    named: dict[str, type[BaseModel]] = {
        "upload": formats.Upload,
        "index-work": formats.IndexWork,
        "index-file": formats.IndexFile,
        "index-withdrawn": formats.IndexWithdrawn,
        "index-merged": formats.IndexMerged,
        "crate-work": formats.CrateWork,
        "crate-file": formats.CrateFile,
        **{f"stage-{m.__name__.lower()}": m for m in contracts.MODELS},
    }
    return {f"{k}.schema.json": json.dumps(m.model_json_schema(), indent=1) + "\n" for k, m in named.items()}


def lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def heads(folders: list[Path]) -> dict[str, Path]:
    """Each work's current metadata file. An archive folder may hold only what a build adds, so an
    object's inventory comes from the last folder that has it and the file from whichever holds it."""
    objects: dict[str, dict] = {}
    for folder in folders:
        for path in sorted(folder.rglob("inventory.json")):
            if not (path.parent.name[1:].isdigit() and (path.parent.parent / "inventory.json").is_file()):
                objects[path.parent.relative_to(folder).as_posix()] = json.loads(path.read_text())
    found = {}
    for where, inventory in objects.items():
        state = inventory["versions"][inventory["head"]]["state"]
        digest = next(d for d, names in state.items() if METADATA in names)
        inside = f"{where}/{inventory['manifest'][digest][0]}"
        found[where] = next((f / inside for f in folders if (f / inside).is_file()), folders[0] / inside)
    return found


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
            gone = lines(Path(folder) / "withdrawn.jsonl") if (Path(folder) / "withdrawn.jsonl").is_file() else []
            merged = lines(Path(folder) / "merged.jsonl") if (Path(folder) / "merged.jsonl").is_file() else []
            what = f"{len(works)} works and {len(files)} files" + (f", {len(gone)} withdrawn" if gone else "")
            what += f", {len(merged)} merged" if merged else ""
            found = formats.check_index(works, files, gone, merged)
        case ["crates", *folders] if folders:
            files = heads([Path(f) for f in folders])
            what = f"current metadata of {len(files)} works"
            found = [x for where, p in files.items() for x in formats.check_crate(json.loads(p.read_text()), where)]
        case ["conform", folder, most]:
            paths = sorted(Path(folder).rglob(METADATA))
            chosen = paths[:: max(1, -(-len(paths) // int(most)))]
            what = f"{len(chosen)} of {len(paths)} metadata files against RO-Crate 1.2,"
            found = ro_crate.conform(chosen)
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
