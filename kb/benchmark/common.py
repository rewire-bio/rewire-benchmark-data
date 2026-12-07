"""Shared utilities for the paper intake benchmark."""
from __future__ import annotations

import ast
import atexit
import collections
import contextlib
from dataclasses import dataclass
import fcntl
import glob
import gzip
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
KB_DIR = REPO_ROOT / "kb"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(KB_DIR) not in sys.path:
    sys.path.insert(0, str(KB_DIR))

import migrate as kb_migrate  # noqa: E402

PAPERS_PATH = Path(__file__).resolve().parent / "papers.jsonl"

# A committed figure about held-back papers must cover at least this many of them, and two
# committed figures must not differ by fewer, or one paper's score can be read or subtracted out.
MIN_HELD_BACK_GROUP = 3

EVIDENCE_ONLY_KINDS = frozenset({"result", "evaluation", "claim", "source"})
STUDY_LOCAL_KINDS = frozenset({"configuration", "protocol", "dataset_subset", "baseline"})
CATALOGUE_ROOT_KINDS = frozenset({"model", "method", "pipeline", "service", "benchmark", "task", "dataset", "evaluator", "use_case"})

# Interstitial and stop-segment rules aligned with shared/archive/artifact.ts.
WEAK_INTERSTITIAL_RE = re.compile(
    r"we use cookies|accept all cookies|cookie (policy|settings|preferences)|manage (your )?cookies"
    r"|cookies_not_supported|cookies are not supported|please enable cookies",
    re.IGNORECASE,
)
STRONG_INTERSTITIAL_RE = re.compile(
    r"verifying you are human|verify you are (a )?human|checking your browser|just a moment|attention required"
    r"|(enable|turn on) javascript|javascript is (disabled|required)"
    r"|get access|access options|buy (this )?article|purchase access|institutional access|access through your"
    r"|subscribe to (continue|read)|subscription required|become a (member|subscriber)"
    r"|(sign|log) in to (continue|read|view|access)",
    re.IGNORECASE,
)
STOP_PATH_SEGMENTS = frozenset({
    "login", "signin", "sign-in", "log-in", "logon", "auth", "authorize",
    "sso", "consent", "cookieabsent", "cookies", "captcha", "challenge",
    "denied", "accessdenied", "forbidden", "paywall", "subscribe", "transit",
})

CANONICAL_EVIDENCE_DIRS: dict[str, str] = {
    "result": "results",
    "evaluation": "evaluations",
    "claim": "claims",
}

ENTITY_FILENAMES: dict[str, str] = {
    "baseline": "baselines.jsonl",
    "benchmark": "benchmarks.jsonl",
    "configuration": "configurations.jsonl",
    "dataset_subset": "dataset-subsets.jsonl",
    "dataset": "datasets.jsonl",
    "evaluator": "evaluators.jsonl",
    "method": "methods.jsonl",
    "model": "models.jsonl",
    "pipeline": "pipelines.jsonl",
    "protocol": "protocols.jsonl",
    "service": "services.jsonl",
    "source": "sources.jsonl",
    "task": "tasks.jsonl",
    "use_case": "use-cases.jsonl",
}


def canonical_json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_canonical(value: Any) -> str:
    return hashlib.sha256(canonical_json_dumps(value).encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def atomic_write_text(path: Path, text: str) -> None:
    """Write text atomically using a temporary file in the target directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def atomic_write_json(path: Path, payload: Any, *, indent: int | None = 2) -> None:
    """Serialize JSON deterministically and write atomically."""
    if indent is None:
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    else:
        text = json.dumps(payload, indent=indent, sort_keys=True, ensure_ascii=False) + "\n"
    atomic_write_text(path, text)


WRITABLE_DATA_SUBDIRS: tuple[str, ...] = (
    "data/archive/objects",
    "data/archive/cache",
    "data/entities",
    "data/evidence",
    "data/omics/layers",
    "data/provenance/records",
)


def _normalize_archive_object_manifest(raw_bytes: bytes) -> bytes:
    """Strip wall-clock first_seen_at from archive object JSONL rows; audits do not read it."""
    lines_out: list[str] = []
    for line in raw_bytes.decode("utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            lines_out.append(line)
            continue
        if isinstance(obj, dict) and "first_seen_at" in obj:
            obj = dict(obj)
            obj.pop("first_seen_at", None)
        lines_out.append(canonical_json_dumps(obj))
    return ("\n".join(lines_out) + ("\n" if lines_out else "")).encode("utf-8")


def hash_writable_data_tree(work_dir: Path) -> str:
    """Hash all regular files under writable paper work_dir/data subdirectories."""
    h = hashlib.sha256()
    root_res = work_dir.resolve()
    unique: dict[str, Path] = {}
    for rel in WRITABLE_DATA_SUBDIRS:
        base = work_dir / rel
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames.sort()
            for fname in sorted(filenames):
                p = Path(dirpath) / fname
                if p.is_file() and not p.is_symlink():
                    pr = p.resolve()
                    try:
                        rel_p = pr.relative_to(root_res).as_posix()
                    except ValueError:
                        rel_p = pr.as_posix()
                    unique[rel_p] = pr
    for rel_p in sorted(unique):
        raw = unique[rel_p].read_bytes()
        if rel_p.startswith("data/archive/objects/") and rel_p.endswith(".jsonl"):
            raw = _normalize_archive_object_manifest(raw)
        h.update(rel_p.encode("utf-8"))
        h.update(b"\x00")
        h.update(raw)
        h.update(b"\x00")
    return h.hexdigest()


def hash_files(paths: list[Path], root: Path) -> str:
    """Hash a set of files deterministically by relative path and contents."""
    h = hashlib.sha256()
    root_res = root.resolve()
    unique: dict[str, Path] = {}
    for p in paths:
        if not p.is_file():
            continue
        pr = p.resolve()
        try:
            rel = pr.relative_to(root_res).as_posix()
        except ValueError:
            rel = pr.as_posix()
        unique[rel] = pr
    for rel in sorted(unique):
        h.update(rel.encode("utf-8"))
        h.update(b"\x00")
        h.update(unique[rel].read_bytes())
        h.update(b"\x00")
    return h.hexdigest()


def python_import_closure(
    entry_files: list[Path],
    root: Path,
    *,
    exclude: set[Path] | None = None,
) -> list[Path]:
    """Return sorted repository Python files transitively imported by `entry_files`."""
    root_res = root.resolve()
    kb_res = root_res / "kb"
    bench_res = kb_res / "benchmark"
    excluded = {p.resolve() for p in exclude} if exclude else set()

    def _resolve_mod(mod_name: str, anchor_dir: Path, level: int) -> list[Path]:
        parts = [p for p in mod_name.split(".") if p] if mod_name else []
        if level > 0:
            base = anchor_dir
            for _ in range(level - 1):
                base = base.parent
            bases = [base]
        else:
            bases = [anchor_dir, root_res, kb_res, bench_res]
        found: list[Path] = []
        for base in bases:
            if parts:
                py_cand = base.joinpath(*parts).with_suffix(".py")
                init_cand = base.joinpath(*parts, "__init__.py")
            else:
                py_cand = None
                init_cand = base / "__init__.py"
            for cand in (py_cand, init_cand):
                if cand is not None and cand.is_file():
                    cr = cand.resolve()
                    if cr in excluded:
                        continue
                    try:
                        cr.relative_to(root_res)
                    except ValueError:
                        continue
                    found.append(cr)
        return found

    visited: set[Path] = set()
    queue: list[Path] = []
    for ef in entry_files:
        if ef.is_file():
            er = ef.resolve()
            if er not in excluded and er not in visited:
                visited.add(er)
                queue.append(er)

    while queue:
        cur = queue.pop()
        try:
            tree = ast.parse(cur.read_text(encoding="utf-8"), filename=str(cur))
        except (OSError, SyntaxError):
            continue
        anchor = cur.parent
        for node in ast.walk(tree):
            targets: list[Path] = []
            if isinstance(node, ast.Import):
                for alias in node.names:
                    targets.extend(_resolve_mod(alias.name, anchor, 0))
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                targets.extend(_resolve_mod(mod, anchor, node.level))
                for alias in node.names:
                    if alias.name != "*":
                        sub = f"{mod}.{alias.name}" if mod else alias.name
                        targets.extend(_resolve_mod(sub, anchor, node.level))
            for tgt in targets:
                if tgt not in excluded and tgt not in visited:
                    visited.add(tgt)
                    queue.append(tgt)
    return sorted(visited)


def cache_root_tag(root: Path) -> str:
    """Name of this checkout's part of a cache directory shared between checkouts."""
    return sha256_bytes(str(root.resolve()).encode("utf-8"))[:12]


STORE_PATTERNS: tuple[str, ...] = (
    "data/entities/*.jsonl",
    "data/evidence/*/*.jsonl",
    "data/vocab/*.ttl",
    "data/archive/objects/*.jsonl",
    "data/omics/layers/registry.jsonl",
    "kb/curation/*.jsonl",
    "kb/curation/*.txt",
)


def _store_files(root: Path) -> list[Path]:
    store_files: list[Path] = []
    for pat in STORE_PATTERNS:
        store_files.extend(Path(p) for p in glob.glob(str(root / pat)))
    return sorted({p for p in store_files if p.is_file()})


def compute_input_hashes(root: Path, *, cache_dir: Path | None = None) -> dict[str, str]:
    """Compute hashes of pipeline/benchmark code and canonical store files for --resume."""
    code_h = hashlib.sha256()
    code_files: list[Path] = []
    for base in (root / "kb", root / "scripts/omics", root / "shared/omics/extract"):
        if base.is_dir():
            for dirpath, dirnames, filenames in os.walk(base, followlinks=True):
                dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
                for fname in sorted(filenames):
                    if fname.endswith((".py", ".ts", ".json")):
                        code_files.append(Path(dirpath) / fname)
    for p in sorted(set(code_files)):
        rel = p.relative_to(root).as_posix()
        code_h.update(rel.encode("utf-8"))
        code_h.update(b"\x00")
        code_h.update(p.read_bytes())
        code_h.update(b"\x00")

    store_files = _store_files(root)
    store_sha256: str | None = None
    stat_path: Path | None = None
    store_stat: list[list[Any]] | None = None
    if cache_dir is not None:
        stat_path = cache_dir / f"store_hash_stat_{cache_root_tag(root)}.json"
        store_stat = []
        for p in store_files:
            st = p.stat()
            store_stat.append([
                p.relative_to(root).as_posix(),
                st.st_size,
                st.st_mtime_ns,
                st.st_ctime_ns,
                st.st_ino,
            ])
        if stat_path.is_file():
            try:
                saved = json.loads(stat_path.read_text(encoding="utf-8"))
                if (
                    saved.get("root") == str(root.resolve())
                    and saved.get("files") == store_stat
                    and isinstance(saved.get("store_sha256"), str)
                ):
                    store_sha256 = saved["store_sha256"]
                    touch_cache_entry(stat_path)
            except (OSError, json.JSONDecodeError):
                pass

    if store_sha256 is None:
        store_h = hashlib.sha256()
        for p in store_files:
            rel = p.relative_to(root).as_posix()
            store_h.update(rel.encode("utf-8"))
            store_h.update(b"\x00")
            store_h.update(p.read_bytes())
            store_h.update(b"\x00")
        store_sha256 = store_h.hexdigest()
        if stat_path is not None and store_stat is not None:
            atomic_write_json(
                stat_path,
                {
                    "root": str(root.resolve()),
                    "files": store_stat,
                    "store_sha256": store_sha256,
                },
                indent=None,
            )

    return {
        "code_sha256": code_h.hexdigest(),
        "store_sha256": store_sha256,
    }


def load_work_dir_source_records(
    work_dir: Path,
    *,
    snapshot: "StoreSnapshot | None" = None,
    source_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Load real store source records created in work_dir, falling back to snapshot if needed."""
    by_id: dict[str, dict[str, Any]] = {}
    sources_path = work_dir / "data/entities/sources.jsonl"
    if sources_path.is_file():
        for line in sources_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if isinstance(rec, dict) and rec.get("id") and rec.get("kind") == "source":
                by_id[str(rec["id"])] = rec
    if source_ids and snapshot is not None:
        for sid in sorted(source_ids):
            if sid not in by_id and sid in snapshot.sources_by_id:
                by_id[sid] = snapshot.sources_by_id[sid]
    return [by_id[k] for k in sorted(by_id)]


def cache_root(root: Path = REPO_ROOT) -> Path:
    env_cache = os.environ.get("ARCHIVE_CACHE")
    if env_cache:
        return Path(env_cache)
    return root / "data/archive/cache"


def cached_object_path(archive_key: str, root: Path = REPO_ROOT) -> Path:
    if not re.fullmatch(r"[0-9a-f]{64}", archive_key):
        raise ValueError(f"Invalid archive SHA-256 key: {archive_key}")
    return cache_root(root) / archive_key[:2] / f"{archive_key}.gz"


def read_archive_bytes(archive_key: str, root: Path = REPO_ROOT) -> bytes | None:
    path = cached_object_path(archive_key, root)
    if not path.exists():
        return None
    raw = gzip.decompress(path.read_bytes())
    digest = sha256_bytes(raw)
    if digest != archive_key:
        raise ValueError(f"Archive object {path} SHA-256 mismatch: expected {archive_key}, got {digest}")
    return raw


def fetch_public_release_object(archive_key: str, root: Path = REPO_ROOT, timeout: int = 30) -> bool:
    """Download a public release asset into the local archive cache and verify SHA-256."""
    if read_archive_bytes(archive_key, root) is not None:
        return True
    url = (
        "https://github.com/rewire-bio/rewire-benchmark-data/releases/download/"
        f"archive/objects-{archive_key[0]}/{archive_key}.gz"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "rewire-benchmark-data/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            gz_bytes = resp.read()
    except Exception:
        return False
    try:
        raw = gzip.decompress(gz_bytes)
    except Exception:
        return False
    if sha256_bytes(raw) != archive_key:
        return False
    dest = cached_object_path(archive_key, root)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_bytes(gzip.compress(raw, compresslevel=9))
    tmp.replace(dest)
    return True


def load_archive_index(root: Path = REPO_ROOT) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    by_sha: dict[str, dict[str, Any]] = {}
    by_source: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for path in sorted((root / "data/archive/objects").glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            sha = obj.get("sha256")
            if sha:
                by_sha[sha] = obj
                for sid in obj.get("source_ids") or []:
                    by_source[sid].append(obj)
    return by_sha, by_source


def extension_for_object(obj: dict[str, Any], raw_bytes: bytes | None = None) -> str:
    mt = (obj.get("media_type") or "").lower()
    origin = (obj.get("origin") or "").lower()
    head = (raw_bytes or b"")[:64].lstrip()

    if head.startswith(b"%PDF") or "pdf" in mt:
        return ".pdf"
    if head.startswith(b"PK\x03\x04"):
        if raw_bytes:
            import io
            import zipfile

            try:
                with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                    names = set(zf.namelist())
                    if "xl/workbook.xml" in names:
                        return ".xlsx"
                    if "word/document.xml" in names:
                        return ".docx"
            except Exception:
                pass
        if "spreadsheetml" in mt or ".xlsx" in origin:
            return ".xlsx"
        if ".docx" in origin or "wordprocessingml" in mt:
            return ".docx"
        if ".zip" in origin or "zip" in mt or "supplementaryfiles" in origin:
            return ".zip"
        return ".zip"
    if "html" in mt or head.lower().startswith(b"<!doctype html") or head.lower().startswith(b"<html"):
        return ".html"
    if "xml" in mt or head.startswith(b"<"):
        return ".xml"
    if "tab-separated" in mt or ".tsv" in origin:
        return ".tsv"
    if "csv" in mt or ".csv" in origin:
        return ".csv"
    if "json" in mt:
        return ".json"
    return ".txt"


def _lands_on_stop_path(url: str) -> bool:
    if not url:
        return False
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return False
    return any(urllib.parse.unquote(seg).lower() in STOP_PATH_SEGMENTS for seg in parsed.path.split("/") if seg)


def detect_fetch_refused(obj: dict[str, Any], raw_bytes: bytes) -> str | None:
    """Return a refusal reason if archived bytes are a block, transit, or interstitial page."""
    origin = obj.get("origin") or ""
    requested = obj.get("requested_url") or ""
    if _lands_on_stop_path(origin) or _lands_on_stop_path(requested):
        return "stop_path"
    mt = (obj.get("media_type") or "").lower()
    if "html" not in mt and not raw_bytes[:128].lstrip().lower().startswith((b"<!doctype html", b"<html")):
        return None
    text = raw_bytes.decode("utf-8", errors="replace")
    stripped_text = re.sub(r"<[^>]+>", " ", text)
    plain_len = len(" ".join(stripped_text.split()))
    if len(raw_bytes) < 30000 and STRONG_INTERSTITIAL_RE.search(text):
        return "interstitial_body"
    if plain_len < 2048 and WEAK_INTERSTITIAL_RE.search(text):
        return "cookie_interstitial"
    if plain_len < 256 and ("<html" in text.lower()):
        return "text_below_threshold"
    return None


@dataclass
class StoreSnapshot:
    records_by_id: dict[str, dict[str, Any]]
    sources_by_id: dict[str, dict[str, Any]]
    results_by_id: dict[str, dict[str, Any]]
    evals_by_id: dict[str, dict[str, Any]]
    systems_by_id: dict[str, dict[str, Any]]
    datasets_by_id: dict[str, dict[str, Any]]
    claims_by_id: dict[str, dict[str, Any]]
    results_by_source: dict[str, list[dict[str, Any]]]
    source_ids_by_doi: dict[str, set[str]]

    @classmethod
    def load(cls, root: Path = REPO_ROOT) -> "StoreSnapshot":
        records_by_id: dict[str, dict[str, Any]] = {}
        sources_by_id: dict[str, dict[str, Any]] = {}
        results_by_id: dict[str, dict[str, Any]] = {}
        evals_by_id: dict[str, dict[str, Any]] = {}
        systems_by_id: dict[str, dict[str, Any]] = {}
        datasets_by_id: dict[str, dict[str, Any]] = {}
        claims_by_id: dict[str, dict[str, Any]] = {}
        results_by_source: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        source_ids_by_doi: dict[str, set[str]] = collections.defaultdict(set)

        files = sorted(glob.glob(str(root / "data/entities/*.jsonl"))) + sorted(
            glob.glob(str(root / "data/evidence/*/*.jsonl"))
        )
        for path in files:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    rec = json.loads(line)
                    rid = rec["id"]
                    kind = rec["kind"]
                    records_by_id[rid] = rec
                    if kind == "source":
                        sources_by_id[rid] = rec
                        doi = ((rec.get("attributes") or {}).get("doi") or "").strip().lower()
                        if doi:
                            source_ids_by_doi[doi].add(rid)
                    elif kind == "result":
                        results_by_id[rid] = rec
                        for sid in rec.get("source_ids") or []:
                            results_by_source[sid].append(rec)
                    elif kind == "evaluation":
                        evals_by_id[rid] = rec
                    elif kind == "claim":
                        claims_by_id[rid] = rec
                    elif kind in ("configuration", "model", "method", "pipeline", "service", "baseline"):
                        systems_by_id[rid] = rec
                    elif kind in ("dataset", "dataset_subset"):
                        datasets_by_id[rid] = rec

        return cls(
            records_by_id=records_by_id,
            sources_by_id=sources_by_id,
            results_by_id=results_by_id,
            evals_by_id=evals_by_id,
            systems_by_id=systems_by_id,
            datasets_by_id=datasets_by_id,
            claims_by_id=claims_by_id,
            results_by_source=results_by_source,
            source_ids_by_doi=source_ids_by_doi,
        )

    def checked_gold_results(self, source_id: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for rec in self.results_by_source.get(source_id, []):
            if rec.get("status") not in ("source_checked", "reproduced"):
                continue
            attrs = rec.get("attributes") or {}
            if attrs.get("promoted_by"):
                continue
            prov = attrs.get("provenance")
            if isinstance(prov, dict) and "promote" in str(prov.get("step") or ""):
                continue
            if isinstance(prov, list) and any(
                isinstance(x, dict) and "promote" in str(x.get("step") or "") for x in prov
            ):
                continue
            out.append(rec)
        return out

    def study_companion_sources(self, source_ids: set[str]) -> set[str]:
        out = set(source_ids)
        for sid in list(source_ids):
            src = self.sources_by_id.get(sid)
            if not src:
                continue
            doi = ((src.get("attributes") or {}).get("doi") or "").strip().lower()
            if doi:
                out.update(self.source_ids_by_doi.get(doi, set()))
        return out


def build_base_sqlite(root: Path, db_path: Path) -> Path:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    prev_cwd = Path.cwd()
    try:
        os.chdir(root)
        conn = sqlite3.connect(db_path)
        try:
            kb_migrate.load(conn)
            kb_migrate.derive(conn)
            conn.commit()
        finally:
            conn.close()
    finally:
        os.chdir(prev_cwd)
    return db_path


def base_sqlite_cache_key(root: Path, store_sha256: str) -> str:
    """Compute cache key for the persisted base SQLite from store and migrate closure."""
    migrate_files = python_import_closure([root / "kb" / "migrate.py"], root)
    code_sha = sha256_canonical({
        "migrate_closure_sha256": hash_files(migrate_files, root),
        "build_base_sqlite": inspect.getsource(build_base_sqlite),
    })
    return sha256_canonical({"store_sha256": store_sha256, "code_sha256": code_sha})[:32]


CACHE_MAX_AGE_DAYS = 14
CACHE_MAX_BYTES = 5 * 1024**3


def touch_cache_entry(path: Path) -> None:
    """Mark a cache entry as used now; prune_cache_dir removes entries by last use."""
    try:
        os.utime(path)
    except OSError:
        pass


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@contextlib.contextmanager
def cache_lock(cache_dir: Path):
    """Hold the cache directory's lock: pruning and run registration never overlap."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    with open(cache_dir / ".lock", "a+b") as fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        except OSError as exc:
            print(
                f"warning: cannot lock {cache_dir / '.lock'} ({exc}); continuing without the lock, so a run "
                "started at the same moment from another checkout may lose a cache entry it is about to use",
                file=sys.stderr,
            )
            yield
            return
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def register_cache_run(cache_dir: Path, root: Path) -> float:
    """Record that this process uses cache_dir for checkout root, until it exits.

    prune_cache_dir in another process keeps everything this run has used since it started,
    and the base files of its checkout. Registration waits while another process prunes, so a
    prune never works from a list of live runs that misses this one. Returns the recorded start time.
    """
    active_dir = cache_dir / "active"
    path = active_dir / f"{os.getpid()}.json"
    with cache_lock(cache_dir):
        active_dir.mkdir(parents=True, exist_ok=True)
        started = time.time()
        atomic_write_json(path, {"pid": os.getpid(), "tag": cache_root_tag(root), "started": started}, indent=None)

    def _unregister() -> None:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            if doc.get("pid") == os.getpid():
                path.unlink()
        except (OSError, ValueError):
            pass

    atexit.register(_unregister)
    return started


def _live_cache_runs(cache_dir: Path) -> list[dict[str, Any]]:
    """Registrations whose process is alive. Others, and unreadable ones, are removed.

    Registrations are written atomically, so an unreadable one is damaged, not half written. A pid
    reused by an unrelated process counts as alive; that only keeps more entries.
    """
    runs: list[dict[str, Any]] = []
    for path in _scan(cache_dir / "active", files=True):
        if path.suffix != ".json":
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            pid = int(doc["pid"])
            started = float(doc["started"])
        except (OSError, ValueError, KeyError, TypeError):
            path.unlink(missing_ok=True)
            continue
        if _pid_alive(pid):
            runs.append({"pid": pid, "tag": str(doc.get("tag") or ""), "started": started})
        else:
            path.unlink(missing_ok=True)
    return runs


def _scan(directory: Path, *, files: bool) -> list[Path]:
    """Real files (files=True) or real directories in directory, never following or returning symlinks."""
    try:
        if directory.is_symlink() or not directory.is_dir():
            return []
        entries = list(os.scandir(directory))
    except OSError:
        return []
    out: list[Path] = []
    for entry in entries:
        if entry.is_symlink():
            continue
        if files and entry.is_file(follow_symlinks=False):
            out.append(Path(entry.path))
        elif not files and entry.is_dir(follow_symlinks=False):
            out.append(Path(entry.path))
    return sorted(out)


def _cache_units(cache_dir: Path) -> list[tuple[Path, str | None]]:
    """Every prunable entry with the checkout tag it belongs to (None when it has none). No symlink is listed or entered."""
    units: list[tuple[Path, str | None]] = []
    for kind, suffix in (("base", ".sqlite"), ("base_cache", ".pkl")):
        top = cache_dir / kind
        for child in _scan(top, files=False):
            units.extend((p, child.name) for p in _scan(child, files=True) if p.name.endswith(suffix) and not p.name.startswith("."))
        # Files written before the cache was split by checkout.
        units.extend((p, None) for p in _scan(top, files=True) if p.name.endswith(suffix) and not p.name.startswith("."))
    units.extend((p, None) for p in _scan(cache_dir / "ingest", files=False) if not p.name.startswith("."))
    units.extend((p, None) for p in _scan(cache_dir / "audit", files=True) if p.suffix == ".json")
    units.extend((p, None) for p in _scan(cache_dir, files=True) if p.name.startswith("store_hash_stat_") and p.suffix == ".json")
    return units


def _inside(path: Path, root: Path) -> bool:
    try:
        resolved = path.parent.resolve(strict=True) / path.name
    except OSError:
        return False
    return resolved.is_relative_to(root) and not path.is_symlink()


def _unit_size(path: Path) -> int:
    if not path.is_dir() or path.is_symlink():
        try:
            return path.lstat().st_size
        except OSError:
            return 0
    total = 0
    for dirpath, _dirnames, filenames in os.walk(path):
        for name in filenames:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def _remove_unit(path: Path, root: Path) -> bool:
    """Remove one entry. Refuses anything that is a symlink or does not sit inside the cache root."""
    if not _inside(path, root):
        return False
    if path.is_dir():
        doomed = path.parent / f".pruned.{path.name}.{os.getpid()}"
        try:
            path.rename(doomed)
        except OSError:
            return False
        shutil.rmtree(doomed, ignore_errors=True)
    else:
        try:
            path.unlink()
        except FileNotFoundError:
            return False
    return True


def prune_cache_dir(
    cache_dir: Path,
    *,
    max_age_days: float = CACHE_MAX_AGE_DAYS,
    max_bytes: int = CACHE_MAX_BYTES,
    now: float | None = None,
) -> dict[str, Any]:
    """Remove cache entries unused for max_age_days, then the least recently used until under max_bytes.

    An entry is never removed while a registered run is alive and either belongs to that run's
    checkout (base files) or was used after that run started. The prune holds the cache lock, so no
    run registers in the meantime, and it reads each entry's last use again just before removing it,
    so a live run that uses an entry during the prune keeps it. Symlinks are never followed or removed,
    and nothing outside the cache directory is touched.
    """
    with cache_lock(cache_dir):
        return _prune_locked(cache_dir, max_age_days=max_age_days, max_bytes=max_bytes, now=now)


def _prune_locked(cache_dir: Path, *, max_age_days: float, max_bytes: int, now: float | None) -> dict[str, Any]:
    root = cache_dir.resolve()
    now = time.time() if now is None else now
    live = _live_cache_runs(cache_dir)
    live_tags = {r["tag"] for r in live}
    protect_after = min((r["started"] for r in live), default=None)

    def last_use(path: Path) -> float | None:
        try:
            return path.lstat().st_mtime
        except OSError:
            return None

    def is_protected(tag: str | None, mtime: float) -> bool:
        return (tag is not None and tag in live_tags) or (protect_after is not None and mtime >= protect_after)

    entries: list[dict[str, Any]] = []
    for path, tag in _cache_units(cache_dir):
        mtime = last_use(path)
        if mtime is None:
            continue
        entries.append({"path": path, "tag": tag, "mtime": mtime, "size": _unit_size(path)})

    removed: list[Path] = []

    def try_remove(e: dict[str, Any], *, older_than: float | None) -> bool:
        # Read the last use again: a live run may have used the entry since it was listed.
        mtime = last_use(e["path"])
        if mtime is None or is_protected(e["tag"], mtime):
            return False
        if older_than is not None and mtime >= older_than:
            return False
        if _remove_unit(e["path"], root):
            removed.append(e["path"])
            return True
        return False

    cutoff = now - max_age_days * 86400
    kept: list[dict[str, Any]] = []
    for e in entries:
        if not (e["mtime"] < cutoff and try_remove(e, older_than=cutoff)):
            kept.append(e)
    total = sum(e["size"] for e in kept)
    for e in sorted(kept, key=lambda x: x["mtime"]):
        if total <= max_bytes:
            break
        if try_remove(e, older_than=None):
            total -= e["size"]

    for kind in ("base", "base_cache"):
        for child in _scan(cache_dir / kind, files=False):
            if child.name not in live_tags:
                try:
                    child.rmdir()
                except OSError:
                    pass
    return {"removed": [str(p) for p in removed], "kept_bytes": total}


def ensure_cached_base_sqlite(root: Path, cache_dir: Path, store_sha256: str) -> tuple[Path, bool, str]:
    """Return `(base_db_path, hit, base_key)`, building atomically on a miss.

    A miss prunes older keys of this checkout only. Other checkouts share the cache
    directory and may be reading their own file.
    """
    key = base_sqlite_cache_key(root, store_sha256)
    base_dir = cache_dir / "base" / cache_root_tag(root)
    base_dir.mkdir(parents=True, exist_ok=True)
    target = base_dir / f"{key}.sqlite"
    if target.is_file():
        touch_cache_entry(target)
        return target, True, key
    tmp = base_dir / f".{key}.{os.getpid()}.tmp"
    try:
        build_base_sqlite(root, tmp)
        tmp.replace(target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    for old in base_dir.glob("*.sqlite"):
        if old.name != target.name:
            old.unlink(missing_ok=True)
    return target, False, key


def _expand_study_sources_in_db(conn: sqlite3.Connection, seed_sources: set[str]) -> set[str]:
    if not seed_sources:
        return set()
    expanded = set(seed_sources)
    placeholders = ",".join("?" for _ in seed_sources)
    rows = conn.execute(
        f"SELECT DISTINCT study_id FROM source_study WHERE source_id IN ({placeholders})",
        tuple(sorted(seed_sources)),
    ).fetchall()
    study_ids = [r[0] for r in rows if r[0]]
    if study_ids:
        ph2 = ",".join("?" for _ in study_ids)
        rows2 = conn.execute(
            f"SELECT DISTINCT source_id FROM source_study WHERE study_id IN ({ph2})",
            tuple(study_ids),
        ).fetchall()
        for r in rows2:
            if r[0]:
                expanded.add(r[0])
    return expanded


def strip_study_from_sqlite(
    conn: sqlite3.Connection,
    study_sources: set[str],
    *,
    commit: bool = True,
) -> set[str]:
    """Delete a study's own evidence records from kb.sqlite while preserving root catalogue records."""
    if not study_sources:
        return set()
    all_study_sources = _expand_study_sources_in_db(conn, study_sources)

    # Identify records cited ONLY by removed study sources whose kind is evidence/local.
    ph = ",".join("?" for _ in all_study_sources)
    cand_rows = conn.execute(
        f"""
        SELECT DISTINCT rs.record_id, r.kind
        FROM record_source rs
        JOIN record r ON r.id = rs.record_id
        WHERE rs.source_id IN ({ph})
        """,
        tuple(sorted(all_study_sources)),
    ).fetchall()

    remove_ids: set[str] = set(all_study_sources)
    for rec_id, kind in cand_rows:
        if kind in CATALOGUE_ROOT_KINDS:
            continue
        if kind not in EVIDENCE_ONLY_KINDS and kind not in STUDY_LOCAL_KINDS:
            continue
        other_cnt = conn.execute(
            f"SELECT COUNT(*) FROM record_source WHERE record_id = ? AND source_id NOT IN ({ph})",
            (rec_id, *sorted(all_study_sources)),
        ).fetchone()[0]
        if other_cnt == 0 or kind in ("result", "evaluation"):
            remove_ids.add(rec_id)

    # Delete study rows referencing these sources.
    conn.execute(f"DELETE FROM source_study WHERE source_id IN ({ph})", tuple(sorted(all_study_sources)))
    conn.execute(
        """
        DELETE FROM study WHERE id NOT IN (SELECT DISTINCT study_id FROM source_study)
        """
    )

    if remove_ids:
        rem_list = sorted(remove_ids)
        for i in range(0, len(rem_list), 500):
            chunk = rem_list[i : i + 500]
            cph = ",".join("?" for _ in chunk)
            for table, col in (
                ("observation", "id"),
                ("evaluation", "id"),
                ("claim", "id"),
                ("system", "id"),
                ("assessment", "id"),
                ("dataset", "id"),
                ("source", "id"),
                ("use_case", "id"),
                ("record_source", "record_id"),
                ("link", "from_id"),
                ("link", "to_id"),
                ("record", "id"),
            ):
                conn.execute(f"DELETE FROM {table} WHERE {col} IN ({cph})", chunk)
    if commit:
        conn.commit()
    return remove_ids


class IsolatedSqliteConnectionProxy:
    """Wrap a SQLite connection so inner commit, rollback, and close do not end a savepoint."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def execute(self, sql: str, parameters: Any = ()) -> sqlite3.Cursor:
        return self._conn.execute(sql, parameters)

    def executemany(self, sql: str, seq_of_parameters: Any) -> sqlite3.Cursor:
        return self._conn.executemany(sql, seq_of_parameters)

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


def clone_sqlite_to_memory(db_path: Path) -> sqlite3.Connection:
    """Load an existing SQLite database file into an isolated in-memory connection."""
    mem = sqlite3.connect(":memory:")
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        src.backup(mem)
    finally:
        src.close()
    return mem


def _symlink_if_exists(src: Path, dst: Path) -> None:
    if not src.exists() or dst.exists() or dst.is_symlink():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(src, dst)


def prepare_paper_workspace(
    *,
    root: Path,
    base_db_path: Path,
    snapshot: StoreSnapshot | None = None,
    source_id: str,
    archive_key: str,
    raw_bytes: bytes,
    obj_meta: dict[str, Any],
    work_dir: Path,
    strip_sources: set[str] | None = None,
    study_sources_override: set[str] | None = None,
    mem_conn: sqlite3.Connection | None = None,
) -> tuple[str, Path, set[str]]:
    """Create an isolated workspace root with store_minus_paper sqlite and materialized paper input."""
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    for rel in ("kb", "shared", "scripts", "prompts", "node_modules", "package.json", "tsconfig.json"):
        _symlink_if_exists(root / rel, work_dir / rel)

    # Symlink only read-only vocabularies and ontologies; create writable local
    # subdirs under work_dir/data so kb.ingest never mutates repo data/ files.
    (work_dir / "data").mkdir(parents=True, exist_ok=True)
    for rel in ("data/vocab", "data/ontology"):
        _symlink_if_exists(root / rel, work_dir / rel)
    for rel in WRITABLE_DATA_SUBDIRS:
        (work_dir / rel).mkdir(parents=True, exist_ok=True)

    if study_sources_override is not None:
        study_sources = set(study_sources_override)
    elif snapshot is not None:
        study_sources = snapshot.study_companion_sources(strip_sources or {source_id})
    else:
        study_sources = set(strip_sources or {source_id})

    # Place the SQLite path outside the symlinked kb directory so we never write
    # stray files into the repository's kb/build tree. When mem_conn is supplied,
    # strip inside the caller's savepoint without copying the database file.
    db_path = work_dir / "_db/kb.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if mem_conn is not None:
        removed_ids = strip_study_from_sqlite(mem_conn, study_sources, commit=False)
    else:
        shutil.copyfile(base_db_path, db_path)
        conn = sqlite3.connect(db_path)
        try:
            removed_ids = strip_study_from_sqlite(conn, study_sources)
        finally:
            conn.close()

    ext = extension_for_object(obj_meta, raw_bytes)
    rel_target = f"inbox/{source_id}{ext}"
    target_path = work_dir / rel_target
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_bytes(raw_bytes)
    return rel_target, db_path, removed_ids


def materialize_filtered_jsonl_store(
    *,
    root: Path,
    work_dir: Path,
    removed_ids: set[str],
    append_records: list[dict[str, Any]] | None = None,
) -> None:
    """Write filtered data/entities and data/evidence JSONL files under work_dir for TS checks."""
    added = list(append_records or [])
    by_entity_file: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    by_ev_dir: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for rec in added:
        kind = rec.get("kind") or ""
        if kind in CANONICAL_EVIDENCE_DIRS:
            by_ev_dir[CANONICAL_EVIDENCE_DIRS[kind]].append(rec)
        elif kind in ENTITY_FILENAMES:
            by_entity_file[ENTITY_FILENAMES[kind]].append(rec)

    ent_out = work_dir / "data/entities"
    ent_out.mkdir(parents=True, exist_ok=True)
    for src_file in sorted((root / "data/entities").glob("*.jsonl")):
        lines = []
        for line in src_file.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec.get("id") not in removed_ids:
                lines.append(line)
        for rec in by_entity_file.get(src_file.name, []):
            lines.append(json.dumps(rec, ensure_ascii=False))
        (ent_out / src_file.name).write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

    for src_dir in sorted((root / "data/evidence").iterdir()):
        if not src_dir.is_dir():
            continue
        dst_dir = work_dir / "data/evidence" / src_dir.name
        dst_dir.mkdir(parents=True, exist_ok=True)
        for src_file in sorted(src_dir.glob("*.jsonl")):
            lines = []
            for line in src_file.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                if rec.get("id") not in removed_ids:
                    lines.append(line)
            (dst_dir / src_file.name).write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        extra = by_ev_dir.get(src_dir.name, [])
        if extra:
            (dst_dir / "benchmark-injected.jsonl").write_text(
                "\n".join(json.dumps(r, ensure_ascii=False) for r in extra) + "\n",
                encoding="utf-8",
            )


def load_selected_papers(
    papers_path: Path = PAPERS_PATH,
    split: str = "all",
    cohort: str = "all",
) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in papers_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if split != "all":
        rows = [r for r in rows if r["split"] == split]
    if cohort != "all":
        rows = [r for r in rows if r.get("cohort") == cohort]
    return rows
