"""Check that no discrepancy ID stops being reported without a recorded reason.

Usage:
  python3 kb/check_discrepancy_ids.py --previous <release-id|latest> --current <discrepancies.json>
  python3 kb/check_discrepancy_ids.py --previous-file <path> --current <discrepancies.json>

`--previous` inspects the `serving/<id>` GitHub release (resolving `latest` to the newest
published `serving/<id>` release), downloads `public.omics.discrepancies.<id>.json.gz` when
present, and falls back to `catalogue-<id>.sqlite` for releases published before that asset
existed. `--previous-file` reads a local `discrepancies.json` (plain or `.gz`) or
`catalogue-<id>.sqlite` file directly.

An ID reported in the previous release counts as still present when it appears in the current
findings (live or `resolved: true`) or in a finding's `previous_ids` aliases. Any other missing
ID fails the check unless `kb/curation/discrepancy_ids_not_reported.jsonl` records `id`, `after`
(the last release that reported it), `reason` and `issue`. A ledger line whose ID is reported
again also fails the check so stale lines are removed.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPO = "rewire-bio/rewire-benchmark-data"
DEFAULT_LEDGER = ROOT / "kb" / "curation" / "discrepancy_ids_not_reported.jsonl"
RELEASE_ID = re.compile(r"^\d{4}-\d{2}-\d{2}-[0-9a-f]{12}$")
DISCREPANCY_ID = re.compile(r"^discrepancy-[0-9a-f]{16}$")
EXPECTED_KEYS = frozenset({"id", "after", "reason", "issue"})


@dataclass(frozen=True)
class Snapshot:
    release_id: str | None
    ids: set[str]
    labels: dict[str, str]


def is_valid_url(value: object) -> bool:
    if not isinstance(value, str) or not value or value != value.strip() or any(ch.isspace() for ch in value):
        return False
    parsed = urlparse(value)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def load_snapshot(path: Path) -> Snapshot:
    head = path.read_bytes()[:16]
    if head.startswith(b"SQLite format 3\x00"):
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            row = db.execute("SELECT value FROM meta WHERE key = 'release_id'").fetchone()
            release_id = str(row[0]) if row else None
            has_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'discrepancies'"
            ).fetchone()
            if not has_table:
                raise ValueError(f"{path} ({release_id or 'unknown release'}): serving database has no discrepancies table")
            findings = [json.loads(gzip.decompress(gz)) for (gz,) in db.execute("SELECT gz FROM discrepancies ORDER BY pos")]
            if not findings:
                raise ValueError(f"{path} ({release_id or 'unknown release'}): serving database has an empty discrepancies table")
            has_aliases = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'discrepancy_aliases'"
            ).fetchone()
            extra_aliases = {str(alias) for (alias,) in db.execute("SELECT previous_id FROM discrepancy_aliases")} if has_aliases else set()
        finally:
            db.close()
    else:
        raw_bytes = path.read_bytes()
        text = gzip.decompress(raw_bytes).decode("utf-8") if path.suffix == ".gz" else raw_bytes.decode("utf-8")
        payload = json.loads(text)
        if not isinstance(payload, dict) or not isinstance(payload.get("discrepancies"), list):
            raise ValueError(f"{path}: expected a JSON object with a 'discrepancies' list")
        release_id = str(payload["release_id"]) if payload.get("release_id") is not None else None
        findings = payload["discrepancies"]
        extra_aliases = set()

    ids: set[str] = set(extra_aliases)
    labels: dict[str, str] = {}
    for finding in findings:
        fid = str(finding["id"])
        ids.add(fid)
        if finding.get("label"):
            labels[fid] = str(finding["label"])
        for previous_id in finding.get("previous_ids") or []:
            ids.add(str(previous_id))
    return Snapshot(release_id, ids, labels)


def run_gh(args: list[str]) -> str:
    proc = subprocess.run(["gh", *args], check=True, capture_output=True, text=True)
    return proc.stdout


def latest_published_release(repo: str) -> str:
    raw = run_gh(["release", "list", "--repo", repo, "--limit", "200", "--json", "tagName,createdAt,isDraft"])
    items = json.loads(raw)
    candidates: list[tuple[str, str]] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or item.get("isDraft"):
            continue
        tag = str(item.get("tagName") or "")
        if not tag.startswith("serving/"):
            continue
        release_id = tag.removeprefix("serving/")
        if RELEASE_ID.match(release_id):
            candidates.append((str(item.get("createdAt") or ""), release_id))
    if not candidates:
        raise ValueError(f"no published serving/<id> release found in {repo}")
    candidates.sort()
    return candidates[-1][1]


def download_previous_release(release_id: str, repo: str, dest_dir: Path) -> Path:
    if release_id == "latest":
        release_id = latest_published_release(repo)
    if not RELEASE_ID.match(release_id):
        raise ValueError(f"invalid release ID: {release_id!r}")
    tag = f"serving/{release_id}"
    meta = json.loads(run_gh(["release", "view", tag, "--repo", repo, "--json", "assets"]))
    asset_names = {
        str(asset.get("name"))
        for asset in (meta.get("assets") or [])
        if isinstance(asset, dict) and asset.get("name")
    }
    discrepancies_asset = f"public.omics.discrepancies.{release_id}.json.gz"
    sqlite_asset = f"catalogue-{release_id}.sqlite"
    if discrepancies_asset in asset_names:
        chosen, mode = discrepancies_asset, "discrepancies asset"
    elif sqlite_asset in asset_names:
        chosen, mode = sqlite_asset, "SQLite fallback"
    else:
        raise ValueError(f"{tag} has neither {discrepancies_asset} nor {sqlite_asset}")

    started = time.monotonic()
    run_gh(["release", "download", tag, "--repo", repo, "--pattern", chosen, "--dir", str(dest_dir)])
    elapsed = time.monotonic() - started
    target = dest_dir / chosen
    if not target.is_file():
        raise FileNotFoundError(f"downloaded asset not found at {target}")
    print(f"Downloaded {chosen} ({mode}) from {tag} in {elapsed:.1f}s.")
    return target


def load_ledger(path: Path) -> tuple[list[dict], list[str]]:
    if not path.is_file():
        return [], [f"ledger file not found: {path}"]
    try:
        lines = path.read_text("utf-8").splitlines()
    except OSError as exc:
        return [], [f"{path}: {exc}"]

    entries: list[dict] = []
    problems: list[str] = []
    seen_ids: set[str] = set()
    for lineno, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        where = f"{path}:{lineno}"
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            problems.append(f"{where}: invalid JSON: {exc}")
            continue
        if not isinstance(raw, dict):
            problems.append(f"{where}: expected a JSON object")
            continue
        missing_keys = sorted(EXPECTED_KEYS - raw.keys())
        extra_keys = sorted(raw.keys() - EXPECTED_KEYS)
        if missing_keys or extra_keys:
            if missing_keys:
                problems.append(f"{where}: missing key(s): {', '.join(missing_keys)}")
            if extra_keys:
                problems.append(f"{where}: unexpected key(s): {', '.join(extra_keys)}")
            continue
        did = raw["id"]
        after = raw["after"]
        reason = raw["reason"]
        issue = raw["issue"]
        if not isinstance(did, str) or not DISCREPANCY_ID.match(did):
            problems.append(f"{where}: invalid discrepancy id {did!r}")
            continue
        if not isinstance(after, str) or not RELEASE_ID.match(after):
            problems.append(f"{where} ({did}): invalid after release {after!r}; expected <release-id>")
            continue
        if not isinstance(reason, str) or not reason.strip():
            problems.append(f"{where} ({did}): reason must be a non-empty string")
            continue
        if not is_valid_url(issue):
            problems.append(f"{where} ({did}): issue must be an http or https URL, got {issue!r}")
            continue
        if did in seen_ids:
            problems.append(f"{where} ({did}): duplicate ledger entry")
            continue
        seen_ids.add(did)
        entries.append({"id": did, "after": after, "reason": reason.strip(), "issue": issue})
    return entries, problems


def release_sort_key(release_id: str, root: Path) -> tuple[str, str]:
    receipt = root / "data" / "omics" / "releases" / f"{release_id}.json"
    if receipt.is_file():
        released_at = json.loads(receipt.read_text("utf-8")).get("released_at")
        if isinstance(released_at, str) and released_at:
            return (released_at, release_id)
    return (release_id[:10], release_id)


def covers(entry: dict, previous_id: str | None, current_id: str | None, root: Path) -> bool:
    after = entry["after"]
    if current_id == after:
        return False
    if previous_id == after:
        if current_id is not None and RELEASE_ID.match(current_id):
            return release_sort_key(after, root) < release_sort_key(current_id, root)
        return True
    if previous_id is not None and RELEASE_ID.match(previous_id):
        prev_key = release_sort_key(previous_id, root)
        after_key = release_sort_key(after, root)
        if after_key < prev_key:
            return False
        if current_id is not None and RELEASE_ID.match(current_id):
            return after_key < release_sort_key(current_id, root)
        return (root / "data" / "omics" / "releases" / f"{after}.json").is_file()
    return False


def check_snapshots(
    previous: Snapshot,
    current: Snapshot,
    ledger_path: Path = DEFAULT_LEDGER,
    root: Path = ROOT,
) -> tuple[list[str], list[str]]:
    """Return (not_reported_ids, problems) comparing `previous` and `current`."""
    entries, problems = load_ledger(ledger_path)
    prev_label = previous.release_id or "previous"
    cur_label = current.release_id or "current"

    by_id = {entry["id"]: entry for entry in entries}
    for entry in entries:
        did = entry["id"]
        if did in current.ids:
            problems.append(
                f"{did} is reported again in {cur_label} while still listed in {ledger_path} "
                f"(after {entry['after']}); delete the stale ledger line"
            )

    not_reported: list[str] = []
    for did in sorted(previous.ids - current.ids):
        entry = by_id.get(did)
        if entry is not None and covers(entry, previous.release_id, current.release_id, root):
            not_reported.append(did)
            continue
        detail = f" ({previous.labels[did]})" if did in previous.labels else ""
        problems.append(
            f"{did}{detail} was reported in {prev_label} and is not reported in {cur_label}; "
            f"if expected, record id, after, reason and issue in {ledger_path}"
        )
    return not_reported, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail when a discrepancy ID stops being reported without a recorded reason.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--previous", help="Previous release ID (or 'latest'); downloads from serving/<id> via gh")
    source.add_argument("--previous-file", type=Path, help="Local discrepancies.json (.gz) or catalogue-<id>.sqlite for the previous release")
    parser.add_argument("--current", type=Path, required=True, help="Candidate discrepancies.json or catalogue-<id>.sqlite")
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER, help="JSONL ledger of discrepancy IDs not reported")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY") or DEFAULT_REPO, help="GitHub repository for gh release commands")
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root holding data/omics/releases receipts")
    args = parser.parse_args(argv)

    prefix = "::error::" if os.environ.get("GITHUB_ACTIONS") == "true" else "  problem: "
    try:
        current = load_snapshot(args.current)
        if args.previous_file is not None:
            previous = load_snapshot(args.previous_file)
        else:
            with tempfile.TemporaryDirectory(prefix="discrepancy-ids-") as tmp:
                downloaded = download_previous_release(args.previous, args.repo, Path(tmp))
                previous = load_snapshot(downloaded)
            if not previous.ids:
                raise ValueError(f"published release {previous.release_id or args.previous} has 0 discrepancy IDs")
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        msg = f"{exc}: {detail}" if detail else str(exc)
        print(f"{prefix}{msg}", file=sys.stderr)
        return 1
    except (OSError, ValueError, json.JSONDecodeError, sqlite3.Error) as exc:
        print(f"{prefix}{exc}", file=sys.stderr)
        return 1

    not_reported, problems = check_snapshots(previous, current, args.ledger, args.root)
    prev_name = previous.release_id or str(args.previous or args.previous_file)
    cur_name = current.release_id or str(args.current)
    if problems:
        for problem in problems:
            print(f"{prefix}{problem}", file=sys.stderr)
        return 1
    print(
        f"Checked {len(previous.ids)} discrepancy IDs from {prev_name} against {cur_name} "
        f"({len(current.ids)} present): {len(not_reported)} recorded as not reported, 0 unexplained disappearances."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
