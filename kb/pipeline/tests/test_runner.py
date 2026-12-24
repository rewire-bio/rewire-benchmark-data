from __future__ import annotations

import json
from pathlib import Path

import pytest

from kb.pipeline import legacy, runner
from kb.pipeline.contracts import Envelope
from kb.pipeline.stage import Budget, Context, Stage, fingerprint
from kb.pipeline.stages import link as link_stage
from kb.pipeline.stages import records as records_stage
from kb.pipeline.store import Store, legacy_slug, slug

from .conftest import Fake, chain, make_work


def statuses(report, i=0):
    return [(r.stage, r.status, r.reused) for r in report.papers[i].stages]


def test_runs_every_stage_and_stores_each_output(tmp_path, ctx):
    stages = chain("", "", "")
    store = Store(tmp_path)
    report = runner.run([make_work()], stages, store, ctx)
    assert statuses(report) == [("a", "ok", False), ("b", "ok", False), ("c", "ok", False)]
    env = store.read("c", "v1", "doi:10.1/x")
    assert env.payload == {"value": 3} and env.eval.status == "fail"
    assert report.summary["c"]["eval"] == {"papers": 1, "status": {"fail": 1}, "mean": {"value": 3.0}}
    assert report.versions == {"a": "v1", "b": "v1", "c": "v1"}


def test_second_run_reuses_current_outputs_and_force_reruns(tmp_path, ctx):
    stages = chain("", "")
    store = Store(tmp_path)
    runner.run([make_work()], stages, store, ctx)
    again = runner.run([make_work()], stages, store, ctx)
    assert statuses(again) == [("a", "ok", True), ("b", "ok", True)]
    assert [s.calls for s in stages] == [1, 1]
    runner.run([make_work()], stages, store, ctx, start=1, force=True)
    assert [s.calls for s in stages] == [1, 2]


def test_a_changed_upstream_output_reruns_the_stages_after_it(tmp_path, ctx):
    stages = chain("", "")
    store = Store(tmp_path)
    runner.run([make_work()], stages, store, ctx)
    path = store.path("a", "v1", "doi:10.1/x")
    env = Envelope.model_validate_json(path.read_text())
    store.write("a", env.model_copy(update={"payload": {"value": 5}}))
    report = runner.run([make_work()], stages, store, ctx)
    assert statuses(report) == [("a", "ok", True), ("b", "ok", False)]
    assert store.read("b", "v1", "doi:10.1/x").payload == {"value": 6}


def test_from_a_stage_uses_stored_earlier_outputs_even_if_stale(tmp_path, ctx):
    stages = chain("", "")
    store = Store(tmp_path)
    runner.run([make_work()], stages, store, ctx, stop=0)
    report = runner.run([make_work()], stages, store, ctx, start=1)
    assert statuses(report) == [("a", "ok", True), ("b", "ok", False)]
    assert stages[0].calls == 1


def test_from_a_stage_uses_the_newest_earlier_version_of_a_stage_before_it(tmp_path, ctx):
    store = Store(tmp_path)
    runner.run([make_work()], chain("", ""), store, ctx, stop=0)  # stage a stored at v1
    newer = [Fake("a", version="v2"), Fake("b", ("a",))]
    report = runner.run([make_work()], newer, store, ctx, start=1)
    assert statuses(report) == [("a", "ok", True), ("b", "ok", False)] and newer[0].calls == 0
    assert store.read("a", "v2", "doi:10.1/x") is None  # nothing is written under the new version
    # without a start stage the changed stage runs, as before
    assert statuses(runner.run([make_work()], newer, store, ctx))[0] == ("a", "ok", False)
    # an older output the stage can no longer read, or a file cut short, is not used
    path = store.path("a", "v1", "doi:10.1/x")
    old = json.loads(path.read_text())
    path.write_text(json.dumps({**old, "payload": {"value": "not a number"}, "created_at": "9999-01-01T00:00:00Z"}))
    last = [Fake("a", version="v3"), Fake("b", ("a",))]
    store.path("a", "v0", "doi:10.1/x").parent.mkdir(parents=True)
    store.path("a", "v0", "doi:10.1/x").write_text("{cut")
    assert runner.earlier(last[0], make_work(), store) is None
    assert store.newest("nothing", "doi:10.1/x") is None


def test_from_a_stage_with_nothing_stored_runs_the_earlier_stage(tmp_path, ctx):
    stages = chain("", "")
    report = runner.run([make_work()], stages, Store(tmp_path), ctx, start=1)
    assert statuses(report) == [("a", "ok", False), ("b", "ok", False)]
    assert stages[0].calls == 1


def test_stop_after_a_stage(tmp_path, ctx):
    report = runner.run([make_work()], chain("", "", ""), Store(tmp_path), ctx, stop=1)
    assert [r.stage for r in report.papers[0].stages] == ["a", "b"] and report.stop == "b"


def test_bad_range_is_refused(tmp_path, ctx):
    with pytest.raises(ValueError):
        runner.run([make_work()], chain("", ""), Store(tmp_path), ctx, start=1, stop=0)


def test_a_skip_is_stored_and_reused_and_blocks_later_stages(tmp_path, ctx):
    stages = chain("skip", "")
    store = Store(tmp_path)
    report = runner.run([make_work()], stages, store, ctx)
    assert statuses(report) == [("a", "skipped", False), ("b", "skipped", False)]
    assert report.papers[0].stages[1].reason == "a skipped"
    again = runner.run([make_work()], stages, store, ctx)
    assert statuses(again) == [("a", "skipped", True), ("b", "skipped", False)]
    assert stages[0].calls == 1


def test_a_stage_that_reads_the_work_runs_again_when_that_part_changes(tmp_path, ctx):
    class Citing(Fake):
        def of_work(self, work):
            return {"title": work.title}

    stages = [Fake("a"), Citing("b", ("a",), "skip")]
    store = Store(tmp_path)
    runner.run([make_work()], stages, store, ctx)
    assert statuses(runner.run([make_work()], stages, store, ctx)) == [("a", "ok", True), ("b", "skipped", True)]
    # the first stage's output is the same, but the part of the work the second reads is not: its skip does not stand
    renamed = make_work().model_copy(update={"title": "Another"})
    stages[0].of_work = lambda work: "unused by a stage that needs nothing"
    assert statuses(runner.run([renamed], [stages[0], Citing("b", ("a",))], store, ctx))[1] == ("b", "ok", False)


def test_a_changed_entity_record_reruns_link_and_records(tmp_path, monkeypatch):
    """Both stages read the store's entity records, which no stage hands them (rule P2)."""
    (tmp_path / "datasets.jsonl").write_text('{"id": "d1", "name": "KIBA"}\n')
    (tmp_path / "notes.txt").write_text("not a record file")
    monkeypatch.setattr(legacy, "entities", lambda: legacy.entities_sha(tmp_path))
    before = [link_stage.LinkStage().of_work(make_work()), records_stage.RecordsStage().of_work(make_work())]
    assert before[1]["source"] == "src-x" and before[0] == {"entities": before[1]["entities"]}
    (tmp_path / "notes.txt").write_text("still not a record file")
    assert link_stage.LinkStage().of_work(make_work()) == before[0]
    (tmp_path / "datasets.jsonl").write_text(
        '{"id": "d1", "name": "KIBA", "attributes": {"printed_names": ["Kiba"]}}\n'
    )
    after = [link_stage.LinkStage().of_work(make_work()), records_stage.RecordsStage().of_work(make_work())]
    assert after[0] != before[0] and after[1] != before[1]


def test_a_lost_stage_blocks_only_the_stages_that_need_it(tmp_path, ctx):
    stages = [Fake("a"), Fake("side", ("a",), "fail"), Fake("b", ("a",)), Fake("c", ("side",)), Fake("d", ("c", "b"))]
    report = runner.run([make_work()], stages, Store(tmp_path), ctx)
    assert [r.status for r in report.papers[0].stages] == ["ok", "error", "ok", "skipped", "skipped"]
    assert [r.reason for r in report.papers[0].stages[3:]] == ["side failed", "side failed"]


def test_an_error_is_reported_not_stored(tmp_path, ctx):
    stages = chain("fail", "")
    store = Store(tmp_path)
    report = runner.run([make_work(), make_work("doi:10.1/y")], stages, store, ctx)
    assert statuses(report) == [("a", "error", False), ("b", "skipped", False)]
    assert "ValueError: broken" in report.papers[0].stages[0].reason
    assert store.read("a", "v1", "doi:10.1/x") is None and len(report.papers) == 2


def test_the_cap_stops_a_paper_and_later_papers_still_run(tmp_path):
    ctx = Context(workdir=tmp_path, budget=Budget(cap_usd=1.0))
    report = runner.run([make_work(), make_work("doi:10.1/y")], chain("stop", ""), Store(tmp_path), ctx)
    assert len(report.papers) == 2 and report.spent_usd == 1.0
    first = report.papers[0].stages
    assert first[0].cost_usd == 0.5 and "spend cap" in first[0].reason
    assert first[1].status == "skipped" and first[1].reason == "a stopped at the spend cap"


def test_spend_is_recorded_per_stage(tmp_path):
    ctx = Context(workdir=tmp_path, budget=Budget(cap_usd=1.0))
    report = runner.run([make_work()], chain("pay"), Store(tmp_path), ctx)
    assert report.summary["a"]["cost_usd"] == 0.25 and ctx.budget.left == 0.75


def test_a_stage_that_is_not_ready_runs_as_a_stub(tmp_path, ctx):
    stages = [Fake("a"), Fake("b", ("a",), not_ready="not merged"), Fake("c", ("b",))]
    report = runner.run([make_work()], stages, Store(tmp_path), ctx)
    assert statuses(report) == [("a", "ok", False), ("b", "stub", False), ("c", "skipped", False)]
    assert report.versions["b"] == "stub" and report.papers[0].stages[1].reason == "not merged"


def test_a_new_version_writes_a_new_folder(tmp_path, ctx):
    store = Store(tmp_path)
    runner.run([make_work()], [Fake("a")], store, ctx)
    report = runner.run([make_work()], [Fake("a", version="v2")], store, ctx)
    assert statuses(report) == [("a", "ok", False)]
    assert store.read("a", "v1", "doi:10.1/x") and store.read("a", "v2", "doi:10.1/x")


class Adopting(Fake):
    adopt_folder = "legacy"

    def adopt(self, raw, work, inputs):
        return None if raw.get("bad") else self.output(value=raw["value"])

    def cost(self, output):
        return 0.1


def test_outputs_written_outside_the_pipeline_are_adopted(tmp_path, ctx):
    store = Store(tmp_path)
    for wid, raw in (("doi:10.1/x", {"value": 1}), ("doi:10.1/y", {"bad": 1}), ("doi:10.1/z", "not json")):
        p = store.legacy_path("legacy", "v1", wid)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(raw) if isinstance(raw, dict) else raw)
    stage = Adopting("a")
    report = runner.run([make_work(), make_work("doi:10.1/y"), make_work("doi:10.1/z")], [stage], store, ctx)
    assert statuses(report, 0) == [("a", "ok", True)]
    assert report.papers[0].stages[0].reason == "adopted from the bucket runner"
    assert store.read("a", "v1", "doi:10.1/x").cost_usd == 0.1
    assert statuses(report, 1) == [("a", "ok", False)] and stage.calls == 2


def test_an_outside_output_replaces_a_stored_one_made_from_other_inputs(tmp_path, ctx):
    store = Store(tmp_path)
    stages = [Fake("a"), Adopting("b", ("a",))]
    runner.run([make_work()], stages, store, ctx)
    assert stages[1].calls == 1 and store.read("b", "v1", "doi:10.1/x").payload == {"value": 2}
    p = store.legacy_path("legacy", "v1", "doi:10.1/x")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"value": 7}))
    again = runner.run([make_work()], stages, store, ctx)  # the stored output is current: left alone
    assert statuses(again)[1] == ("b", "ok", True) and store.read("b", "v1", "doi:10.1/x").payload == {"value": 2}
    changed = Fake("a", version="v2")
    changed.run = lambda work, inputs, ctx: changed.output(value=5)  # a new input for b
    report = runner.run([make_work()], [changed, stages[1]], store, ctx)
    assert statuses(report)[1] == ("b", "ok", True) and report.papers[0].stages[1].reason.startswith("adopted")
    assert store.read("b", "v1", "doi:10.1/x").payload == {"value": 7} and stages[1].calls == 1


def test_store_and_report_files(tmp_path, ctx):
    store = Store(tmp_path)
    report = runner.run([make_work()], chain(""), store, ctx, run_id="r1")
    path = store.write_report(report)
    assert path.name == "r1.json" and json.loads(path.read_text())["run_id"] == "r1"
    assert store.path("a", "v1", "doi:10.1/x").name == f"{slug('doi:10.1/x')}.json"
    assert runner.summary([Fake("zz")], report.papers) == {}


def test_fingerprint_and_base_version(tmp_path):
    f = tmp_path / "x.py"
    f.write_text("a")
    one = fingerprint([f], {"k": 1})
    assert one == fingerprint([f, f], {"k": 1}) != fingerprint([f], {"k": 2})
    f.write_text("b")
    assert fingerprint([f], {"k": 1}) != one
    inside = fingerprint([Stage.__module__ and __file__])
    assert len(inside) == 12

    class Plain(Fake):
        version = Stage.version

    assert Plain("p").version() == "stub"
    Plain.code_files = lambda self: [f]
    assert Plain("p").version() == fingerprint([f])
    assert Stage.ready(Plain("p")) is None and Stage.cost(Plain("p"), None) == 0.0 and Stage.settings(Plain("p")) == {}


def test_slugs_never_collide_and_safe_ids_keep_their_name():
    assert slug("doi:10.1/a_b") != slug("doi:10.1/a/b")
    assert slug("doi:10.1/x").startswith("doi_10.1_x-") and len(slug("doi:10.1/x")) == len("doi_10.1_x-") + 8
    assert slug("p2889740d0133") == "p2889740d0133" and legacy_slug("doi:10.1/x") == "doi_10.1_x"


def test_version_folder_has_its_description_and_an_index(tmp_path, ctx):
    store = Store(tmp_path)
    stages = chain("", "")
    runner.run([make_work(), make_work("doi:10.1/y")], stages, store, ctx)
    runner.run([make_work()], stages, store, ctx, force=True)
    folder = store.folder("b", "v1")
    info = json.loads((folder / "_version.json").read_text())
    assert info["stage"] == "b" and info["contract"] == stages[1].contract() and info["git_commit"]
    rows = [json.loads(x) for x in (folder / "_index.jsonl").read_text().splitlines()]
    assert [r["work_id"] for r in rows] == ["doi:10.1/x", "doi:10.1/y", "doi:10.1/x"]
    assert rows[0]["file"] == store.path("b", "v1", "doi:10.1/x").name and len(rows[0]["sha256"]) == 64
    env = store.read("b", "v1", "doi:10.1/x")
    assert [(r.stage, r.version) for r in env.inputs] == [("a", "v1")] and env.contract == stages[1].contract()
    assert store.read("a", "v1", "doi:10.1/x").inputs[0].stage == "work"


def test_a_changed_contract_reruns_the_stage(tmp_path, ctx):
    store = Store(tmp_path)
    stage = Fake("a")
    runner.run([make_work()], [stage], store, ctx)
    env = store.read("a", "v1", "doi:10.1/x")
    store.write("a", env.model_copy(update={"contract": "old"}))
    report = runner.run([make_work()], [stage], store, ctx)
    assert statuses(report) == [("a", "ok", False)] and stage.calls == 2


def test_commit_names_the_code(monkeypatch):
    monkeypatch.setenv("GITHUB_SHA", "abc")
    assert runner.commit() == "abc"
    monkeypatch.delenv("GITHUB_SHA")
    assert len(runner.commit()) in (40, 7)
    monkeypatch.setattr(runner, "ROOT", Path("/nonexistent"))
    assert runner.commit() == "unknown"


def test_describe_lists_code_files_with_hashes(tmp_path):
    f = tmp_path / "code.py"
    f.write_text("x")

    class Described(Fake):
        def code_files(self):
            return [f, Path(__file__)]

    info = Described("d").describe()
    assert {c["path"] for c in info["code_files"]} == {"code.py", "kb/pipeline/tests/test_runner.py"}
    assert info["output"] == "Out" and info["settings"] == {}


def test_papers_run_at_once_keep_their_order_and_their_own_spend(tmp_path):
    works = [make_work(f"doi:10.1/{n}") for n in "abcdef"]
    ctx = Context(workdir=tmp_path, budget=Budget(cap_usd=3.0))
    report = runner.run(works, chain("pay", ""), Store(tmp_path), ctx, workers=4)
    assert [p.work_id for p in report.papers] == [w.work_id for w in works]
    # each paper is charged its own 0.25, whatever the others spent meanwhile
    assert [p.stages[0].cost_usd for p in report.papers] == [0.25] * 6 and report.spent_usd == 1.5
    assert ctx.budget.shares == 4 and ctx.budget.left == pytest.approx(1.5 / 4)
    one = Context(workdir=tmp_path / "one", budget=Budget(cap_usd=1.0))
    runner.run(works[:1], chain(""), Store(tmp_path / "one"), one, workers=4)
    assert one.budget.shares == 1 and one.budget.left == 1.0


def test_stages_running_together_are_never_offered_more_than_the_cap_between_them():
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from kb.pipeline.stage import Budget

    budget = Budget(cap_usd=1.0, shares=3)
    gate = threading.Barrier(3)

    def begin() -> float:
        gate.wait()  # three papers' stages, each on its own thread
        return budget.left

    with ThreadPoolExecutor(max_workers=3) as pool:
        offers = [f.result() for f in [pool.submit(begin) for _ in range(3)]]
    assert offers == pytest.approx([1 / 3] * 3) and sum(budget._offers.values()) == pytest.approx(1.0)
    # a stage beginning while those three are unspent is offered nothing (this was the fault: it was
    # offered a third again, and a run spent 1.25 of 1.00)
    assert budget.left == 0.0 and budget.allow(0.05) == 0.0
    budget.release()
    # one stage ends having spent 0.2 of its third: the next stage gets only what that leaves
    budget._offers.pop(next(iter(budget._offers)))
    budget.charge(0.2)
    assert budget.left == pytest.approx(1.0 - 0.2 - 2 / 3)
    assert budget.spent_usd + sum(budget._offers.values()) <= 1.0 + 1e-9
    budget.release()
    # a call that needs room other stages' offers hold waits for those stages to end
    got: list[float | None] = []
    waiter = threading.Thread(target=lambda: got.append(budget.take(0.3)))
    waiter.start()
    waiter.join(timeout=0.2)
    assert waiter.is_alive() and not got
    with budget._lock:
        budget._offers.clear()
        budget._lock.notify_all()
    waiter.join(timeout=5)
    assert got and got[0] == pytest.approx(0.8) and budget.held_usd == pytest.approx(0.3)
    budget.settle(0.3, 0.1)
    assert budget.spent_usd == pytest.approx(0.3) and budget.take(5.0) is None
