"""The specification (docs/spec/archive-and-data.md) held to the code, and the code to it."""

import gzip
import hashlib
import json
import re
import shutil
import subprocess
import sys

import pytest

from kb.pipeline.spec import __main__ as cli
from kb.pipeline.spec import formats, ro_crate
from kb.pipeline.stage import ROOT
from kb.pipeline.structure import model, read

SPEC = (ROOT / "docs/spec/archive-and-data.md").read_text()
RULE = re.compile(r"^\| ([A-Z]\d+) \| (.+) \| ([^|]+) \|$", re.M)
GAP = re.compile(r"\bG\d+\b")


def rules():
    return [m.groups() for m in RULE.finditer(SPEC) if not m.group(1).startswith("G")]


# --------------------------------------------------------------------------------- the document itself


def test_every_rule_names_a_check_that_exists_or_a_gap():
    found = rules()
    assert len(found) >= 50
    assert len({r[0] for r in found}) == len(found), "a rule id is used twice"
    for rule, text, by in found:
        assert re.search(r"\b(MUST|SHOULD|MAY)\b|private", text), f"{rule} says nothing in RFC 2119 words"
        checks = re.findall(r"`([^`]+)`", by)
        assert checks or by.startswith("Gap G"), f"{rule} names no check and no gap"
        for check in checks:
            path, _, name = check.partition("::")
            assert name and (ROOT / path).is_file(), f"{rule}: no file {path}"
            assert name in (ROOT / path).read_text(), f"{rule}: {path} has no {name!r}"


def test_the_gap_list_and_the_rules_agree():
    named = {g for _, _, by in rules() if by.startswith("Gap") for g in GAP.findall(by)}
    listed = re.findall(r"^\| (G\d+) \|", SPEC, re.M)
    assert len(listed) == len(set(listed))
    assert set(listed) == named, "a gap with no rule, or a rule whose gap is not listed"


def test_links_in_the_document_lead_to_files():
    for target in re.findall(r"\]\((?!http|#)([^)#]+)", SPEC):
        assert (ROOT / "docs/spec" / target).resolve().is_file(), target


def test_the_committed_schemas_are_the_code():
    committed = {p.name: p.read_text() for p in cli.SCHEMAS.glob("*.json")}
    assert committed == cli.schemas(), "run `uv run python -m kb.pipeline.spec schemas` and update the specification"


def test_the_address_examples_match_the_resolver():
    listed = set(re.findall(r"^\| `([a-z-]+)` \| .+ \| .+ \| .+ \|$", SPEC.split("## 7.")[1].split("## 8.")[0], re.M))
    assert listed - {"kind"} == set(model.Kind.__args__)
    example = json.loads(SPEC.split("```json")[1].split("```")[0])
    address = model.Address.model_validate(example)
    text = "\n" * 16 + "Union required one  caller, majority two callers\n"
    lines = read.resolve(address.model_copy(update={"member": None}), text.encode(), "methods.md")
    assert lines == address.exact


# ------------------------------------------------------------------------- what kb/archive really writes


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """The bucket's index and archive, made by the real commands from two sources and one upload."""
    root = tmp_path_factory.mktemp("bucket")
    objects, inbox = root / "objects", root / "inbox/2026-12-22/u1"
    for folder in (root / "data/entities", root / "data/archive/objects", objects, inbox):
        folder.mkdir(parents=True)
    sources, rows = [], []
    for n, (url, doi, media, data) in enumerate([
        ("https://x.org/a.pdf", "10.1234/A.b", "application/pdf", b"%PDF-1.7 article"),
        ("https://github.com/Owner/Name", None, "text/x-python", b"print(1)"),
    ]):  # fmt: skip
        sha = hashlib.sha256(data).hexdigest()
        (objects / f"{sha}.gz").write_bytes(gzip.compress(data))
        sources.append({"id": f"s{n}", "name": f"Source {n}", "attributes": {"url": url, "doi": doi, "year": 2026}})
        rows.append({"sha256": sha, "media_type": media, "bytes": len(data), "origin": url, "source_ids": [f"s{n}"],
                     "observed_licence": "CC BY 4.0", "archive_tier": "t0-public", "visibility": "public",
                     "first_seen_at": "2026-12-01T00:00:00Z", "store": "r2", "mirrors": []})  # fmt: skip
    (objects / f"{hashlib.sha256(b'loose').hexdigest()}.gz").write_bytes(gzip.compress(b"loose"))
    (root / "data/entities/sources.jsonl").write_text("".join(json.dumps(s) + "\n" for s in sources))
    (root / "data/archive/objects/0.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (inbox / "table.csv").write_text("a,b\n1,2\n")
    (inbox / "upload.json").write_text(json.dumps({
        "work_id": "doi:10.1234/A.B", "title": "A", "files": [{"name": "table.csv", "role_hint": "supplement"}],
        "code_repositories": [{"url": "https://github.com/owner/name", "relation": "own"}],
    }))  # fmt: skip
    for script, args in (
        ("ingest", ["--inbox", root / "inbox", "--extras", root / "extras.jsonl", "--reports", root / "reports"]),
        ("migrate", ["--extras", root / "extras.jsonl", "--out", root / "out"]),
    ):
        command = [sys.executable, ROOT / f"kb/archive/{script}.py", "--root", root, "--objects", objects, *args]
        done = subprocess.run(list(map(str, command)), capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
    return root


def test_the_index_and_metadata_a_build_writes_follow_the_specification(built, capsys):
    assert cli.main(["index", str(built / "out/index")]) == 0
    assert cli.main(["crates", str(built / "out/archive")]) == 0
    assert cli.main(["upload", str(built / "inbox/2026-12-22/u1/upload.json")]) == 0
    assert "3 works and 4 files checked: all follow" in capsys.readouterr().out
    ids = {w["work_id"] for w in cli.lines(built / "out/index/works.jsonl")}
    assert {"doi:10.1234/a.b", "github:owner/name"} < ids
    linked = {w["work_id"]: w.get("code_repositories") for w in cli.lines(built / "out/index/works.jsonl")}
    assert linked["doi:10.1234/a.b"] == [{"url": "https://github.com/owner/name", "relation": "own"}]


def test_the_archival_agent_writes_uploads_to_the_schema(tmp_path):
    from kb.archive_agent import agent

    files = [{"raw": b"%PDF-1.7", "role": "article-pdf", "url": "https://x.org/a.pdf", "licence": "CC BY 4.0"}]
    repos = [{"url": "https://github.com/a/b", "relation": "own", "evidence": "abstract"}]
    folder = agent.write_upload(tmp_path, "2026-12-22", "u1", {"work_id": "doi:10.1/x"}, "A paper", files, [], "tim",
                                None, "crossref", repos)  # fmt: skip
    assert cli.main(["upload", str(folder / "upload.json")]) == 0


# --------------------------------------------------------------------------------------- what is refused


def broken(built, change):
    works, files = (cli.lines(built / f"out/index/{n}.jsonl") for n in ("works", "files"))
    change(works, files)
    return "\n".join(formats.check_index(works, files))


@pytest.mark.parametrize(("change", "why"), [
    (lambda w, f: w[0].update(work_id="doi:10.1234/UPPER"), "works.jsonl line 1: work_id"),
    (lambda w, f: f[0].update(role="main-text"), "files.jsonl line 1: role"),
    (lambda w, f: f[0].update(extra=1), "extra: Extra inputs"),
    (lambda w, f: w.append(dict(w[0])), "listed twice"),
    (lambda w, f: f.append(dict(f[0])), "share a file path"),
    (lambda w, f: w[0].update(kind="other"), "kind other, but doi is paper"),
    (lambda w, f: w[0].update(path="archive/papers/arxiv/x"), "filed at"),
    (lambda w, f: f[0].update(path="archive/papers/doi/else/v1/content/a"), "outside its work's folder"),
    (lambda w, f: f.pop(0), "says 2 files, lists 1"),
    (lambda w, f: w.pop(0), "is not in works.jsonl"),
])  # fmt: skip
def test_a_broken_index_is_named(built, change, why):
    assert why in broken(built, change)


def test_a_withdrawn_file_of_a_work_the_index_does_not_hold_is_named(built):
    works, files = (cli.lines(built / f"out/index/{n}.jsonl") for n in ("works", "files"))
    gone = {"work_id": "doi:10.9999/none", "sha256": "0" * 64, "name": "data.zip", "bytes": 9}
    gone |= {"reason": "code-host-source", "withdrawn_at": "2026-12-23"}
    assert "withdrawn.jsonl: the work doi:10.9999/none is not in works.jsonl" in formats.check_index(
        works, files, [gone]
    )


def test_a_merged_work_that_the_index_still_lists_or_does_not_lead_anywhere_is_named(built, capsys):
    works, files = (cli.lines(built / f"out/index/{n}.jsonl") for n in ("works", "files"))
    stays = works[0]["work_id"]
    row = {"work_id": "pmc:PMC1", "into": stays, "reason": "same-paper", "merged_at": "2026-12-24"}
    row |= {"versions": ["v1"], "files": ["0" * 64]}
    assert formats.check_index(works, files, [], [row]) == [
        f"merged.jsonl: {stays} does not list pmc:PMC1 in also_known_as"
    ]
    works[0]["also_known_as"] = ["pmc:PMC1"]
    assert formats.check_index(works, files, [], [row]) == []
    assert formats.check_index(works, files, [], [{**row, "work_id": works[1]["work_id"]}])[0].endswith(
        "and is still in works.jsonl"
    )
    assert "reason" in formats.check_index(works, files, [], [{**row, "reason": "tidy"}])[0]
    (built / "out/index/merged.jsonl").write_text(json.dumps(row) + "\n")
    assert cli.main(["index", str(built / "out/index")]) == 1
    assert "1 merged" in capsys.readouterr().out
    (built / "out/index/merged.jsonl").write_text("")


def test_a_work_with_two_default_files_of_one_full_text_role_or_none_is_named(built):
    works, files = (cli.lines(built / f"out/index/{n}.jsonl") for n in ("works", "files"))
    first = next(f for f in files if f["role"] in formats.FULL_TEXT)
    twin = {**first, "sha256": "f" * 64, "path": first["path"] + "-2", "name": first["name"] + "-2"}
    held = [{**w, "files": w["files"] + 1} if w["work_id"] == first["work_id"] else w for w in works]
    said = formats.check_index(held, [*files, twin])
    assert said == [
        f"{first['work_id']}: 2 of its 2 {first['role']} files are without second_copy, and exactly one must be"
    ]
    assert formats.check_index(held, [*files, {**twin, "second_copy": True}]) == []
    marked = [{**f, "second_copy": True} if f is first else f for f in files]
    assert formats.check_index(works, marked)[0].startswith(f"{first['work_id']}: 0 of its 1 {first['role']} files")
    # a default named by list (rule A40) is the default: never a marked file, never another role
    assert (
        formats.check_index(works, [{**f, "default_because": "fuller-text"} if f is first else f for f in files]) == []
    )
    named = formats.check_index(held, [*files, {**twin, "second_copy": True, "default_because": "fuller-text"}])
    assert named == [f"{twin['path']}: default_because is for the default file of a full-text role"]
    assert (
        "default_because"
        in formats.check_index(works, [{**f, "default_because": "nicer"} if f is first else f for f in files])[0]
    )
    entity = {"@id": "a.pdf", "@type": "File", "name": "a.pdf", "sha256": "0" * 64, "encodingFormat": "application/pdf"}
    entity |= {"contentSize": "3", "rw:role": "article-pdf", "rw:copies": [], "rw:sourceIds": []}
    assert formats.faults(formats.CrateFile, {**entity, "rw:defaultBecause": "later-version"}, "f") == []
    said = formats.faults(
        formats.CrateFile, {**entity, "rw:defaultBecause": "later-version", "rw:secondCopy": True}, "f"
    )
    assert "rw:defaultBecause is for the default file of a full-text role" in said[0]
    # a file corrected as the paper's preprint has the role preprint and records the preprint's DOI
    moved = {
        **entity,
        "rw:role": "preprint",
        "rw:roleWas": "article-pdf",
        "rw:roleChangedBecause": "preprint-of-the-paper",
    }
    assert "the preprint's DOI in rw:doiSeen" in formats.faults(formats.CrateFile, moved, "f")[0]
    assert formats.faults(formats.CrateFile, {**moved, "rw:doiSeen": "10.1101/2024.05.10.592927"}, "f") == []


def test_broken_metadata_is_named(built, tmp_path, capsys):
    path = next((built / "out/archive/papers").rglob("ro-crate-metadata.json"))
    doc = json.loads(path.read_text())
    root = next(e for e in doc["@graph"] if e["@id"] == "./")
    root["hasPart"].pop()
    assert formats.check_crate(doc, "w") == ["w: hasPart does not list the File entities"]
    next(e for e in doc["@graph"] if e.get("@type") == "File")["rw:role"] = "main-text"
    assert "rw:role" in formats.check_crate(doc, "w")[0]
    assert formats.check_crate({"@graph": []}, "w") == ["w: 0 root entities"]
    old = tmp_path / "papers"
    shutil.copytree(path.parents[2], old)
    (old / path.relative_to(path.parents[2])).write_text("{}")
    assert cli.main(["crates", str(tmp_path)]) == 1
    assert "1 faults" in capsys.readouterr().out


@pytest.mark.parametrize(("change", "why"), [
    (lambda root, file: root.pop("description"), "description: Field required"),
    (lambda root, file: root.pop("datePublished"), "datePublished: Field required"),
    (lambda root, file: root.pop("license"), "license"),
    (lambda root, file: file.update({"rw:tier": "t0-public"}), "rw:tier is no longer written"),
    (lambda root, file: file.update({"rw:check": {"verdict": "ok"}}), "holds a nested entity"),
    (lambda root, file: file.update(license={"@id": "https://x.org/l"}), "which is not in the document"),
    (lambda root, file: file.update({"rw:roleWas": "other"}), "rw:roleWas and rw:roleChangedBecause go together"),
    (lambda root, file: file.update({"rw:roleWas": file["rw:role"], "rw:roleChangedBecause": "no-body"}),
     "rw:roleWas is the role the file has"),
])  # fmt: skip
def test_metadata_that_is_not_flat_and_complete_is_named(built, change, why):
    path = next((built / "out/archive/papers").rglob("ro-crate-metadata.json"))
    doc = json.loads(path.read_text())
    assert formats.check_crate(doc, "w") == []
    change(doc["@graph"][1], next(e for e in doc["@graph"] if e.get("@type") == "File"))
    assert why in "\n".join(formats.check_crate(doc, "w"))


def test_the_metadata_conforms_to_ro_crate(built, tmp_path, capsys):
    """The published RO-Crate 1.2 profile, run by its own validator, on every kind of work."""
    assert cli.main(["conform", str(built / "out/archive"), "10"]) == 0
    assert "3 of 3 metadata files against RO-Crate 1.2, checked: all follow" in capsys.readouterr().out
    doc = json.loads(next((built / "out/archive/papers").rglob("ro-crate-metadata.json")).read_text())
    del doc["@graph"][1]["license"]
    broken = tmp_path / "ro-crate-metadata.json"
    broken.write_text(json.dumps(doc))
    assert any("license" in fault for fault in ro_crate.conforms(broken))


def test_a_failed_fetch_of_the_context_is_not_a_fault_of_the_file(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from rocrate_validator import services

    answers = [["Unable to retrieve the JSON-LD context"], [], *[["Unable to retrieve the JSON-LD context"]] * 2]
    issues = lambda *_: SimpleNamespace(get_issues=lambda: [SimpleNamespace(message=m) for m in answers.pop(0)])  # noqa: E731
    monkeypatch.setattr(services, "validate_metadata_as_dict", issues)
    monkeypatch.setattr(ro_crate, "WAITS", (0, 0))
    path = tmp_path / "ro-crate-metadata.json"
    path.write_text("{}")
    assert ro_crate.conforms(path) == []
    with pytest.raises(ro_crate.Unreachable):
        ro_crate.conforms(path)


def test_the_current_metadata_is_checked_across_a_build_and_what_it_adds_to(tmp_path):
    """Old versions stay as they were written, so only each work's head is held to the format."""

    def put(folder, version):
        name = f"v{version}/content/ro-crate-metadata.json"
        (folder / "papers/x" / name).parent.mkdir(parents=True)
        (folder / "papers/x" / name).write_text("{}")
        states = {f"v{n}": {"state": {f"d{n}": ["ro-crate-metadata.json"]}} for n in range(1, version + 1)}
        paths = {f"d{n}": [f"v{n}/content/ro-crate-metadata.json"] for n in range(1, version + 1)}
        text = json.dumps({"head": f"v{version}", "versions": states, "manifest": paths})
        for place in ("inventory.json", f"v{version}/inventory.json"):
            (folder / "papers/x" / place).write_text(text)

    held, added = tmp_path / "held", tmp_path / "added"
    put(held, 1)
    added.mkdir()
    assert cli.heads([held, added]) == {"papers/x": held / "papers/x/v1/content/ro-crate-metadata.json"}
    put(added, 2)
    assert cli.heads([held, added]) == {"papers/x": added / "papers/x/v2/content/ro-crate-metadata.json"}


def test_command_line_writes_schemas_and_explains_itself(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "SCHEMAS", tmp_path / "schemas")
    assert cli.main(["schemas"]) == 0
    assert len(list((tmp_path / "schemas").iterdir())) == len(cli.schemas())
    assert cli.main([]) == 2
    assert "rewrite its schemas" in capsys.readouterr().out
