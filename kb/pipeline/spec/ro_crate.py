"""The archive's metadata against the published RO-Crate 1.2 profile, with rocrate-validator.

`formats.check_crate` is fast and runs on every work; this takes about 3 seconds a file on each core
and needs roc-validator, so a build runs it on a sample of what it writes.
"""

from __future__ import annotations

import json
import multiprocessing
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

WAITS = (0, 2, 10, 30)


class Unreachable(Exception):
    """The validator could not fetch the RO-Crate context, so it checked nothing."""


def conforms(path: Path) -> list[str]:
    """What rocrate-validator says breaks a MUST of RO-Crate 1.2 in one metadata file. The validator
    reads the RO-Crate context from the web each time; a failed fetch is tried again, never reported
    as a fault of the file."""
    from rocrate_validator import models, services

    settings = services.ValidationSettings(
        profile_identifier="ro-crate-1.2", metadata_only=True, requirement_severity=models.Severity.REQUIRED
    )
    doc = json.loads(path.read_text())
    for wait in WAITS:
        time.sleep(wait)
        faults = [str(issue.message) for issue in services.validate_metadata_as_dict(doc, settings).get_issues()]
        if not any("Unable to retrieve" in fault for fault in faults):
            return [f"{path.parent}: {fault}" for fault in faults]
    raise Unreachable("https://w3id.org/ro/crate/1.2/context")


def conform(paths: list[Path]) -> list[str]:
    """`conforms` on each file, one process a core."""
    with ProcessPoolExecutor(mp_context=multiprocessing.get_context("spawn")) as pool:
        return [fault for faults in pool.map(conforms, paths) for fault in faults]
