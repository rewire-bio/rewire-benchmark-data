"""Stage structure: the paper's files into the normalised store, readers by setting, and its eval."""

from __future__ import annotations

import hashlib

import pytest

from kb.pipeline.contracts import Work
from kb.pipeline.stage import Stop
from kb.pipeline.stages import structure
from kb.pipeline.structure import store

from .test_structure import JATS, TSV
from .test_structure_pdf import GRID, PDF


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def work(*files: tuple[str, bytes], big: int = 0) -> tuple[Work, dict[str, bytes]]:
    held = {sha(data): data for _, data in files}
    listed = [{"sha256": sha(d), "role": role, "media_type": "x", "bytes": big or len(d)} for role, d in files]
    return Work(work_id="doi:10.1/x", kind="paper", files=listed), held


def test_markup_and_data_are_read_and_the_articles_pdf_is_left_to_its_markup(ctx, monkeypatch):
    monkeypatch.delenv("PIPELINE_TABLE_READER", raising=False)
    paper, held = work(("article-xml", JATS), ("article-pdf", PDF), ("supplement", TSV), ("other", b"gone"))
    ctx.settings["read_object"] = lambda s: None if held.get(s) == b"gone" else held.get(s)
    stage = structure.StructureStage()
    out = stage.run(paper, {}, ctx)
    assert (out.table_reader, out.cost_usd, len(out.document.tables), len(out.document.passages)) == ("", 0.0, 2, 4)
    why = {k.split(":")[1]: v for k, v in out.document.unread.items()}
    assert why == {"article-pdf": "the article's markup is read instead", "other": "not held"}
    ev = stage.evaluate(paper, out, {}, ctx)
    assert ev.status == "pass" and ev.metrics["addresses_resolved"] == 1 and ev.metrics["cells"] == 13
    assert ev.metrics["unread"] == 2 and len(stage.version()) == 12 and stage.cost(out) == 0.0
    ctx.settings["read_object"] = lambda s: JATS.replace(b"0.91", b"0.19") if held.get(s) == JATS else held.get(s)
    ev = stage.evaluate(paper, out, {}, ctx)  # the archive no longer prints what the store says
    assert ev.status == "fail" and ev.metrics["addresses_resolved"] < 1 and "prints '0.19'" in ev.notes[-1]


def test_a_pdf_only_paper_needs_a_reader(ctx, monkeypatch):
    paper, held = work(("article-pdf", PDF))
    ctx.settings["read_object"] = held.get
    monkeypatch.delenv("PIPELINE_TABLE_READER", raising=False)
    stage = structure.StructureStage()
    none = stage.run(paper, {}, ctx)
    ev = stage.evaluate(paper, none, {}, ctx)
    assert ev.status == "fail" and ev.metrics["pdfs_without_a_reader"] == 1
    monkeypatch.setenv("PIPELINE_TABLE_READER", "ruling-lines")
    assert stage.run(paper, {}, ctx).table_reader == "ruling-lines" and stage.version() != none and stage.settings()
    monkeypatch.setenv("PIPELINE_TABLE_READER", "openai/gpt-5.6-luna")

    class Reader:
        spent, counts = 0.25, {"over the cap": 0}

        def __call__(self, data, number, lines):
            return [GRID]

    ctx.budget.cap_usd = 1.0
    ctx.settings["table_reader"] = lambda cap: Reader()
    out = stage.run(paper, {}, ctx)
    assert (out.table_reader, out.cost_usd, ctx.budget.spent_usd, stage.cost(out)) == (
        "openai/gpt-5.6-luna",
        0.25,
        0.25,
        0.25,
    )
    ev = stage.evaluate(paper, out, {}, ctx)
    assert ev.status == "pass" and ev.metrics["pdf_cells_not_placed"] == 3 and ev.metrics["cells"] == 13
    Reader.counts = {"over the cap": 2}
    with pytest.raises(Stop, match="spend cap"):
        stage.run(paper, {}, ctx)
    monkeypatch.setenv("PIPELINE_TABLE_READER", "some/model")
    with pytest.raises(ValueError, match="PIPELINE_TABLE_READER must be"):
        stage.settings()


def test_nothing_readable_is_an_empty_store_and_a_bad_address_is_refused(ctx, monkeypatch):
    monkeypatch.delenv("PIPELINE_TABLE_READER", raising=False)
    paper, held = work(("supplement", TSV), big=structure.MAX_BYTES + 1)
    ctx.settings["read_object"] = held.get
    stage = structure.StructureStage()
    empty = stage.run(paper, {}, ctx)
    assert not empty.document.files and list(empty.document.unread.values()) == ["larger than the limit"]
    assert stage.evaluate(paper, empty, {}, ctx).status == "fail"
    paper, held = work(("supplement", TSV))
    monkeypatch.setattr(store, "check", lambda doc, read: ["t1 r1 c1: moved"])
    with pytest.raises(store.Unfaithful, match="1 addresses do not resolve"):
        stage.run(paper, {}, ctx)
    assert stage.cost(paper) == 0.0


def test_a_member_of_a_zip_has_one_address_the_zip_and_its_path(ctx, monkeypatch):
    """Rule A26: a member the store reads inside its zip is not read again from its unpacked copy."""
    import gzip
    import io
    import zipfile

    monkeypatch.delenv("PIPELINE_TABLE_READER", raising=False)
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("deep.tsv", TSV)
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as z:
        z.writestr("Table S1.tsv", TSV)
        z.writestr("more.zip", inner.getvalue())
    bundle, ball, other = packed.getvalue(), gzip.compress(TSV + b"x\ty\n"), TSV + b"x\ty\n"
    files = [
        {"sha256": sha(bundle), "role": "supplement", "media_type": "application/zip", "bytes": len(bundle),
         "packed_kind": "zip"},
        {"sha256": sha(TSV), "role": "supplement", "media_type": "text/tab-separated-values", "bytes": len(TSV),
         "unpacked_from": {"sha256": sha(bundle), "member": "Table S1.tsv"}},
        {"sha256": sha(ball), "role": "supplement", "media_type": "application/gzip", "bytes": len(ball),
         "packed_kind": "gzip"},
        {"sha256": sha(other), "role": "supplement", "media_type": "text/tab-separated-values", "bytes": len(other),
         "unpacked_from": {"sha256": sha(ball), "member": "t.tsv"}},
    ]  # fmt: skip
    paper = Work(work_id="doi:10.1/x", kind="paper", files=files)
    assert structure.read_in_place(paper) == {sha(TSV)}
    held = {sha(bundle): bundle, sha(TSV): TSV, sha(ball): ball, sha(other): other}
    ctx.settings["read_object"] = held.get
    doc = structure.StructureStage().run(paper, {}, ctx).document
    at = {(t.address.file, t.address.member) for t in doc.tables}
    # the zip's member where it is, and the file out of the gzip, which the store cannot read in place
    assert at == {(sha(bundle), "Table S1.tsv"), (sha(other), None)}
    # a copy of a member inside a packed member, or too large to read in place, is read as a file
    nested = files[1] | {"unpacked_from": {"sha256": sha(bundle), "member": "more.zip!/deep.tsv"}}
    large = files[1] | {"bytes": structure.readers.MAX_MEMBER_BYTES + 1}
    for one in (nested, large):
        assert structure.read_in_place(Work(work_id="doi:10.1/x", kind="paper", files=[files[0], one])) == set()


def test_a_second_copy_of_a_full_text_is_not_read(ctx, monkeypatch):
    """Rule A39: a file marked second_copy is skipped when the work holds another file of its role."""
    monkeypatch.delenv("PIPELINE_TABLE_READER", raising=False)
    other = JATS.replace(b"</body>", b"<sec><title>Copy</title><p>The same paper from a second place.</p></sec></body>")
    first = {"sha256": sha(JATS), "role": "article-xml", "media_type": "application/xml", "bytes": len(JATS)}
    second = {"sha256": sha(other), "role": "article-xml", "media_type": "application/xml", "bytes": len(other),
              "second_copy": True}  # fmt: skip
    paper = Work(work_id="doi:10.1/x", kind="paper", files=[first, second])
    assert structure.second_copies(paper) == {sha(other)}
    ctx.settings["read_object"] = {sha(JATS): JATS, sha(other): other}.get
    doc = structure.StructureStage().run(paper, {}, ctx).document
    assert {f.sha256 for f in doc.files} == {sha(JATS)}
    assert doc.unread[f"{sha(other)[:12]}:article-xml"] == "a second copy of a full text the work holds"
    # the only file of its role is read, marked or not
    alone = Work(work_id="doi:10.1/x", kind="paper", files=[second])
    assert structure.second_copies(alone) == set()
    assert {f.sha256 for f in structure.StructureStage().run(alone, {}, ctx).document.files} == {sha(other)}


def test_an_address_into_a_withdrawn_zip_leads_to_the_member_file(ctx, monkeypatch, tmp_path):
    """Rule A31: once a zip is withdrawn its members are read as files, and an address written
    while the zip was held still resolves, through the member map of index/withdrawn.jsonl."""
    import io
    import json
    import zipfile

    from kb.pipeline import works
    from kb.pipeline.structure import read

    monkeypatch.delenv("PIPELINE_TABLE_READER", raising=False)
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as z:
        z.writestr("Table S1.tsv", TSV)
    bundle = packed.getvalue()
    zipped = {"sha256": sha(bundle), "role": "supplement", "media_type": "application/zip", "bytes": len(bundle),
              "packed_kind": "zip"}  # fmt: skip
    member = {"sha256": sha(TSV), "role": "supplement", "media_type": "text/tab-separated-values", "bytes": len(TSV),
              "unpacked_from": {"sha256": sha(bundle), "member": "Table S1.tsv"}}  # fmt: skip
    ctx.settings["read_object"] = {sha(bundle): bundle, sha(TSV): TSV}.get
    before = structure.StructureStage().run(Work(work_id="doi:10.1/x", kind="paper", files=[zipped, member]), {}, ctx)
    old = before.document.tables[0].cells[0].address
    assert (old.file, old.member) == (sha(bundle), "Table S1.tsv")

    # withdrawn: the work lists the member only, and the store reads it as the file it is
    ctx.settings["read_object"] = {sha(TSV): TSV}.get
    after = structure.StructureStage().run(Work(work_id="doi:10.1/x", kind="paper", files=[member]), {}, ctx)
    new = after.document.tables[0].cells[0].address
    assert (new.file, new.member) == (sha(TSV), None)
    (tmp_path / "withdrawn.jsonl").write_text(
        json.dumps({"sha256": sha(bundle), "work_id": "doi:10.1/x", "members": {"Table S1.tsv": sha(TSV)}})
        + "\n"
        + json.dumps({"sha256": "c" * 64, "work_id": "github:o/r"})
        + "\n"
    )
    moved = works.moved(tmp_path)
    assert moved == {sha(bundle): {"Table S1.tsv": sha(TSV)}} and works.moved(tmp_path / "none") == {}
    followed = read.current(old, moved)
    assert followed == new and read.resolve(followed, TSV) == old.exact
    # the document written while the zip was held still checks out, once its addresses are followed
    from kb.pipeline.structure import store

    assert store.check(before.document, {sha(TSV): TSV}.get, moved) == []
    assert len(store.check(before.document, {sha(TSV): TSV}.get)) > 1
    ctx.settings["moved"] = moved
    stage = structure.StructureStage()
    assert stage.evaluate(Work(work_id="doi:10.1/x", kind="paper", files=[member]), before, {}, ctx).status == "pass"
    assert read.fetched(old, {sha(TSV): TSV}.get, moved) == (new, TSV)
    # an address that names no withdrawn file, or a member the map does not hold, is left as it is
    assert read.current(new, moved) == new
    assert read.current(old.model_copy(update={"member": "other.tsv"}), moved).file == sha(bundle)
