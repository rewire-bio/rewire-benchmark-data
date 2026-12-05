"""Agentic harness: a tool-using agent decides how to read each paper and submits answers.

The agent gets tools to list the paper's inputs, read a page's text layer, a markup table or a
range of sheet rows, render a page as an image at a chosen resolution, and run a small
calculation. It submits one answer per input unit in the same schemas as the fixed-step arm.
Submissions then go through the same value check, conversion and scoring.

The tool layer (`PaperTools`) is shared by the ADK and LangGraph harnesses so the two differ only
in the agent loop.
"""
from __future__ import annotations

import ast
import hashlib
import json
import math
import operator
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from . import prompts
from .inputs import Unit

AGENT_VERSION = "agent-v1"
RENDER_DPI_DEFAULT = 150
RENDER_DPI_MAX = 220

AGENT_INSTRUCTION = f"""\
You extract reported results from one scientific paper's archived files, using tools.

{prompts._RESULT_RULES}
Work like this:
1. Call list_inputs to see the paper's input units. Each unit is one of: a group of PDF pages,
   one markup table, a chunk of running text, or one spreadsheet sheet.
2. For each unit that may hold results, read it (read_unit for text, markup and sheets;
   read_sheet_rows for more rows of a long sheet; render_page to see a PDF page as an image,
   at higher dpi when the table is dense). Use calculate only to check your reading, never to
   produce a value.
3. Submit each unit's answer once with submit_table_answer (PDF pages, markup tables, running
   text) or submit_sheet_answer (sheets). A second submission for the same unit replaces the
   first. Skip units with no results.
4. When every unit is done, reply with the single word DONE.

submit_table_answer takes JSON in this shape:
{json.dumps(prompts.TABLE_SCHEMA)}
How to fill it: {prompts.TABLE_SYSTEM_PROMPT.split('How to answer:', 1)[1]}
submit_sheet_answer takes JSON in this shape:
{json.dumps(prompts.GRID_SCHEMA)}
How to fill it: {prompts.GRID_SYSTEM_PROMPT.split('How to answer, per block of results in the sheet (most sheets have one block; a sheet with', 1)[1]}
The program checks every value you submit against the text of the page or table you name and
drops values it cannot find, so copy values exactly and give the right page number.
"""

_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos, ast.Mod: operator.mod,
}
_FUNCS = {"sqrt": math.sqrt, "log": math.log, "log10": math.log10, "exp": math.exp, "abs": abs,
          "round": round, "min": min, "max": max, "sum": sum, "mean": lambda xs: sum(xs) / len(xs)}


def _safe_eval(node: ast.AST) -> Any:
    if isinstance(node, ast.Expression):
        return _safe_eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_safe_eval(e) for e in node.elts]
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_safe_eval(node.left), _safe_eval(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_safe_eval(node.operand))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS:
        return _FUNCS[node.func.id](*[_safe_eval(a) for a in node.args])
    raise ValueError("only arithmetic and sqrt, log, log10, exp, abs, round, min, max, sum, mean are allowed")


class PaperTools:
    def __init__(self, units: list[Unit], scratch: Path):
        self.units = {u.unit_id: u for u in units}
        self.scratch = scratch
        self.submissions: dict[str, dict[str, Any]] = {}
        self.pending_images: list[bytes] = []
        self.tool_calls: dict[str, int] = {}
        self.errors: list[str] = []

    def _count(self, name: str) -> None:
        self.tool_calls[name] = self.tool_calls.get(name, 0) + 1

    def list_inputs(self) -> dict:
        """List the paper's input units: id, kind, file, pages or sheet, and size."""
        self._count("list_inputs")
        out = []
        for u in self.units.values():
            row = {"unit_id": u.unit_id, "kind": u.kind, "file": u.file, "chars": len(u.text)}
            if u.images:
                row["pages"] = [int(p) for p in u.check_texts]
                row["kind"] = "pdf_pages"
            elif u.kind == "grid":
                row["sheet"] = u.sheet
                row["kind"] = "sheet"
            elif "/prose" in u.unit_id:
                row["kind"] = "running_text"
            else:
                row["kind"] = "markup_table"
            out.append(row)
        return {"units": out}

    def read_unit(self, unit_id: str) -> dict:
        """Return a unit's text: the PDF pages' text layer, a table's markup, running text, or a sheet (long sheets are cut; use read_sheet_rows)."""
        self._count("read_unit")
        u = self.units.get(unit_id)
        if u is None:
            return {"error": f"no unit {unit_id}"}
        return {"unit_id": unit_id, "text": u.text}

    def read_sheet_rows(self, unit_id: str, first_row: int, last_row: int) -> dict:
        """Return rows first_row to last_row (at most 200) of a sheet unit, as '<row>: <A1>=<value> | ...' lines."""
        self._count("read_sheet_rows")
        u = self.units.get(unit_id)
        if u is None or u.kind != "grid":
            return {"error": f"no sheet unit {unit_id}"}
        last_row = min(int(last_row), int(first_row) + 199)
        by_row: dict[int, list[str]] = {}
        for addr, v in u.cells.items():
            r = int("".join(ch for ch in addr if ch.isdigit()))
            if int(first_row) <= r <= last_row:
                by_row.setdefault(r, []).append(f"{addr}={v[:80]}")
        return {"rows": "\n".join(f"{r}: " + " | ".join(by_row[r]) for r in sorted(by_row))}

    def render_page(self, unit_id: str, page: int, dpi: int = RENDER_DPI_DEFAULT) -> dict:
        """Render one PDF page of a unit as an image (dpi 72 to 220). The image is shown to you on your next turn."""
        self._count("render_page")
        u = self.units.get(unit_id)
        if u is None or str(page) not in u.check_texts or not u.images:
            return {"error": f"page {page} is not in unit {unit_id}"}
        raw = u.pdf
        if not raw:
            return {"error": "no PDF bytes for this unit"}
        dpi = max(72, min(RENDER_DPI_MAX, int(dpi)))
        work = Path(tempfile.mkdtemp(prefix="mx-agent-", dir=self.scratch))
        try:
            pdf = work / "in.pdf"
            pdf.write_bytes(raw)
            prefix = work / "p"
            subprocess.run(["pdftoppm", "-r", str(dpi), "-jpeg", "-jpegopt", "quality=80", "-f", str(page), "-l", str(page), "-singlefile", str(pdf), str(prefix)], check=True)
            self.pending_images.append(prefix.with_suffix(".jpg").read_bytes())
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return {"ok": f"page {page} rendered at {dpi} dpi; the image follows"}

    def calculate(self, expression: str) -> dict:
        """Evaluate an arithmetic expression (numbers, + - * / ** %, sqrt, log, log10, exp, abs, round, min, max, sum, mean of a list)."""
        self._count("calculate")
        try:
            return {"result": _safe_eval(ast.parse(expression, mode="eval"))}
        except Exception as exc:
            return {"error": str(exc)[:200]}

    def _submit(self, unit_id: str, answer_json: str, kind: str) -> dict:
        u = self.units.get(unit_id)
        if u is None:
            return {"error": f"no unit {unit_id}"}
        if (u.kind == "grid") != (kind == "grid"):
            return {"error": "use submit_sheet_answer for sheets and submit_table_answer for everything else"}
        try:
            ans = json.loads(answer_json) if isinstance(answer_json, str) else answer_json
        except json.JSONDecodeError as exc:
            self.errors.append(f"invalid_json:{unit_id}")
            return {"error": f"answer is not valid JSON: {exc}"}
        if not isinstance(ans, dict):
            return {"error": "answer must be a JSON object"}
        from .expand import expand_and_check

        kept, drops, returned = expand_and_check(u, ans)
        self.submissions[unit_id] = ans
        return {"accepted": len(kept), "rejected": returned - len(kept)}

    def submit_table_answer(self, unit_id: str, answer_json: str) -> dict:
        """Submit the results for one PDF page group, markup table or running-text unit, as JSON in the table answer shape."""
        self._count("submit_table_answer")
        return self._submit(unit_id, answer_json, "table")

    def submit_sheet_answer(self, unit_id: str, answer_json: str) -> dict:
        """Submit the layout of results in one sheet unit, as JSON in the sheet answer shape."""
        self._count("submit_sheet_answer")
        return self._submit(unit_id, answer_json, "grid")

    def tool_functions(self) -> list:
        return [self.list_inputs, self.read_unit, self.read_sheet_rows, self.render_page, self.calculate,
                self.submit_table_answer, self.submit_sheet_answer]


def replay_key(harness: str, model: str, raw: bytes) -> str:
    h = hashlib.sha256()
    h.update(json.dumps({"harness": harness, "model": model, "agent": AGENT_VERSION,
                         "prompt": prompts.PROMPT_VERSION, "instruction": AGENT_INSTRUCTION}, sort_keys=True).encode())
    h.update(raw)
    return h.hexdigest()


def load_replay(store: Path, key: str) -> dict | None:
    p = store / "agent-answers" / f"{key}.json"
    return json.loads(p.read_text()) if p.is_file() else None


def save_replay(store: Path, key: str, doc: dict) -> None:
    d = store / "agent-answers"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{key}.json").write_text(json.dumps(doc))
