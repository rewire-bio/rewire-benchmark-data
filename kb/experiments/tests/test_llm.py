import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import ledger  # noqa: E402
import llm  # noqa: E402
from arms import text_results  # noqa: E402


class FakeClient:
    """Stands in for anthropic.Anthropic(): returns `answer` as JSON text and counts calls."""

    def __init__(self, answer, stop_reason="end_turn", input_tokens=1000, output_tokens=500):
        self.answer, self.stop_reason = answer, stop_reason
        self.input_tokens, self.output_tokens = input_tokens, output_tokens
        self.requests = []
        self.messages = self

    def stream(self, **kwargs):
        self.requests.append(kwargs)
        message = SimpleNamespace(
            stop_reason=self.stop_reason, model=kwargs["model"],
            content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=json.dumps(self.answer))],
            usage=SimpleNamespace(input_tokens=self.input_tokens, output_tokens=self.output_tokens))
        outer = self

        class Ctx:
            def __enter__(self):
                return SimpleNamespace(get_final_message=lambda: message)

            def __exit__(self, *a):
                return False
        return Ctx()


SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}
CONTENT = [{"type": "text", "text": "hello"}]


def test_cost_uses_pinned_prices():
    assert llm.cost_usd("claude-opus-5-5", 1_000_000, 1_000_000) == 24.0
    assert llm.cost_usd("claude-haiku-5-5", 50_000, 0) == pytest.approx(0.005)
    assert llm.cost_usd("claude-haiku-5-5", 200_000, 0) == pytest.approx(0.1)


def test_ask_pays_once_then_reads_the_cache(tmp_path):
    client = FakeClient({"ok": 1})
    s = llm.Session(tmp_path, 5.0, client)
    first = s.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 0)
    again = s.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 0)
    assert first["data"] == {"ok": 1} and not first["cached"] and again["cached"] and again["data"] == {"ok": 1}
    assert len(client.requests) == 1 and s.calls == {"cached": 1, "paid": 1, "failed": 0, "refused": 0, "fallback": 0}
    assert s.spent == pytest.approx(0.014) and s.answers_cost == pytest.approx(0.028)
    req = client.requests[0]
    assert req["model"] == "claude-opus-5-5" and req["output_config"]["effort"] == "high"
    assert req["output_config"]["format"] == {"type": "json_schema", "schema": SCHEMA}
    assert "temperature" not in req and "thinking" not in req and "fallbacks" not in req


def test_repeat_model_and_prompt_each_change_the_key(tmp_path):
    client = FakeClient({})
    s = llm.Session(tmp_path, 9.0, client)
    s.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 0)
    s.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 1)
    s.ask("claude-sonnet-5-5", "sys", CONTENT, SCHEMA, 0)
    s.ask("claude-opus-5-5", "sys changed", CONTENT, SCHEMA, 0)
    assert len(client.requests) == 4


def test_cap_refuses_before_calling(tmp_path):
    client = FakeClient({})
    s = llm.Session(tmp_path, 0.5, client)
    with pytest.raises(llm.BudgetExceeded):
        s.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 0)  # worst case 64k output tokens is $1.28
    assert client.requests == []


def test_unknown_model_is_refused(tmp_path):
    with pytest.raises(ValueError):
        llm.Session(tmp_path, 1.0, FakeClient({})).ask("claude-latest", "s", CONTENT, SCHEMA, 0)


def test_refusal_is_counted_apart_and_never_cached(tmp_path):
    client = FakeClient({"x": 1}, stop_reason="refusal")
    s = llm.Session(tmp_path, 5.0, client)
    out = s.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 0)
    assert out["data"] is None and out["stop_reason"] == "refusal"
    assert s.calls == {"cached": 0, "paid": 0, "failed": 0, "refused": 1, "fallback": 0} and s.spent > 0
    assert not list(tmp_path.rglob("*.json"))
    client.stop_reason = "end_turn"
    assert s.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 0)["data"] == {"x": 1} and len(client.requests) == 2
    cut = llm.Session(tmp_path / "cut", 5.0, FakeClient({"x": 1}, stop_reason="max_tokens"))
    assert cut.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 0)["data"] is None and cut.calls["failed"] == 1
    assert len(list((tmp_path / "cut").rglob("*.json"))) == 1


def test_refusal_stored_by_an_earlier_version_is_asked_again_when_the_cap_allows(tmp_path):
    key = llm.call_key("claude-opus-5-5", "high", "sys", CONTENT, SCHEMA, 0)
    path = tmp_path / "llm" / f"{key}.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"data": None, "stop_reason": "refusal", "model": "claude-opus-5-5", "usage": {}, "cost_usd": 0.1}))
    free = llm.Session(tmp_path, 0.0, FakeClient({"x": 1}))
    out = free.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 0)
    assert out["data"] is None and out["cached"] and free.calls["refused"] == 1 and free.calls["cached"] == 0
    paid = llm.Session(tmp_path, 5.0, FakeClient({"x": 1}))
    assert paid.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 0)["data"] == {"x": 1}
    assert json.loads(path.read_text())["stop_reason"] == "end_turn"


class RefusesFirst(FakeClient):
    def stream(self, **kwargs):
        self.stop_reason = "refusal" if kwargs["model"] in self.refusing else "end_turn"
        return super().stream(**kwargs)


def test_refused_call_goes_to_the_fallback_model_and_the_answer_names_it(tmp_path):
    client = RefusesFirst({"x": 1})
    client.refusing = {"claude-opus-5-5"}
    s = llm.Session(tmp_path, 5.0, client, fallback="claude-sonnet-5-5")
    out = s.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 0)
    assert out["data"] == {"x": 1} and out["model"] == "claude-sonnet-5-5" and out["refused_by"] == "claude-opus-5-5"
    assert s.calls == {"cached": 0, "paid": 1, "failed": 0, "refused": 1, "fallback": 1}
    assert out["cost_usd"] == pytest.approx(s.spent)
    again = llm.Session(tmp_path, 0.0, client, fallback="claude-sonnet-5-5")
    assert again.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 0)["cached"] and len(client.requests) == 2
    client.refusing = {"claude-opus-5-5", "claude-sonnet-5-5"}
    both = llm.Session(tmp_path / "b", 5.0, client, fallback="claude-sonnet-5-5")
    assert both.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 0)["data"] is None and both.calls["fallback"] == 0
    assert not list((tmp_path / "b").rglob("*.json"))
    same = llm.Session(tmp_path / "c", 5.0, client, fallback="claude-opus-5-5")
    assert same.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 0)["stop_reason"] == "refusal"


ARTICLE = """<article><body><p>We trained on 5,000 genomes.</p>
<p>DNABERT-2 reached an AUROC of 0.91 on the promoter task.</p>
<table-wrap><table><tr><td>0.33</td></tr></table></table-wrap></body></article>"""


def make_folder(root: Path) -> Path:
    folder = root / "p1"
    folder.mkdir(parents=True)
    (folder / "a.xml").write_text(ARTICLE)
    (folder / "manifest.json").write_text(json.dumps({"files": [{"path": "a.xml", "role": "main article"}]}))
    return folder


def result(value, sentence):
    return {"value": value, "sentence": sentence, "system": "DNABERT-2", "metric": "AUROC", "dataset": "promoter task", "unit": ""}


def test_article_text_leaves_tables_out(tmp_path):
    text = text_results.article_text(make_folder(tmp_path) / "a.xml")
    assert "0.91" in text and "0.33" not in text


def test_text_results_keeps_only_grounded_entries(tmp_path):
    folder = make_folder(tmp_path)
    answer = {"results": [
        result("0.91", "DNABERT-2 reached an AUROC of 0.91 on  the promoter task."),
        result("0.95", "DNABERT-2 reached an AUROC of 0.95 on the promoter task."),
        result("0.91", "DNABERT-2 was best."),
    ]}
    s = llm.Session(tmp_path / "cache", 5.0, FakeClient(answer))
    preds = text_results.extract(folder, folder, {}, session=s, repeat=0)
    assert [(p["value"], p["kind"], p["file"]) for p in preds] == [("0.91", "text", "a.xml")]
    assert preds[0]["context"].startswith("DNABERT-2 reached") and preds[0]["system"] == "DNABERT-2"


def test_ledger_runs_a_model_arm_and_records_cost(tmp_path):
    folder = make_folder(tmp_path / "folders")
    gold = tmp_path / "gold" / "p1"
    gold.mkdir(parents=True)
    cell = {"cell_id": "c1", "item": "a.xml#text", "kind": "text", "address": "x", "locator": {"kind": "text", "file": "a.xml"},
            "printed_value": "0.91", "marker": None, "category": "result", "semantic": {"unit": "unreported"},
            "group_id": None, "unresolved": False, "status": "majority", "row_labels": [], "column_headers": [],
            "context": "DNABERT-2 reached an AUROC of 0.91 on the promoter task.", "stored": None, "caption": None}
    (gold / "gold.jsonl").write_text(json.dumps(cell) + "\n")
    (gold / "items.json").write_text(json.dumps({"a.xml#text": {"kind": "text", "status": "transcribed"}}))
    (tmp_path / "gold" / "manifest.json").write_text("{}")
    answer = {"results": [result("0.91", "DNABERT-2 reached an AUROC of 0.91 on the promoter task.")]}
    client = FakeClient(answer)
    args = ("text_results", {}, tmp_path / "folders", tmp_path / "prepass", tmp_path / "gold", tmp_path / "cache", 3, "t")
    e = ledger.run(*args, cap_usd=5.0, client=client)
    assert len(client.requests) == 3 and e["models"] == ["claude-opus-5-5"]
    assert e["summary"]["f1_primary_macro"] == 1.0 and e["cost_usd"] == pytest.approx(0.042)
    assert list(e["prompts_sha256"]) == ["text_results.md"] and e["model_calls"] == {"cached": 0, "paid": 3, "failed": 0, "refused": 0, "fallback": 0}
    again = ledger.run(*args, cap_usd=0.0, client=client)
    assert len(client.requests) == 3 and again["paid_now_usd"] == 0.0 and again["cost_usd"] == pytest.approx(0.042)
    assert again["repeats"] == e["repeats"]


def grid_cell(role, value, row, col, kind="markup_table"):
    loc = ({"kind": "markup_table", "file": "a.xml", "table_id": "t1", "row": row, "col": col} if kind == "markup_table"
           else {"kind": "spreadsheet", "file": "s.xlsx", "sheet": "S", "cell": f"{col}{row}"})
    return {"role": role, "value": value, "marker": None, "locator": loc,
            "row_labels": ["DNABERT"] if role == "data" else [], "column_headers": []}


def test_column_roles_emits_only_result_columns(tmp_path):
    from arms import column_roles
    cells = [grid_cell("header", "Model", 0, 0), grid_cell("header", "Layers", 0, 1), grid_cell("header", "AUROC", 0, 2),
             grid_cell("stub", "DNABERT", 1, 0), grid_cell("data", "12", 1, 1), grid_cell("data", "0.91", 1, 2)]
    (tmp_path / "grid.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cells))
    (tmp_path / "prepass.json").write_text(json.dumps({"floor": []}))
    text, data_cols = column_roles.render(cells, column_roles.DEFAULTS)
    assert data_cols == ["1", "2"] and text.splitlines()[0] == "column ids:\t0\t1\t2"
    assert text.splitlines()[1:] == ["Model\tLayers\tAUROC", "DNABERT\t12\t0.91"]
    answer = {"columns": [{"column": "1", "role": "setting", "metric": "", "unit": ""},
                          {"column": "2", "role": "result", "metric": "AUROC", "unit": ""},
                          {"column": "9", "role": "result", "metric": "x", "unit": ""}]}
    s = llm.Session(tmp_path / "cache", 5.0, FakeClient(answer))
    preds = column_roles.extract(tmp_path, tmp_path, {}, session=s, repeat=0)
    assert [(p["address"], p["value"], p["metric"]) for p in preds] == [("r1c2", "0.91", "AUROC")]


def test_tables_of_one_shape_are_asked_once_when_the_first_answers_agree(tmp_path):
    from arms import column_roles

    def sheet(name, value, head="AUROC"):
        cells = [grid_cell("header", "Model", 1, "A", kind="spreadsheet"), grid_cell("header", head, 1, "B", kind="spreadsheet"),
                 grid_cell("stub", "DNABERT", 2, "A", kind="spreadsheet"), grid_cell("data", value, 2, "B", kind="spreadsheet")]
        return [{**c, "locator": {**c["locator"], "sheet": name}} for c in cells]

    class ByTable(FakeClient):
        """Answers with the metric the test gives for the sheet the request shows, AUROC otherwise."""

        def __init__(self, metrics):
            super().__init__({})
            self.metrics = metrics

        def stream(self, **kwargs):
            shown = json.dumps(kwargs["messages"])
            metric = next((m for name, m in self.metrics.items() if f"!{name}" in shown), "AUROC")
            metric, unit = metric if isinstance(metric, tuple) else (metric, "")
            self.answer = {"columns": [{"column": "B", "role": "result", "metric": metric, "unit": unit}] if metric else []}
            return super().stream(**kwargs)

    def run(folder, sheets, config, metrics=None):
        folder.mkdir()
        (folder / "grid.jsonl").write_text("".join(json.dumps(c) + "\n" for cells in sheets for c in cells))
        (folder / "prepass.json").write_text(json.dumps({"floor": []}))
        client = ByTable(metrics or {})
        session = llm.Session(folder / "cache", 5.0, client)
        preds = column_roles.extract(folder, folder, config, session=session, repeat=0)
        return [(p["table_ref"][-2:], p["value"], p["metric"]) for p in preds], len(client.requests)

    five = [sheet(f"P{n}", f"0.{n}") for n in range(1, 6)]
    wanted = [(f"P{n}", f"0.{n}", "AUROC") for n in range(1, 6)]
    often = {"same_shape": 5, "agreeing": 2}
    # The first two tables of a shape that repeats often enough are asked; alike, they stand for the rest.
    assert run(tmp_path / "often", five, often) == (wanted, 2)
    # Under the count each table is asked, as before.
    assert run(tmp_path / "few", five, {}) == (wanted, 5)
    # Sheets with one header whose measure differs by sheet are each asked and keep their own measure.
    own = {f"P{n}": f"measure {n}" for n in range(1, 6)}
    preds, calls = run(tmp_path / "differ", five, often, own)
    assert calls == 5 and preds[1] == ("P2", "0.2", "measure 2") and preds[4] == ("P5", "0.5", "measure 5")
    # One odd answer early does not switch the saving off: the next two alike in a row stand.
    preds, calls = run(tmp_path / "odd", five, often, {"P2": "L2 norm"})
    assert calls == 4 and preds[1] == ("P2", "0.2", "L2 norm") and preds[4] == ("P5", "0.5", "AUROC")
    # A table headed otherwise is not of the shape, and neither is one with no header row.
    assert run(tmp_path / "other", [*five, sheet("Q9", "5", head="Layers")], often)[1] == 3
    bare = [[c for c in cells if c["role"] != "header"] for cells in five]
    assert run(tmp_path / "bare", bare, often)[1] == 5
    # A unit one answer leaves out, or a measure written in another case, is the same answer: the first stands.
    preds, calls = run(tmp_path / "unit", five, often, {"P1": ("AUROC", "%"), "P2": ("auroc ", "")})
    assert calls == 2 and [preds[0], *preds[2:]] == [wanted[0], *wanted[2:]] and column_roles.used([{"column": "A", "role": "setting", "metric": "x"}]) == []
    # Answers that name no column stand for nothing.
    assert run(tmp_path / "empty", five, often, {f"P{n}": "" for n in range(1, 6)}) == ([], 5)


def test_column_roles_orders_sheet_columns(tmp_path):
    from arms import column_roles
    cells = [grid_cell("data", "1", 2, c, kind="spreadsheet") for c in ("AA", "B", "Z")]
    assert column_roles.render(cells, column_roles.DEFAULTS)[1] == ["B", "Z", "AA"]


def test_file_names_do_not_change_the_cache_key(tmp_path):
    schema = {"type": "object"}
    one = [llm.named_text("Table: a.xml#t1\nbody", "Table: abc#t1\nbody")]
    two = [llm.named_text("Table: article-xml-0.xml#t1\nbody", "Table: abc#t1\nbody")]
    args = ("claude-opus-5-5", "high", "system")
    assert llm.call_key(*args, one, schema, 0) == llm.call_key(*args, two, schema, 0)
    assert llm.call_key(*args, one, schema, 0, names=False) != llm.call_key(*args, two, schema, 0, names=False)

    client = FakeClient({"ok": 1})
    session = llm.Session(tmp_path, 5.0, client=client)
    assert session.ask(args[0], args[2], one, schema, 0)["cached"] is False
    assert session.ask(args[0], args[2], two, schema, 0)["cached"] is True
    assert len(client.requests) == 1


def test_answer_stored_under_the_file_name_key_is_adopted(tmp_path):
    schema = {"type": "object"}
    content = [llm.named_text("File name: fig.pdf", "File: abc")]
    old = tmp_path / "llm" / f"{llm.call_key('claude-opus-5-5', 'high', 's', content, schema, 0, names=False)}.json"
    old.parent.mkdir(parents=True)
    old.write_text(json.dumps({"data": {"kept": True}, "stop_reason": "end_turn", "usage": {}, "cost_usd": 0.2}))
    session = llm.Session(tmp_path, 0.0, client=FakeClient({"kept": False}))
    answer = session.ask("claude-opus-5-5", "s", content, schema, 0)
    assert answer["cached"] is True and answer["data"] == {"kept": True}
    assert (tmp_path / "llm" / f"{llm.call_key('claude-opus-5-5', 'high', 's', content, schema, 0)}.json").exists()


def test_answer_cached_under_an_earlier_file_name_is_found(tmp_path):
    schema = {"type": "object"}
    args = ("claude-opus-5-5", "high", "s")
    then = [{"type": "text", "text": "Table: supplement-2.xlsx!S1\nbody"}]
    old = tmp_path / "llm" / f"{llm.call_key(*args, then, schema, 0, names=False)}.json"
    old.parent.mkdir(parents=True)
    old.write_text(json.dumps({"data": {"kept": True}, "stop_reason": "end_turn", "usage": {}, "cost_usd": 0.1}))
    now = [llm.named_text("Table: supplement-1.xlsx!S1\nbody", "Table: abc!S1\nbody", ["Table: supplement-2.xlsx!S1\nbody"])]
    session = llm.Session(tmp_path, 0.0, client=FakeClient({"kept": False}))
    assert session.ask(args[0], args[2], now, schema, 0)["data"] == {"kept": True}


def test_openrouter_answers_like_the_anthropic_client(tmp_path, monkeypatch):
    sent = []

    def post(body):
        sent.append(body)
        return {"model": "anthropic/claude-haiku-5.5", "usage": {"prompt_tokens": 1000, "completion_tokens": 10},
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"ok": 1})}}]}

    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}
    s = llm.Session(tmp_path, 1.0, llm.OpenRouter("k", post))
    out = s.ask("claude-haiku-5-5", "sys", [*CONTENT, image], SCHEMA, 0, effort="low", max_tokens=100)
    assert out["data"] == {"ok": 1} and out["stop_reason"] == "end_turn" and out["model"] == "anthropic/claude-haiku-5.5"
    body = sent[0]
    assert body["model"] == "anthropic/claude-haiku-5.5" and body["reasoning"] == {"effort": "low"}
    assert body["messages"][0] == {"role": "system", "content": "sys"}
    assert body["messages"][1]["content"][1]["image_url"]["url"] == "data:image/png;base64,QUJD"
    assert body["response_format"]["json_schema"]["schema"] == SCHEMA and body["provider"] == {"require_parameters": True}
    assert s.spent == pytest.approx(llm.cost_usd("claude-haiku-5-5", 1000, 10))
    # the same question asked again is read from the cache, as for the Anthropic client
    assert llm.Session(tmp_path, 0.0, llm.OpenRouter("k", post)).ask("claude-haiku-5-5", "sys", [*CONTENT, image], SCHEMA, 0,
                                                                     effort="low", max_tokens=100)["cached"]
    cut = llm.OpenRouter("k", lambda body: {"choices": [{"finish_reason": "length", "message": {"content": ""}}]})
    assert llm.Session(tmp_path, 1.0, cut).ask("claude-haiku-5-5", "other", CONTENT, SCHEMA, 0)["stop_reason"] == "max_tokens"
    with pytest.raises(RuntimeError, match="OpenRouter"):
        llm.Session(tmp_path, 1.0, llm.OpenRouter("k", lambda body: {"error": {"code": 402}})).ask(
            "claude-haiku-5-5", "third", CONTENT, SCHEMA, 0)
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    assert isinstance(llm.Session(tmp_path, 1.0)._client(), llm.OpenRouter)
    assert llm.openrouter_model("claude-sonnet-5-5") == "anthropic/claude-sonnet-5.5"
    assert llm.openrouter_model("deepseek/deepseek-v4.1-flash") == "deepseek/deepseek-v4.1-flash"


def test_cache_fallback_models_reuse_stored_answers(tmp_path, monkeypatch):
    paid = llm.Session(tmp_path, 5.0, FakeClient({"ok": 1}))
    paid.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 0)
    monkeypatch.setenv("PIPELINE_CACHE_FALLBACK_MODELS", "claude-opus-5-5")
    s = llm.Session(tmp_path, 0.0, FakeClient({"ok": 2}))
    got = s.ask("deepseek/deepseek-v4.1-flash", "sys", CONTENT, SCHEMA, 0)
    assert got["cached"] is True and got["data"] == {"ok": 1} and s.spent == 0.0


def test_a_new_question_goes_to_the_local_model_and_a_stored_answer_is_still_used(tmp_path, monkeypatch):
    paid = llm.Session(tmp_path, 5.0, FakeClient({"x": 1}))
    paid.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 0)
    monkeypatch.setenv("LLM_PROVIDER", "local")
    monkeypatch.setenv("LOCAL_MODEL", "small:1b")
    asked = []

    def local(name, system, content, schema, max_tokens):
        asked.append((name, max_tokens))
        return llm.local_record(name, {"done_reason": "stop", "message": {"content": '{"x": 2}'}, "prompt_eval_count": 7, "eval_count": 3})

    s = llm.Session(tmp_path, 0.0)
    s.local = local
    assert s.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 0)["data"] == {"x": 1} and not asked
    got = s.ask("claude-opus-5-5", "other", CONTENT, SCHEMA, 0)
    assert got["data"] == {"x": 2} and got["model"] == "local:small:1b" and got["cost_usd"] == 0.0 and not got["cached"]
    assert asked == [("small:1b", llm.LOCAL_MAX_TOKENS)] and s.spent == 0.0 and s.calls["local"] == 1
    assert s.ask("claude-opus-5-5", "other", CONTENT, SCHEMA, 0)["cached"] and len(asked) == 1
    monkeypatch.delenv("LLM_PROVIDER")
    assert llm.local_model() is None  # and the pinned model does not read the local answer
    with pytest.raises(llm.BudgetExceeded):
        llm.Session(tmp_path, 0.0, FakeClient({"x": 3})).ask("claude-opus-5-5", "other", CONTENT, SCHEMA, 0)


def test_a_local_answer_that_is_cut_or_not_json_is_not_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "local")
    # an answer that is no JSON is asked for once more, and only then given up
    replies = [{"done_reason": "length", "message": {"content": '{"x"'}}, {"done_reason": "stop", "message": {"content": "no"}},
               {"done_reason": "stop", "message": {"content": "no again"}}, {"done_reason": "stop", "message": {"content": "no"}},
               {"done_reason": "stop", "message": {"content": '{"x": 1}'}}]
    s = llm.Session(tmp_path, 0.0)
    s.local = lambda name, *a: llm.local_record(name, replies.pop(0))
    stops = [s.ask("claude-opus-5-5", "sys", CONTENT, SCHEMA, 0)["stop_reason"] for _ in range(3)]
    assert stops == ["max_tokens", "malformed", "end_turn"] and s.calls["failed"] == 2 and not replies
    body = llm.local_body("m", "sys", [{"type": "text", "text": "a"}, {"type": "image", "source": {"media_type": "image/png", "data": "QQ=="}}], SCHEMA, 9)
    assert body["messages"][1] == {"role": "user", "content": "a", "images": ["QQ=="]} and body["format"] == SCHEMA
    assert body["options"]["num_predict"] == 9 and body["think"] is False and llm.local_model() == llm.LOCAL_DEFAULT


def test_a_new_question_goes_to_claude_through_the_machines_sign_in(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "subscription")
    monkeypatch.setenv("SUBSCRIPTION_MODEL", "claude-sonnet-5-5")
    s = llm.Session(tmp_path, 0.0)
    assert s.calls["local"] == 0  # there from the start: the extractor subtracts the counters of before
    asked = []
    replies = ['```json\n{"x": 3}\n```', "not json", None]

    def claude(name, system, content, schema, max_tokens):
        asked.append(llm.subscription_prompt(content, schema))
        return llm.subscription_record(name, replies.pop(0))

    s.subscription = claude
    got = s.ask("claude-haiku-5-5", "sys", [{"type": "text", "text": "q"}], SCHEMA, 0)
    assert got["data"] == {"x": 3} and got["model"] == "subscription:claude-sonnet-5-5" and got["cost_usd"] == 0.0
    assert asked[0].startswith("q\n\nAnswer with one JSON object") and s.spent == 0.0
    assert s.ask("claude-haiku-5-5", "sys", [{"type": "text", "text": "q"}], SCHEMA, 0)["cached"] and len(asked) == 1
    replies[:0] = ["still not json"]
    assert s.ask("claude-haiku-5-5", "sys", [{"type": "text", "text": "b"}], SCHEMA, 0)["stop_reason"] == "malformed"
    # the object is read out of a reply that puts a sentence round it
    assert llm.subscription_record("m", 'Here it is:\n{"x": 4}\nDone.')["data"] == {"x": 4}
    assert llm.braced("no braces") is None and llm.braced("{not json}") is None and llm.braced("x {} y") == {}
    assert s.ask("claude-haiku-5-5", "sys", [{"type": "text", "text": "c"}], SCHEMA, 0)["stop_reason"] == "empty"
    assert llm.subscription_record("m", "x", "error_max_turns")["data"] is None
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}
    assert llm.subscription_message([{"type": "text", "text": "Read it."}], SCHEMA) is None
    sent = llm.subscription_message([image, {"type": "text", "text": "Read it."}], SCHEMA)
    assert sent["message"]["content"][0] == image and sent["message"]["content"][1]["text"].startswith("Read it.\n\nAnswer")
    monkeypatch.delenv("LLM_PROVIDER")
    assert llm.subscription_model() is None


def test_a_named_image_is_keyed_by_its_id_and_the_default_client_is_anthropic(tmp_path, monkeypatch):
    import hashlib

    monkeypatch.setitem(llm.IMAGE_IDS, hashlib.sha256(b"abc").hexdigest(), "page-3")
    image = {"type": "image", "source": {"type": "base64", "data": "abc"}}
    other = {"type": "image", "source": {"type": "base64", "data": "xyz"}}
    assert llm.keyed_content([image, other]) == [{"type": "image", "image_id": "page-3"}, other]
    made = []
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(Anthropic=lambda: made.append(1) or "client"))
    session = llm.Session(tmp_path, 1.0)
    assert session._client() == "client" and session._client() == "client" and made == [1]
    with pytest.raises(ValueError, match="no pinned price"):
        session._paid("a-model-without-a-price", "s", [{"type": "text", "text": "q"}], {}, "low", 100)


def test_a_reworded_sentence_is_grounded_by_its_word_pairs_and_an_empty_article_is_passed_over(tmp_path):
    folder = make_folder(tmp_path)
    reworded = result("0.91", "DNABERT-2 reached AUROC of 0.91 on the promoter task.")
    invented = result("0.91", "A value of 0.91 was seen for another model entirely.")
    text = text_results.article_text(folder / "a.xml")
    kept, dropped = text_results.grounded([reworded, invented], text, 0.8)
    assert (kept, dropped) == ([reworded], 1)
    assert text_results.grounded([reworded], text, None) == ([], 1)
    (folder / "a.xml").write_text("<article><body></body></article>")
    session = llm.Session(tmp_path / "cache", 5.0, FakeClient({"results": []}))
    assert text_results.extract(folder, folder, {}, session=session, repeat=0) == []
    assert session.calls["paid"] == 0


def test_column_roles_passes_over_a_table_with_no_data_column(tmp_path):
    from arms import column_roles
    cells = [grid_cell("header", "Model", 0, 0), grid_cell("stub", "DNABERT", 1, 0)]
    (tmp_path / "grid.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cells))
    (tmp_path / "prepass.json").write_text(json.dumps({"floor": []}))
    session = llm.Session(tmp_path / "cache", 5.0, FakeClient({"columns": []}))
    assert column_roles.extract(tmp_path, tmp_path, {}, session=session, repeat=0) == []


def test_an_answer_is_stored_whole_and_leaves_no_part_file(tmp_path):
    path = tmp_path / "llm" / "k.json"
    llm.keep(path, {"data": {"a": 1}})
    llm.keep(path, {"data": {"a": 2}})
    assert json.loads(path.read_text()) == {"data": {"a": 2}} and [p.name for p in path.parent.iterdir()] == ["k.json"]


def test_a_text_value_holds_one_number():
    def entry(value, unit="", **more):
        return {"value": value, "unit": unit, "sentence": "s", "system": "A", "metric": "m", "dataset": "", **more}

    out = text_results.one_number([
        entry("18.42 s", "s"), entry("71.5%", "%"), entry("0.27 versus 0.81", dataset="low versus high cohort"),
        entry("0.86 and 0.93"), entry("0.85 ± 0.02"), entry("0.99 (0.97-1.00)"), entry("5 ms", "s"),
        entry("12", "s"), entry("1.1X–1.3X", "X"), entry("166.15 ± 25.25 bp", "bp"),
        entry("75% and 95%", metric="sensitivity and precision", system="A vs. B"),
        entry("9 and 247 mg", "mg", system="X, Y and Z"),
    ])  # fmt: skip
    assert [r["value"] for r in out] == [
        "18.42", "71.5%", "0.27", "0.81", "0.86", "0.93", "0.85 ± 0.02", "0.99 (0.97-1.00)", "5 ms", "12",
        "1.1X–1.3X", "166.15 ± 25.25", "75%", "95%", "9", "247",
    ]  # fmt: skip
    assert [r["dataset"] for r in out[2:6]] == ["low", "high cohort", "", ""]
    assert [(r["system"], r["metric"]) for r in out[-4:-2]] == [("A", "sensitivity"), ("B", "precision")]
    assert [r["system"] for r in out[-2:]] == ["X, Y and Z"] * 2 and all(r["system"] == "A" for r in out[:-4])


def test_article_text_reads_a_formula_as_printed(tmp_path):
    math = '<math><semantics><mo>±</mo><annotation encoding="application/x-tex">\\pm</annotation></semantics></math>'
    (tmp_path / "a.html").write_text(f'<html><head><meta charset="utf-8"></head><body><p>AUROC was 0.52 {math} 0.03.</p></body></html>')
    assert text_results.article_text(tmp_path / "a.html") == "AUROC was 0.52 ± 0.03."


def test_article_text_reads_a_formula_given_in_several_forms_once(tmp_path):
    alt = '<inline-formula id="IEq20"><alternatives><textual-form><italic>-0.016</italic></textual-form><mml:math xmlns:mml="http://www.w3.org/1998/Math/MathML"><mml:mrow><mml:mo>-</mml:mo><mml:mn>0.016</mml:mn></mml:mrow></mml:math></alternatives></inline-formula>'
    tex = '<inline-formula><alternatives><tex-math>$-0.062$</tex-math><mml:math xmlns:mml="http://www.w3.org/1998/Math/MathML"><mml:mo>-</mml:mo><mml:mn>0.062</mml:mn></mml:math><inline-graphic/></alternatives></inline-formula>'
    only = '<inline-formula><alternatives><tex-math>x</tex-math><inline-graphic/></alternatives></inline-formula>'
    (tmp_path / "a.xml").write_text(f"<article><body><p>Slopes were {alt} and {tex}{only}.</p></body></article>")
    assert text_results.article_text(tmp_path / "a.xml") == "Slopes were -0.016 and -0.062."


def test_a_cell_under_a_heading_for_two_measures_is_two_values():
    from arms import grid_cells

    def cell(pid, value, head, kind="table", rows=("AssayLLM",)):
        return {"pred_id": pid, "kind": kind, "value": value, "row_labels": list(rows), "column_labels": ["Screen A", head],
                "labels": [*rows, "Screen A", head], "metric": head, "address": "r2c3"}  # fmt: skip

    out = grid_cells.joint([
        cell("g1", "62.1 / 30.4", "nAUC (%) / FH (%)"), cell("g2", "12/40", "Solved"), cell("g3", "0.5/0.7", "2024/2025"),
        cell("g4", "n.a. / 3", "nAUC / FH"), cell("g5", "1 / 2 / 3", "A / B"), cell("t1", "1 / 2", "A / B", kind="text"),
        cell("g6", "0.91", "AUROC"),
    ])  # fmt: skip
    assert [(p["pred_id"], p["value"], p["metric"]) for p in out[:2]] == [("g1.1", "62.1", "nAUC (%)"), ("g1.2", "30.4", "FH (%)")]
    assert out[0]["column_labels"] == ["Screen A", "nAUC (%)"] and out[1]["labels"] == ["AssayLLM", "Screen A", "FH (%)"]
    assert out[0]["address"] == out[1]["address"] == "r2c3"
    # One name over a fraction, numbers for names, a part that is no number, parts that do not pair,
    # and a value that is not a table cell are all left as they are.
    assert [(p["pred_id"], p["value"]) for p in out[2:]] == [
        ("g2", "12/40"), ("g3", "0.5/0.7"), ("g4", "n.a. / 3"), ("g5", "1 / 2 / 3"), ("t1", "1 / 2"), ("g6", "0.91")]  # fmt: skip


def test_a_slash_inside_a_bracket_splits_only_what_the_bracket_holds():
    from arms import grid_cells

    assert grid_cells.names_of("Net speedup (raw / steady)") == ["Net speedup (raw)", "Net speedup (steady)"]
    assert grid_cells.names_of("MNLI-(m/mm) 392k") == ["MNLI-(m) 392k", "MNLI-(mm) 392k"]
    assert grid_cells.names_of("VS Baseline (win/tie / lose)") == ["VS Baseline (win)", "VS Baseline (tie)", "VS Baseline (lose)"]
    assert grid_cells.names_of("AUC (0/1) / FH (%)") == ["AUC (0/1)", "FH (%)"]
    assert grid_cells.names_of("AUROC") == ["AUROC"] and grid_cells.names_of("(a/b) and (c/d)") == ["(a/b) and (c/d)"]


def test_a_block_of_a_sheet_is_asked_about_by_itself(tmp_path):
    from arms import column_roles

    cells = [grid_cell("header", "Model", 1, "A", kind="spreadsheet"), grid_cell("header", "F1", 1, "B", kind="spreadsheet"),
             grid_cell("stub", "DNABERT", 2, "A", kind="spreadsheet"), grid_cell("data", "0.8", 2, "B", kind="spreadsheet"),
             {**grid_cell("header", "Model", 4, "A", kind="spreadsheet"), "block": 2},
             {**grid_cell("header", "Errors", 4, "B", kind="spreadsheet"), "block": 2},
             {**grid_cell("stub", "DNABERT", 5, "A", kind="spreadsheet"), "block": 2},
             {**grid_cell("data", "17", 5, "B", kind="spreadsheet"), "block": 2}]  # fmt: skip

    class ByBlock(FakeClient):
        def stream(self, **kwargs):
            shown = json.dumps(kwargs["messages"])
            role, metric = ("count", "") if "(block 2)" in shown else ("result", "F1")
            assert ("Errors" in shown) == ("(block 2)" in shown) and ("F1" in shown) != ("(block 2)" in shown)
            self.answer = {"columns": [{"column": "B", "role": role, "metric": metric, "unit": ""}]}
            return super().stream(**kwargs)

    (tmp_path / "grid.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cells))
    (tmp_path / "prepass.json").write_text(json.dumps({"floor": []}))
    client = ByBlock({})
    preds = column_roles.extract(tmp_path, tmp_path, {}, session=llm.Session(tmp_path / "cache", 5.0, client), repeat=0)
    # Each block is shown with its own header and answered for itself: the count column of the second is no result.
    assert len(client.requests) == 2 and [(p["value"], p["metric"]) for p in preds] == [("0.8", "F1")]


def test_a_second_line_of_headings_starts_a_new_table():
    from arms import pdf_table_pages

    def row(label, *cells, group=""):
        return {"group": group, "label": label, "cells": list(cells)}

    columns = [{"group": "", "header": "EF (SFT)"}, {"group": "", "header": "EF (RL)"}]
    table = {"caption": "Table 3", "columns": columns, "rows": [
        row("Random", "3.1", "4.0"), row("ESM", "3.9", "4.8"), row("Training strategy", "EF", "nAUC (%) / FH (%)"),
        row("SFT", "4.83", "17.2 / 23.2"), row("GRPO", "4.29", "14.9 / 20.5")]}  # fmt: skip
    top, below = pdf_table_pages.stacked(table)
    assert [r["label"] for r in top["rows"]] == ["Random", "ESM"] and top["columns"] == columns
    assert [c["header"] for c in below["columns"]] == ["EF", "nAUC (%) / FH (%)"] and below["caption"] == "Table 3"
    cells = pdf_table_pages.table_cells([table], {"numeric_only": False})
    assert [(c["value"], c["columns"]) for c in cells][-2:] == [("4.29", ["EF"]), ("14.9 / 20.5", ["nAUC (%) / FH (%)"])]

    def whole(*body):
        t = {**table, "rows": [table["rows"][0], *body, table["rows"][1]]}
        return pdf_table_pages.stacked(t) == [t]

    # A row of repeated words, a heading said again, a row with a number, a row whose label is a
    # number and a line of names with no numbers under it stay rows of the one table.
    assert whole(row("Large", "n.a.", "n.a.")) and whole(row("Large", "OOM", "n.a."), row("XL", "OOM", "1.0"))
    assert whole(row("Again", "EF (SFT)", "Other")) and whole(row("Large", "failed", "2.0")) and whole(row("2024", "A", "B"))
    assert whole(row("Names", "A", "B"), row("group", "words", "only")) and whole(row("One", "x"))
    settings = {"caption": "", "columns": columns, "rows": [
        row("Layers", "12", "3 blocks"), row("Optimizer", "AdamW", "Used in training"),
        row("Learning rate", "1e-4", "5 warm-up epochs"), row("Schedule", "cosine", "to zero")]}  # fmt: skip
    assert pdf_table_pages.stacked(settings) == [settings]
    blank_stub = {**table, "rows": [table["rows"][0], table["rows"][1], row("", "EF", "nAUC (%) / FH (%)"), *table["rows"][3:]]}
    assert len(pdf_table_pages.stacked(blank_stub)) == 2
    # a repeated word and repeated header inside 5-row tables hit the loop's continue lines
    for mid in (row("Large", "n.a.", "n.a."), row("Again", "EF (SFT)", "Other")):
        five = {**table, "rows": [table["rows"][0], table["rows"][1], mid, table["rows"][3], table["rows"][4]]}
        assert pdf_table_pages.stacked(five) == [five]


def test_remember_evicts_when_full():
    mapping = {}
    for i in range(llm._TAG_LIMIT + 3):
        llm._remember(mapping, f"k{i}", f"v{i}")
    assert len(mapping) == llm._TAG_LIMIT
    assert "k0" not in mapping and f"k{llm._TAG_LIMIT + 2}" in mapping
