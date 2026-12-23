import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kb.archive_agent import bench, check  # noqa: E402
from kb.archive_agent import eval as ev  # noqa: E402
from kb.tests.archive_fixtures import article_pdf  # noqa: E402

PDF = article_pdf("doi: 10.1234/a")
SUPP = b"PK" + b"s" * 300
WORKS = [
    {"work_id": "doi:10.1234/a", "kind": "paper", "files": [{"role": "article-pdf", "sha256": check.sha256(PDF)},
                                                            {"role": "supplement", "sha256": check.sha256(SUPP)}]},
    {"work_id": "doi:10.1234/b", "kind": "paper", "files": [{"role": "article-xml", "sha256": "x"}]},
    {"work_id": "doi:10.1234/c", "kind": "paper", "files": [{"role": "article-pdf", "sha256": "y"}]},
    {"work_id": "doi:10.1234/d", "kind": "dataset", "files": [{"role": "other", "sha256": "z"}]},
]


def fake_archive(title, **kw):
    if title == "Paper a":
        return {"status": "archived", "rec": {"work_id": "doi:10.1234/a"}, "resolved_by": "title",
                "files": [{"raw": PDF, "role": "article-pdf", "url": "https://a.pdf"},
                          {"raw": SUPP, "role": "supplement", "url": "https://s1.xlsx"}],
                "log": [{"tier": 2, "url": "https://a.pdf", "raw": b"x"}]}
    return {"status": "not_found", "rec": {"work_id": "doi:10.9/other", "aliases": []}, "reason": "none",
            "log": [{"tier": 3, "action": "done", "why": "nothing"}]}


class Model:
    calls, spent_usd = 3, 0.01


class TestEval(unittest.TestCase):
    def papers(self):
        return ev.freeze(WORKS, set(), 5, title_for=lambda w: {"doi:10.1234/a": "Paper a", "doi:10.1234/b": "Paper b",
                                                                 "doi:10.1234/c": ""}[w["work_id"]])

    def test_freeze_keeps_titled_papers(self):
        ps = self.papers()
        self.assertEqual(sorted(p["work_id"] for p in ps), ["doi:10.1234/a", "doi:10.1234/b"])
        self.assertTrue(all(p["split"] == "dev" for p in ps))

    def test_run_report_and_compare(self):
        papers = self.papers()
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            res = Path(tmp, "r.jsonl")
            rows = ev.run(papers, res, "dev", 10, 0.1, 0.1, False, archive_one=fake_archive)
            self.assertEqual(len(rows), 2)
            again = ev.run(papers, res, "dev", 10, 0.1, 0.1, False, archive_one=fake_archive)
            self.assertEqual(len(again), 2)
            text = ev.report(rows, "v1", {"dev": 2, "test": 0})
            self.assertIn("Misses", text)
            self.assertIn("doi:10.1234/b", ev.compare(rows, [dict(r, full_text=True, same_work=True) for r in rows]))
            m = ev.by_split(rows)
            self.assertEqual(m["dev"]["papers"], 2)

    def test_main_commands(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out:
            works = Path(tmp, "works.jsonl")
            works.write_text("".join(json.dumps(w) + "\n" for w in WORKS))
            excl = Path(tmp, "excl.txt")
            excl.write_text("doi:10.1234/c\n")
            freeze = ev.freeze
            with mock.patch.object(ev, "freeze", side_effect=lambda w, e, n: freeze(w, e, n, title_for=lambda x: "T")):
                ev.main(["freeze", "--works", str(works), "--exclude", str(excl), "--out", str(Path(tmp, "p.jsonl"))])
            ev.main(["version"])
            rows = [{"work_id": "doi:10.1234/a", "split": "dev", "same_work": True, "same_id": True, "full_text": True,
                     "archive_roles": ["article-pdf"], "agent_roles": ["article-pdf"], "roles_matched": ["article-pdf"],
                     "archive_supplements": 0, "agent_supplements": 0, "identical_supplements": 0, "agent_files": 1,
                     "identical_files": 1, "spend_usd": 0.0, "reason": None, "resolved_by": "t"}]
            with mock.patch.object(ev, "run", return_value=rows):
                ev.main(["run", "--papers", str(Path(tmp, "p.jsonl")), "--results", str(Path(tmp, "r.jsonl")),
                         "--out", str(Path(tmp, "o")), "--no-browser"])
            self.assertTrue(Path(tmp, "o", "metrics.json").exists())
            Path(tmp, "r.jsonl").write_text(json.dumps(rows[0]) + "\n")
            ev.main(["compare", "--results", str(Path(tmp, "r.jsonl")), "--baseline", str(Path(tmp, "r.jsonl"))])
            with mock.patch.object(ev, "run", return_value=[]) as r:
                ev.main(["run", "--papers", str(Path(tmp, "p.jsonl")), "--results", str(Path(tmp, "r2.jsonl")),
                         "--out", str(Path(tmp, "o")), "--shard", "0/2"])
            self.assertEqual(r.call_args.kwargs["shard"], (0, 2))
        self.assertIn("papers", out.getvalue())

    def test_a_shared_browser_is_closed_after_the_run(self):
        closed = []
        shared = mock.Mock(close=lambda: closed.append(True))
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            ev.run(self.papers(), Path(tmp, "r.jsonl"), "dev", 10, 0.1, 0.1, True, archive_one=fake_archive,
                   browser_factory=shared)
        self.assertEqual(closed, [True])

    def test_run_can_browse_only_and_split_the_work_between_workers(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            papers = Path(tmp, "p.jsonl")
            papers.write_text("".join(json.dumps(p) + "\n" for p in self.papers()))
            args = ["run", "--papers", str(papers), "--results", str(Path(tmp, "r.jsonl")), "--out", str(Path(tmp, "o")),
                    "--browser-only", "--workers", "2"]
            with mock.patch.dict(ev.os.environ), mock.patch.object(ev, "run", return_value=[]), \
                 mock.patch.object(ev, "run_shards") as shards:
                ev.main(args)
                self.assertEqual(ev.os.environ["ARCHIVE_AGENT_BROWSER_ONLY"], "1")
            self.assertEqual(shards.call_args.args[1], args)

    def test_run_shards_joins_parts(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = Path(tmp, "r.jsonl")
            Path(f"{res}.shard0").write_text('{"a": 1}\n')
            Path(f"{res}.shard1").write_text('{"a": 2}\n')

            class P:
                def __init__(self, *a, **kw):
                    pass

                def wait(self):
                    return 0

            a = mock.Mock(workers=2, results=str(res))
            with mock.patch("subprocess.Popen", P):
                ev.run_shards(a, ["run"])
            self.assertEqual(res.read_text(), '{"a": 1}\n{"a": 2}\n')


class TestBench(unittest.TestCase):
    def test_sample_and_title(self):
        s = bench.sample(WORKS, 2)
        self.assertEqual(len(s), 2)
        gj = lambda url: {"message": {"title": ["A title"]}} if "crossref" in url else None
        self.assertEqual(bench.true_title(WORKS[0], gj), "A title")
        with mock.patch.object(bench.resolve, "lookup_ids", return_value={"title": "From EPMC"}):
            self.assertEqual(bench.true_title({"work_id": "pmc:PMC1"}, lambda u: None), "From EPMC")

    def test_main(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            works = Path(tmp, "works.jsonl")
            works.write_text("".join(json.dumps(w) + "\n" for w in WORKS))
            titles = iter(["Paper a", "", "Paper b"])
            with mock.patch.object(bench, "true_title", side_effect=lambda w: next(titles)), \
                 mock.patch.object(bench.agent, "archive_one", side_effect=fake_archive), \
                 mock.patch.object(bench, "LLM", return_value=Model()):
                self.assertEqual(bench.main(["--works", str(works), "--sample", "3", "--out", tmp, "--no-browser"]), 0)
            rows = [json.loads(x) for x in Path(tmp, "bench.jsonl").read_text().splitlines()]
            self.assertEqual(len(rows), 2)
            titles = iter(["Paper a", "Paper b", "Paper b"])
            shared = mock.Mock()
            with mock.patch.object(bench, "true_title", side_effect=lambda w: next(titles)), \
                 mock.patch.object(bench.agent, "archive_one", side_effect=fake_archive), \
                 mock.patch.object(bench, "LLM", return_value=Model()), \
                 mock.patch.object(bench, "SharedBrowser", return_value=shared):
                self.assertEqual(bench.main(["--works", str(works), "--sample", "3", "--out", tmp]), 0)
            shared.close.assert_called_once_with()
            self.assertIn("Archival agent benchmark", Path(tmp, "summary.md").read_text())


if __name__ == "__main__":
    unittest.main()
