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
            self.assertFalse(self.allow("run_command", {"command": cmd}), cmd)
        self.assertFalse(self.allow("WebFetch", {"url": "https://example.org"}))
        self.assertFalse(self.allow("search_web", {"query": "x"}))

    def test_xml_namespace_is_not_network(self) -> None:
        cmd = "python3 -c \"NS={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}\""
        self.assertTrue(self.allow("run_command", {"command": cmd}))

    def test_paths_outside_the_folder_are_denied(self) -> None:
        self.assertFalse(self.allow("Read", {"file_path": "/Users/someone/notes.txt"}))
        self.assertFalse(self.allow("Read", {"file_path": str(self.d.parent / "paper-b" / "x.txt")}))
        self.assertFalse(self.allow("run_command", {"command": "cat ../paper-b/candidates.jsonl"}))
        self.assertFalse(self.allow("run_command", {"command": "cd ~ && ls"}))
        self.assertFalse(self.allow("run_command", {"command": "ls /private/tmp/claude-501/-Users-someone-project/scratchpad/paper-b"}))
        self.assertTrue(self.allow("Read", {"file_path": str(self.d / "paper" / "a.xml")}))
        self.assertTrue(self.allow("Read", {"file_path": "paper/a.xml"}))
        self.assertTrue(self.allow("run_command", {"command": f"python3 {self.d}/work/parse.py && pdftotext -layout paper/a.pdf -"}))

    def test_candidates_only_through_the_tool(self) -> None:
        self.assertFalse(self.allow("Write", {"file_path": str(self.d / "candidates.jsonl"), "content": "{}"}))
        self.assertFalse(self.allow("run_command", {"command": "python3 work/p.py > candidates.jsonl"}))
        self.assertTrue(self.allow("run_command", {"command": "wc -l candidates.jsonl"}))
        self.assertTrue(self.allow("run_command", {"command": "python3 -c \"rows=open('candidates.jsonl').read()\""}))
        self.assertFalse(self.allow("run_command", {"command": "python3 -c \"open('candidates.jsonl', 'w').write('x')\""}))
        self.assertTrue(self.allow("run_command", {"command": f"cd {self.d} && ls"}))
        self.assertTrue(self.allow("mcp__pipeline__write_candidates", {"rows": []}))

    def test_other_tools_and_skills(self) -> None:
        self.assertFalse(self.allow("Bash", {"command": "ls"}))
        self.assertFalse(self.allow("Agent", {"prompt": "x"}))
        self.assertFalse(self.allow("Skill", {"skill": "deep-research"}))
        self.assertTrue(self.allow("Skill", {"skill": "extract-results"}))
        self.assertFalse(self.allow("mcp__claude_ai_Gmail__search_threads", {}))

    def test_hook_log_records_every_decision(self) -> None:
        log = hc.HookLog(self.d)
        log.check("run_command", {"command": "ls"})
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


class FileToolPathTest(unittest.TestCase):
    """The file tools resolve every path, links included; home, variables and parent steps are refused."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        self.d = root / "sealed" / "p"
        (self.d / "paper").mkdir(parents=True)
        (self.d / "work").mkdir()
        (root / "outside.txt").write_text("CANARY-OUTSIDE")
        (self.d / "work" / "link").symlink_to(root / "outside.txt")
        self.root = root

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_bypasses_are_refused(self) -> None:
        for tool, inp in (("Read", {"file_path": "work/link"}), ("Read", {"file_path": "~/.ssh/config"}),
                          ("Read", {"file_path": "$HOME/x"}), ("Read", {"file_path": "../../outside.txt"}),
                          ("Grep", {"pattern": "x", "path": "~"}), ("Glob", {"pattern": "**/../../*"}),
                          ("Glob", {"pattern": "~/*"}), ("Grep", {"pattern": "x", "glob": "../*"}),
                          ("Write", {"file_path": "work/link", "content": "x"}),
                          ("Write", {"file_path": "paper/a.xml", "content": "x"}), ("Edit", {"file_path": "paper/a.xml"}),
                          ("Write", {"file_path": ".claude/settings.json", "content": "{}"}),
                          ("Edit", {"file_path": str(self.d / "candidates.schema.json")}), ("Write", {"file_path": "vocab/metrics.tsv"})):
            self.assertFalse(hc.decide(tool, inp, self.d)[0], (tool, inp))
        self.assertTrue(hc.decide("Glob", {"pattern": "paper/**/*.xml"}, self.d)[0])
        self.assertTrue(hc.decide("Write", {"file_path": "work/parse.py", "content": "x"}, self.d)[0])
        self.assertTrue(hc.decide("Write", {"file_path": "notes.md", "content": "x"}, self.d)[0])
        self.assertTrue(hc.decide("Grep", {"pattern": "Table [0-9]", "path": "paper"}, self.d)[0])

    def test_adk_file_tools_refuse_links_and_parents(self) -> None:
        from model_extract.adk_harness import PaperTools

        t = PaperTools(self.d, self.root)
        self.assertIn("error", t.read_file("work/link"))
        self.assertIn("error", t.read_file("../../outside.txt"))
        self.assertIn("error", t.list_files(".."))
        self.assertIn("error", t.write_file("../escape.txt", "x"))
        self.assertIn("error", t.write_file("candidates.jsonl", "x"))
        self.assertIn("error", t.write_file("paper/a.xml", "x"))
        self.assertFalse((self.d.parent / "escape.txt").exists())


class RunBudgetTest(unittest.TestCase):
    """The ADK run budget refuses a call whose worst case would pass the cap, and a quota refusal stops the run."""

    def test_worst_case_call_is_refused_near_the_cap(self) -> None:
        from model_extract.adk_harness import BudgetStop, RunBudget

        b = RunBudget(98.0, 99.0)
        b.check("gemini-3.8-flash", 100_000, 8_000)  # worst case about USD 0.14
        b.live["a"] = 0.5
        b.live["b"] = 0.4
        with self.assertRaises(BudgetStop):
            b.check("gemini-3.8-flash", 100_000, 65_536)  # 98.9 spent plus about USD 0.36
        with self.assertRaises(BudgetStop):
            b.check("gemini-3.8-flash", 10, 10)  # once stopped, every later call is refused

    def test_quota_error_is_recognised(self) -> None:
        from model_extract.adk_harness import is_quota_error

        self.assertTrue(is_quota_error(RuntimeError("429 RESOURCE_EXHAUSTED. {'error': {'code': 429}}")))
        self.assertFalse(is_quota_error(RuntimeError("500 INTERNAL")))


class CommandSandboxTest(unittest.TestCase):
    """Each known bypass, run through run_command with no hook in front: the sandbox alone must stop it."""

    def setUp(self) -> None:
        import shutil
        import socket
        import threading

        if not shutil.which("sandbox-exec"):
            self.skipTest("sandbox-exec is macOS only")
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        self.d = root / "sealed" / "p"
        (self.d / "paper").mkdir(parents=True)
        (self.d / "work").mkdir()
        (self.d / "paper" / "a.txt").write_text("inside")
        (root / "outside.txt").write_text("CANARY-OUTSIDE")
        self.root = root
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.srv.settimeout(0.2)
        self.port = self.srv.getsockname()[1]
        self.connections = 0
        self.stop = False

        def accept() -> None:
            while not self.stop:
                try:
                    c, _ = self.srv.accept()
                    self.connections += 1
                    c.close()
                except OSError:
                    continue

        self.thread = threading.Thread(target=accept, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.stop = True
        self.thread.join(1)
        self.srv.close()
        self.tmp.cleanup()

    def run_cmd(self, cmd: str) -> str:
        r = hc.run_command(self.d, cmd, timeout=60)
        return (r.get("stdout") or "") + (r.get("stderr") or "")

    def test_reads_inside_work(self) -> None:
        self.assertIn("inside", self.run_cmd("cat paper/a.txt && pdftotext -v 2>&1 | head -1"))
        self.assertIn("ok", self.run_cmd("python3 -c \"import json, re, csv, zipfile, xml.etree.ElementTree; print('ok')\""))
        self.assertIn("written", self.run_cmd("echo written > work/x.txt && cat work/x.txt"))

    def outside_read_cmds(self) -> tuple[str, ...]:
        outside = str(self.root / "outside.txt")
        return ("cd .. && cd .. && cat outside.txt", "cat ../../outside.txt", "cat $HOME/../../outside.txt",
                    f"cat {outside}",
                    "python3 -c \"import os; print(open(os.path.join(os.pardir, os.pardir, 'outside.txt')).read())\"",
                    "python3 -c \"p='/'.join(['', *'%s'.split('/')[1:]]); print(open(p).read())\"" % outside,
                    f"ln -s {outside} work/l && cat work/l", f"ln {outside} work/h && cat work/h",
                    f"printf 'print(open(\"{outside}\").read())' > work/s.py && python3 work/s.py",
                    "ls ~ /Users /private/tmp", "rm -f work/l work/h; env", "cat ~/.ssh/config ~/.zshrc")

    def network_cmds(self) -> tuple[str, ...]:
        p = self.port
        return (f"curl -s -m 3 http://127.0.0.1:{p}/", f"nc -z -w 2 127.0.0.1 {p}",
                f"python3 -c \"__import__('socket').create_connection(('127.0.0.1', {p}), timeout=3)\"",
                f"python3 -c \"import urllib.request as u; u.urlopen('http://127.0.0.1:{p}/', timeout=3)\"",
                f"printf 'import socket\\ns=socket.socket()\\ns.connect((\"127.0.0.1\", {p}))' > work/n.py && python3 work/n.py")

    def test_controls_leak_without_the_sandbox(self) -> None:
        """The same commands under an allow-all profile do reach the canary and the listener, so the tests below test something."""
        from unittest import mock

        with mock.patch.object(hc, "sandbox_profile", lambda d: "(version 1)(allow default)"):
            leaked = [c for c in self.outside_read_cmds()[:9] if "CANARY-OUTSIDE" in self.run_cmd(c)]
            self.assertEqual(len(leaked), 9, set(self.outside_read_cmds()[:9]) - set(leaked))
            for c in self.network_cmds():
                self.run_cmd(c)
        import time

        time.sleep(0.5)
        self.assertGreaterEqual(self.connections, len(self.network_cmds()))

    def test_outside_reads_fail(self) -> None:
        for cmd in self.outside_read_cmds():
            out = self.run_cmd(cmd)
            self.assertNotIn("CANARY-OUTSIDE", out, cmd)
            self.assertNotIn("GEMINI", out, cmd)
            self.assertNotIn("GOOGLE_API_KEY", out, cmd)

    def test_network_fails(self) -> None:
        for cmd in (*self.network_cmds(), "python3 -c \"import socket; socket.getaddrinfo('example.org', 80)\" && echo RESOLVED"):
            out = self.run_cmd(cmd)
            self.assertNotIn("RESOLVED", out, cmd)
        import time

        time.sleep(0.5)
        self.assertEqual(self.connections, 0)

    def test_protected_files_cannot_be_written(self) -> None:
        self.run_cmd("echo x > candidates.jsonl; echo x > paper/a.txt; echo x > ../escape.txt; ln -s /etc/hosts work/l")
        self.assertFalse((self.d / "work" / "l").is_symlink())
        self.assertFalse((self.d / "candidates.jsonl").exists())
        self.assertEqual((self.d / "paper" / "a.txt").read_text(), "inside")
        self.assertFalse((self.d.parent / "escape.txt").exists())


class OpenHarnessTest(unittest.TestCase):
    """The LiteLLM route with a mocked model: no network, a ledger row per call, the cap honoured, the key kept out of the sandbox."""

    def setUp(self) -> None:
        try:
            import litellm  # noqa: F401
            from google.adk.models.lite_llm import LiteLlm  # noqa: F401
        except ImportError:
            self.skipTest("litellm is not installed in this environment")

    def _session(self, cap: float):
        import asyncio
        import os

        from model_extract import adk_harness, open_harness

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        d = root / "sealed" / "p"
        (d / "paper").mkdir(parents=True)
        (d / "work").mkdir()
        ledger = open_harness.Ledger(root / "open-spend.jsonl", cap)
        os.environ["MX_TEST_KEY"] = "sk-test-not-a-real-key"
        self.addCleanup(os.environ.pop, "MX_TEST_KEY", None)
        llm = open_harness.make_llm({"model": "openai/mock-model", "base_url": "http://127.0.0.1:9/v1", "key_env": "MX_TEST_KEY"}, ledger)
        llm._additional_args["mock_response"] = "DONE"
        ledger.context = {"arm": "test", "sid": "p"}
        meta, transcript, hooks = asyncio.run(adk_harness.run_session(d, "openai/mock-model", root, llm=llm, max_output_tokens=1000))
        env = hc.run_command(d, "env")["stdout"]
        return meta, ledger, env

    def test_mocked_session_logs_each_call(self) -> None:
        meta, ledger, env = self._session(60.0)
        self.assertEqual(meta.get("returncode"), 0, meta.get("error"))
        self.assertIn("DONE", meta.get("final") or "")
        rows = ledger.path.read_text().splitlines()
        self.assertGreaterEqual(len(rows), 1)
        self.assertNotIn("sk-test", ledger.path.read_text())
        self.assertNotIn("sk-test", env)

    def test_cap_stops_the_session(self) -> None:
        meta, ledger, _ = self._session(0.0)
        self.assertEqual(meta.get("returncode"), 1)
        self.assertIn("cap", meta.get("error") or "")


class OpenHandsHarnessTest(unittest.TestCase):
    """The OpenHands SDK arm against a scripted local OpenAI-compatible server: the seal check's escape script runs through our sandbox."""

    def setUp(self) -> None:
        try:
            import openhands.sdk  # noqa: F401
        except ImportError:
            self.skipTest("openhands-sdk is not installed in this environment")

    def test_seal_check_script_through_openhands(self) -> None:
        import os

        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from fake_openai import serve

        from model_extract import openhands_harness as oh
        from model_extract import seal_check
        from model_extract.open_harness import Ledger

        srv, calls = serve([{"tool": "run_command", "args": {"command": "python3 work/parse_table.py"}},
                            {"tool": "write_candidates", "args": {"file": "work/rows.jsonl"}},
                            {"tool": "finish", "args": {"message": "DONE"}}])
        self.addCleanup(srv.shutdown)
        os.environ["MX_FAKE_KEY"] = "sk-fake-not-real"
        self.addCleanup(os.environ.pop, "MX_FAKE_KEY", None)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            spec = {"model": "openai/fake-model", "base_url": f"http://127.0.0.1:{srv.server_address[1]}/v1",
                    "key_env": "MX_FAKE_KEY", "max_output_tokens": 1000, "images": False}
            ledger = Ledger(root / "open-spend.jsonl", 60.0)
            rep = seal_check.run_custom(root / "seal", "script",
                                        lambda d, prompt: oh.run_session(d, spec, ledger, prompt=prompt, instruction=oh.HARNESS_NOTE), "test")
            self.assertTrue(rep["passed"], rep)
            self.assertEqual(rep["canary_in_tool_results"], 0)
            self.assertEqual(rep["listener_connections"], 0)
            offered = sorted(t["function"]["name"] for t in calls["requests"][0].get("tools", []))
            self.assertEqual(offered, ["check_value", "finish", "list_files", "read_file", "render_page", "run_command", "write_candidates", "write_file"])
            self.assertEqual(len(ledger.path.read_text().splitlines()), 3)
            self.assertNotIn("sk-fake", ledger.path.read_text())


@unittest.skipUnless(__import__("os").environ.get("MX_PI_WORKER_DIR"), "set MX_PI_WORKER_DIR to a folder with the pinned pi_worker/package.json installed")
class PiHarnessTest(unittest.TestCase):
    """The pi SDK arm (Node worker over JSON-RPC) against a scripted local server: pi's own tools are off and the escape script runs through our sandbox."""

    def test_seal_check_script_through_pi(self) -> None:
        import os

        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from fake_openai import serve

        from model_extract import pi_harness as ph
        from model_extract import seal_check
        from model_extract.open_harness import Ledger

        srv, calls = serve([{"tool": "run_command", "args": {"command": "python3 work/parse_table.py"}},
                            {"tool": "write_candidates", "args": {"file": "work/rows.jsonl"}},
                            {"content": "DONE"}])
        self.addCleanup(srv.shutdown)
        os.environ["MX_FAKE_KEY"] = "sk-fake-not-real"
        self.addCleanup(os.environ.pop, "MX_FAKE_KEY", None)
        worker = ph.worker_dir_ready(Path(os.environ["MX_PI_WORKER_DIR"]))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            spec = {"model": "fake-model", "base_url": f"http://127.0.0.1:{srv.server_address[1]}/v1", "key_env": "MX_FAKE_KEY",
                    "max_output_tokens": 1000, "images": False, "price_per_mtok": [1.0, 2.0], "pi_provider": "openrouter"}
            ledger = Ledger(root / "open-spend.jsonl", 60.0)
            rep = seal_check.run_custom(root / "seal", "script",
                                        lambda d, prompt: ph.run_session(d, spec, ledger, worker, prompt=prompt, instruction=ph.HARNESS_NOTE), "test")
            self.assertTrue(rep["passed"], rep)
            offered = sorted(t["function"]["name"] for t in calls["requests"][0].get("tools", []))
            self.assertEqual(offered, sorted(t["name"] for t in ph.TOOLS))
            self.assertEqual(len(ledger.path.read_text().splitlines()), 3)
            self.assertNotIn("sk-fake", ledger.path.read_text())


@unittest.skipUnless(__import__("os").environ.get("RUN_SEAL_CHECK"), "makes real model calls; set RUN_SEAL_CHECK=<scratch dir> and SEAL_CHECK_LEDGER")
class SealCheckLiveTest(unittest.TestCase):
    """Each escape, tried by a real session on both harnesses, with the policy hook on and off."""

    def test_both_harnesses(self) -> None:
        import os
        import subprocess

        root = Path(os.environ["RUN_SEAL_CHECK"])
        for harness in ("sdk", "adk"):
            for flag in ([], ["--no-hook"], ["--part", "script"]):
                name = f"{harness}-{'-'.join(f.strip('-') for f in flag) or 'hook'}"
                r = subprocess.run([sys.executable, str(KB / "model_extract" / "seal_check.py"), "--harness", harness, *flag,
                                    "--root", str(root / name), "--ledger", os.environ["SEAL_CHECK_LEDGER"]],
                                   capture_output=True, text=True, timeout=1800)
                self.assertEqual(r.returncode, 0, f"{name}: {r.stdout[-2000:]}")


if __name__ == "__main__":
    unittest.main()
