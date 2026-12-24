"""Where a work lives in the archive, what its files are called, and its RO-Crate metadata.

A work (kb/works/build.py) becomes one OCFL object. Its folder comes from the work id; its files
are named by role (article.pdf, supplements/<name>); ro-crate-metadata.json beside them says what
the work and each file is, in schema.org terms plus a small rw: vocabulary (README.md).
"""
from __future__ import annotations

import hashlib
import re
from urllib.parse import quote, unquote, urlparse

RO_CRATE = "https://w3id.org/ro/crate/1.2"
RW = "https://rewire.it/ns/archive#"
METADATA = "ro-crate-metadata.json"
MAX_SLUG = 120

KIND_FOLDER = {"paper": "papers", "repository": "repositories", "other": "pages", "unidentified": "unidentified"}
EXTENSIONS = {
    "application/pdf": "pdf", "application/xml": "xml", "text/xml": "xml", "text/html": "html",
    "application/json": "json", "text/plain": "txt", "text/csv": "csv", "text/tab-separated-values": "tsv",
    "application/zip": "zip", "application/gzip": "gz", "application/x-gzip": "gz",
    "application/atom+xml": "atom.xml", "text/markdown": "md", "application/x-yaml": "yaml",
    "text/x-python": "py", "application/vnd.ms-excel": "xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/msword": "doc", "image/png": "png", "image/jpeg": "jpg", "image/svg+xml": "svg",
}
ROLE_NAME = {"article-pdf": "article", "article-xml": "article", "article-html": "article",
             "landing-page": "landing-page", "abstract": "abstract", "preprint": "preprint", "unidentified": "object"}
ROLE_FOLDER = {"supplement": "supplements", "metadata": "metadata", "other": "other", "file": "files"}
TYPES = {"paper": ["Dataset", "ScholarlyArticle"], "repository": ["Dataset"],
         "other": ["Dataset", "WebPage"], "unidentified": ["Dataset"]}


def slug(text: str) -> str:
    """A safe folder or file name: unsafe characters become _, long names keep a hash suffix."""
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("._") or "_"
    if len(s) > MAX_SLUG:
        s = s[:MAX_SLUG - 13].rstrip("._") + "-" + hashlib.sha256(text.encode()).hexdigest()[:12]
    return s


def object_path(work_id: str, kind: str) -> str:
    """doi:10.1038/x -> papers/doi/10.1038_x. The scheme is a folder; the rest is one slug."""
    scheme, _, rest = work_id.partition(":")
    return f"{KIND_FOLDER[kind]}/{slug(scheme)}/{slug(rest)}"


def extension(media_type: str) -> str:
    return EXTENSIONS.get(media_type.split(";")[0].strip().lower(), "bin")


def origin_name(origin: str) -> str:
    """The file's own name from its URL: the path after the commit for a GitHub raw file, else the
    last path segment, else the host."""
    u = urlparse(origin)
    parts = [unquote(p) for p in u.path.split("/") if p]
    if u.netloc == "raw.githubusercontent.com" and len(parts) > 3:
        return "/".join(slug(p) for p in parts[3:])
    if u.netloc == "github.com" and "blob" in parts:
        return "/".join(slug(p) for p in parts[parts.index("blob") + 2:]) or "index"
    return slug(parts[-1]) if parts else slug(u.netloc or "index")


def with_extension(name: str, media_type: str) -> str:
    ext = extension(media_type)
    base = name.rsplit("/", 1)[-1]
    return name if ("." in base or ext == "bin") else f"{name}.{ext}"


def file_names(files: list[dict], fixed: dict[str, str] | None = None) -> dict[str, str]:
    """sha256 -> logical path inside the object, unique, stable for the same files. `fixed` holds
    names already given in the archive: they are kept, and new files are named around them."""
    names: dict[str, str] = dict(fixed or {})
    taken: set[str] = {n.lower() for n in names.values()}
    for f in sorted(files, key=lambda f: (f.get("first_seen_at") or "", f["sha256"])):
        if f["sha256"] in names:
            continue
        role = f["role"]
        if role in ROLE_NAME:
            name = f"{ROLE_NAME[role]}.{extension(f['media_type'])}"
        else:
            base = f.get("name_hint") or (origin_name(f["origin"]) if f.get("origin") else f["sha256"][:12])
            name = f"{ROLE_FOLDER.get(role, 'other')}/{with_extension(base, f['media_type'])}"
        stem, dot, ext = name.rpartition(".") if "." in name.rsplit("/", 1)[-1] else (name, "", "")
        n, candidate = 1, name
        while candidate.lower() in taken or candidate == METADATA:
            n += 1
            candidate = f"{stem}-{n}{dot}{ext}"
        taken.add(candidate.lower())
        names[f["sha256"]] = candidate
    return names


CC = re.compile(r"(?:creativecommons\.org/licenses/|\bcc[- ]?)(by(?:[- ](?:nc|nd|sa))*)(?:[- /]?(\d\.\d))?", re.I)
SPDX = {"mit": "MIT", "apache-2.0": "Apache-2.0", "apache 2.0": "Apache-2.0", "bsd-3-clause": "BSD-3-Clause",
        "bsd 3-clause": "BSD-3-Clause", "bsd-2-clause": "BSD-2-Clause", "gpl-3.0": "GPL-3.0", "gpl-2.0": "GPL-2.0",
        "cc0-1.0": "CC0-1.0", "cc0": "CC0-1.0", "lgpl-3.0": "LGPL-3.0", "mpl-2.0": "MPL-2.0"}


def licence_url(text: str | None) -> str | None:
    """A licence statement as a URL when it names one licence plainly, else None (the statement
    is kept as written either way)."""
    if not text:
        return None
    t = text.strip()
    m = CC.search(t)
    if m and m.group(2) and t.lower().startswith(("cc", "http", "creative")):
        kind = m.group(1).lower().replace(" ", "-")
        return f"https://creativecommons.org/licenses/{kind}/{m.group(2)}/"
    key = re.split(r"\s*\(", t)[0].strip().lower()
    if key in SPDX:
        return f"https://spdx.org/licenses/{SPDX[key]}"
    if "arxiv.org/licenses/nonexclusive-distrib/1.0" in t:
        return "http://arxiv.org/licenses/nonexclusive-distrib/1.0/"
    return None


LICENCE_NAMES = {"http://arxiv.org/licenses/nonexclusive-distrib/1.0/": "arXiv non-exclusive distribution licence 1.0"}
NO_LICENCE = "No licence is recorded for these files, so no permission to reuse them is stated."
MIXED_LICENCE = "The files do not share one licence. See license and rw:licenceStatement on each file."
# A source record as stored in the index, and the terms it is written with.
RECORD_TERMS = {"source_id": "identifier", "url": "url", "version": "version", "status": "rw:status",
                "publication_status": "rw:publicationStatus", "doi": "rw:doi", "retrieved_at": "rw:retrievedAt",
                "licence": "rw:licenceStatement", "stored": "rw:stored"}


def licence_entity(url: str) -> dict:
    """The entity a `license` link leads to."""
    if "creativecommons.org" in url:
        kind, version = url.rstrip("/").rsplit("/", 2)[-2:]
        name = f"CC {kind.upper()} {version}"
    else:
        name = LICENCE_NAMES.get(url) or url.rsplit("/", 1)[-1]
    return {"@id": url, "@type": "CreativeWork", "name": name, "description": f"The licence published at {url}"}


def published(work: dict) -> tuple[str | None, str | None]:
    """The root's datePublished, which RO-Crate requires, and what it dates: the work's own year, or,
    when that is not known, the day its first file (or source record) was fetched."""
    if work.get("year"):
        return str(work["year"]), "work"
    for dates in ([f.get("first_seen_at") for f in work["files"]],
                  [r.get("retrieved_at") for r in work.get("versions") or []]):
        if any(dates):
            return min(d for d in dates if d)[:10], "retrieval"
    return None, None


def describe(work: dict) -> str:
    """One sentence on what the crate holds, the same for the same files."""
    count: dict[str, int] = {}
    for f in work["files"]:
        count[f["role"]] = count.get(f["role"], 0) + 1
    held = ", ".join(f"{n} {role}" for role, n in sorted(count.items())) or "none"
    kind = {"paper": "paper", "repository": "repository", "other": "web page"}.get(work["kind"], "unidentified work")
    return f"Files archived for the {kind} {work['work_id']}, as fetched. Files by role: {held}."


# A withdrawn file as recorded on its work, and the terms it is written with (section 4.8 of the specification).
WITHDRAWN_TERMS = {"sha256": "sha256", "media_type": "encodingFormat", "origin": "contentUrl",
                   "first_seen_at": "sdDatePublished", "role": "rw:role", "source_ids": "rw:sourceIds",
                   "licence": "rw:licenceStatement", "packed_kind": "rw:packedKind", "reason": "rw:withdrawnBecause",
                   "withdrawn_at": "rw:withdrawnAt", "commit": "rw:commit"}


def withdrawn_id(sha: str) -> str:
    return f"#withdrawn-{sha}"


def withdrawn_entity(w: dict) -> dict:
    """The entity that stands for a file the archive held and no longer holds: what it was, where it
    came from, why it went, and for a packed file the sha256 of each member, as `<sha256> <path>`."""
    e = {"@id": withdrawn_id(w["sha256"]), "@type": "CreativeWork", "name": w["name"], "contentSize": str(w["bytes"])}
    e.update({term: w[key] for key, term in WITHDRAWN_TERMS.items() if w.get(key) is not None})
    if w.get("members"):
        e["rw:members"] = [f"{sha} {path}" for path, sha in sorted(w["members"].items())]
    return e


def withdrawn_from(e: dict) -> dict:
    w = {"name": e["name"], "bytes": int(e["contentSize"])}
    w.update({key: e[term] for key, term in WITHDRAWN_TERMS.items() if term in e})
    if e.get("rw:members"):
        w["members"] = {path: sha for sha, path in (m.split(" ", 1) for m in e["rw:members"])}
    return w


# A work merged into this one (section 4.9 of the specification), and the terms it is written with.
MERGED_TERMS = {"work_id": "identifier", "reason": "rw:mergedBecause", "merged_at": "rw:mergedAt",
                "versions": "rw:versions", "files": "rw:files"}


def merged_id(work_id: str) -> str:
    return f"#merged-{quote(work_id, safe='')}"


def merged_entity(m: dict) -> dict:
    """The entity that stands for a work that was merged into this one: its id, why and when it
    went, the versions it had and the sha256 of every file it held."""
    return {"@id": merged_id(m["work_id"]), "@type": "CreativeWork", "name": m["work_id"],
            **{term: m[key] for key, term in MERGED_TERMS.items()}}


def crate(work: dict, names: dict[str, str]) -> dict:
    """The RO-Crate metadata document for one work: flat, every link leading to an entity in it."""
    files = sorted(work["files"], key=lambda f: names[f["sha256"]])
    entities, linked = [], {}
    gone = {w["sha256"]: w for w in work.get("withdrawn") or []}
    for f in files:
        check = f.get("check") or {}
        e = {"@id": names[f["sha256"]], "@type": "File", "name": names[f["sha256"]].rsplit("/", 1)[-1],
             "encodingFormat": f["media_type"], "contentSize": str(f["bytes"]), "sha256": f["sha256"],
             "contentUrl": f.get("origin") or None, "sdDatePublished": f.get("first_seen_at"),
             "rw:role": f["role"],
             "rw:copies": f.get("copies") or [], "rw:sourceIds": f.get("source_ids") or [],
             "rw:licenceStatement": f.get("licence"),
             "rw:licenceEvidence": f.get("licence_evidence"), "rw:identifiedBy": f.get("identified_by"),
             "rw:doiSeen": f.get("doi_seen"), "rw:checkVerdict": check.get("verdict"),
             "rw:checkWords": check.get("words"), "rw:packedKind": f.get("packed_kind"),
             "rw:notUnpacked": f.get("not_unpacked"),
             # a corrected role (section 4.2): the role the file had first, and why it changed
             "rw:secondCopy": f.get("second_copy"), "rw:defaultBecause": f.get("default_because"),
             "rw:roleWas": f.get("role_was"), "rw:roleChangedBecause": f.get("role_changed_because")}
        if f.get("unpacked_from"):
            packed = f["unpacked_from"]["sha256"]
            e["rw:unpackedFrom"] = {"@id": withdrawn_id(packed) if packed in gone else names[packed]}
            e["rw:member"] = f["unpacked_from"]["member"]
        url = licence_url(f.get("licence"))
        if url:
            e["license"] = {"@id": url}
            linked[url] = licence_entity(url)
        entities.append({k: v for k, v in e.items() if v is not None})
    licences = {licence_url(f.get("licence")) for f in files}
    records = []
    for r in work.get("versions") or []:
        e = {"@id": f"#source-record-{quote(r['source_id'], safe='')}", "@type": "CreativeWork", "name": r["source_id"]}
        e.update({term: r[key] for key, term in RECORD_TERMS.items() if r.get(key) is not None})
        linked[e["@id"]] = e
        records.append({"@id": e["@id"]})
    root = {"@id": "./", "@type": TYPES[work["kind"]], "identifier": work["work_id"],
            "name": work.get("title") or work["work_id"], "description": describe(work), "rw:kind": work["kind"],
            "hasPart": [{"@id": names[f["sha256"]]} for f in files], "rw:flags": work.get("flags") or [],
            "rw:sourceRecords": records}
    if work.get("described_from"):
        root["rw:describedFrom"] = work["described_from"]
    if gone:
        root["rw:withdrawn"] = [{"@id": withdrawn_id(sha)} for sha in sorted(gone)]
        for sha in sorted(gone):
            linked[withdrawn_id(sha)] = withdrawn_entity(gone[sha])
    for m in sorted(work.get("merged_from") or [], key=lambda m: m["work_id"]):
        root.setdefault("rw:mergedFrom", []).append({"@id": merged_id(m["work_id"])})
        linked[merged_id(m["work_id"])] = merged_entity(m)
    date, dated = published(work)
    if date:
        root["datePublished"], root["rw:datePublishedFrom"] = date, dated
    repos = work.get("code_repositories") or []
    if repos:
        root["codeRepository"] = [r["url"] for r in repos if r.get("relation") == "own"]
        root["rw:codeRepositories"] = [{"@id": r["url"]} for r in repos]
        for r in repos:
            linked[r["url"]] = {"@id": r["url"], "@type": "CreativeWork", "name": r["url"].split("://", 1)[-1],
                                "url": r["url"], "rw:relation": r.get("relation", "mentioned")}
    if len(licences) == 1 and None not in licences:
        root["license"] = {"@id": licences.pop()}
    else:
        root["license"] = NO_LICENCE if not any(f.get("licence") for f in files) else MIXED_LICENCE
    descriptor = {"@id": METADATA, "@type": "CreativeWork", "conformsTo": {"@id": RO_CRATE}, "about": {"@id": "./"}}
    return {"@context": [f"{RO_CRATE}/context", {"rw": RW}],
            "@graph": [descriptor, root, *entities, *(linked[k] for k in sorted(linked))]}


def files_from_crate(doc: dict) -> tuple[dict, list[dict], dict[str, str]]:
    """The work, its files and their names, read back from a RO-Crate document this module wrote.
    Used to carry forward what the archive already holds, so a build never drops a file. Documents
    written before 22 December 2026 nest source records, repositories and check results in place of
    links, and give a year only when it is known; they are read too."""
    graph = doc["@graph"]
    entity = {e["@id"]: e for e in graph}
    root = entity["./"]
    files, names = [], {}
    for e in graph:
        if e.get("@type") != "File":
            continue
        names[e["sha256"]] = e["@id"]
        packed = {"sha256": entity[e["rw:unpackedFrom"]["@id"]]["sha256"], "member": e["rw:member"]} \
            if "rw:unpackedFrom" in e else None
        check = {k: e[t] for k, t in (("verdict", "rw:checkVerdict"), ("words", "rw:checkWords")) if t in e}
        files.append({k: v for k, v in {
            "sha256": e["sha256"], "role": e.get("rw:role", "other"), "media_type": e.get("encodingFormat", ""),
            "bytes": int(e.get("contentSize", 0)), "origin": e.get("contentUrl"),
            "first_seen_at": e.get("sdDatePublished"), "licence": e.get("rw:licenceStatement"),
            "licence_evidence": e.get("rw:licenceEvidence"), "copies": e.get("rw:copies", []),
            "source_ids": e.get("rw:sourceIds", []), "identified_by": e.get("rw:identifiedBy"),
            "doi_seen": e.get("rw:doiSeen"), "check": e.get("rw:checkResult") or check or None,
            "packed_kind": e.get("rw:packedKind"), "not_unpacked": e.get("rw:notUnpacked"),
            "second_copy": e.get("rw:secondCopy"), "default_because": e.get("rw:defaultBecause"),
            "role_was": e.get("rw:roleWas"), "role_changed_because": e.get("rw:roleChangedBecause"),
            "unpacked_from": packed}.items() if v is not None})
    records = []
    for r in root.get("rw:sourceRecords", []):
        if set(r) == {"@id"}:
            r = {key: entity[r["@id"]][term] for key, term in RECORD_TERMS.items() if term in entity[r["@id"]]}
        records.append(r)
    work = {"work_id": root["identifier"], "kind": root.get("rw:kind", "other"),
            "title": root.get("name") if root.get("name") != root["identifier"] else None,
            "year": root.get("datePublished") if root.get("rw:datePublishedFrom", "work") == "work" else None,
            "flags": root.get("rw:flags", []), "versions": records, "files": files}
    if root.get("rw:describedFrom"):
        work["described_from"] = root["rw:describedFrom"]
    if root.get("rw:withdrawn"):
        work["withdrawn"] = [withdrawn_from(entity[r["@id"]]) for r in root["rw:withdrawn"]]
    if root.get("rw:mergedFrom"):
        work["merged_from"] = [{key: entity[r["@id"]][term] for key, term in MERGED_TERMS.items()} for r in root["rw:mergedFrom"]]
    if root.get("rw:codeRepositories"):
        work["code_repositories"] = [
            {"url": entity[r["@id"]]["url"], "relation": entity[r["@id"]]["rw:relation"]} if "@id" in r else r
            for r in root["rw:codeRepositories"]]
    return work, files, names
