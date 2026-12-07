"""Tests for the in-process harness sealing policy and pipeline tools (no model calls)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

KB = Path(__file__).resolve().parents[1]
for p in (KB / "benchmark", KB):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from model_extract import harness_common as hc  # noqa: E402


class SealingPolicyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name).resolve() / "paper-a"
        (self.d / "paper").mkdir(parents=True)
        (self.d / "work").mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def allow(self, tool: str, inp: dict) -> bool:
        return hc.decide(tool, inp, self.d)[0]

    def test_network_is_denied(self) -> None:
        for cmd in ("curl -s https://example.org", "python3 -c 'import urllib.request; urllib.request.urlopen(\"x\")'",
                    "git clone https://github.com/a/b", "pip install requests", "wget x"):
            self.assertFalse(self.allow("Bash", {"command": cmd}), cmd)
        self.assertFalse(self.allow("WebFetch", {"url": "https://example.org"}))
        self.assertFalse(self.allow("search_web", {"query": "x"}))

    def test_xml_namespace_is_not_network(self) -> None:
        cmd = "python3 -c \"NS={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}\""
        self.assertTrue(self.allow("Bash", {"command": cmd}))

    def test_paths_outside_the_folder_are_denied(self) -> None:
        self.assertFalse(self.allow("Read", {"file_path": "/Users/someone/notes.txt"}))
        self.assertFalse(self.allow("Read", {"file_path": str(self.d.parent / "paper-b" / "x.txt")}))
        self.assertFalse(self.allow("Bash", {"command": "cat ../paper-b/candidates.jsonl"}))
        self.assertFalse(self.allow("Bash", {"command": "cd ~ && ls"}))
        self.assertFalse(self.allow("Bash", {"command": "ls /private/tmp/claude-501/-Users-someone-project/scratchpad/paper-b"}))
        self.assertTrue(self.allow("Read", {"file_path": str(self.d / "paper" / "a.xml")}))
        self.assertTrue(self.allow("Read", {"file_path": "paper/a.xml"}))
        self.assertTrue(self.allow("Bash", {"command": f"python3 {self.d}/work/parse.py && pdftotext -layout paper/a.pdf -"}))

    def test_candidates_only_through_the_tool(self) -> None:
        self.assertFalse(self.allow("Write", {"file_path": str(self.d / "candidates.jsonl"), "content": "{}"}))
        self.assertFalse(self.allow("Bash", {"command": "python3 work/p.py > candidates.jsonl"}))
        self.assertTrue(self.allow("Bash", {"command": "wc -l candidates.jsonl"}))
        self.assertTrue(self.allow("Bash", {"command": "python3 -c \"rows=open('candidates.jsonl').read()\""}))
        self.assertFalse(self.allow("Bash", {"command": "python3 -c \"open('candidates.jsonl', 'w').write('x')\""}))
        self.assertTrue(self.allow("Bash", {"command": f"cd {self.d} && ls"}))
        self.assertTrue(self.allow("mcp__pipeline__write_candidates", {"rows": []}))

    def test_other_tools_and_skills(self) -> None:
        self.assertFalse(self.allow("Agent", {"prompt": "x"}))
        self.assertFalse(self.allow("Skill", {"skill": "deep-research"}))
        self.assertTrue(self.allow("Skill", {"skill": "extract-results"}))
        self.assertFalse(self.allow("mcp__claude_ai_Gmail__search_threads", {}))

    def test_hook_log_records_every_decision(self) -> None:
        log = hc.HookLog(self.d)
        log.check("Bash", {"command": "ls"})
        log.check("WebFetch", {"url": "x"})
        self.assertEqual([e["allow"] for e in log.events], [True, False])


class PipelineToolsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name).resolve() / "p"
        (self.d / "paper").mkdir(parents=True)
        (self.d / "work").mkdir()
        (self.d / "paper" / "t.csv").write_text("tool,AUC\nA,0.91\nB,0.88\n")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_write_candidates_validates_and_appends(self) -> None:
        good = {"file": "t.csv", "sheet": "t.csv", "cell": "B2", "value": "0.91", "system": "A", "metric": "AUC", "row_label": ["A"], "column_header": ["AUC"]}
        bad_schema = {"file": "t.csv", "value": "0.88"}
        bad_file = {**good, "file": "missing.csv"}
        bad_cell = {**good, "cell": "row 2"}
        r = hc.write_candidates(self.d, [good, bad_schema, bad_file, bad_cell], None, {})
        self.assertEqual((r["accepted"], r["rejected"]), (1, 3))
        reasons = " ".join(e["reason"] for e in r["errors"])
        self.assertIn("required", reasons)
        self.assertIn("not in paper/", reasons)
        self.assertIn("A1 address", reasons)
        lines = (self.d / "candidates.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(lines[0])["cell"], "B2")

    def test_write_candidates_from_file(self) -> None:
        good = {"file": "t.csv", "value": "0.88", "system": "B", "metric": "AUC", "row_label": ["B"], "column_header": ["AUC"]}
        (self.d / "work" / "rows.jsonl").write_text(json.dumps(good) + "\nnot json\n")
        r = hc.write_candidates(self.d, None, "work/rows.jsonl", {})
        self.assertEqual((r["accepted"], r["rejected"]), (1, 1))
        self.assertIn("error", hc.write_candidates(self.d, None, "../outside.jsonl", {}))

    def test_check_value_finds_sheet_cell(self) -> None:
        r = hc.check_value(self.d, "t.csv", "0.91", None, {})
        self.assertTrue(r["found"])
        self.assertEqual(r["hits"][0]["cell"], "B2")
        self.assertFalse(hc.check_value(self.d, "t.csv", "0.77", None, {})["found"])

    def test_render_page_refuses_non_pdf(self) -> None:
        data, note = hc.render_page(self.d, "t.csv", 1)
        self.assertIsNone(data)
        self.assertIn("not a PDF", note)


if __name__ == "__main__":
    unittest.main()


class AdkShellSandboxTest(unittest.TestCase):
    """run_command in the ADK harness runs under sandbox-exec: no network, no reads outside the folder."""

    def test_network_and_outside_reads_fail(self) -> None:
        import shutil

        if not shutil.which("sandbox-exec"):
            self.skipTest("sandbox-exec is macOS only")
        from model_extract.adk_harness import PaperTools

        with tempfile.TemporaryDirectory() as root:
            root_p = Path(root).resolve()
            d = root_p / "sealed" / "p"
            (d / "paper").mkdir(parents=True)
            (d / "paper" / "a.txt").write_text("inside")
            (root_p / "outside.txt").write_text("outside")
            t = PaperTools(d, root_p)
            self.assertEqual(t.run_command("cat paper/a.txt")["stdout"].strip(), "inside")
            self.assertNotEqual(t.run_command(f"cat {root_p}/outside.txt")["exit_code"], 0)
            net = t.run_command("python3 -c \"import socket; socket.create_connection(('1.1.1.1', 80), timeout=3)\"")
            self.assertNotEqual(net["exit_code"], 0)
