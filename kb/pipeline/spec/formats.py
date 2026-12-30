"""The shapes the specification fixes for the bucket: uploads, index rows and archive metadata.

The formats of the normalised store and of the stage outputs live with their code
(`structure/model.py`, `contracts.py`). These are the ones that had no schema of their own: they are
written by kb/archive, which runs with the standard library only, and read by everything else.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

SHA256 = r"^[0-9a-f]{64}$"
# One form per scheme. A work id is compared as a string, so each work has exactly one spelling.
WORK_ID = (
    r"^(doi:10\.\d{4,9}/[^\sA-Z]+|arxiv:\d{4}\.\d{4,5}|pmc:PMC\d+|acl:(\d{4}\.[a-z0-9]+-[a-z0-9]+\.\d+|[A-Z]\d{2}-\d{4})"
    r"|pmlr:v\d+/[a-z][a-z0-9-]*\d\d[a-z]{0,2}|github:[^\sA-Z/]+/[^\sA-Z/]+"
    r"|huggingface:(datasets/|spaces/)?[^\sA-Z/]+/[^\sA-Z/]+|url:[^\sA-Z]+|sha256:[0-9a-f]{64})$"
)
FULL_TEXT = ("article-pdf", "article-xml", "article-html")
KIND_OF_SCHEME = {
    "doi": "paper", "arxiv": "paper", "pmc": "paper", "acl": "paper", "pmlr": "paper",
    "github": "repository", "huggingface": "repository", "url": "other", "sha256": "unidentified",
}  # fmt: skip
FOLDER_OF_KIND = {"paper": "papers", "repository": "repositories", "other": "pages", "unidentified": "unidentified"}

WorkKind = Literal["paper", "repository", "other", "unidentified"]
Role = Literal[
    "article-pdf", "article-xml", "article-html", "preprint", "supplement", "landing-page", "abstract",
    "metadata", "other", "file", "unidentified",
]  # fmt: skip
RoleChangedBecause = Literal[
    "not-the-papers-text", "no-body", "sign-in-or-consent-page", "landing-page", "preprint-of-the-paper",
    "passes-the-byte-check",
]  # fmt: skip
DefaultBecause = Literal["fuller-text", "later-version", "damaged-file"]
Flag = Literal[
    "no-full-text", "landing-page-stored", "licence-missing", "single-copy", "source-record-without-file",
    "origin-unknown",
]  # fmt: skip


# Terms of the public/private split that ended on 2026-12-17.
DROPPED = {"rw:tier", "rw:visibility"}


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Named(BaseModel):
    """An RO-Crate entity: the terms this specification uses are checked, others are allowed."""

    model_config = ConfigDict(extra="allow", validate_by_name=True, validate_by_alias=True)


# --------------------------------------------------------------------------------------------- inbox


class UploadFile(Closed):
    name: str = Field(min_length=1)  # a file beside upload.json
    url: str | None = None  # where it was fetched
    retrieved_at: str | None = None
    role_hint: Role | None = None
    licence: str | None = None  # word for word
    licence_evidence: str | None = None


class CodeRepository(Closed):
    url: str
    relation: Literal["own", "mentioned"] = "mentioned"


class Upload(Closed):
    """inbox/<date>/<upload-id>/upload.json, written last."""

    work_id: str | None = None
    title: str | None = None
    requested_by: str | None = None
    notify_url: str | None = None
    files: list[UploadFile]
    code_repositories: list[CodeRepository] = []


# --------------------------------------------------------------------------------------------- index


class IndexWork(Closed):
    """One line of index/works.jsonl."""

    work_id: str = Field(pattern=WORK_ID)
    kind: WorkKind
    title: str | None
    year: int | str | None
    path: str = Field(pattern=r"^archive/(papers|repositories|pages|unidentified)/[^/]+/[^/]+$")
    head: str = Field(pattern=r"^v[1-9]\d*$")
    metadata: str
    files: int = Field(ge=0)
    roles: list[Role]
    licences: list[str]
    flags: list[Flag]
    # the links the work's metadata records to its code, so a reader of the index need not open each manifest
    code_repositories: list[CodeRepository] = []
    # section 4.9: the ids of the works merged into this one; each still leads here
    also_known_as: list[Annotated[str, Field(pattern=WORK_ID)]] = []


PackedKind = Literal["zip", "gzip", "tar", "bzip2", "xz", "7z", "rar", "zstd"]


class UnpackedFrom(Closed):
    """The packed file of the same work a file was taken out of, and its path inside it."""

    sha256: str = Field(pattern=SHA256)
    member: str = Field(min_length=1)


class IndexFile(Closed):
    """One line of index/files.jsonl."""

    sha256: str = Field(pattern=SHA256)
    work_id: str = Field(pattern=WORK_ID)
    name: str
    path: str
    role: Role
    media_type: str
    bytes: int = Field(ge=0)
    origin: str | None
    licence: str | None
    # section 4.6: a packed file says what it is, a member says where it came from
    packed_kind: PackedKind | None = None
    not_unpacked: str | None = None
    unpacked_from: UnpackedFrom | None = None
    # section 4.2: the role the file had before a correction
    role_was: Role | None = None
    # rule A37: not the file a reader takes by default, when the work holds several of one full-text role
    second_copy: Literal[True] | None = None
    # rule A40: why an approved list, and not the order, made this file its work's default of its role
    default_because: DefaultBecause | None = None


MergedBecause = Literal["same-paper", "copy-of-a-file"]


class IndexMerged(Closed):
    """One line of index/merged.jsonl: a work that was merged into another (section 4.9)."""

    work_id: str = Field(pattern=WORK_ID)
    into: str = Field(pattern=WORK_ID)
    reason: MergedBecause
    merged_at: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    versions: list[Annotated[str, Field(pattern=r"^v[1-9]\d*$")]]
    files: list[Annotated[str, Field(pattern=SHA256)]]


WithdrawnBecause = Literal["unpacked", "code-host-source", "code-host-snapshot"]


class IndexWithdrawn(Closed):
    """One line of index/withdrawn.jsonl: a file a work held and no longer holds (section 4.8)."""

    sha256: str = Field(pattern=SHA256)
    work_id: str = Field(pattern=WORK_ID)
    name: str = Field(min_length=1)
    bytes: int = Field(ge=0)
    reason: WithdrawnBecause
    withdrawn_at: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    media_type: str | None = None
    role: Role | None = None
    origin: str | None = None
    first_seen_at: str | None = None
    source_ids: list[str] = []
    licence: str | None = None
    packed_kind: PackedKind | None = None
    commit: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    # for a packed file: the sha256 of each member by its path, which is where an address naming
    # the packed file and that path now leads
    members: dict[str, Annotated[str, Field(pattern=SHA256)]] = {}


# ------------------------------------------------------------------------------------------ metadata


class Link(Closed):
    """A link to another entity of the same document. RO-Crate allows no other nested object."""

    model_config = ConfigDict(extra="forbid", validate_by_name=True, validate_by_alias=True)
    id: str = Field(alias="@id")


class CrateWork(Named):
    """The root entity `./` of a work's ro-crate-metadata.json."""

    id: Literal["./"] = Field(alias="@id")
    type: list[str] = Field(alias="@type")
    identifier: str = Field(pattern=WORK_ID)
    name: str = Field(min_length=1)
    kind: WorkKind = Field(alias="rw:kind")
    flags: list[Flag] = Field(alias="rw:flags")
    description: str = Field(min_length=1)
    datePublished: str = Field(pattern=r"^\d{4}(-\d{2}(-\d{2})?)?$")
    datePublishedFrom: Literal["work", "retrieval"] = Field(alias="rw:datePublishedFrom")
    license: Link | str
    sourceRecords: list[Link] = Field(alias="rw:sourceRecords")
    hasPart: list[Link]
    describedFrom: Literal["article", "identifier", "none"] | None = Field(default=None, alias="rw:describedFrom")
    withdrawn: list[Link] = Field(default=[], alias="rw:withdrawn")
    mergedFrom: list[Link] = Field(default=[], alias="rw:mergedFrom")


class CrateFile(Named):
    """One `File` entity of a work's ro-crate-metadata.json."""

    id: str = Field(alias="@id")
    type: Literal["File"] = Field(alias="@type")
    sha256: str = Field(pattern=SHA256)
    encodingFormat: str
    contentSize: str = Field(pattern=r"^\d+$")
    role: Role = Field(alias="rw:role")
    packedKind: PackedKind | Literal["none"] | None = Field(default=None, alias="rw:packedKind")
    notUnpacked: str | None = Field(default=None, alias="rw:notUnpacked")
    unpackedFrom: Link | None = Field(default=None, alias="rw:unpackedFrom")
    member: str | None = Field(default=None, alias="rw:member")
    secondCopy: Literal[True] | None = Field(default=None, alias="rw:secondCopy")
    defaultBecause: DefaultBecause | None = Field(default=None, alias="rw:defaultBecause")
    doiSeen: str | None = Field(default=None, alias="rw:doiSeen")
    # section 4.2: a corrected role keeps the role the file had and the reason, together
    roleWas: Role | None = Field(default=None, alias="rw:roleWas")
    roleChangedBecause: RoleChangedBecause | None = Field(default=None, alias="rw:roleChangedBecause")

    @model_validator(mode="after")
    def a_correction_is_whole(self) -> CrateFile:
        if (self.roleWas is None) != (self.roleChangedBecause is None):
            raise ValueError("rw:roleWas and rw:roleChangedBecause go together")
        if self.roleWas is not None and self.roleWas == self.role:
            raise ValueError("rw:roleWas is the role the file has")
        if (self.roleChangedBecause == "preprint-of-the-paper") and not (self.role == "preprint" and self.doiSeen):
            raise ValueError(
                "preprint-of-the-paper is for a file with the role preprint and the preprint's DOI in rw:doiSeen"
            )
        if self.defaultBecause is not None and (self.secondCopy or self.role not in FULL_TEXT):
            raise ValueError("rw:defaultBecause is for the default file of a full-text role")
        return self


# -------------------------------------------------------------------------------------------- checks


def faults(model: type[BaseModel], value: Any, where: str) -> list[str]:
    """Every way `value` breaks `model`, one line each."""
    try:
        model.model_validate(value)
    except ValidationError as error:
        return [f"{where}: {'.'.join(map(str, e['loc'])) or 'value'}: {e['msg']}" for e in error.errors()]
    return []


def check_index(works: list[dict], files: list[dict], withdrawn: list[dict] = (), merged: list[dict] = ()) -> list[str]:  # type: ignore[assignment]
    """The index files against their schemas and against each other."""
    out = []
    for n, row in enumerate(merged, 1):
        out += faults(IndexMerged, row, f"merged.jsonl line {n}")
    for n, row in enumerate(withdrawn, 1):
        out += faults(IndexWithdrawn, row, f"withdrawn.jsonl line {n}")
    for n, row in enumerate(works, 1):
        out += faults(IndexWork, row, f"works.jsonl line {n}")
    for n, row in enumerate(files, 1):
        out += faults(IndexFile, row, f"files.jsonl line {n}")
    if out:
        return out  # the checks below read the fields the schemas promise
    held = {w["work_id"]: w for w in works}
    count: dict[str, int] = {}
    if len(held) != len(works):
        out.append("works.jsonl: a work id is listed twice")
    for what, paths in (("folder", [w["path"].lower() for w in works]), ("file path", [f["path"] for f in files])):
        if len(set(paths)) != len(paths):
            out.append(f"index: two rows share a {what}")
    for w in works:
        scheme = w["work_id"].split(":", 1)[0]
        if w["kind"] != KIND_OF_SCHEME[scheme]:
            out.append(f"{w['work_id']}: kind {w['kind']}, but {scheme} is {KIND_OF_SCHEME[scheme]}")
        if not w["path"].startswith(f"archive/{FOLDER_OF_KIND[w['kind']]}/{scheme}/"):
            out.append(f"{w['work_id']}: filed at {w['path']}")
    for f in files:
        count[f["work_id"]] = count.get(f["work_id"], 0) + 1
        work = held.get(f["work_id"])
        if work is None:
            out.append(f"{f['path']}: its work {f['work_id']} is not in works.jsonl")
        elif not re.match(re.escape(work["path"]) + r"/v[1-9]\d*/content/.+", f["path"]):
            out.append(f"{f['path']}: outside its work's folder {work['path']}")
    holds = {(f["work_id"], f["sha256"]) for f in files}
    for g in withdrawn:
        if g["work_id"] not in held:
            out.append(f"withdrawn.jsonl: the work {g['work_id']} is not in works.jsonl")
        if (g["work_id"], g["sha256"]) in holds:
            out.append(f"withdrawn.jsonl: {g['work_id']} still holds {g['name']}")
        out += [f"withdrawn.jsonl: {g['name']} of {g['work_id']}: member {path} is not a file of the work"
                for path, sha in g.get("members", {}).items() if (g["work_id"], sha) not in holds]  # fmt: skip
    for m in merged:
        stays = held.get(m["into"])
        if m["work_id"] in held:
            out.append(f"merged.jsonl: {m['work_id']} was merged into {m['into']} and is still in works.jsonl")
        if stays is None or m["work_id"] not in stays.get("also_known_as", []):
            out.append(f"merged.jsonl: {m['into']} does not list {m['work_id']} in also_known_as")
    # rule A37: of a work's files of one full-text role, exactly one is the default
    texts: dict[tuple[str, str], list[bool]] = {}
    for f in files:
        if f.get("default_because") and (f.get("second_copy") or f["role"] not in FULL_TEXT):
            out.append(f"{f['path']}: default_because is for the default file of a full-text role")
        if f["role"] in FULL_TEXT:
            texts.setdefault((f["work_id"], f["role"]), []).append(bool(f.get("second_copy")))
    for (work_id, role), marks in sorted(texts.items()):
        if len(marks) - sum(marks) != 1:
            plain = f"{len(marks) - sum(marks)} of its {len(marks)} {role} files"
            out.append(f"{work_id}: {plain} are without second_copy, and exactly one must be")
    out += [f"{w['work_id']}: says {w['files']} files, lists {count.get(w['work_id'], 0)}"
            for w in works if w["files"] != count.get(w["work_id"], 0)]  # fmt: skip
    return out


def check_crate(doc: dict, where: str) -> list[str]:
    """One ro-crate-metadata.json: its root, its files, that the root lists exactly those files, and
    that the document is flat, every link leads to an entity in it, and no dropped term is left."""
    graph = doc.get("@graph") or []
    roots = [e for e in graph if e.get("@id") == "./"]
    if len(roots) != 1:
        return [f"{where}: {len(roots)} root entities"]
    files = [e for e in graph if e.get("@type") == "File"]
    out = faults(CrateWork, roots[0], where)
    for e in files:
        out += faults(CrateFile, e, f"{where} {e.get('@id')}")
    held = {e.get("@id") for e in graph}
    for e in graph:
        for term, value in e.items():
            if term in DROPPED:
                out.append(f"{where} {e.get('@id')}: {term} is no longer written")
            for v in value if isinstance(value, list) else [value]:
                if isinstance(v, dict) and set(v) != {"@id"}:
                    out.append(f"{where} {e.get('@id')}: {term} holds a nested entity")
                elif isinstance(v, dict) and v["@id"] not in held and term != "conformsTo":
                    out.append(f"{where} {e.get('@id')}: {term} leads to {v['@id']}, which is not in the document")
    if not out and sorted(p.get("@id", "") for p in roots[0]["hasPart"]) != sorted(e["@id"] for e in files):
        out.append(f"{where}: hasPart does not list the File entities")
    return out
