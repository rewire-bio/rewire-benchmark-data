"""The agent's tools over a paper's normalised store (kb/pipeline/structure).

Every step that reads a paper uses these, so every step finds content the same way and cites it the
same way: a reference (`t3`, `t3!r4c2`, `p12`) that the store turns into a standard address.

    tables   the paper's tables: reference, label, caption, size, how each was read
    table    one table as a numbered grid, so a cell can be named by row and column
    where    the cells of a table that print some text
    cell     one cell with its caption, the headings above it and the labels beside it
    find     passages of prose that hold some words
    view     the picture of a PDF table or cell, for a reader that wants to see it as printed
    cite     check a reference and a quote: the quote must be printed at the reference

`StoreTools` holds the logic and returns text; `sdk_tools` wraps it for the Claude Agent SDK.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kb.pipeline.structure import pdf, store

ROWS_SHOWN = 60
CELL_CHARS = 40


class StoreTools:
    def __init__(
        self,
        index: store.Index,
        read: Callable[[str], bytes | None] | None = None,
        moved: dict[str, dict[str, str]] | None = None,
    ):
        self.index, self.read, self.moved = index, read or (lambda sha: None), moved or {}
        self.cited: list[dict] = []

    def tables(self, query: str = "") -> str:
        found = self.index.tables(query)
        lines = [f"{t['id']} | {t['label'] or '(no label)'} | {t['rows']}x{t['cols']} | read from {t['read_by']} | "
                 f"{t['caption'][:160]}" for t in found]  # fmt: skip
        return "\n".join(lines) or ("No table matches." if query else "This paper has no tables in its store.")

    def table(self, ref: str, start: int = 1, rows: int = ROWS_SHOWN) -> str:
        meta = next((t for t in self.index.tables() if t["id"] == ref), None)
        if meta is None:
            return f"No table {ref}. Call tables to list them."
        last = min(meta["rows"], start + rows - 1)
        grid = [[""] * meta["cols"] for _ in range(max(0, last - start + 1))]
        for c in self.index.cells(ref):
            for i in range(c["row_span"]):
                for j in range(c["col_span"]):
                    if start <= c["row"] + i <= last and c["col"] + j <= meta["cols"]:
                        grid[c["row"] + i - start][c["col"] + j - 1] = c["text"][:CELL_CHARS]
        head = [
            f"{ref} {meta['label']}: {meta['caption']}"[:400],
            "row | " + " | ".join(f"c{k}" for k in range(1, meta["cols"] + 1)),
        ]
        body = [f"r{start + n} | " + " | ".join(row) for n, row in enumerate(grid)]
        more = (
            [f"Rows {start} to {last} of {meta['rows']}. Call table with start {last + 1} for more."]
            if last < meta["rows"]
            else []
        )
        return "\n".join([*head, *body, *more])

    def where(self, ref: str, text: str) -> str:
        want = pdf.squash(text).lower()
        hits = [c for c in self.index.cells(ref) if want and want in pdf.squash(c["text"]).lower()]
        return (
            "\n".join(f"{ref}!r{c['row']}c{c['col']} | {c['text']}" for c in hits[:40])
            or f"No cell of {ref} prints {text}."
        )

    def cell(self, ref: str) -> str:
        found = store.REF.fullmatch(ref.strip())
        if not found or not found.group("row"):
            return f"{ref} is not a cell. A cell is written like t3!r4c2."
        try:
            seen = self.index.context(found.group("table"), int(found.group("row")), int(found.group("col")))
        except KeyError as error:
            return str(error.args[0])
        return "\n".join([
            f"{ref} prints: {seen['text']}",
            f"table: {seen['table']} {seen['caption']}"[:400],
            "headings above: " + " > ".join(seen["columns"]),
            "labels in its row: " + " > ".join(seen["rows"]),
            *([f"footnotes: {seen['footnotes']}"[:400]] if seen["footnotes"] else []),
        ])  # fmt: skip

    def find(self, query: str) -> str:
        hits = self.index.find(query, 8)
        return (
            "\n".join(f"{h['id']} | {h['section']} | {h['text'][:300]}" for h in hits)
            or "No passage holds all of those words."
        )

    def view(self, ref: str) -> bytes | str:
        """The PNG of a PDF table or cell with some margin, or why there is none."""
        try:
            address = self.index.address(ref)
        except KeyError as error:
            return str(error.args[0])
        found = pdf.RECT.fullmatch(address.value) if address.kind == "pdf-rect" else None
        address, data = store.readers.fetched(address, self.read, self.moved)
        if not found or data is None:
            return f"{ref} is not in a PDF that is held; read it with table or cell."
        top, high = float(found.group(3)), float(found.group(5))
        return pdf.png(store.readers.member_of(address, data), int(found.group(1)), 200, (top - 30, top + high + 30))

    def cite(self, ref: str, quote: str) -> str:
        """Record a citation when the quote is printed at the reference; say why not otherwise."""
        try:
            address = self.index.address(ref)
        except KeyError as error:
            return str(error.args[0])
        printed = address.exact
        if not printed and store.REF.fullmatch(ref.strip()).group("row") is None and ref.strip().startswith("t"):
            meta = next(t for t in self.index.tables() if t["id"] == ref.strip())
            printed = " ".join([meta["label"], meta["caption"], meta["footnotes"]])
        if not quote.strip() or pdf.squash(quote).lower() not in pdf.squash(printed).lower():
            return f"Not accepted: {ref} does not print that quote. It prints: {printed[:300]}"
        self.cited.append({"ref": ref.strip(), "quote": quote, "address": address})
        return f"Accepted: {ref}."


def sdk_tools(tools: StoreTools) -> list[Any]:
    import base64

    from claude_agent_sdk import tool

    def text(value: str) -> dict:
        return {"content": [{"type": "text", "text": value}]}

    @tool(
        "tables",
        "The paper's tables: reference, label, size, how it was read, caption. Optional query words.",
        {"query": str},
    )
    async def tables(args: dict) -> dict:
        return text(tools.tables(str(args.get("query") or "")))

    @tool(
        "table",
        "One table as a grid with numbered rows (r) and columns (c). Optional start row.",
        {"ref": str, "start": int},
    )
    async def table(args: dict) -> dict:
        return text(tools.table(str(args.get("ref", "")), int(args.get("start") or 1)))

    @tool("where", "The cells of a table that print some text, as references like t3!r4c2.", {"ref": str, "text": str})
    async def where(args: dict) -> dict:
        return text(tools.where(str(args.get("ref", "")), str(args.get("text", ""))))

    @tool("cell", "One cell (t3!r4c2) with its caption, the headings above it and the labels in its row.", {"ref": str})
    async def cell(args: dict) -> dict:
        return text(tools.cell(str(args.get("ref", ""))))

    @tool(
        "find",
        "Passages of the paper's prose that hold every word of the query, as references like p12.",
        {"query": str},
    )
    async def find(args: dict) -> dict:
        return text(tools.find(str(args.get("query", ""))))

    @tool("view", "The picture of a PDF table (t3) or cell (t3!r4c2) as printed.", {"ref": str})
    async def view(args: dict) -> dict:
        shown = tools.view(str(args.get("ref", "")))
        if isinstance(shown, str):
            return text(shown)
        return {"content": [{"type": "image", "data": base64.b64encode(shown).decode(), "mimeType": "image/png"}]}

    @tool(
        "cite",
        "Cite a reference (t3, t3!r4c2, p12) with the exact words it prints that support your answer.",
        {"ref": str, "quote": str},
    )
    async def cite(args: dict) -> dict:
        return text(tools.cite(str(args.get("ref", "")), str(args.get("quote", ""))))

    return [tables, table, where, cell, find, view, cite]
