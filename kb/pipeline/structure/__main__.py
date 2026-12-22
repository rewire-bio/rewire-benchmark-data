"""Build or check a source's store from local copies of its archived files.

    python -m kb.pipeline.structure build <work id> <folder> <file>...
    python -m kb.pipeline.structure check <folder> <file>...

`build` refuses to write a store with an address that does not lead back to its text. `check`
exits 1 when a stored address no longer does. Files are named by their sha256, as in the archive.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

from kb.pipeline.structure import store


def held(paths: list[str]) -> dict[str, tuple[str, bytes]]:
    out = {}
    for path in paths:
        data = Path(path).read_bytes()
        out[hashlib.sha256(data).hexdigest()] = (Path(path).name, data)
    return out


def main(argv: list[str]) -> int:
    if len(argv) >= 4 and argv[0] == "build":
        files = held(argv[3:])
        doc = store.build(argv[1], [(sha, "file", name, data) for sha, (name, data) in files.items()])
        try:
            store.save(doc, Path(argv[2]), lambda sha: files[sha][1] if sha in files else None)
        except store.Unfaithful as error:
            print(f"refused: {error}")
            return 1
        cells = sum(len(t.cells) for t in doc.tables)
        print(f"{len(doc.tables)} tables, {cells} cells, {len(doc.passages)} passages, {len(doc.unread)} unread")
        return 0
    if len(argv) >= 3 and argv[0] == "check":
        files = held(argv[2:])
        misses = store.check(store.load(Path(argv[1])), lambda sha: files[sha][1] if sha in files else None)
        print("\n".join(misses) or "every address resolves")
        return 1 if misses else 0
    print(__doc__)
    return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
