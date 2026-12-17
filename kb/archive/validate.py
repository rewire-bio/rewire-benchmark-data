#!/usr/bin/env python3
"""Validate an archive storage root with ocfl-py (pip install ocfl-py), every object and digest.

    python kb/archive/validate.py <storage root>

Exits 1 when the root or any object is invalid. ocfl-py warns that sha256 is used where OCFL
prefers sha512 (W004); the archive uses sha256 on purpose, the key it has always used.
"""
from __future__ import annotations

import sys


def validate(root: str) -> tuple[bool, int, int]:
    import ocfl  # ocfl-py

    store = ocfl.StorageRoot(root=root)
    ok = store.validate(validate_objects=True, check_digests=True, log_warnings=False)
    return bool(ok) and store.num_objects == store.good_objects, store.num_objects, store.good_objects


def main(argv: list[str]) -> int:
    ok, total, good = validate(argv[1])
    print(f"{good} of {total} objects valid; storage root {'valid' if ok else 'INVALID'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
