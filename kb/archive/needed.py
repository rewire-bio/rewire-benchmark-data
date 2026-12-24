#!/usr/bin/env python3
"""List the objects a build must download: only bytes that a new version will have to write.

The archive is the source of every file it already holds. A build needs the bytes of a file only
when the work it belongs to does not hold that file yet, or when the file could be packed and nobody has
looked inside it (kb/archive/unpack.py). They come from the archive when another
work holds them, and otherwise from the flat store, where a fetched file waits to be filed. An
object that no work lists is needed too, so that kb/archive/ingest.py can file it.

    python kb/archive/needed.py --flat <file of flat-store keys, one a line> \
        --existing <archive inventories and metadata> --out <copies.tsv>

Each line of the output is a bucket key, a tab, and the name to save it under in the folder that
`migrate.py --objects` reads: <sha256> for a file from the archive, <sha256>.gz from the flat store.
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import describe  # noqa: E402
import merge_works  # noqa: E402
import migrate  # noqa: E402
import unpack  # noqa: E402
import withdraw  # noqa: E402

FLAT = re.compile(r"^([0-9a-f]{64})\.gz$")


def needed(works: list[dict], archived: dict[str, dict], flat: set[str],
           withdrawing: bool = False, merging: list[tuple[str, str]] = ()) -> list[tuple[str, str]]:  # type: ignore[assignment]
    """(bucket key, file name) of every object the build has to read."""
    holds = {wid: set(a["inventory"]["manifest"]) for wid, a in archived.items()}
    where = {sha: f"archive/{a['path']}/{paths[0]}"
             for a in archived.values() for sha, paths in a["inventory"]["manifest"].items()}
    merged = migrate.merge(works, [], archived)
    # a withdrawn file still waits in the flat store until Tim agrees to delete that copy; it is not filed again
    listed = {f["sha256"] for w in merged for f in w["files"]} | migrate.withdrawn_shas(merged)
    wanted = {f["sha256"] for w in merged for f in w["files"] if f["sha256"] not in holds.get(w["work_id"], ())}
    out = []
    for sha in sorted(wanted | (flat - listed)):
        if sha in wanted and sha in where:
            out.append((where[sha], sha))
        elif sha in flat:
            out.append((f"{sha}.gz", f"{sha}.gz"))
    # files that could be packed and have not been looked at (kb/archive/unpack.py)
    # and the article markup of papers whose title and year have not been read from it (kb/archive/describe.py)
    # and, when a withdrawal is planned, the packed files it opens again (kb/archive/withdraw.py)
    # and the files a merged work brings to the work that stays (kb/archive/merge_works.py)
    more = [*unpack.suspects(archived), *describe.wanted(archived), *(withdraw.wanted(archived) if withdrawing else []), *merging]
    out += [pair for pair in dict.fromkeys(more) if pair not in out]
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=migrate.ROOT)
    ap.add_argument("--flat", type=Path, required=True)
    ap.add_argument("--existing", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--withdrawing", action="store_true", help="also fetch the packed files a withdrawal plan opens")
    ap.add_argument("--merging", type=Path, help="an approved list of merges: also fetch the files the staying works gain")
    args = ap.parse_args()
    flat = {m.group(1) for line in args.flat.read_text().splitlines() if (m := FLAT.match(line.strip()))}
    works = migrate.works_build.build(*migrate.works_build.load(args.root))
    archived = migrate.load_archive(args.existing)
    merging = merge_works.wanted(archived, merge_works.read_approved(args.merging)) if args.merging else []
    copies = needed(works, archived, flat, args.withdrawing, merging)
    args.out.write_text("".join(f"{key}\t{name}\n" for key, name in copies))
    print(json.dumps({"flat_store_objects": len(flat), "to_download": len(copies), "from": dict(
        collections.Counter("flat store" if n.endswith(".gz") else "archive" for _, n in copies))}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
