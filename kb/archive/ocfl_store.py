"""A small OCFL 1.1 writer for the archive bucket, with sha256 digests.

OCFL (https://ocfl.io/1.1/spec/) keeps one folder per object: a version folder per change
(v1, v2, ...) holding only the files that version added, and an inventory.json listing every file
of every version by digest. Nothing in an older version is rewritten; a new version writes its own
folder and replaces the two root inventory files.

This module plans and writes objects into a local folder that is then copied to the bucket. Only
new files are written, so the local folder can hold just the changes and be uploaded as it is.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

SPEC = "1.1"
INVENTORY_TYPE = "https://ocfl.io/1.1/spec/#inventory"
ROOT_DECLARATION = "0=ocfl_1.1"
OBJECT_DECLARATION = "0=ocfl_object_1.1"
DIGEST = "sha256"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def dump(inventory: dict) -> bytes:
    return (json.dumps(inventory, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode()


def init_root(root: Path, readme: str) -> None:
    """The storage root's conformance declaration and its README (OCFL 4.1 allows other files)."""
    root.mkdir(parents=True, exist_ok=True)
    (root / ROOT_DECLARATION).write_text("ocfl_1.1\n")
    (root / "README.md").write_text(readme)


def plan_version(object_id: str, state: dict[str, bytes | str], previous: dict | None,
                 created: str, message: str, user: dict) -> tuple[dict, dict[str, bytes]] | None:
    """The new inventory and the files to write for a version whose state is `state`
    (logical path -> bytes), or None when `state` is what the head version already holds.

    A value may be a sha256 hex digest instead of bytes, for a file the object already holds:
    its bytes are not needed, because nothing is written for content already in the manifest.
    `previous` is the object's current root inventory, None for a new object.
    """
    digests = {path: data if isinstance(data, str) else sha256(data) for path, data in state.items()}
    new_state: dict[str, list[str]] = {}
    for path, digest in sorted(digests.items()):
        new_state.setdefault(digest, []).append(path)
    if previous:
        if previous["id"] != object_id or previous["digestAlgorithm"] != DIGEST:
            raise ValueError(f"inventory for {previous['id']} does not match {object_id}")
        head_state = previous["versions"][previous["head"]]["state"]
        if {d: sorted(p) for d, p in head_state.items()} == new_state:
            return None
        number = int(previous["head"][1:]) + 1
        manifest = {d: list(p) for d, p in previous["manifest"].items()}
        versions = dict(previous["versions"])
    else:
        number, manifest, versions = 1, {}, {}
    head = f"v{number}"
    writes: dict[str, bytes] = {}
    for digest, paths in new_state.items():
        if digest in manifest:
            continue
        content_path = f"{head}/content/{paths[0]}"
        data = state[paths[0]]
        if isinstance(data, str):
            raise ValueError(f"{object_id}: no bytes for {paths[0]}, which the object does not hold yet")
        manifest[digest] = [content_path]
        writes[content_path] = data
    versions[head] = {"created": created, "message": message, "user": user, "state": new_state}
    inventory = {"id": object_id, "type": INVENTORY_TYPE, "digestAlgorithm": DIGEST, "head": head,
                 "contentDirectory": "content", "manifest": dict(sorted(manifest.items())),
                 "versions": versions}
    return inventory, writes


def without(inventory: dict, digests: set[str]) -> dict:
    """The inventory with some content taken out of the manifest and out of every version's state:
    the one change to a stored version the archive allows (a withdrawal)."""
    versions = {v: {**block, "state": {d: p for d, p in block["state"].items() if d not in digests}}
                for v, block in inventory["versions"].items()}
    return {**inventory, "manifest": {d: p for d, p in inventory["manifest"].items() if d not in digests},
            "versions": versions}


def write_version(object_root: Path, inventory: dict, writes: dict[str, bytes]) -> list[str]:
    """Write one planned version under object_root. Returns the paths written, relative to it."""
    out = []
    if inventory["head"] == "v1":
        object_root.mkdir(parents=True, exist_ok=True)
        (object_root / OBJECT_DECLARATION).write_text("ocfl_object_1.1\n")
        out.append(OBJECT_DECLARATION)
    for rel, data in sorted(writes.items()):
        path = object_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        out.append(rel)
    body = dump(inventory)
    sidecar = f"{sha256(body)} inventory.json\n"
    for folder in (object_root / inventory["head"], object_root):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "inventory.json").write_bytes(body)
        (folder / f"inventory.json.{DIGEST}").write_text(sidecar)
    head = inventory["head"]
    out += [f"{head}/inventory.json", f"{head}/inventory.json.{DIGEST}", "inventory.json", f"inventory.json.{DIGEST}"]
    return out


def check_object(object_root: Path, inventory: dict | None = None) -> list[str]:
    """What is wrong with a complete object on disk: sidecar, every manifest file's digest, and
    every file under the object accounted for. Empty when it is sound."""
    problems = []
    body = (object_root / "inventory.json").read_bytes()
    inventory = inventory or json.loads(body)
    side = (object_root / f"inventory.json.{DIGEST}").read_text().split()
    if not side or side[0] != sha256(body):
        problems.append("inventory sidecar does not match inventory.json")
    listed = set()
    for digest, paths in inventory["manifest"].items():
        for rel in paths:
            listed.add(rel)
            path = object_root / rel
            if not path.is_file():
                problems.append(f"missing {rel}")
            elif sha256(path.read_bytes()) != digest:
                problems.append(f"digest mismatch {rel}")
    for path in object_root.rglob("*"):
        rel = path.relative_to(object_root).as_posix()
        if path.is_file() and "/content/" in rel and rel not in listed:
            problems.append(f"unlisted {rel}")
    return problems
