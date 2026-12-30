"""PDF tables in the store: a reader proposes the grid, the text layer places and checks every cell."""

import hashlib
import json

import pytest

from kb.pipeline.agent import table_reader
from kb.pipeline.structure import locate, pdf, read, store

HIGH = 792
PRINTED = [
    (72, 100, "Table 1. Accuracy of callers"),
    (72, 120, "Caller"), (250, 120, "Score"),
    (200, 132, "F1"), (300, 132, "Recall"),
    (72, 150, "Deep"), (200, 150, "0.91"), (300, 150, "0.91"),
    (72, 161, "Somatic"),
    (72, 180, "Strelka"), (200, 180, "0.91"), (300, 180, "0.85"),
    (72, 200, "Union"), (200, 200, "0.75"), (300, 200, "0.80"),
]  # fmt: skip
GRID = {
    "label": "Table 1",
    "header_rows": 2,
    "rows": [["Caller", "Score", "Score"], ["Caller", "F1", "Recall"], ["Deep Somatic", "0.91", "0.91"],
             ["Strelka", "0.91", "0.85"], ["Union", "0.75", "0.80"], ["Ghost", "9.99", "1.11"]],
}  # fmt: skip


def make_pdf(pages: list[list[tuple[float, float, str]]]) -> bytes:
    """A PDF that prints each (left, top, text) in Helvetica 10."""
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(len(pages)))
    font = 3 + 2 * len(pages)
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>"]
    for i, items in enumerate(pages):
        text = "\n".join(f"BT /F1 10 Tf 1 0 0 1 {x} {HIGH - y - 8} Tm ({t}) Tj ET" for x, y, t in items)
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 {HIGH}] /Contents {4 + 2 * i} 0 R "
                       f"/Resources << /Font << /F1 {font} 0 R >> >> >>")  # fmt: skip
        objects.append(f"<< /Length {len(text)} >>\nstream\n{text}\nendstream")
    objects.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    return out + f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


PDF = make_pdf([[(72, 100, "Methods. We ran three callers on one sample.")], PRINTED])
SHA = hashlib.sha256(PDF).hexdigest()


def fixed(data, number, lines):
    return [GRID, {"label": "", "header_rows": 0, "rows": [["Ghost"]]}, {"rows": None}]


def built(reader=fixed):
    return store.build("doi:10.1/x", [(SHA, "article-pdf", "a.pdf", PDF)], reader, "test reader")


def test_cells_take_their_text_and_place_from_the_text_layer(tmp_path):
    doc = built()
    (table,) = doc.tables
    assert (table.label, table.caption, table.read_by) == ("Table 1", "Table 1. Accuracy of callers", "test reader")
    assert (table.rows, table.cols, len(table.cells)) == (6, 3, 13)
    assert doc.unread == {f"{SHA[:12]}:a.pdf page 2 table 1": "3 of 16 cells not placed in the text layer",
                          f"{SHA[:12]}:a.pdf page 2 table 2": "1 of 1 cells not placed in the text layer"}  # fmt: skip
    by_place = {(c.row, c.col): c for c in table.cells}
    assert (by_place[1, 1].row_span, by_place[1, 2].col_span, by_place[1, 2].header) == (2, 2, True)
    assert by_place[3, 1].text == "Deep Somatic" and not by_place[3, 1].header  # a label wrapped over two lines
    lefts = {at: float(pdf.RECT.fullmatch(c.address.value).group(2)) for at, c in by_place.items()}
    tops = {at: float(pdf.RECT.fullmatch(c.address.value).group(3)) for at, c in by_place.items()}
    assert lefts[3, 2] < lefts[3, 3] and lefts[4, 2] < lefts[3, 3]  # the three 0.91s each went to their own place
    assert tops[3, 2] == tops[3, 3] < tops[4, 2]
    assert store.check(doc, {SHA: PDF}.get) == []
    index = store.Index(store.save(doc, tmp_path, {SHA: PDF}.get))
    seen = index.context("t1", 4, 2)
    assert (seen["columns"], seen["rows"], seen["text"]) == (["Score", "F1"], ["Strelka"], "0.91")
    assert seen["address"].annotation()["selector"]["conformsTo"] == "http://tools.ietf.org/rfc/rfc8118"


def test_sections_and_symbols_the_text_layer_leaves_out(tmp_path):
    printed = [(72, 80, "Table 2. Scores"), (72, 100, "Method"), (200, 100, "EF ( )"), (300, 100, "AUC"),
               (150, 115, "Base models"), (72, 130, "GLM"), (200, 130, "4.00"), (300, 130, "16.3"),
               (72, 145, "Qwen"), (200, 145, "4.00"), (300, 145, "4.00")]  # fmt: skip
    data = make_pdf([printed])
    rows = [["Method", "EF (\u2191)", "AUC"], ["Base models"] * 3, ["GLM", "4.00", "16.3"], ["Qwen", "4.00", "4.00"]]
    grid = {"label": "Table 2", "header_rows": 1, "rows": rows}
    sha = hashlib.sha256(data).hexdigest()
    doc = store.build("w", [(sha, "article-pdf", "b.pdf", data)], lambda d, n, lines: [grid], "test reader")
    by_place = {(c.row, c.col): c for c in doc.tables[0].cells}
    assert by_place[1, 2].text == "EF ( )"  # the arrow is drawn, not text: the stored text is the page's
    assert (by_place[2, 1].col_span, len(by_place)) == (3, 10)  # one section cell; equal numbers stay apart
    seen = store.Index(store.save(doc, tmp_path, {sha: data}.get)).context("t1", 4, 2)
    assert (seen["columns"], seen["rows"], seen["text"]) == (["EF ( )"], ["Base models", "Qwen"], "4.00")
    archive = zipped_pdf(data)
    assert table_reader.heights(archive) == [[HIGH]] and [n for _, n, _ in table_reader.pages(archive)] == [1]
    assert table_reader.pdfs(b"PK\x03\x04 not a zip") == [] and table_reader.heights(b"%PDF-1.4 cut") == []


def zipped_pdf(data: bytes) -> bytes:
    import io
    import zipfile

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("d/x.pdf", data)
        z.writestr("d/bad.pdf", b"not a pdf")
        z.writestr("d/notes.txt", b"hello")
    return out.getvalue()


def test_a_pdfs_paragraphs_are_passages_with_the_rectangle_that_holds_them():
    lines = [
        "The first paragraph runs over two",
        "lines and ends here.",
        "A second one starts further in and",
        "goes on.",
    ]
    left = [(72, 100 + 12 * i, text) for i, text in enumerate(lines)]
    left[2] = (84, left[2][1], left[2][2])
    right = [(330, 100, "A second column of five words"), (330, 112, "continues below it.")]
    crossing = [(72, 300, "Five words that sit below"), (72, 312, "a note"), (120, 306, "x")]  # x lies in their box
    data = make_pdf([[*left, *right, (72, 200, "12"), *crossing]])
    sha = hashlib.sha256(data).hexdigest()
    doc = store.build("w", [(sha, "article-pdf", "a.pdf", data)])
    assert [p.text for p in doc.passages] == [
        "The first paragraph runs over two lines and ends here.",
        "A second column of five words continues below it.",
        "A second one starts further in and goes on.",
    ]
    assert {p.section for p in doc.passages} == {"page 1"} and store.check(doc, {sha: data}.get) == []
    assert doc.unread[f"{sha[:12]}:a.pdf prose"].startswith("1 blocks of text not read")
    assert doc.unread[f"{sha[:12]}:a.pdf"] == "a PDF, and no table reader was given"
    found = locate.Locator(doc)
    assert found.sentence(sha, "two", "runs over two lines")[0] == doc.passages[0].address
    assert found.sentence(sha, "two", "runs over two li- nes")[0] == doc.passages[0].address  # a word cut at a line end


def test_a_pdf_without_a_reader_or_an_answer_is_listed_unread():
    assert list(built(None).unread.values()) == ["a PDF, and no table reader was given"] and built(None).passages
    doc = built(lambda data, number, lines: None)
    assert doc.tables == [] and list(doc.unread.values()) == ["the table reader gave no answer"]
    assert built(pdf.ruled).tables == []  # nothing is ruled on this page
    assert built(lambda data, number, lines: [{"rows": [["Ghost"]]}]).tables == []


@pytest.mark.parametrize("value", ["page=9&viewrect=1,1,5,5", "page=2", "page=0&viewrect=1,1,5,5"])
def test_a_region_off_the_document_does_not_resolve(value):
    address = built().tables[0].cells[0].address.model_copy(update={"value": value})
    with pytest.raises(read.Unresolved, match="not a page region"):
        read.resolve(address, PDF)


def test_pages_bands_and_pictures():
    pages = pdf.pages_of(PDF)
    assert [pdf.has_table(lines) for lines in pages] == [False, True]
    assert pdf.crops(pages[0]) == [] and len(pdf.crops(pages[1])) == 1
    top, bottom = pdf.crops(pages[1])[0]
    assert top < 100 and bottom > 205  # the caption above and the last row
    far = [[{"text": "1 2", "x0": 0, "x1": 9, "top": 10.0 * i, "bottom": 10.0 * i + 8}] for i in range(40)]
    rows = [[{**w, "text": "1"}, {**w, "text": "2", "x0": 20}] if i in (0, 1, 2, 20, 21) else [{**w, "text": "a"}]
            for i, (w,) in enumerate(far)]  # fmt: skip
    assert len(pdf.crops(rows)) == 1  # a second run of numbers that is too short is no table
    assert pdf.heights(PDF) == [HIGH, HIGH]
    whole, band = pdf.png(PDF, 2, 50), pdf.png(PDF, 2, 50, (top, bottom))
    assert whole[:4] == band[:4] == b"\x89PNG" and len(band) < len(whole)
    assert pdf.runs("", pages[1]) == [] and len(pdf.runs("0.91", pages[1])) == 3


# ------------------------------------------------------------------------------- scoring the readers


def reply(tables, fence=True):
    body = json.dumps({"tables": tables})
    usage = {"prompt_tokens": 1000, "completion_tokens": 1000}
    return {"choices": [{"message": {"content": f"```json\n{body}\n```" if fence else body}}], "usage": usage}


def test_reader_asks_once_keeps_the_answer_and_stops_at_the_cap(tmp_path):
    sent = []

    def post(payload):
        sent.append(payload)
        return reply([GRID])

    reader = table_reader.Reader(tmp_path, 1.0, "google/gemini-3.8-flash", "page", post)
    lines = pdf.pages_of(PDF)[1]
    assert reader(PDF, 2, lines)[0]["rows"] == GRID["rows"]
    assert reader(PDF, 2, lines)[0]["label"] == "Table 1" and len(sent) == 1
    assert reader.counts == {"stored": 1, "paid": 1, "over the cap": 0, "no answer": 0}
    assert round(reader.spent, 6) == round((1000 * 0.825 + 1000 * 4.125) / 1e6, 6)
    assert "Table 1. Accuracy of callers" in sent[0]["messages"][0]["content"][2]["text"]
    crop = table_reader.Reader(tmp_path, 1.0, "google/gemini-3.8-flash", "crop", post)
    assert len(crop(PDF, 2, lines)) == 1 and len(sent) == 2  # a different picture is a new question
    fresh = table_reader.Reader(tmp_path / "w", 1.0, "google/gemini-3.8-flash", "page", post)
    assert table_reader.warm(fresh, [(SHA, "article-pdf", "a.pdf", PDF)]) == 1 and fresh.counts["paid"] == 1
    # through the machine's sign-in: no price, the image as an image block, one page at a time
    seen = []

    def chat(name, system, content, schema, max_tokens):
        seen.append((name, [b["type"] for b in content], content[1]["source"]["media_type"]))
        return {"data": {"tables": [GRID]} if len(seen) == 1 else None}

    plan = table_reader.Reader(tmp_path / "plan", 0.0, "subscription:claude-sonnet-5-5", "page",
                               lambda payload: table_reader.plan_post(payload, chat))  # fmt: skip
    assert table_reader.warm(plan, [(SHA, "article-pdf", "a.pdf", PDF)]) == 1 and plan.spent == 0.0
    assert plan.counts["paid"] == 1 and seen == [("claude-sonnet-5-5", ["text", "image", "text"], "image/png")]
    again = table_reader.Reader(tmp_path / "plan2", 0.0, "subscription:claude-sonnet-5-5", "page",
                                lambda payload: table_reader.plan_post(payload, chat))  # fmt: skip
    assert again(PDF, 2, lines) is None and again.counts["no answer"] == 1  # no answer is not kept
    assert table_reader.Reader(tmp_path, 0.0, "subscription:claude-sonnet-5-5").post is table_reader.plan_post
    poor = table_reader.Reader(tmp_path / "other", 0.0001, "google/gemini-3.8-flash", "page", post)
    assert poor(PDF, 2, lines) is None and poor.counts["over the cap"] == 1 and len(sent) == 3
    broken = table_reader.Reader(tmp_path / "b", 1.0, "google/gemini-3.8-flash", "page", lambda p: {"choices": []})
    assert broken(PDF, 2, lines) is None and broken.counts["no answer"] == 1
    assert table_reader.parse('{"tables": [{"rows": [[1, "a"]]}]}') == [
        {"label": "", "header_rows": 0, "rows": [["1", "a"]]}
    ]


def test_each_arm_shows_the_model_what_it_says(tmp_path):
    sent = []

    def post(payload):
        sent.append(payload)
        return reply([GRID], fence=False)

    lines = pdf.pages_of(PDF)[1]
    kinds = {}
    for arm in ("image", "text", "pdf"):
        reader = table_reader.Reader(tmp_path, 1.0, "anthropic/claude-haiku-5.5", arm, post)
        assert reader(PDF, 2, lines)[0]["label"] == "Table 1" and reader(PDF, 2, lines) and reader.counts["paid"] == 1
        kinds[arm] = [part["type"] for part in sent[-1]["messages"][0]["content"]]
    assert kinds == {"image": ["text", "image_url"], "text": ["text", "text"], "pdf": ["text", "file"]}
    assert sent[-1]["plugins"] == [{"id": "file-parser", "pdf": {"engine": "native"}}] and "plugins" not in sent[0]
    assert "text layer" not in sent[0]["messages"][0]["content"][0]["text"]
    one_page = pdf.page_pdf(PDF, 2)
    assert one_page[:5] == b"%PDF-" and len(pdf.pages_of(one_page)) == 1
    assert pdf.line_text(pdf.pages_of(one_page)[0][0]) == "Table 1. Accuracy of callers"
    for model, arm in (("unpriced/model", "page"), ("google/gemini-3.8-flash", "sideways")):
        with pytest.raises(ValueError, match="no pinned price"):
            table_reader.Reader(tmp_path, 1.0, model, arm)


def test_docling_tables_become_grids_for_the_same_placing():
    from types import SimpleNamespace as N

    def cell(text, r, c, wide=1, head=False):
        return N(text=text, start_row_offset_idx=r, end_row_offset_idx=r + 1, start_col_offset_idx=c,
                 end_col_offset_idx=c + wide, column_header=head)  # fmt: skip

    cells = [cell("Caller", 0, 0, head=True), cell("Score", 0, 1, 2, head=True), cell("Strelka", 1, 0),
             cell("0.91", 1, 1), cell("0.85", 1, 2), cell("off the grid", 1, 2, 5)]  # fmt: skip
    cells[-1].text = "0.85"
    table = N(prov=[N(page_no=2)], data=N(num_rows=2, num_cols=3, table_cells=cells))
    other = N(prov=[], data=None)
    grids = table_reader.grids_of([table, other], 2)
    assert grids == [
        {"label": "", "header_rows": 1, "rows": [["Caller", "Score", "Score"], ["Strelka", "0.91", "0.85"]]}
    ]
    assert table_reader.grids_of([table], 1) == []
    calls = []
    reader = table_reader.Docling(lambda data: calls.append(1) or [table])
    doc = store.build("w", [(SHA, "article-pdf", "a.pdf", PDF)], reader, "docling")
    assert len(calls) == 1 and [c.text for c in doc.tables[0].cells] == ["Caller", "Score", "Strelka", "0.91", "0.85"]

    def broken(data):
        raise RuntimeError("no model")

    assert table_reader.Docling(broken)(PDF, 2, []) is None


def gold_folder(tmp_path):
    def row(text, left, top, labels, kind="pdf_table"):
        box = [left, HIGH - top - 9, left + 18, HIGH - top]  # measured from the bottom of the page
        return {"kind": kind, "printed_value": text, "locator": {"page": 2, "bbox_pt": box},
                "row_labels": labels[:1], "column_headers": labels[1:]}  # fmt: skip

    rows = [row("0.91", 200, 180, ["Strelka", "F1", "Score"]), row("0.85", 300, 180, ["Strelka", "Recall", "2020"]),
            row("0.80", 300, 200, ["Majority", "Recall"]), row("0.75", 400, 200, ["Union", "F1"]),
            row("0.91", 200, 150, ["x"], "figure"),
            {"kind": "pdf_table", "printed_value": "1", "locator": None}]  # fmt: skip
    for name, lines in (("p1", rows), ("p2", rows[4:5])):
        (tmp_path / name).mkdir()
        (tmp_path / name / "gold.jsonl").write_text("\n".join(map(json.dumps, lines)) + "\n\n")
        (tmp_path / name / "metadata.json").write_text(json.dumps({"source_id": f"source-{name}"}))
    (tmp_path / "notes.txt").write_text("not a paper")
    return tmp_path


def test_gold_cells_are_scored_through_the_store(tmp_path):
    gold = table_reader.gold_cells(gold_folder(tmp_path))
    assert list(gold) == ["source-p1"] and len(gold["source-p1"]) == 4
    files = [(SHA, "article-pdf", "a.pdf", PDF)]
    misses: list[dict] = []
    counts = table_reader.run_paper(files, gold["source-p1"], fixed, "test reader", misses)
    assert [(m["text"], m["lost"], m["rows"]) for m in misses] == [("0.80", ["Majority"], ["Union"])]
    # 0.91 and 0.85 are found with their labels; 0.80 is found under another label; 0.75 is not at that place
    assert counts == {"gold": 4, "answered": 4, "found": 3, "labelled": 2, "stored": 13, "not placed": 4}
    none = table_reader.run_paper(files, gold["source-p1"], lambda d, n, lines: None, "silent")
    assert none == {"gold": 4, "answered": 0, "found": 0, "labelled": 0, "stored": 0, "not placed": 0}
    assert table_reader.summary({"a": counts, "b": none}) == {
        "gold": 8, "answered": 4, "found": 3, "labelled": 2, "stored": 13, "papers": 1,
        "found_mean": 0.75, "labelled_mean": 0.5}  # fmt: skip
    assert table_reader.summary({"b": none})["found_mean"] is None
    bad = [(SHA, "article-pdf", "a.pdf", PDF), ("0" * 64, "supplement", "b.pdf", b"%PDF-1.4 cut short"),
           ("1" * 64, "supplement", "c.zip", b"PK\x03\x04")]  # fmt: skip
    assert table_reader.run_paper(bad, gold["source-p1"], fixed, "test reader")["found"] == 3
    assert table_reader.pages(b"%PDF-1.4 cut short") == [] and table_reader.pages(b"x") == []
    inside = [("2" * 64, "supplement", "deposit", zipped_pdf(PDF))]
    assert table_reader.run_paper(inside, gold["source-p1"], fixed, "test reader")["found"] == 3


# ------------------------------------------------------------------------- the agent's tools


def test_agents_find_read_view_and_cite_through_the_store(tmp_path):
    import asyncio

    from kb.pipeline.agent.store_tools import StoreTools, sdk_tools

    text = b"# Methods\n\nUnion required one caller.\n"
    files = [(SHA, "article-pdf", "a.pdf", PDF), (hashlib.sha256(text).hexdigest(), "supplement", "README.md", text)]
    doc = store.build("w", files, fixed, "test reader")
    held = {sha: data for sha, _, _, data in files}
    tools = StoreTools(store.Index(store.save(doc, tmp_path, held.get)), held.get)
    assert tools.tables() == "t1 | Table 1 | 6x3 | read from test reader | Table 1. Accuracy of callers"
    assert tools.tables("nothing") == "No table matches." and tools.tables("accuracy").startswith("t1 |")
    grid = tools.table("t1").splitlines()
    assert (
        grid[1] == "row | c1 | c2 | c3"
        and grid[2] == "r1 | Caller | Score | Score"
        and grid[5] == "r4 | Strelka | 0.91 | 0.85"
    )
    assert tools.table("t1", 4, 1).splitlines()[2:] == [
        "r4 | Strelka | 0.91 | 0.85",
        "Rows 4 to 4 of 6. Call table with start 5 for more.",
    ]
    assert tools.table("t9").startswith("No table t9")
    assert tools.where("t1", "0.85") == "t1!r4c3 | 0.85" and tools.where("t1", "zzz") == "No cell of t1 prints zzz."
    assert tools.cell("t1!r4c3").splitlines() == [
        "t1!r4c3 prints: 0.85", "table: Table 1 Table 1. Accuracy of callers", "headings above: Score > Recall",
        "labels in its row: Strelka"]  # fmt: skip
    assert tools.cell("t1").startswith("t1 is not a cell") and "no cell at row 99" in tools.cell("t1!r99c1")
    assert " | Methods | Union required one caller." in tools.find("union caller")
    assert tools.find("three callers").startswith("p1 | page 1 | Methods. We ran three callers")  # the PDF's prose
    assert tools.find("zzz") == "No passage holds all of those words."
    assert tools.view("t1")[:4] == b"\x89PNG" and tools.view("t1!r4c3")[:4] == b"\x89PNG"
    passage = tools.find("union caller").split(" | ")[0]
    assert (
        "not in a PDF" in tools.view(passage)
        and tools.view("t9") == "nothing at t9"
        and "not a reference" in tools.view("x")
    )
    assert (
        tools.cite("t1!r4c3", "0.85") == "Accepted: t1!r4c3."
        and tools.cite(passage, "one caller") == f"Accepted: {passage}."
    )
    assert tools.cite("t1", "Accuracy of callers") == "Accepted: t1."
    assert tools.cite("t1!r4c3", "0.99").startswith("Not accepted: t1!r4c3 does not print that quote. It prints: 0.85")
    assert (
        tools.cite("t1!r4c3", " ").startswith("Not accepted") and tools.cite("t1!r99c9", "x") == "nothing at t1!r99c9"
    )
    assert tools.cite("p99", "x") == "nothing at p99"
    assert [c["ref"] for c in tools.cited] == ["t1!r4c3", passage, "t1"] and tools.cited[0][
        "address"
    ].kind == "pdf-rect"
    assert StoreTools(tools.index).view("t1").endswith("read it with table or cell.")  # no file reader given
    made = {t.name: t for t in sdk_tools(tools)}
    assert sorted(made) == ["cell", "cite", "find", "table", "tables", "view", "where"]

    def call(name, **args):
        return asyncio.run(made[name].handler(args))["content"][0]

    assert call("tables")["text"].startswith("t1 |") and call("table", ref="t1")["text"].startswith("t1 Table 1")
    assert (
        call("where", ref="t1", text="0.85")["text"] == "t1!r4c3 | 0.85"
        and "Strelka" in call("cell", ref="t1!r4c3")["text"]
    )
    assert call("find", query="union")["text"].startswith("p") and call("cite", ref="t1!r4c3", quote="0.85")[
        "text"
    ].startswith("Acc")
    assert call("view", ref="t1")["mimeType"] == "image/png" and call("view", ref="x")["text"].startswith(
        "not a reference"
    )


def test_a_run_of_words_is_followed_only_so_far(monkeypatch):
    line = [{"text": t, "x0": 10.0 * i, "x1": 10.0 * i + 8, "top": 0.0, "bottom": 8.0} for i, t in enumerate("abcd")]
    assert pdf.runs("a b c d", [line]) == [(0.0, 0.0, 38.0, 8.0)]
    monkeypatch.setattr(pdf, "MAX_RUN", 3)
    assert pdf.runs("a b c d", [line]) == []


def test_a_value_with_its_interval_under_it_is_one_cell():
    def word(text: str, x0: float, x1: float, top: float) -> dict:
        return {"text": text, "x0": x0, "x1": x1, "top": top, "bottom": top + 7}

    # each value over its interval, which is centred under it; the row's label on a line between
    lines = [
        [word("0.9487", 168, 201, 75), word("0.9904", 294, 327, 75)],
        [word("CpGPT", 60, 97, 81)],
        [word("(0.8887\u20131.0000)", 144, 224, 88), word("(0.9715\u20131.0000)", 271, 351, 88)],
    ]
    assert pdf.runs("0.9487 (0.8887\u20131.0000)", lines) == [(144, 75, 224, 95)]
    assert pdf.runs("0.9904 (0.9715\u20131.0000)", lines) == [(271, 75, 351, 95)]
    # a value is not joined to another column's interval, nor to one a row further down
    assert pdf.runs("0.9487 (0.9715\u20131.0000)", lines) == []
    far = [lines[0], lines[1], [word("(0.8887\u20131.0000)", 144, 224, 120)]]
    assert pdf.runs("0.9487 (0.8887\u20131.0000)", far) == []
    # a wrapped label still carries on under its first word
    label = [[word("Elastic", 60, 90, 10)], [word("Net", 60, 75, 19)]]
    assert pdf.runs("Elastic Net", label) == [(60, 10, 90, 26)]
    # a short label is not carried on to any word under it, only under its first word
    exp = [[word("Exp.", 60, 80, 10), word("Exp.", 120, 140, 10)], [word("4", 50, 65, 19)]]
    assert pdf.runs("Exp. 4", exp) == []
    # a page of many lines of the same words is searched quickly
    import time

    dense = [
        [word(t, 40.0 * i, 40.0 * i + 30, 9.0 * n) for i, t in enumerate(["GO", "GO", "tokens", "\u2191", "GO"] * 4)]
        for n in range(60)
    ]
    start = time.perf_counter()
    pdf.runs("GO tokens", dense)
    assert time.perf_counter() - start < 1
    # a cell printed whole on its line has that one place, whatever brackets stand under it
    rows = [[word("n.s.", 60, 75, 10), word("(0.40)", 78, 100, 10)], [word("(0.40)", 50, 72, 19)]]
    assert pdf.runs("n.s. (0.40)", rows) == [(60, 10, 100, 17)]
    # one row's value is not joined to the next row's bracket over its own
    column = [
        [word("n.s.", 60, 75, 10), word("(0.40)", 78, 100, 10)],
        [word("n.s.", 60, 75, 19), word("(0.54)", 78, 100, 19)],
    ]
    assert pdf.runs("n.s. (0.54)", column) == [(60, 19, 100, 26)]


def test_two_tables_stacked_in_one_frame_are_two_tables():
    top = [["Initialization", "EF (SFT)", "EF (RL)"], ["Random", "3.1", "4.0"], ["ESM", "3.9", "4.8"]]
    below = [
        ["Training strategy", "EF", "nAUC (%) / FH (%)"],
        ["SFT", "4.83", "17.2 / 23.2"],
        ["GRPO", "4.29", "14.9 / 20.5"],
    ]
    parts = pdf.stacked({"label": "Table 3", "header_rows": 1, "rows": top + below})
    assert [(p["header_rows"], p["rows"], p["label"]) for p in parts] == [(1, top, "Table 3"), (1, below, "Table 3")]
    assert (
        len(
            pdf.stacked(
                {
                    "label": "",
                    "header_rows": 1,
                    "rows": top + below + [["Data", "Hits", "Rate"], ["A", "5", "0.5"], ["B", "7", "0.7"]],
                }
            )
        )
        == 3
    )

    def whole(*body):
        grid = {"label": "", "header_rows": 1, "rows": [top[0], top[1], *body, top[2]]}
        return pdf.stacked(grid) == [grid]

    # A group name, words that repeat, a heading said again, a row with a number, and a line of
    # names with no numbers under it or over it are all rows of the one table.
    assert (
        whole(["Protein models", "", ""])
        and whole(["Large", "n.a.", "n.a."])
        and whole(["Large", "OOM", "n.a."], ["XL", "OOM", "1.0"])
    )
    assert whole(["Again", "EF (SFT)", "Other"], ["x", "EF (SFT)", "1"]) and whole(["Large", "failed", "2.0"])
    assert whole(["Names", "A", "B"], ["group", "words", "only"])
    settings = [["Setting", "Value", "Note"], ["Layers", "12", "3 blocks"], ["Optimizer", "AdamW", "Used in training"],
                ["Learning rate", "1e-4", "5 warm-up epochs"], ["Schedule", "cosine", "to zero"]]  # fmt: skip
    assert pdf.stacked({"label": "", "header_rows": 1, "rows": settings}) == [
        {"label": "", "header_rows": 1, "rows": settings}
    ]
    assert pdf.stacked(
        {"label": "", "header_rows": 1, "rows": [top[0], ["Names", "A", "B"], ["x", "1", "2"], ["y", "3", "4"]]}
    )[0]["rows"][1] == ["Names", "A", "B"]
    blank_stub = [["", "EF", "nAUC (%) / FH (%)"], *below[1:]]
    assert len(pdf.stacked({"label": "Table 3", "header_rows": 1, "rows": top + blank_stub})) == 2
    assert whole(["2024", "A", "B"]) and whole(["One", "x"])
    assert pdf.stacked({"label": "", "header_rows": 1, "rows": [*top, ["One", "x"], top[1], top[2]]})[0]["rows"][3] == [
        "One",
        "x",
    ]
    # a repeated heading inside a 6-row table hits the heading-repeat continue line
    repeat_in_six = [*top, ["Again", "EF (SFT)", "Other"], top[1], top[2]]
    assert pdf.stacked({"label": "", "header_rows": 1, "rows": repeat_in_six}) == [
        {"label": "", "header_rows": 1, "rows": repeat_in_six}
    ]
