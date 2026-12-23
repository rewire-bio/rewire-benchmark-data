"""The context packet (agent/context.py) and the probe that measures it (agent/context_probe.py)."""

import io
import zipfile
from types import SimpleNamespace

import pytest

from kb.pipeline.agent import context_probe as probe
from kb.pipeline.agent.context import Packet, grid_of, holding, number_of, packet, table_doc
from kb.pipeline.agent.workspace import Doc, Workspace
from kb.pipeline.contracts import Work

ROWS = [["Mode", "Precision"], ["note", ""], ["x", "1"], ["GLM", "4.0"], ["- hit labels", "3.6"], ["other", "9"]]


def space() -> Workspace:
    s = Workspace()
    s.add(Doc("section:Tools", "section", "Tools", "We ran DRAGEN. The sensitive mode is called HS. HS was slow."))
    s.add(Doc("section:Results", "section", "Results", "Table 1 shows precision of HS. Nothing else (see Table 2)."))
    s.add(Doc("caption:Table 1", "caption", "Table 1", "Precision for different DRAGEN modalities"))
    s.add(Doc("table:Table 1", "table", "Table 1", "Precision\n| Mode |", ROWS))
    s.add(Doc("data:s.xlsx#STATS", "data", "s.xlsx#STATS", "HS TF", [["HS", "TF"]]))
    s.add(Doc("page:3", "page", "page 3", "intro\nTable 9 sizes\n100M 0.5\n500M 0.6"))
    return s


def test_number_of():
    assert number_of("2609.pdf#supplementary table 4") == "supplementary table 4"
    assert number_of("Fig. 2: x") == "figure 2"
    assert number_of("x.xlsx!S1") == ""


def test_packet_holds_caption_rows_mentions_and_definitions():
    p = packet(space(), "A title", "x.xml#tbl1", "Table 1", ["HS", "- hit labels", ">5", ""])
    assert "DRAGEN" in p.caption
    assert "GLM" in p.grid and "- hit labels" in p.grid and "other" not in p.grid  # the row and the one above
    assert p.mentions[0][0] == "section:Results"
    assert p.defined["HS"][0][1] == "The sensitive mode is called HS."
    text = p.render()
    assert "The paper on 'HS'" in text and "As printed" in text and "DRAGEN" in p.text()
    assert Packet().render() == ""


def test_table_doc_by_labels_and_sheet():
    s = space()
    assert table_doc(s, "s.xlsx!STATS", "", ["TF"]).locator == "data:s.xlsx#STATS"
    assert table_doc(s, "p.pdf#table 9", "Table 9", ["100M"]).locator == "page:3"
    assert table_doc(s, "p.pdf#x", "", ["absent"]) is None
    assert grid_of(None, []) == ""
    assert "100M" in grid_of(s.doc("page:3"), ["100M"]) and grid_of(s.doc("page:3"), ["zzz"]) == ""


def test_holding_skips_numbers_and_keeps_case_of_short_labels():
    assert holding(">5", [("a", "more than 5")]) == []
    assert holding("HS", [("a", "the hs mode")]) == []
    assert holding("w/o attention", [("a", "Attention layers")]) == [("a", "Attention layers")]


class Store:
    def __init__(self):
        self.records = {
            "p": {"id": "p", "kind": "source", "name": "Paper", "attributes": {"doi": "10.1/x"}},
            "dragen": {"id": "dragen", "kind": "method", "name": "DRAGEN", "description": "caller"},
            "glm": {"id": "glm", "kind": "model", "name": "GLM-5.1"},
        }
        self.paper_of = {"p": "p"}


class Catalogue:
    def __init__(self):
        self.longest = {"system": 1}
        self.reach = {}

    def lookup(self, slot, name, paper):
        return {"dragen": 1} if name == "dragen" else {}

    def lookup_squashed(self, slot, name, paper):
        return {}

    lookup_short = lookup_stem = lookup_squashed

    def lookup_similar(self, slot, text, paper, least=0.6):
        return {}


CELLS = [
    {"cell_id": "1", "item": "t", "kind": "table", "row_labels": ["HS"], "column_headers": ["Precision"]},
    {"cell_id": "2", "item": "t", "kind": "table", "row_labels": ["HS"], "column_headers": ["Recall"]},
    {"cell_id": "3", "item": "t", "kind": "table", "row_labels": ["- hit labels"], "column_headers": []},
    {"cell_id": "4", "item": "x", "kind": "text", "context": "GLM got 3.", "semantic": {"system_printed": "GLM"}},
    {"cell_id": "5", "item": "x", "kind": "text", "context": "None", "semantic": {}},
]
TRUTHS = {
    "1": {"system": "dragen", "status": "existing", "direction": "higher"},
    "2": {"system": "dragen", "status": "existing", "direction": "higher"},
    "3": {"system": "glm", "status": "new", "direction": "higher"},
    "4": {"system": "glm", "status": "new", "direction": "higher"},
    "5": {"system": "glm", "status": "new", "direction": "unknown"},
}


def asked() -> list[dict]:
    out = probe.questions_of(CELLS, TRUTHS, "p", lambda x: x in ("Precision", "Recall"))
    for n, q in enumerate(out):
        q.update(id=n, suspect=False, value="1", caption="Table 1" if q["item"] == "t" else "")
    return out


def test_questions_group_cells_by_labels_without_the_metric():
    out = asked()
    assert [q["cells"] for q in out] == [["1", "2"], ["3"], ["4"]]
    assert out[2]["labels"] == ["GLM"] and out[2]["sentence"] == "GLM got 3."


class Session:
    answers_cost = 0.0

    def __init__(self):
        self.seen = []

    def ask(self, model, prompt, content, schema, repeat, effort, max_tokens):
        text = content[0]["text"]
        self.seen.append(text)
        self.answers_cost += 0.01
        if prompt.startswith("You match"):
            self.schema = schema
            picks = [{"question": 1, "choice": "c1", "why": "same"}, {"question": 2, "choice": "New", "why": ""}]
            return {"data": {"answers": [*picks, {"question": 9, "choice": "c1", "why": ""}]}}
        told = "c1: DRAGEN" in text or prompt == probe.READ_PROMPT
        answers = [
            {"question": 1, "system": "DRAGEN", "change": "HS", "choice": "c1" if told else "new",
             "quote": "different DRAGEN modalities" if told else ""},
            {"question": 2, "system": "GLM-5.1", "change": "", "choice": "c99", "quote": "made up"},
            {"question": 77, "system": "", "change": "", "choice": "new", "quote": ""},
        ]  # fmt: skip
        return {"data": {"answers": answers}}


def test_run_scores_each_arm_on_the_same_questions(capsys):
    session = Session()
    entry = probe.run(asked(), {"p": space()}, Store(), Catalogue(), session, "m", show=9)
    arms = entry["arms"]
    assert arms["labels"]["right"] == 0 and arms["caption"]["right"] == 2 and arms["packet"]["right"] == 2
    assert arms["packet"]["right_with_quote"] == 2
    assert entry["questions"] == 3 and arms["packet"]["cells"] == 4
    assert "Caption:" not in session.seen[0] and "a value printed there" not in session.seen[0]
    # resolve: step one shows no candidates, step two gives each name one record
    assert arms["resolve"]["right"] == 3
    step_one, step_two = session.seen[-2:]
    assert "Candidates" not in session.seen[-3] and "Candidates" not in step_one
    assert "c1: DRAGEN" in step_two and "Question 2: GLM-5.1" in step_two
    assert "-++" in capsys.readouterr().out


def test_right_needs_the_record_or_a_new_name_that_agrees():
    new = {"system": "glm", "status": "new"}
    assert not probe.right(None, new, Store())
    assert probe.right({"choice": "new", "system": "GLM-5.1 base"}, new, Store())
    assert not probe.right({"choice": "new", "system": "- hit labels"}, new, Store())
    assert probe.right({"choice": "new", "system": "TheGLM-5.1 base"}, new, Store())
    assert not probe.right({"choice": "dragen", "system": "GLM-5.1"}, new, Store())
    empty = probe.score([], {}, Store())
    assert empty["right_share"] is None and empty["right_per_paper"] is None


def test_gather_marks_a_key_that_contradicts_the_printed_name(tmp_path, monkeypatch):
    folder = tmp_path / "p1"
    folder.mkdir()
    (folder / "metadata.json").write_text('{"source_id": "p"}')
    (folder / "gold.jsonl").write_text(
        '{"cell_id": "1", "item": "t", "kind": "table", "category": "result", "row_labels": ["DRAGEN"],'
        ' "semantic": {"system_printed": "DRAGEN"}}\n'
    )
    truth = {"1": {"system": "vote", "status": "existing", "direction": "higher"}}
    lb = probe.legacy.module("link_benchmark")
    monkeypatch.setattr(lb, "known_elsewhere", lambda store, reach: {})
    monkeypatch.setattr(lb, "cell_truth", lambda *a: truth)
    store = Store()
    store.reach = lambda: {}
    assert [q["suspect"] for q in probe.gather(store, Catalogue(), lambda x: False, tmp_path)] == [True]


def zipped(files: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.mkdir("d")
        for name, text in files.items():
            z.writestr(name, text)
    return out.getvalue()


def test_paper_files_and_the_text_inside_a_deposit():
    sha = {k: k * 64 for k in "abc"}
    files = [
        {"sha256": sha["a"], "role": "article-xml", "media_type": "application/xml", "source_ids": ["p"]},
        {"sha256": sha["b"], "role": "supplement", "media_type": "application/zip"},
        {"sha256": sha["c"], "role": "supplement", "media_type": "video/mp4"},
    ]
    work = Work.model_validate({"work_id": "doi:10.1/x", "kind": "paper", "files": files})
    other = Work.model_validate({"work_id": "doi:10.1/y", "kind": "paper", "files": [{**files[1], "sha256": "d" * 64}]})
    found = probe.paper_files(Store(), [work, other], {"p"})
    assert [f.sha256 for f in found["p"]] == [sha["a"], sha["b"]]
    data = {
        sha["a"]: b"<article><sec><title>M</title><p>We ran it.</p></sec></article>",
        sha["b"]: zipped({"README.md": "Union means at least one.", "t.tsv": "a\tb\n1\t2\n", "x.bin": "0"}),
    }
    s = probe.workspace(found["p"], data.get)
    assert {d.locator for d in s.docs} >= {"text:README.md", "data:t.tsv", "section:M"}
    assert packet(s, "", "t.tsv", "", ["Union"]).defined["Union"][0][0] == "text:README.md"


def test_named_in_counts_records_by_line():
    assert probe.named_in("DRAGEN ran.\n\nDRAGEN again", "p", Catalogue()) == ["dragen"]
    assert probe.named_in("", "p", SimpleNamespace()) == []


def test_kind_is_read_from_the_bytes():
    assert probe.kind_of(b"%PDF") == ""
    assert probe.kind_of(zipped({"README.md": "x"})) == "zip"
    assert probe.kind_of(zipped({"xl/workbook.xml": "x"})) == ".xlsx"


def test_match_names_without_a_name_asks_nothing():
    answers = {1: {"system": "", "choice": None}}
    probe.match_names(answers, "p", "", Catalogue(), {}, lambda *a: pytest.fail("asked"))
    assert answers[1]["choice"] is None


def test_a_caption_printed_in_the_table_itself_is_used_when_it_is_the_longest():
    s = Workspace()
    first = "Table 3. Recall of every caller on the held out chromosomes"
    s.add(Doc("table:Table 3", "table", "Table 3", first + "\n| Caller | Recall |", [["Caller", "Recall"]]))
    assert packet(s, "", "x.xml#tbl3", "Table 3", ["Caller"]).caption == first
