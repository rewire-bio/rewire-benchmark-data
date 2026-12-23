"""The parts of collect_pdfs.py and check_bytes.py that reach the network, npm or the object cache."""

import json
import subprocess
import sys
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_bytes  # noqa: E402
import collect_pdfs  # noqa: E402

WORKS = [
    {
        "work_id": "doi:10.1/a",
        "kind": "paper",
        "files": [
            {
                "role": "article-xml",
                "sha256": "aa",
                "origin": "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC123/fullTextXML",
                "source_ids": ["src-a"],
            }
        ],
    },
    {
        "work_id": "doi:10.1/b",
        "kind": "dataset",
        "files": [{"role": "article-pdf", "sha256": "bb", "origin": "o", "source_ids": []}],
    },
]


class Response:
    status = 200
    headers = {"Content-Type": "application/pdf"}

    def read(self):
        return b"%PDF-1.7"

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_a_download_returns_status_type_and_bytes(monkeypatch):
    seen = []
    monkeypatch.setattr(collect_pdfs.urllib.request, "urlopen", lambda req, timeout: seen.append(req) or Response())
    assert collect_pdfs.download("https://example.org/a.pdf") == (200, "application/pdf", b"%PDF-1.7")
    assert seen[0].get_header("User-agent") == collect_pdfs.USER_AGENT


def test_a_failed_download_returns_its_status_and_no_bytes(monkeypatch):
    def refuse(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(collect_pdfs.urllib.request, "urlopen", refuse)
    assert collect_pdfs.download("https://example.org/a.pdf") == (404, None, b"")


def test_adopt_hands_the_file_to_the_archive_under_the_papers_source(monkeypatch, tmp_path):
    runs = []

    def fake_run(cmd, cwd, stdout):
        runs.append((cmd, cwd))
        return subprocess.CompletedProcess(cmd, 0 if len(runs) == 1 else 1)

    monkeypatch.setattr(collect_pdfs.subprocess, "run", fake_run)
    paper = {"source_id": "src-a", "url": "https://bucket/PMC123.1/PMC123.1.pdf"}
    assert collect_pdfs.adopt(tmp_path / "PMC123.pdf", paper, None, tmp_path) is True
    assert collect_pdfs.adopt(tmp_path / "PMC123.pdf", paper, 206, tmp_path) is False
    cmd, cwd = runs[0]
    assert cwd == tmp_path
    assert cmd[:6] == ["npm", "run", "-s", "archive", "--", "adopt"]
    assert cmd[cmd.index("--source-id") + 1] == "src-a"
    assert cmd[cmd.index("--origin") + 1] == paper["url"]
    assert cmd[cmd.index("--http-status") + 1] == "200"
    assert runs[1][0][runs[1][0].index("--http-status") + 1] == "206"


def test_main_lists_the_papers_or_collects_them(monkeypatch, tmp_path, capsys):
    works = tmp_path / "works.jsonl"
    works.write_text("\n".join(json.dumps(w) for w in WORKS) + "\n\n")
    assert collect_pdfs.main(["--works", str(works), "--list"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "doi:10.1/a\tPMC123\tsrc-a\n"
    assert captured.err == "1 papers\n"
    assert collect_pdfs.main(["--works", str(works), "--limit", "0"]) == 0
    assert capsys.readouterr().err == "0 papers\n"

    calls = []
    outcome = {"adopt_failed": 0, "stored": 1}
    monkeypatch.setattr(collect_pdfs, "collect", lambda papers, out: calls.append((papers, out)) or outcome)
    assert collect_pdfs.main(["--works", str(works), "--out", str(tmp_path / "pdfs")]) == 0
    assert json.loads(capsys.readouterr().out) == outcome
    assert calls[0][0][0]["pmcid"] == "PMC123" and calls[0][1] == tmp_path / "pdfs"
    outcome["adopt_failed"] = 1
    assert collect_pdfs.main(["--works", str(works), "--out", str(tmp_path / "pdfs")]) == 1


def test_check_bytes_reads_from_the_object_cache(monkeypatch):
    import common

    monkeypatch.setattr(common, "read_archive_bytes", lambda sha: sha.encode())
    assert check_bytes.cached({"sha256": "aa"}) == b"aa"


def test_check_bytes_main_lists_keys_or_prints_the_report(monkeypatch, tmp_path, capsys):
    (tmp_path / "data/archive").mkdir(parents=True)
    (tmp_path / "data/archive/works.jsonl").write_text("\n".join(json.dumps(w) for w in WORKS) + "\n")
    monkeypatch.setattr(check_bytes, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["check_bytes.py", "--list-keys"])
    assert check_bytes.main() == 0
    assert capsys.readouterr().out == "aa\n"

    monkeypatch.setattr(sys, "argv", ["check_bytes.py"])
    monkeypatch.setattr(check_bytes, "cached", lambda f: None)
    assert check_bytes.main() == 0
    assert json.loads(capsys.readouterr().out) == {"counts": {"article-xml not-available": 1}, "problems": []}
