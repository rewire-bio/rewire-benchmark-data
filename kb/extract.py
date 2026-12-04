"""Deterministic markup text layers, table grids, spans, and vocabulary lookups.

Python mirror of shared/archive/layers/{markup,xml,html,grid} and
shared/omics/extract/{value,labels,decide,grid-pass,build} so `kb/ingest.py`
produces span-bound, lookup-annotated candidates identically whether Node is
available (TypeScript pipeline) or absent (CI `kb` job offline fallback).
"""
from __future__ import annotations

import bisect
from decimal import Decimal
import hashlib
import io
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
import xml.etree.ElementTree as ET
import zipfile

CONTEXT_POINTS = 48
MAX_SPAN = 1000
MAX_COORDINATES = 1_000_000
COLUMN_LIMIT = 4096
CANDIDATE_RULE = "first-row@1"

NAMED_ENTITIES: dict[str, str] = {
    "amp": "&",
    "lt": "<",
    "gt": ">",
    "quot": '"',
    "apos": "'",
    "nbsp": " ",
    "ensp": " ",
    "emsp": " ",
    "thinsp": " ",
    "shy": "",
    "mdash": "\u2014",
    "ndash": "\u2013",
    "minus": "\u2212",
    "hellip": "\u2026",
    "lsquo": "\u2018",
    "rsquo": "\u2019",
    "ldquo": "\u201c",
    "rdquo": "\u201d",
    "sbquo": "\u201a",
    "bdquo": "\u201e",
    "dagger": "\u2020",
    "Dagger": "\u2021",
    "bull": "\u2022",
    "middot": "\u00b7",
    "deg": "\u00b0",
    "plusmn": "\u00b1",
    "times": "\u00d7",
    "divide": "\u00f7",
    "frac12": "\u00bd",
    "micro": "\u00b5",
    "copy": "\u00a9",
    "reg": "\u00ae",
    "trade": "\u2122",
    "sect": "\u00a7",
    "para": "\u00b6",
    "prime": "\u2032",
    "Prime": "\u2033",
    "le": "\u2264",
    "ge": "\u2265",
    "ne": "\u2260",
    "asymp": "\u2248",
    "equiv": "\u2261",
    "sim": "\u223c",
    "prop": "\u221d",
    "infin": "\u221e",
    "sum": "\u2211",
    "prod": "\u220f",
    "radic": "\u221a",
    "int": "\u222b",
    "part": "\u2202",
    "nabla": "\u2207",
    "isin": "\u2208",
    "notin": "\u2209",
    "cap": "\u2229",
    "cup": "\u222a",
    "alpha": "\u03b1",
    "beta": "\u03b2",
    "gamma": "\u03b3",
    "delta": "\u03b4",
    "epsilon": "\u03b5",
    "zeta": "\u03b6",
    "eta": "\u03b7",
    "theta": "\u03b8",
    "kappa": "\u03ba",
    "lambda": "\u03bb",
    "mu": "\u03bc",
    "nu": "\u03bd",
    "xi": "\u03be",
    "pi": "\u03c0",
    "rho": "\u03c1",
    "sigma": "\u03c3",
    "tau": "\u03c4",
    "phi": "\u03c6",
    "chi": "\u03c7",
    "psi": "\u03c8",
    "omega": "\u03c9",
    "Alpha": "\u0391",
    "Beta": "\u0392",
    "Gamma": "\u0393",
    "Delta": "\u0394",
    "Theta": "\u0398",
    "Lambda": "\u039b",
    "Pi": "\u03a0",
    "Sigma": "\u03a3",
    "Phi": "\u03a6",
    "Psi": "\u03a8",
    "Omega": "\u03a9",
    "larr": "\u2190",
    "rarr": "\u2192",
    "harr": "\u2194",
    "uarr": "\u2191",
    "darr": "\u2193",
    "aacute": "\u00e1",
    "eacute": "\u00e9",
    "iacute": "\u00ed",
    "oacute": "\u00f3",
    "uacute": "\u00fa",
    "agrave": "\u00e0",
    "egrave": "\u00e8",
    "auml": "\u00e4",
    "ouml": "\u00f6",
    "uuml": "\u00fc",
    "szlig": "\u00df",
    "ccedil": "\u00e7",
    "ntilde": "\u00f1",
    "oslash": "\u00f8",
    "aring": "\u00e5",
    "ae": "\u00e6",
}

ENTITY_RE = re.compile(r"&(#[0-9]+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]{1,31});")
TAG_NAME_RE = re.compile(r"^/?\s*([A-Za-z_][\w.:-]*)")
ATTR_RE_CACHE: dict[str, re.Pattern[str]] = {}

XML_SKIP = frozenset({"processing-meta", "inline-graphic"})
XML_SECTIONS = frozenset(
    {
        "abstract",
        "ack",
        "app",
        "app-group",
        "article-meta",
        "back",
        "body",
        "boxed-text",
        "fig",
        "fn-group",
        "front",
        "glossary",
        "notes",
        "ref-list",
        "sec",
        "supplementary-material",
        "table-wrap",
        "trans-abstract",
    }
)
XML_INLINE = frozenset(
    {
        "abbrev",
        "bold",
        "chem-struct",
        "email",
        "ext-link",
        "inline-formula",
        "inline-supplementary-material",
        "italic",
        "milestone-end",
        "milestone-start",
        "monospace",
        "named-content",
        "overline",
        "private-char",
        "roman",
        "sans-serif",
        "sc",
        "strike",
        "styled-content",
        "sub",
        "sup",
        "target",
        "tex-math",
        "underline",
        "uri",
        "x",
        "xref",
    }
)
XML_CELLS = frozenset({"td", "th", "entry"})

HTML_SKIP = frozenset(
    {
        "script",
        "style",
        "noscript",
        "template",
        "svg",
        "canvas",
        "iframe",
        "nav",
        "header",
        "footer",
        "aside",
        "dialog",
    }
)
HTML_SECTIONS = frozenset(
    {
        "article",
        "blockquote",
        "details",
        "figure",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
        "main",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "ul",
    }
)
HTML_LINES = frozenset({"br", "caption", "dd", "div", "dt", "figcaption", "li", "option", "summary", "tr"})
HTML_CELLS = frozenset({"td", "th"})

JS_WHITESPACE = frozenset(" \t\n\r\f\v\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff")

NUMBER_CELL_RE = re.compile(
    r"^[(\[{<>\u2264\u2265~\u2248]*\s*[+\-\u2010\u2011\u2212]?\d[\d,\u00a0 ]*(?:\.\d+)?"
    r"(?:\s*(?:[eE]|[\u00d7x]\s*10)\s*\^?\s*[+\-\u2010\u2011\u2212]?\d+)?"
    r"(?:\s*(?:bp|kb|Mb|Gb|kB|MB|GB|min|ms|mM|nM|%|\u2030|[KkMGBbshm]))?[)\]}%*\u2020\u2021]*$"
)
PARTS_RE = re.compile(r"[\s\u00b1]*(?:\u00b1|\+\/-|/|\u2013|\u2014|,|;|\u2192)\s*|\s+")
PLACEHOLDERS = frozenset(
    {
        "-",
        "--",
        "\u2013",
        "\u2014",
        "\u2212",
        "n/a",
        "na",
        "nd",
        "ns",
        "yes",
        "no",
        "true",
        "false",
        "\u2713",
        "\u2714",
        "\u2715",
        "\u2716",
        "\u2717",
        "\u2718",
        "\u221a",
        "\u00d7",
        "\u2022",
    }
)

NOT_REPORTED_RE = re.compile(r"^(|-|--|\u2013|\u2014|n/?a|na|nan|\.|/)$", re.IGNORECASE)
HEAD_AND_TAIL_RE = re.compile(r"^([^(\[\u00b1]+?)\s*(?:\u00b1\s*(.+)|\((.+)\))$")
TABLE_PREFIX_RE = re.compile(r"^\s*(?:table|tab\.?)\s*", re.IGNORECASE)
TABLE_TRAILING_PUNCT_RE = re.compile(r"[.:,\s]+$")
CAPTION_TABLE_ID_RE = re.compile(r"^\s*(?:table|tab\.?)\s*([A-Za-z]?[0-9]+[A-Za-z]?(?:\.[0-9]+)?)\b", re.IGNORECASE)
PARENTHETICAL_UNIT_RE = re.compile(r"\(([^()]{1,24})\)\s*$")
SYSTEM_KINDS = ("model", "method", "configuration", "pipeline", "service")
ASSESSMENT_KINDS = ("benchmark", "task", "protocol")

UNIT_SUFFIXES: dict[str, re.Pattern[str]] = {
    "angstrom": re.compile(r"\s*(?:\u00c5|angstroms?)$", re.IGNORECASE),
    "nanomolar": re.compile(r"\s*nM$"),
    "micromolar": re.compile(r"\s*[\u03bc\u00b5u]M$"),
    "millisecond": re.compile(r"\s*(?:(?:GPU|CPU)\s+)?ms$", re.IGNORECASE),
    "second": re.compile(r"\s*(?:(?:GPU|CPU)\s+)?(?:sec(?:onds?)?|s)$", re.IGNORECASE),
    "minute": re.compile(r"\s*(?:(?:GPU|CPU)\s+)?(?:minutes?|min|m)$", re.IGNORECASE),
    "hour": re.compile(r"\s*(?:(?:GPU|CPU)\s+)?(?:hours?|hr|h)$", re.IGNORECASE),
    "unitless": re.compile(r"\s*(?:\u00d7|-fold)$", re.IGNORECASE),
}


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def xml_boundary(name: str) -> int:
    if name in XML_SECTIONS:
        return 3
    if name in XML_INLINE or name.startswith("mml:") or name.startswith("m:"):
        return 0
    if name in XML_CELLS:
        return 1
    return 2


def html_boundary(name: str) -> int:
    if name in HTML_SECTIONS:
        return 3
    if name in HTML_LINES:
        return 2
    if name in HTML_CELLS:
        return 1
    return 0


def decode_text_bytes(raw: bytes) -> tuple[str, str]:
    """Decode bytes matching shared/archive/layers/classify.ts (UTF-8 / UTF-16 BOM / latin-1)."""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", errors="replace"), "utf-8-bom"
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", errors="replace"), "utf-16le"
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="replace"), "utf-16be"
    if 0 not in raw:
        try:
            return raw.decode("utf-8", errors="strict"), "utf-8"
        except UnicodeDecodeError:
            high = sum(1 for byte in raw if byte >= 0x80)
            if high * 20 <= len(raw):
                return raw.decode("latin-1"), "latin-1"
    return raw.decode("utf-8", errors="replace"), "utf-8"


def decode_entities(text: str) -> str:
    if "&" not in text:
        return text

    def _sub(match: re.Match[str]) -> str:
        body = match.group(1)
        if body.startswith("#"):
            code = int(body[2:], 16) if body[1:2].lower() == "x" else int(body[1:], 10)
            if code <= 0 or code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
                return match.group(0)
            return chr(code)
        return NAMED_ENTITIES.get(body, match.group(0))

    return ENTITY_RE.sub(_sub, text)


def _tag_end(text: str, start: int) -> int:
    quote = ""
    for idx in range(start, len(text)):
        ch = text[idx]
        if quote:
            if ch == quote:
                quote = ""
            continue
        if ch == '"' or ch == "'":
            quote = ch
        elif ch == ">":
            return idx
    return -1


def scan_raw(
    text: str,
    skip_tags: frozenset[str],
    boundary_fn: Callable[[str], int],
    *,
    on_open: Callable[[str, str, bool], None] | None = None,
    on_close: Callable[[str], None] | None = None,
    on_text: Callable[[int, int], None] | None = None,
) -> str:
    parts: list[str] = []
    pending = 0
    skipping: str | None = None
    skip_depth = 0
    length = 0

    def push(value: str) -> None:
        nonlocal length
        parts.append(value)
        length += len(value)

    def emit(value: str) -> None:
        nonlocal pending
        if not value:
            return
        if pending:
            push("\n\n" if pending == 3 else "\n" if pending == 2 else " ")
            pending = 0
        start = length
        push(value)
        if on_text is not None:
            on_text(start, length)

    def boundary(strength: int) -> None:
        nonlocal pending
        if strength > pending:
            pending = strength

    index = 0
    n = len(text)
    while index < n:
        open_pos = text.find("<", index)
        if open_pos < 0:
            if not skipping:
                emit(decode_entities(text[index:]))
            break
        if open_pos > index and not skipping:
            emit(decode_entities(text[index:open_pos]))

        if text.startswith("<!--", open_pos):
            end = text.find("-->", open_pos + 4)
            index = n if end < 0 else end + 3
            continue
        if text.startswith("<![CDATA[", open_pos):
            end = text.find("]]>", open_pos + 9)
            if not skipping:
                emit(text[open_pos + 9 : n if end < 0 else end])
            index = n if end < 0 else end + 3
            continue
        if text.startswith("<!", open_pos):
            depth = 0
            end = -1
            for at in range(open_pos + 2, n):
                ch = text[at]
                if ch == "[":
                    depth += 1
                elif ch == "]":
                    depth -= 1
                elif ch == ">" and depth <= 0:
                    end = at
                    break
            index = n if end < 0 else end + 1
            continue
        if text.startswith("<?", open_pos):
            end = text.find("?>", open_pos + 2)
            index = n if end < 0 else end + 2
            continue

        end = _tag_end(text, open_pos + 1)
        if end < 0:
            if not skipping:
                emit(decode_entities(text[open_pos:]))
            break
        body = text[open_pos + 1 : end]
        closing = body.startswith("/")
        self_closing = body.endswith("/")
        m = TAG_NAME_RE.match(body)
        index = end + 1
        if not m:
            continue
        name = m.group(1).lower()

        if skipping:
            if name != skipping:
                continue
            if closing:
                skip_depth -= 1
                if skip_depth <= 0:
                    skipping = None
                    boundary(2)
            elif not self_closing:
                skip_depth += 1
            continue

        if not closing and name in skip_tags:
            if not self_closing:
                skipping = name
                skip_depth = 1
            boundary(2)
            continue

        attrs = body[len(m.group(0)) :]
        if attrs.endswith("/"):
            attrs = attrs[:-1]
        if closing:
            if on_close is not None:
                on_close(name)
        else:
            if on_open is not None:
                on_open(name, attrs)
            if self_closing and on_close is not None:
                on_close(name)
        boundary(boundary_fn(name))

    return "".join(parts)


def tidy_traced(raw: str) -> tuple[str, list[int]]:
    out = [-1] * len(raw)
    pieces: list[str] = []
    length = 0
    held = 0
    wrote = False
    at = 0
    raw_len = len(raw)
    while at <= raw_len:
        stop = raw.find("\n", at)
        if stop < 0:
            stop = raw_len
        units: list[str] = []
        origins: list[int] = []
        run = -1
        for idx in range(at, stop):
            unit = raw[idx]
            if unit != "\n" and unit in JS_WHITESPACE:
                if run < 0:
                    run = idx
                continue
            if run >= 0:
                if units:
                    units.append(" ")
                    origins.append(run)
                run = -1
            units.append(unit)
            origins.append(idx)
        if not units:
            if wrote:
                held = 1
        else:
            if wrote:
                sep = "\n" * (1 + held)
                pieces.append(sep)
                length += 1 + held
            held = 0
            for offset, origin in enumerate(origins):
                out[origin] = length + offset
            pieces.append("".join(units))
            length += len(units)
            wrote = True
        if stop == raw_len:
            break
        at = stop + 1
    if wrote:
        pieces.append("\n")
    return "".join(pieces), out


@dataclass
class _RawRange:
    start: int = -1
    end: int = -1

    def extend(self, from_pos: int, to_pos: int) -> None:
        if self.start < 0:
            self.start = from_pos
        self.end = to_pos


@dataclass
class _RawCell:
    header: bool
    row_span: int
    column_span: int
    range: _RawRange = field(default_factory=_RawRange)
    row: int = -1
    column: int = -1


@dataclass
class _RawRow:
    cells: list[_RawCell] = field(default_factory=list)
    marked: bool = False


@dataclass
class _RawTable:
    index: int
    rows: list[_RawRow] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    label: _RawRange | None = None
    caption: _RawRange | None = None
    row: _RawRow | None = None
    cell: _RawCell | None = None
    head: int = 0
    any_head: bool = False


@dataclass
class _Wrap:
    label: _RawRange | None = None
    caption: _RawRange | None = None
    tables: list[_RawTable] = field(default_factory=list)


def _attr_value(attributes: str, name: str) -> str | None:
    pat = ATTR_RE_CACHE.get(name)
    if pat is None:
        pat = re.compile(rf"""(?:^|\s){name}\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""", re.IGNORECASE)
        ATTR_RE_CACHE[name] = pat
    m = pat.search(attributes)
    if not m:
        return None
    for grp in (m.group(1), m.group(2), m.group(3)):
        if grp is not None:
            return grp
    return None


def _parse_span(attributes: str, name: str, problems: list[str], where: str) -> int:
    written = _attr_value(attributes, name)
    if written is None:
        return 1
    try:
        val = int(written.strip(), 10)
    except ValueError:
        problems.append(f'{where} writes {name}="{written}", which is not a count of cells, so it is placed as one')
        return 1
    if val < 1:
        problems.append(f'{where} writes {name}="{written}", which is not a count of cells, so it is placed as one')
        return 1
    if val > MAX_SPAN:
        problems.append(f'{where} writes {name}="{written}", over the {MAX_SPAN} cell limit, so it is placed as one')
        return 1
    return val


def _read_tables(markup: str, skip_tags: frozenset[str], boundary_fn: Callable[[str], int]) -> tuple[str, list[_RawTable]]:
    tables: list[_RawTable] = []
    open_tables: list[_RawTable] = []
    wraps: list[_Wrap] = []
    capture: dict[str, Any] | None = None
    structure = frozenset({"table", "table-wrap", "thead", "tbody", "tfoot", "tr", "td", "th"})

    def top() -> _RawTable | None:
        return open_tables[-1] if open_tables else None

    def close_capture() -> None:
        nonlocal capture
        if capture is None:
            return
        rng: _RawRange = capture["range"]
        if rng.start >= 0:
            capture["assign"](rng)
        capture = None

    def start_capture(name: str) -> None:
        nonlocal capture
        if capture is not None:
            if capture["name"] == name:
                capture["depth"] += 1
            return
        table = top()
        wrap = wraps[-1] if wraps else None
        if table is None and wrap is None:
            return
        field_name = "label" if name == "label" else "caption"

        def assign(val: _RawRange) -> None:
            if table is not None:
                if getattr(table, field_name) is None:
                    setattr(table, field_name, val)
            elif wrap is not None and getattr(wrap, field_name) is None:
                setattr(wrap, field_name, val)

        capture = {"range": _RawRange(), "name": name, "depth": 1, "assign": assign}

    def end_capture(name: str) -> None:
        if capture is None or capture["name"] != name:
            return
        capture["depth"] -= 1
        if capture["depth"] <= 0:
            close_capture()

    def close_row(table: _RawTable) -> None:
        table.cell = None
        table.row = None

    def on_open(name: str, attrs: str) -> None:
        if name in structure:
            close_capture()
        if name == "table-wrap":
            wraps.append(_Wrap())
            return
        if name == "table":
            table = _RawTable(index=len(tables))
            tables.append(table)
            open_tables.append(table)
            if wraps:
                wraps[-1].tables.append(table)
            return
        if name in ("caption", "label"):
            start_capture(name)
            return
        table = top()
        if table is None:
            return
        if name == "thead":
            close_row(table)
            table.head += 1
            table.any_head = True
            return
        if name in ("tbody", "tfoot"):
            close_row(table)
            return
        if name == "tr":
            close_row(table)
            table.row = _RawRow(marked=table.head > 0)
            table.rows.append(table.row)
            return
        if name in ("td", "th"):
            table.cell = None
            if table.row is None:
                table.row = _RawRow(marked=table.head > 0)
                table.rows.append(table.row)
                table.problems.append(f"a {name} outside any tr, placed in a row of its own")
            where = f"table {table.index}, row {len(table.rows)}"
            cell = _RawCell(
                header=(name == "th"),
                row_span=_parse_span(attrs, "rowspan", table.problems, where),
                column_span=_parse_span(attrs, "colspan", table.problems, where),
            )
            table.row.cells.append(cell)
            table.cell = cell

    def on_close(name: str) -> None:
        if name in ("caption", "label"):
            end_capture(name)
            return
        if name in ("table", "table-wrap"):
            close_capture()
        if name == "table-wrap":
            if wraps:
                wrap = wraps.pop()
                for tbl in wrap.tables:
                    if tbl.label is None:
                        tbl.label = wrap.label
                    if tbl.caption is None:
                        tbl.caption = wrap.caption
            return
        table = top()
        if table is None:
            return
        if name in ("td", "th"):
            table.cell = None
        elif name == "tr":
            close_row(table)
        elif name == "thead":
            table.head = max(0, table.head - 1)
        elif name == "table":
            close_row(table)
            open_tables.pop()

    def on_text(start: int, end: int) -> None:
        if capture is not None:
            capture["range"].extend(start, end)
        for tbl in open_tables:
            if tbl.cell is not None:
                tbl.cell.range.extend(start, end)

    raw = scan_raw(markup, skip_tags, boundary_fn, on_open=on_open, on_close=on_close, on_text=on_text)
    return raw, tables


def _place(table: _RawTable) -> tuple[int, dict[int, _RawCell]]:
    taken: set[int] = set()
    cover: dict[int, _RawCell] = {}
    columns = 0
    coordinates = 0
    overflowed = False

    def key(row: int, col: int) -> int:
        return row * COLUMN_LIMIT + col

    for r_idx, row in enumerate(table.rows):
        col = 0
        for cell in row.cells:
            while col < COLUMN_LIMIT and key(r_idx, col) in taken:
                col += 1
            if col >= COLUMN_LIMIT:
                if not overflowed:
                    table.problems.append(f"the table runs past column {COLUMN_LIMIT}, so the rest of it is not placed")
                    overflowed = True
                break
            cell.row = r_idx
            cell.column = col
            coordinates += cell.row_span * cell.column_span
            if coordinates > MAX_COORDINATES:
                if not overflowed:
                    table.problems.append(f"the spans cover more than {MAX_COORDINATES} coordinates, so the rest of the table is not placed")
                    overflowed = True
                break
            for r in range(r_idx, r_idx + cell.row_span):
                for c in range(col, min(col + cell.column_span, COLUMN_LIMIT)):
                    k = key(r, c)
                    taken.add(k)
                    if r < len(table.rows) and k not in cover:
                        cover[k] = cell
            col += cell.column_span
            if col > columns:
                columns = col
        if overflowed:
            break
    return min(columns, COLUMN_LIMIT), cover


def _header_rows(table: _RawTable) -> int:
    count = 0
    for row in table.rows:
        marked = row.marked if table.any_head else (len(row.cells) > 0 and all(c.header for c in row.cells))
        if not marked:
            break
        count += 1
    return count


def _range(text: str, out: list[int], raw_range: _RawRange | None) -> dict[str, Any] | None:
    if raw_range is None or raw_range.start < 0:
        return None
    first = -1
    last = -1
    limit = min(raw_range.end, len(out))
    for idx in range(raw_range.start, limit):
        at = out[idx]
        if at < 0 or text[at] in JS_WHITESPACE:
            continue
        if first < 0:
            first = at
        last = at
    if first < 0:
        return None
    end = last + 1
    return {"start": first, "end": end, "text": text[first:end]}


def prints_number(text: str) -> bool:
    trimmed = text.strip()
    if not trimmed:
        return False
    if NUMBER_CELL_RE.match(trimmed):
        return True
    parts = [p for p in PARTS_RE.split(trimmed) if p and p.strip()]
    return len(parts) > 1 and all(NUMBER_CELL_RE.match(p) for p in parts)


def prints_value(text: str) -> bool:
    trimmed = text.strip()
    if trimmed.lower() in PLACEHOLDERS:
        return True
    return prints_number(trimmed)


def candidate_header(rows: int, columns: int, cells: list[dict[str, Any]], *, thead: bool) -> dict[str, Any] | None:
    marked = [c for c in cells if c["header"]]
    if thead or (marked and not any(c["row"] == 0 for c in marked)):
        return None
    if columns < 3 or rows < 3:
        return None
    first = {c["column"]: c for c in cells if c["row"] == 0}
    if len(first) != columns:
        return None
    heading: list[str] = []
    for col in range(columns):
        cell = first.get(col)
        if cell is None or cell["row_span"] != 1 or cell["column_span"] != 1:
            return None
        heading.append(cell["text"].strip())
    for col in range(1, columns):
        if heading[col] == "":
            return None
    named = [h for h in heading if h != ""]
    if any(prints_value(h) for h in named):
        return None
    norm_heads = [re.sub(r"\s+", " ", h).strip().lower() for h in named]
    if len(set(norm_heads)) != len(named):
        return None
    covered: dict[tuple[int, int], dict[str, Any]] = {}
    for c in cells:
        for r in range(c["row"], c["row"] + c["row_span"]):
            for col in range(c["column"], c["column"] + c["column_span"]):
                covered.setdefault((r, col), c)
    cols_of_vals = 0
    for col in range(columns):
        printed = []
        for row in range(1, rows):
            cell = covered.get((row, col))
            if cell and cell["text"].strip():
                printed.append(cell["text"].strip())
        if len(printed) < 2:
            continue
        vals = sum(1 for t in printed if prints_number(t))
        if vals >= 2 and vals * 2 >= len(printed):
            cols_of_vals += 1
    if cols_of_vals == 0:
        return None
    below = [covered[(1, col)]["text"].strip() for col in range(columns) if (1, col) in covered and covered[(1, col)]["text"].strip()]
    if not any(prints_value(t) for t in below):
        return None
    return {"rule": CANDIDATE_RULE, "rows": 1, "headers": [[h] for h in heading]}


def grid_of(
    markup: str,
    copy_kind: str,
    text_layer_sha256: str,
) -> tuple[dict[str, Any], str]:
    is_html = copy_kind == "html"
    skip = HTML_SKIP if is_html else XML_SKIP
    bfn = html_boundary if is_html else xml_boundary
    grid_norm = "html-table-grid@1" if is_html else "jats-table-grid@1"
    text_norm = "html-text@1" if is_html else "europepmc-fulltext-xml@1"

    raw, tables = _read_tables(markup, skip, bfn)
    text, out = tidy_traced(raw)
    built: list[dict[str, Any]] = []
    for table in tables:
        columns, cover = _place(table)
        h_rows = _header_rows(table)
        cells: list[dict[str, Any]] = []
        for row in table.rows:
            for cell in row.cells:
                if cell.row < 0:
                    continue
                where = _range(text, out, cell.range)
                cells.append(
                    {
                        "row": cell.row,
                        "column": cell.column,
                        "row_span": cell.row_span,
                        "column_span": cell.column_span,
                        "header": cell.header,
                        "start": where["start"] if where else None,
                        "end": where["end"] if where else None,
                        "text": where["text"] if where else "",
                    }
                )
        cells.sort(key=lambda c: (c["row"], c["column"]))
        headers: list[list[str]] = []
        for col in range(columns):
            path: list[str] = []
            for lvl in range(h_rows):
                cell = cover.get(lvl * COLUMN_LIMIT + col)
                where = _range(text, out, cell.range) if cell else None
                path.append(where["text"] if where else "")
            headers.append(path)
        inferred = None if h_rows > 0 else candidate_header(len(table.rows), columns, cells, thead=table.any_head)
        entry: dict[str, Any] = {
            "index": table.index,
            "rows": len(table.rows),
            "columns": columns,
            "header_rows": h_rows,
            "headers": headers,
            "label": _range(text, out, table.label),
            "caption": _range(text, out, table.caption),
            "cells": cells,
            "problems": table.problems,
        }
        if inferred is not None:
            entry["inferred_header"] = inferred
        built.append(entry)

    return {
        "normaliser": grid_norm,
        "text_layer_sha256": text_layer_sha256,
        "text_normaliser": text_norm,
        "tables": built,
    }, text


def serialise_grid(grid: dict[str, Any]) -> str:
    cells = sum(len(t["cells"]) for t in grid["tables"])
    empty = sum(1 for t in grid["tables"] for c in t["cells"] if c["start"] is None)
    header = {
        "normaliser": grid["normaliser"],
        "text_layer_sha256": grid["text_layer_sha256"],
        "text_normaliser": grid["text_normaliser"],
        "tables": len(grid["tables"]),
        "cells": cells,
        "empty_cells": empty,
    }
    lines = [canonical_json(header), *(canonical_json(t) for t in grid["tables"])]
    return "\n".join(lines) + "\n"


class LayerTextIndex:
    """Fast code-point and UTF-8 byte offset converter matching offsets.ts."""

    def __init__(self, text: str, layer_sha256: str, normaliser: str) -> None:
        self.text = text
        self.layer_sha256 = layer_sha256
        self.normaliser = normaliser
        self.lines = text.split("\n")
        self.points: list[int] = []
        self.bytes: list[int] = []
        pt = 0
        bt = 0
        for line in self.lines:
            self.points.append(pt)
            self.bytes.append(bt)
            pt += len(line) + 1
            bt += len(line.encode("utf-8")) + 1
        self.points.append(pt - 1)
        self.bytes.append(bt - 1)

    def byte_at(self, point: int) -> int:
        line_idx = bisect.bisect_right(self.points, point, 0, len(self.lines)) - 1
        line_idx = max(0, min(line_idx, len(self.lines) - 1))
        rel = point - self.points[line_idx]
        if rel <= 0:
            return self.bytes[line_idx]
        chunk = self.text[self.points[line_idx] : point]
        return self.bytes[line_idx] + len(chunk.encode("utf-8"))

    def span_of_points(self, start: int, end: int) -> dict[str, Any]:
        return {
            "layer_sha256": self.layer_sha256,
            "start": start,
            "end": end,
            "byte_start": self.byte_at(start),
            "byte_end": self.byte_at(end),
            "exact": self.text[start:end],
            "prefix": self.text[max(0, start - CONTEXT_POINTS) : start],
            "suffix": self.text[end : min(len(self.text), end + CONTEXT_POINTS)],
        }


def _ascii_digits(value: str) -> str:
    out: list[str] = []
    for ch in value:
        cp = ord(ch)
        if 0x1D7CE <= cp <= 0x1D7FF:
            out.append(str((cp - 0x1D7CE) % 10))
        else:
            out.append(ch)
    return "".join(out)


def _number_from(text: str) -> str | None:
    clean = _ascii_digits(text)
    clean = re.sub(r"[\u2212\u2010-\u2015-]", "-", clean)
    clean = re.sub(r"(\d)\u00b7(\d)", r"\1.\2", clean)
    clean = re.sub(r"[,\s]", "", clean)
    clean = re.sub(r"[\u2191\u2193*\u2020\u2021]", "", clean)
    sci = re.match(r"^([+-]?\d*\.?\d+)\u00d710\^?\{?(-?\d+)\}?$", clean)
    if sci:
        mantissa = sci.group(1).lstrip("+")
        try:
            val = float(f"{mantissa}e{sci.group(2)}")
        except ValueError:
            return None
        if not math.isfinite(val):
            return None
        if val == 0.0:
            return "0"
        if 1e-6 <= abs(val) < 1e21:
            if val.is_integer():
                return str(int(val))
            rep = repr(val)
            if "e" not in rep.lower():
                return rep
            dec = format(Decimal(rep), "f")
            return dec.rstrip("0").rstrip(".") if "." in dec else dec
        return repr(val).replace("e-0", "e-").replace("e+0", "e+")
    plain = re.match(r"^([+-]?\d*\.?\d+(?:[eE][-+]?\d+)?)$", clean)
    if not plain:
        return None
    try:
        pval = float(plain.group(1))
    except ValueError:
        return None
    if not math.isfinite(pval):
        return None
    num = plain.group(1)
    return num[1:] if num.startswith("+") else num


def _normalise_duration_or_unit(text: str, unit: str | None = None) -> str:
    s = _ascii_digits(text).strip()
    if unit == "minute":
        hm = re.match(r"^(\d+)\s*h\s+(\d+)\s*m$", s, re.IGNORECASE)
        if hm:
            return str(int(hm.group(1)) * 60 + int(hm.group(2)))
        ho = re.match(r"^(\d*\.?\d+)\s*h$", s, re.IGNORECASE)
        if ho:
            return str(float(ho.group(1)) * 60)
    if unit == "second":
        hms = re.match(r"^(\d+):(\d{2}):(\d{2})$", s)
        if hms:
            return str(int(hms.group(1)) * 3600 + int(hms.group(2)) * 60 + int(hms.group(3)))
        ms = re.match(r"^(\d+)\s*m\s+(\d+)\s*s$", s, re.IGNORECASE)
        if ms:
            return str(int(ms.group(1)) * 60 + int(ms.group(2)))
    pat = UNIT_SUFFIXES.get(unit) if unit else None
    return pat.sub("", s).strip() if pat else text


def _split_bounds(raw: str) -> tuple[str, str] | None:
    if "," in raw:
        idx = raw.index(",")
        if idx > 0:
            return raw[:idx], raw[idx + 1 :]
    for sep in (" to ", " \u2013 ", " - ", "\u2013"):
        if sep in raw:
            idx = raw.index(sep)
            if idx > 0:
                return raw[:idx], raw[idx + len(sep) :]
    m = re.match(r"^(.+?[\d%])\s*-\s*([+-]?[\d.]+%?)$", raw)
    return (m.group(1), m.group(2)) if m else None


def parse_cell(printed: str, unit: str | None = None) -> tuple[str | None, str | None] | None:
    stripped = re.sub(r"\s+", " ", _ascii_digits(printed).replace("\u00b1plus-or-minus\u00b1", "\u00b1")).strip()
    if NOT_REPORTED_RE.match(stripped):
        return (None, None)

    def numeric(part: str, allow_percent: bool = False) -> str | None:
        p = re.sub(r"%\s*$", "", part) if (unit == "percent" or allow_percent) else part
        return _number_from(p)

    without_pct = re.sub(r"([)\]}])\s*%$", r"\1", stripped) if unit == "percent" else stripped
    interval = re.match(r"^(.+?)\s*(?:\(([^()]+)\)|\{([^{}]+)\}|\[([^\[\]]+)\])$", without_pct)
    if interval:
        head_raw = _normalise_duration_or_unit(interval.group(1), unit)
        body = interval.group(2) or interval.group(3) or interval.group(4) or ""
        bounds = _split_bounds(body)
        if bounds:
            hv = numeric(head_raw)
            lv = numeric(bounds[0])
            rv = numeric(bounds[1])
            if hv is not None and lv is not None and rv is not None:
                return (hv, None)

    spread_m = re.match(r"^([^\u00b1(]+?)\s*(?:\u00b1|\()\s*([^)]+?)\)?$", stripped)
    in_parens = bool(spread_m and "(" in stripped and "\u00b1" not in spread_m.group(1))
    head = spread_m.group(1) if spread_m else _normalise_duration_or_unit(stripped, unit)
    raw_tail = re.sub(r"^\u00b1\s*", "", spread_m.group(2)) if spread_m else None
    val = numeric(head)
    if val is None:
        return None
    sd = numeric(raw_tail, in_parens) if raw_tail else None
    if raw_tail and (sd is None or float(sd) < 0):
        return None
    return (val, sd)


_DURATION_CELL_UNITS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^\d+\s*h\s+\d+\s*m$", re.I), "minute"),
    (re.compile(r"^\d+:\d{2}:\d{2}$"), "second"),
    (re.compile(r"^[+-]?\d[\d,\s.]*\s*(?:(?:GPU|CPU)\s+)?ms$", re.I), "millisecond"),
    (re.compile(r"^[+-]?\d[\d,\s.]*\s*(?:(?:GPU|CPU)\s+)?(?:sec(?:onds?)?|s)$", re.I), "second"),
    (re.compile(r"^[+-]?\d[\d,\s.]*\s*(?:(?:GPU|CPU)\s+)?(?:minutes?|min)$", re.I), "minute"),
    (re.compile(r"^[+-]?\d[\d,\s.]*\s*(?:(?:GPU|CPU)\s+)?(?:hours?|hrs?|h)$", re.I), "hour"),
)

_RESOURCE_SUFFIX_STRIP_RE = re.compile(
    r"^(?:"
    r"([+-]?\d[\d,\s.]*(?:\.\d+)?)\s*(?:MB|MiB|GB|GiB)"
    r"|([+-]?\d[\d,\s.]*(?:\.\d+)?)\s+days?"
    r"|([+-]?\d[\d,\s.]*(?:\.\d+)?)\s*(?:USD|\$)"
    r"|\$\s*([+-]?\d[\d,\s.]*(?:\.\d+)?)"
    r"|([+-]?\d[\d,\s.]*(?:\.\d+)?)\s*(?:W|watts?)"
    r")$"
)
_THROUGHPUT_SUFFIX_STRIP_RE = re.compile(
    r"^([+-]?\d[\d,\s.]*(?:\.\d+)?)\s*(?:reads?|samples?|items?|seqs?|sequences?|cells?|tokens?|queries?|designs?|clusters?)\s*/\s*(?:s(?:ec(?:onds?)?)?|h(?:ours?|r)?|GPU-?hours?)$",
    re.I,
)


def _read_plain_or_unit(printed: str, resource_units: bool = False) -> tuple[str | None, str | None] | None:
    res = parse_cell(printed)
    if res is not None:
        return res
    stripped = printed.strip()
    if stripped.endswith("%"):
        return parse_cell(printed, unit="percent")
    if not resource_units:
        return None
    s = re.sub(r"\s+", " ", stripped)
    for pat, unit in _DURATION_CELL_UNITS:
        if not pat.match(s):
            continue
        if unit == "second" and s.endswith("S") and not re.search(r"(?:secs?|seconds?)$", s, re.I):
            return None
        if unit == "hour" and s.endswith("H") and not re.search(r"(?:hrs?|hours?)$", s, re.I):
            return None
        return parse_cell(s, unit=unit)
    m = _RESOURCE_SUFFIX_STRIP_RE.match(s)
    tm = None if m else _THROUGHPUT_SUFFIX_STRIP_RE.match(s)
    bare = next((g for g in m.groups() if g is not None), "").strip() if m else (tm.group(1).strip() if tm else "")
    return parse_cell(bare) if bare else None


def read_cell_value(printed: str, resource_units: bool = False) -> tuple[str, str | None] | None:
    """Read the number a cell prints.

    A unit suffix such as `45 min`, `16 GB` or `$ 120` is read only with `resource_units`, which
    the caller sets where the cell sits under a resource metric. Under any other metric the suffix
    is not a unit this reader can stand behind, and the cell is refused.
    """
    whole = _read_plain_or_unit(printed, resource_units)
    if whole is not None:
        return None if whole[0] is None else whole
    normalized = re.sub(r"\s+", " ", printed).strip()
    m = HEAD_AND_TAIL_RE.match(normalized)
    if not m:
        return None
    head_str = m.group(1).strip()
    head = _read_plain_or_unit(head_str, resource_units)
    if head is None or head[0] is None:
        return None
    tail = (m.group(2) if m.group(2) is not None else m.group(3) or "").strip()
    return (head[0], tail or None)


def normalise_label(text: str) -> str:
    t = re.sub(r"[\u2018\u2019\u201c\u201d'\"]", "", text)
    t = re.sub(r"[*\u2020\u2021\u00a7\u00b6]+", "", t)
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"^[\s.,:;]+|[\s.,:;]+$", "", t)
    return t.lower()


def _add_label(index: dict[str, list[str]], label: str, value: str) -> None:
    key = normalise_label(label)
    if not key:
        return
    held = index.setdefault(key, [])
    if value not in held:
        held.append(value)


def _unescape_turtle_str(raw: str) -> str:
    return (
        raw.replace('\\"', '"')
        .replace("\\n", "\n")
        .replace("\\t", "\t")
        .replace("\\\\", "\\")
    )


REPO_ROOT = Path(__file__).resolve().parents[1]


def _vocab_path(root: Path, scheme: str) -> Path:
    candidate = root / "data" / "vocab" / f"{scheme}.ttl"
    return candidate if candidate.is_file() else REPO_ROOT / "data" / "vocab" / f"{scheme}.ttl"


def load_scheme_labels(scheme: str, root: Path) -> dict[str, list[str]]:
    path = _vocab_path(root, scheme)
    index: dict[str, list[str]] = {}
    if not path.is_file():
        return index
    text = path.read_text("utf-8")
    current: str | None = None
    for line in text.splitlines():
        subj = re.match(r"^:([a-z0-9-]+)\s+a\s+skos:Concept", line)
        if subj:
            current = subj.group(1)
            continue
        if not line.strip():
            current = None
            continue
        if current is None:
            continue
        if "skos:prefLabel" in line or "skos:altLabel" in line:
            for lit in re.findall(r'"((?:[^"\\]|\\.)*)"(?:@[A-Za-z-]+)?', line):
                _add_label(index, _unescape_turtle_str(lit), current)
    return index


def load_metric_directions(root: Path) -> dict[str, str]:
    path = _vocab_path(root, "metric")
    directions: dict[str, str] = {}
    if not path.is_file():
        return directions
    current: str | None = None
    for line in path.read_text("utf-8").splitlines():
        subj = re.match(r"^:([a-z0-9-]+)\s+a\s+skos:Concept", line)
        if subj:
            current = subj.group(1)
            continue
        if not line.strip():
            current = None
            continue
        if current and "rb:defaultDirection" in line:
            m = re.search(r"/vocab/direction/([a-z0-9-]+)>", line)
            if m:
                directions[current] = m.group(1)
    return directions


def load_store_entities(root: Path) -> list[dict[str, Any]]:
    ent_dir = root / "data" / "entities"
    if not ent_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(ent_dir.glob("*.jsonl")):
        for line in path.read_text("utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec.get("status") not in ("superseded", "excluded"):
                out.append(rec)
    return out


def record_names(records: list[dict[str, Any]]) -> dict[str, list[str]]:
    index: dict[str, list[str]] = {}
    for rec in records:
        rid = rec.get("id", "")
        if not rid:
            continue
        if rec.get("name"):
            _add_label(index, str(rec["name"]), rid)
        rep = (rec.get("attributes") or {}).get("reported_name")
        if isinstance(rep, str):
            _add_label(index, rep, rid)
    return index


@dataclass
class Decider:
    metrics: dict[str, list[str]]
    units: dict[str, list[str]]
    directions: dict[str, str]
    systems: dict[str, list[str]]
    assessments: dict[str, list[str]]


def build_decider(root: Path, *, records: list[dict[str, Any]] | None = None) -> Decider:
    recs = load_store_entities(root) if records is None else records
    return Decider(
        metrics=load_scheme_labels("metric", root),
        units=load_scheme_labels("unit", root),
        directions=load_metric_directions(root),
        systems=record_names([r for r in recs if r.get("kind") in SYSTEM_KINDS]),
        assessments=record_names([r for r in recs if r.get("kind") in ASSESSMENT_KINDS]),
    )


def lookup(index: dict[str, list[str]], printed: str) -> tuple[str | None, int]:
    held = index.get(normalise_label(printed), [])
    return (held[0] if len(held) == 1 else None, len(held))


COMPOUND_METRIC_PREFIX_STOPWORDS = frozenset(
    {
        "rank",
        "delta",
        "diff",
        "difference",
        "change",
        "rel",
        "relative",
        "pct",
        "percent",
        "std",
        "sd",
        "se",
        "sem",
        "var",
        "variance",
        "iqr",
        "min",
        "max",
        "ci",
        "p",
        "pval",
        "q",
        "qval",
        "fdr",
        "log",
        "abs",
        "adj",
        "adjusted",
        "weighted",
        "macro",
        "micro",
        "norm",
        "normalised",
        "normalized",
        "raw",
        "scaled",
        "unweighted",
    }
)


def lookup_metric_key(index: dict[str, list[str]], printed: str) -> tuple[str | None, int]:
    """Look up a metric label, resolving an exact concept ID when aliases collide."""
    norm = normalise_label(printed)
    if not norm:
        return None, 0
    held = index.get(norm, [])
    if len(held) == 1:
        return held[0], 1
    if len(held) > 1:
        exact_id = [cid for cid in held if cid == norm or cid.replace("-", " ") == norm]
        if len(exact_id) == 1:
            return exact_id[0], 1
        return None, len(held)
    return None, 0


_PERCENT_BRACKET_RE = re.compile(r"[\(\[]\s*%\s*[\)\]]\s*[*\u2020\u2021]*")
_RESOURCE_UNIT_BRACKET_RE = re.compile(
    r"(?:\[\s*%\s*\]|[\(\[]\s*(?:(?:gpu|cpu|tpu|wall[-\s]?clock|core)[-\s]+)?(?:ms|msecs?|milliseconds?|s|secs?|seconds?|min|mins?|minutes?|h|hrs?|hours?|d|days?|mb|mib|megabytes?|gb|gib|gigabytes?|watts?|w|usd|\$|(?:reads?|samples?|items?|seqs?|sequences?|designs?|clusters?)\s*(?:/|per)\s*(?:s(?:ec(?:onds?)?)?|(?:gpu|tpu)?[-\s]*hours?|h|hr|j|joule)|per\s+(?:s|sec|second|hour|(?:gpu|tpu)[-\s]*hour)|%)\s*[\)\]]\s*[*\u2020\u2021]*)",
    re.IGNORECASE,
)
_METRIC_GRANULARITY_SUFFIX_RE = re.compile(
    r",\s*(?:hit|sample|patient|site|residue|variant|gene|protein|read|cell)\s+level\s*$",
    re.IGNORECASE,
)
_ABBR_PROSE_NOTE_RE = re.compile(r"^([A-Z][A-Z0-9+-]{1,7})\s*\(([^()]+)\)\s*$")
_VARIANT_MODIFIER_WORDS = frozenset(
    {
        "macro",
        "micro",
        "weighted",
        "balanced",
        "adjusted",
        "normalized",
        "normalised",
        "mean",
        "median",
        "top",
    }
)
_METRIC_HEADING_RULES_PATH = REPO_ROOT / "shared" / "omics" / "extract" / "metric-heading-rules.json"
_METRIC_HEADING_RULES = json.loads(_METRIC_HEADING_RULES_PATH.read_text("utf-8"))
# Metrics that disambiguate bare "PCR" in a table as scIB batch PCR rather than diagnostic PCR.
SCIB_CONTEXT_METRICS = frozenset(_METRIC_HEADING_RULES["scib_context_metrics"])
# Bare headings that are ambiguous unless disambiguated by parent headers, sibling columns, or caption.
AMBIGUOUS_METRIC_HEADINGS = frozenset(_METRIC_HEADING_RULES["ambiguous_headings"])
# Metrics whose value is a quantity of time, memory, throughput, energy, power or money.
RESOURCE_METRICS = frozenset(_METRIC_HEADING_RULES["resource_metrics"])

_STUB_RULES_PATH = REPO_ROOT / "shared" / "omics" / "extract" / "stub-rules.json"
_STUB_RULES = json.loads(_STUB_RULES_PATH.read_text("utf-8"))
NON_RESULT_COL_EXACT = frozenset(_STUB_RULES["non_result_col_exact"])
_NON_RESULT_COL_PATTERNS = tuple(re.compile(pat) for pat in _STUB_RULES["non_result_col_patterns"])


NON_RESULT_ROW_EXACT = frozenset(_STUB_RULES["non_result_row_exact"])
_NON_RESULT_ROW_PATTERN = re.compile(_STUB_RULES["non_result_row_pattern"])
_NON_RESULT_ROW_SQUASHED = frozenset(_STUB_RULES["non_result_row_squashed"])
_SECTION_BANNER_RULES = _STUB_RULES["section_banner"]
_SECTION_NOTE_PREFIX = re.compile(_SECTION_BANNER_RULES["note_prefix_pattern"], re.I)
_WORD_RUN = re.compile(r"[^\W_]+")


def is_non_result_row(label: str) -> bool:
    """Return True if a row label names an aggregate, a difference or a statistic rather than a result row."""
    norm = re.sub(r"\s+", " ", re.sub(r"[*\u2020\u2021\u00a7\u00b6]+", "", label).strip()).strip().casefold()
    if not norm:
        return False
    if norm in NON_RESULT_ROW_EXACT:
        return True
    if _NON_RESULT_ROW_PATTERN.match(norm):
        return True
    return "".join(_WORD_RUN.findall(label.casefold())) in _NON_RESULT_ROW_SQUASHED


def is_non_result_col(label: str) -> bool:
    """Return True if a column heading names a count or hyperparameter column rather than a result metric."""
    cleaned = re.sub(r"[*\u2020\u2021\u00a7\u00b6]+", "", label)
    norm = re.sub(r"\s+", " ", cleaned).strip().casefold()
    if not norm:
        return False
    if norm in NON_RESULT_COL_EXACT:
        return True
    return any(pat.match(norm) for pat in _NON_RESULT_COL_PATTERNS)

_BATCH_QUALIFIER_RE = re.compile(r"\b(?:batch|batch[- ]correction|batch[- ]mixing|batch[- ]effect)\b", re.IGNORECASE)
_LABEL_QUALIFIER_RE = re.compile(
    r"\b(?:cell[- ]type|label|labels|bio[- ]conservation|biological[- ]conservation|biological[- ]preservation|bio)\b",
    re.IGNORECASE,
)


def disambiguate_heading_levels(levels: list[str] | tuple[str, ...]) -> tuple[str, str] | None:
    """Disambiguate a multi-level heading whose leaf or parent is bare 'ASW' or 'Batch integration'."""
    norms = [normalise_label(lvl) for lvl in levels]
    if "asw" in norms:
        asw_idx = norms.index("asw")
        other = " ".join(lvl for i, lvl in enumerate(levels) if i != asw_idx)
        has_batch = bool(_BATCH_QUALIFIER_RE.search(other))
        has_label = bool(_LABEL_QUALIFIER_RE.search(other))
        if has_batch and not has_label:
            return levels[asw_idx], "scib-asw-batch"
        if has_label and not has_batch:
            return levels[asw_idx], "scib-asw-label"
    if "batch integration" in norms and "asw" in norms:
        bi_idx = norms.index("batch integration")
        return levels[bi_idx], "scib-asw-batch"
    return None


def _has_scib_context(context_metrics: set[str] | frozenset[str] | None) -> bool:
    return bool(context_metrics and (SCIB_CONTEXT_METRICS & set(context_metrics)))


def table_metric_context(index: dict[str, list[str]], labels: list[str] | tuple[str, ...]) -> frozenset[str]:
    """Collect unambiguous metric concepts present across a table's axis labels."""
    found: set[str] = set()
    for lbl in labels:
        if not lbl or not lbl.strip():
            continue
        dec, _, _ = resolve_metric_heading(index, lbl)
        if dec is not None:
            found.add(dec)
    return frozenset(found)


def names_resource_metric(
    index: dict[str, list[str]],
    labels: list[str] | tuple[str, ...],
    context_metrics: set[str] | frozenset[str] | None = None,
) -> bool:
    """Whether any of a cell's column heading levels or its row label names a resource metric."""
    for lbl in labels:
        if not lbl or not lbl.strip():
            continue
        dec, _, _ = resolve_metric_heading(index, lbl, context_metrics=context_metrics)
        if dec in RESOURCE_METRICS:
            return True
    return False


def resolve_metric_heading(
    index: dict[str, list[str]],
    printed: str,
    context_metrics: set[str] | frozenset[str] | None = None,
) -> tuple[str | None, int, str | None]:
    """Resolve a metric heading, `<DATASET>_<metric>`, unit-bracketed, or `<ABBR> (<note>)` heading."""
    dec, cnt = lookup_metric_key(index, printed)
    if dec is not None or cnt > 1:
        return dec, cnt, None
    if normalise_label(printed) in AMBIGUOUS_METRIC_HEADINGS:
        return None, 2, None
    if normalise_label(printed) == "pcr" and _has_scib_context(context_metrics):
        return "scib-pcr-batch", 1, None
    trimmed = printed.strip()
    if "_" in trimmed:
        prefix, rest = trimmed.split("_", 1)
        prefix = prefix.strip()
        rest = rest.strip()
        if (
            prefix
            and not re.search(r"\s", prefix)
            and prefix.lower() not in COMPOUND_METRIC_PREFIX_STOPWORDS
            and re.search(r"[A-Z0-9]", prefix)
            and len(rest) >= 2
            and not rest.isdigit()
        ):
            sub_dec, _ = lookup_metric_key(index, rest)
            if sub_dec is not None:
                return sub_dec, 1, prefix
    # A unit bracket is dropped from the heading only where what remains is a resource metric;
    # under any other metric `(S)`, `(W)` or `(min)` is a subset or aggregation mark.
    for bracket_re, resource_only in ((_PERCENT_BRACKET_RE, False), (_RESOURCE_UNIT_BRACKET_RE, True)):
        stripped_unit = re.sub(
            r"\s+",
            " ",
            _METRIC_GRANULARITY_SUFFIX_RE.sub("", bracket_re.sub(" ", trimmed)),
        ).strip()
        if stripped_unit and stripped_unit != trimmed:
            sub_dec, _ = lookup_metric_key(index, stripped_unit)
            if sub_dec is not None and (not resource_only or sub_dec in RESOURCE_METRICS):
                return sub_dec, 1, None
    abbr_m = _ABBR_PROSE_NOTE_RE.match(trimmed)
    if abbr_m:
        abbr = abbr_m.group(1)
        words = re.findall(r"[a-z]+", abbr_m.group(2).lower())
        if len(words) >= 4 and not any(w in _VARIANT_MODIFIER_WORDS for w in words):
            sub_dec, _ = lookup_metric_key(index, abbr)
            if sub_dec is not None:
                return sub_dec, 1, None
    return None, 0, None


def printed_unit(value: str, heading: str) -> str | None:
    if "%" in value:
        return "percent"
    if re.search(r"^\s*%\s+[^\W\d_]|[\(\[]\s*%\s*[\)\]]|\bin\s*%(?![A-Za-z])|%\s*[\)\]]", heading):
        return "percent"
    return None


def heading_levels(path: list[str]) -> list[str]:
    return [p for p in path if p.strip()][::-1]


def trailing_parenthetical(heading: str) -> str | None:
    m = PARENTHETICAL_UNIT_RE.search(heading.strip())
    return m.group(1).strip() if m else None


def orientation_of(decider: Decider, row_labels: list[str], col_headings: list[str]) -> str:
    row_hits = sum(1 for lbl in row_labels if lookup(decider.systems, lbl)[0] is not None)
    col_hits = sum(1 for lbl in col_headings if lookup(decider.systems, lbl)[0] is not None)
    return "systems_in_columns" if col_hits > row_hits else "systems_in_rows"


def decide_cell(
    decider: Decider,
    *,
    metric_levels: list[str],
    metric_read_from: str,
    metric_context: set[str] | frozenset[str] | None = None,
    system_text: str,
    system_read_from: str,
    assessment_text: str,
    assessment_read_from: str,
    printed_value: str,
    header_present: bool,
    header_reason: str,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    undecided: list[dict[str, Any]] = []
    leaf = metric_levels[0] if metric_levels else ""

    m_printed = leaf if header_present else ""
    if not header_present:
        metric_f = {"printed": "", "decided": None, "read_from": metric_read_from}
        undecided.append(
            {
                "field": "metric",
                "reason": header_reason or "no_header_marked",
                "evidence": "",
                "decide": "which quantity this column reports, from the table's caption and the surrounding text, since the markup marks no heading over it",
            }
        )
    else:
        ambig = False
        m_printed = leaf
        m_decided = None
        for lvl in metric_levels:
            dec, cnt, _ = resolve_metric_heading(decider.metrics, lvl, context_metrics=metric_context)
            if dec:
                m_printed = lvl
                m_decided = dec
                ambig = False
                break
            if cnt > 1:
                ambig = True
        if not m_decided:
            parent_dis = disambiguate_heading_levels(metric_levels)
            if parent_dis:
                m_printed, m_decided = parent_dis
                ambig = False
        if m_decided:
            metric_f = {"printed": m_printed, "decided": m_decided, "read_from": metric_read_from}
        else:
            metric_f = {"printed": m_printed, "decided": None, "read_from": metric_read_from}
            undecided.append(
                {
                    "field": "metric",
                    "reason": "concept_ambiguous" if ambig else "no_concept_matched",
                    "evidence": " | ".join(metric_levels),
                    "decide": f"which concept of data/vocab/metric.ttl the heading {json.dumps(m_printed, ensure_ascii=False)} names, or that it names none",
                }
            )

    declared_dir = decider.directions.get(metric_f["decided"]) if metric_f["decided"] else None
    if declared_dir:
        dir_f = {"printed": "", "decided": declared_dir, "read_from": "metric_concept"}
    else:
        dir_f = {"printed": "", "decided": None, "read_from": "metric_concept"}
        undecided.append(
            {
                "field": "direction",
                "reason": "no_concept_matched",
                "evidence": metric_f["decided"] or "",
                "decide": (
                    f"whether a higher or a lower {metric_f['decided']} is better, which data/vocab/metric.ttl does not declare for that concept"
                    if metric_f["decided"]
                    else "whether a higher or a lower value is better, which follows from the metric once the metric is decided"
                ),
            }
        )

    # Only apply heading % rules to the metric heading, not an orthogonal condition header.
    p_unit = printed_unit(printed_value, m_printed if header_present else "")
    bracket = trailing_parenthetical(leaf)
    b_dec, b_cnt = lookup(decider.units, bracket) if bracket else (None, 0)
    if p_unit:
        unit_f = {"printed": "%", "decided": p_unit, "read_from": "printed_value" if "%" in printed_value else metric_read_from}
    elif b_dec:
        unit_f = {"printed": bracket or "", "decided": b_dec, "read_from": metric_read_from}
    else:
        unit_f = {"printed": bracket or "", "decided": None, "read_from": metric_read_from}
        undecided.append(
            {
                "field": "unit",
                "reason": "concept_ambiguous" if b_cnt > 1 else "no_unit_printed",
                "evidence": leaf,
                "decide": (
                    "which concept of data/vocab/unit.ttl this column's values carry; "
                    "the document prints no unit mark, and percent against fraction against "
                    "unitless on a proportion metric is the convention question ADR 0002 leaves to a person"
                ),
            }
        )

    if not system_text.strip():
        model_f = {"printed": "", "decided": None, "read_from": system_read_from}
        undecided.append(
            {
                "field": "model",
                "reason": "no_row_label",
                "evidence": "",
                "decide": "what this row is a row of, which the table prints nowhere this pass can read",
            }
        )
    else:
        s_dec, s_cnt = lookup(decider.systems, system_text)
        if s_dec:
            model_f = {"printed": system_text, "decided": s_dec, "read_from": system_read_from}
        else:
            model_f = {"printed": system_text, "decided": None, "read_from": system_read_from}
            undecided.append(
                {
                    "field": "model",
                    "reason": "record_ambiguous" if s_cnt > 1 else "no_record_matched",
                    "evidence": system_text,
                    "decide": f"which stored {', '.join(SYSTEM_KINDS)} record the printed name {json.dumps(system_text, ensure_ascii=False)} is, or that it is a new one",
                }
            )

    if not assessment_text.strip():
        assess_f = {"printed": "", "decided": None, "read_from": assessment_read_from}
        undecided.append(
            {
                "field": "assessment",
                "reason": "no_anchor_text",
                "evidence": "",
                "decide": "which benchmark or task this table reports, which the document labels nowhere this pass can read",
            }
        )
    else:
        a_dec, a_cnt = lookup(decider.assessments, assessment_text)
        if a_dec:
            assess_f = {"printed": assessment_text, "decided": a_dec, "read_from": assessment_read_from}
        else:
            assess_f = {"printed": assessment_text, "decided": None, "read_from": assessment_read_from}
            undecided.append(
                {
                    "field": "assessment",
                    "reason": "record_ambiguous" if a_cnt > 1 else "no_record_matched",
                    "evidence": assessment_text,
                    "decide": (
                        "which benchmark, task or protocol record this caption names, "
                        "which needs the caption read as a sentence rather than matched as a name"
                    ),
                }
            )

    return {
        "metric": metric_f,
        "direction": dir_f,
        "unit": unit_f,
        "model": model_f,
        "assessment": assess_f,
    }, undecided


def table_identifier(label: str, caption: str) -> str:
    from_label = TABLE_TRAILING_PUNCT_RE.sub("", TABLE_PREFIX_RE.sub("", label)).strip()
    if from_label:
        return from_label
    m = CAPTION_TABLE_ID_RE.match(caption)
    return m.group(1) if m else ""


def anchor_of(anchor: dict[str, Any]) -> dict[str, str] | None:
    if anchor["kind"] == "sheet":
        lbl = anchor["label"]
        return {"kind": "sheet", "value": lbl, "raw": f"sheet '{lbl}'"}
    ident = table_identifier(anchor.get("label", ""), anchor.get("caption", ""))
    if not ident:
        return None
    return {"kind": "table", "value": ident, "raw": f"Table {ident}"}


def _quote_value(value: str) -> str:
    return f'"{value}"' if "'" in value else f"'{value}'"


def _render_locator(
    anchors: list[dict[str, str]],
    address: dict[str, Any] | None,
    selectors: list[dict[str, Any]],
    qualifiers: list[dict[str, str]],
) -> str:
    parts: list[str] = []
    for a in anchors:
        if a.get("kind") == "sheet":
            parts.append(f"sheet {_quote_value(a['value'])}")
        else:
            parts.append(a["raw"])
    if address:
        if address.get("kind") == "sheet_cell":
            parts.append(f"cell {address['value']}")
        elif address.get("raw"):
            parts.append(address["raw"])
    for sel in selectors:
        parts.append(f"{sel['key']} {_quote_value(sel['value'])}")
    out = ", ".join(parts)
    for qual in qualifiers:
        out += f" ({qual['text'].lstrip('(').rstrip(')')})"
    return out


def build_candidate(
    *,
    source_id: str,
    layer_sha256: str,
    normaliser: str,
    route: str,
    grid_layer_sha256: str | None,
    anchor: dict[str, Any],
    position: dict[str, Any],
    row_label: str,
    row_label_parts: list[str] | None = None,
    row_label_unresolved: str | None = None,
    row_section: str | None = None,
    section_in_row_selector: bool = False,
    column_selector: str | None = None,
    column_header: list[str],
    header_source: str,
    header_rule: str | None,
    fields: dict[str, dict[str, Any]],
    printed_value: str,
    numeric_value: str | None,
    uncertainty_printed: str | None,
    span: dict[str, Any],
    row_label_span: dict[str, Any] | None,
    column_header_span: dict[str, Any] | None,
    address: dict[str, Any] | None,
    undecided: list[dict[str, Any]],
) -> dict[str, Any]:
    cid = hashlib.sha256(
        "\u0000".join(
            [source_id, layer_sha256, route, str(anchor["index"]), str(position["row"]), str(position["column"])]
        ).encode("utf-8")
    ).hexdigest()[:16]
    parts = list(row_label_parts) if row_label_parts is not None else ([row_label] if row_label.strip() else [])
    non_empty_parts = [p.strip() for p in parts if p.strip()]
    row_selector_text = " | ".join(non_empty_parts) if len(parts) > 1 and non_empty_parts else row_label
    if row_section and section_in_row_selector and row_selector_text.strip():
        row_selector_text = f"{row_section} | {row_selector_text}"
    anc = anchor_of(anchor)
    anchors = [anc] if anc else []
    selectors: list[dict[str, Any]] = []
    if row_selector_text.strip():
        selectors.append({"key": "row", "value": row_selector_text, "form": "quoted", "raw": f"row '{row_selector_text}'"})
    col_leaf = column_selector or next((lvl for lvl in reversed(column_header) if lvl.strip()), "")
    if col_leaf:
        selectors.append({"key": "column", "value": col_leaf, "form": "quoted", "raw": f"column '{col_leaf}'"})
    qualifiers = [{"kind": "layer", "text": f"layer {layer_sha256[:12]}"}]
    locator: dict[str, Any] = {
        "anchors": anchors,
        "selectors": selectors,
        "qualifiers": qualifiers,
        "span": span,
    }
    if address is not None:
        locator["address"] = address
    printed = _render_locator(anchors, address, selectors, qualifiers)
    locator["printed"] = printed

    return {
        "candidate_id": cid,
        "source_id": source_id,
        "layer_sha256": layer_sha256,
        "normaliser": normaliser,
        "route": route,
        "grid_layer_sha256": grid_layer_sha256,
        "anchor": anchor,
        "position": position,
        "row_label": row_label,
        "row_label_parts": parts,
        "row_label_unresolved": row_label_unresolved,
        # Present only for a row under a section row, so tables without sections are unchanged.
        **({"row_section": row_section} if row_section else {}),
        "column_header": column_header,
        "header_source": header_source,
        "header_rule": header_rule,
        "metric": fields["metric"],
        "direction": fields["direction"],
        "unit": fields["unit"],
        "model": fields["model"],
        "assessment": fields["assessment"],
        "printed_value": printed_value,
        "numeric_value": numeric_value,
        "uncertainty_printed": uncertainty_printed,
        "span": span,
        "row_label_span": row_label_span,
        "column_header_span": column_header_span,
        "locator": locator,
        "source_locator": printed,
        "undecided": undecided,
        "complete": len(undecided) == 0,
    }


def table_stub_columns(
    table: dict[str, Any],
    metric_labels: dict[str, list[str]],
    *,
    col_cand_counts: Mapping[int, int] | None = None,
    cell_map: Mapping[tuple[int, int], dict[str, Any]] | None = None,
) -> list[int]:
    """Return leading label-column indices for a table using the shared stub-block rule."""
    cmap = cell_map if cell_map is not None else _grid_cell_map(table)
    h_rows, raw_headers, _, _ = _headers_of(table)
    body_start = int(table.get("body_start", h_rows))
    headers_levels = [heading_levels(path) for path in raw_headers]
    ncols = int(table["columns"])
    if ncols <= 0:
        return []
    nrows = int(table["rows"])
    if col_cand_counts is None:
        label_col = 0 if ncols > 1 else -1
        inferred_counts: dict[int, int] = {}
        for c in table["cells"]:
            if c["header"] or c["row"] < body_start or c["column"] == label_col:
                continue
            if c["start"] is None or c["end"] is None:
                continue
            if read_cell_value(c["text"]) is None:
                continue
            inferred_counts[int(c["column"])] = inferred_counts.get(int(c["column"]), 0) + 1
        cand_counts: Mapping[int, int] = inferred_counts
    else:
        cand_counts = col_cand_counts

    col_context = table_metric_context(
        metric_labels,
        [headers_levels[c][0] for c in range(ncols) if c < len(headers_levels) and headers_levels[c]],
    )
    stub_cols: list[int] = [0]
    for col in range(1, ncols):
        lvls = headers_levels[col] if col < len(headers_levels) else []
        leaf = lvls[0] if lvls else ""
        if leaf and resolve_metric_heading(metric_labels, leaf, context_metrics=col_context)[0] is not None:
            break
        col_cand_rows = cand_counts.get(col, 0)
        in_cand_cols = col_cand_rows > 0
        if in_cand_cols and leaf:
            break
        body_non_empty = 0
        body_text_non_num = 0
        for r in range(body_start, nrows):
            val = ((cmap.get((r, col)) or {}).get("text") or "").strip()
            if val:
                body_non_empty += 1
                if read_cell_value(val) is None:
                    body_text_non_num += 1
        if leaf and is_non_result_col(leaf):
            if not in_cand_cols and body_text_non_num > 0:
                stub_cols.append(col)
                continue
            break
        if in_cand_cols:
            # Keep a blank-header, predominantly text column (e.g. a single ragged shifted row) in stub_cols.
            if not leaf and body_text_non_num > col_cand_rows and body_text_non_num >= 2:
                stub_cols.append(col)
                continue
            break
        if body_non_empty > 0 or leaf:
            stub_cols.append(col)
        else:
            break
    return stub_cols


def _grid_cell_map(table: dict[str, Any]) -> dict[tuple[int, int], dict[str, Any]]:
    cell_map: dict[tuple[int, int], dict[str, Any]] = {}
    for c in table["cells"]:
        r0 = int(c["row"])
        c0 = int(c["column"])
        rs = int(c.get("row_span", 1))
        cs = int(c.get("column_span", 1))
        for rr in range(r0, r0 + rs):
            for cc in range(c0, c0 + cs):
                cell_map.setdefault((rr, cc), c)
    return cell_map


def _cell_at(table: dict[str, Any], row: int, col: int) -> dict[str, Any] | None:
    for c in table["cells"]:
        if c["row"] <= row < c["row"] + c["row_span"] and c["column"] <= col < c["column"] + c["column_span"]:
            return c
    return None


def _headers_of(table: dict[str, Any]) -> tuple[int, list[list[str]], str, str | None]:
    if table["header_rows"] > 0:
        return table["header_rows"], table["headers"], "markup", None
    inf = table.get("inferred_header")
    if inf:
        return inf["rows"], inf["headers"], "inferred", inf["rule"]
    return 0, [], "none", None


def _header_row_for(
    table: dict[str, Any],
    header_rows: int,
    col: int,
    cell_map: dict[tuple[int, int], dict[str, Any]] | None = None,
) -> int | None:
    for r in range(header_rows - 1, -1, -1):
        c = cell_map.get((r, col)) if cell_map is not None else _cell_at(table, r, col)
        if c and c["start"] is not None and c["text"].strip():
            return r
    return None


_PLACEHOLDER_CELL_TEXTS = frozenset({"-", "—", "–", "NA", "N/A", "n/a", "nan", "NaN", "None", "none"})


def _cell_alignment_kind(cell: dict[str, Any] | None) -> str:
    if cell is None or cell.get("start") is None or cell.get("end") is None:
        return "empty"
    txt = str(cell.get("text") or "").strip()
    if not txt:
        return "empty"
    if read_cell_value(txt) is not None:
        return "num"
    if txt in _PLACEHOLDER_CELL_TEXTS:
        return "placeholder"
    return "text"


def _misaligned_body_rows(
    table: dict[str, Any],
    h_rows: int,
    cell_map: dict[tuple[int, int], dict[str, Any]],
    headers: list[list[str]] | None = None,
) -> dict[int, str]:
    """Identify body rows whose covered cell count or numeric value placement disagrees with the rest of the table."""
    ncols = int(table["columns"])
    nrows = int(table["rows"])
    if ncols <= 1 or nrows <= h_rows:
        return {}

    raw_headers = headers if headers is not None else (table.get("headers") or [])
    col_leaves = [
        (heading_levels(raw_headers[c])[0] if c < len(raw_headers) and heading_levels(raw_headers[c]) else "")
        for c in range(ncols)
    ]

    origin_by_row: dict[int, list[dict[str, Any]]] = {}
    for c in table["cells"]:
        origin_by_row.setdefault(int(c["row"]), []).append(c)

    cov_by_row: dict[int, int] = {}
    is_banner_or_header: dict[int, bool] = {}
    kinds_by_row: dict[int, list[str]] = {}
    num_rows: list[int] = []

    for r in range(h_rows, nrows):
        orig = origin_by_row.get(r, [])
        all_header = bool(orig) and all(bool(c.get("header")) for c in orig)
        ks = [_cell_alignment_kind(cell_map.get((r, c))) for c in range(ncols)]
        kinds_by_row[r] = ks
        has_num = any(k == "num" for k in ks)
        max_cs = max((int(c.get("column_span", 1)) for c in orig), default=0)
        banner = len(orig) == 1 and (max_cs >= ncols or not has_num)
        is_banner_or_header[r] = all_header or banner
        cov = sum(1 for c in range(ncols) if (r, c) in cell_map)
        cov_by_row[r] = cov
        if not is_banner_or_header[r] and cov > 0 and has_num:
            num_rows.append(r)

    body_cov_rows = [r for r in range(h_rows, nrows) if not is_banner_or_header[r] and cov_by_row[r] > 0]
    misaligned: dict[int, str] = {}
    if len(body_cov_rows) >= 2:
        cov_counts: dict[int, int] = {}
        for r in body_cov_rows:
            cov_counts[cov_by_row[r]] = cov_counts.get(cov_by_row[r], 0) + 1
        top_cnt = max(cov_counts.values())
        tied = [cov for cov, cnt in cov_counts.items() if cnt == top_cnt]
        expected_cov: int | None = None
        if len(tied) == 1:
            expected_cov = tied[0]
        elif ncols in tied and len(cov_counts) > 1:
            expected_cov = ncols
        if expected_cov is not None:
            for r in body_cov_rows:
                # Never refuse a full-width row whose covered cell count matches the table grid width.
                if cov_by_row[r] != expected_cov and cov_by_row[r] < ncols:
                    misaligned[r] = "cell_count_mismatch"

    comp_num_rows = [r for r in num_rows if r not in misaligned]
    if len(comp_num_rows) >= 3:
        for r in comp_num_rows:
            others = [o for o in comp_num_rows if o != r]
            n_num = [sum(1 for o in others if kinds_by_row[o][c] == "num") for c in range(ncols)]
            n_val = [sum(1 for o in others if kinds_by_row[o][c] in ("num", "placeholder")) for c in range(ncols)]
            n_text = [sum(1 for o in others if kinds_by_row[o][c] == "text") for c in range(ncols)]
            n_empty = [sum(1 for o in others if kinds_by_row[o][c] == "empty") for c in range(ncols)]
            min_val_rows = max(2, (len(others) + 1) // 2)
            value_cols = [c for c in range(ncols) if n_num[c] > n_text[c] and n_val[c] >= min_val_rows]
            if not value_cols:
                continue
            min_vc = value_cols[0]
            max_vc = value_cols[-1]
            ks = kinds_by_row[r]

            left_num_cols = [
                c
                for c in range(min_vc)
                if ks[c] == "num" and n_text[c] >= 1 and n_text[c] > n_num[c] and (c == 0 or n_text[c] >= 2 or n_num[c] == 0)
            ]
            if left_num_cols:
                c0 = left_num_cols[0]
                trailing_empty = ks[max_vc] == "empty" and n_val[max_vc] > n_empty[max_vc]
                text_in_val = any(
                    vc > c0
                    and ks[vc] == "text"
                    and n_text[vc] == 0
                    and n_val[vc] > n_empty[vc]
                    and any(rc > vc and n_text[rc] > 0 for rc in range(ncols))
                    for vc in value_cols
                )
                if trailing_empty or text_in_val:
                    misaligned[r] = "value_position_shifted_left"
                    continue

            right_num_cols = [c for c in range(max_vc + 1, ncols) if ks[c] == "num" and n_num[c] == 0]
            if right_num_cols:
                text_in_val = any(
                    (n_val[vc] > n_empty[vc]) and ks[vc] == "text" and n_text[vc] == 0
                    for vc in value_cols
                )
                leading_edge_hole = (
                    n_val[min_vc] > n_empty[min_vc]
                    and ks[min_vc] in ("empty", "text")
                    and n_text[min_vc] == 0
                )
                blank_hdr_overflow = any(n_text[c] == 0 and not col_leaves[c] for c in right_num_cols)
                shift_w = max(right_num_cols) - max_vc
                row_vc_cnt = sum(1 for c in range(min_vc, ncols) if ks[c] in ("num", "placeholder"))
                peer_vc_counts = [
                    sum(1 for c in range(min_vc, ncols) if kinds_by_row[o][c] in ("num", "placeholder"))
                    for o in others
                ]
                cnt_hist: dict[int, int] = {}
                for pvc in peer_vc_counts:
                    cnt_hist[pvc] = cnt_hist.get(pvc, 0) + 1
                modal_peer_vc = max(cnt_hist, key=lambda k: (cnt_hist[k], k)) if cnt_hist else 0
                edge_hole_run = all(
                    c < ncols and ks[c] in ("empty", "text") and n_text[c] == 0
                    for c in range(min_vc, min(min_vc + shift_w, ncols))
                )
                headed_shift = (
                    shift_w >= 1
                    and n_empty[min_vc] == 0
                    and edge_hole_run
                    and row_vc_cnt == modal_peer_vc
                    and any(n_text[c] == 0 for c in right_num_cols)
                )
                if (leading_edge_hole or text_in_val) and (text_in_val or blank_hdr_overflow or headed_shift):
                    misaligned[r] = "value_position_shifted_right"
    return misaligned


def table_section_banners(
    table: dict[str, Any],
    h_rows: int,
    cell_map: Mapping[tuple[int, int], dict[str, Any]],
    misaligned: Mapping[int, str],
    cand_rows: set[int],
) -> dict[int, str]:
    """Return the section rows of a table: grid row to section text.

    A section row is a body row with no value and no candidate whose only text spans the table
    (one cell across every column, or text in the first cell and nothing else), short enough to
    be a label. A table has sections only when at least two such rows each have result rows
    under them; one spanning row alone is not read as a section.
    """
    ncols = int(table["columns"])
    nrows = int(table["rows"])
    body_start = int(table.get("body_start", h_rows))
    origin_by_row: dict[int, list[dict[str, Any]]] = {}
    for c in table["cells"]:
        origin_by_row.setdefault(int(c["row"]), []).append(c)
    candidate_banners: dict[int, str] = {}
    for r in range(body_start, nrows):
        orig = origin_by_row.get(r, [])
        if not orig or r in cand_rows or r in misaligned:
            continue
        if any(read_cell_value(c.get("text") or "") is not None for c in orig):
            continue
        max_cs = max((int(c.get("column_span", 1)) for c in orig), default=0)
        banner_txt = ""
        if len(orig) == 1 and max_cs >= ncols:
            banner_txt = re.sub(r"\s+", " ", (orig[0].get("text") or "")).strip()
        elif ncols >= 2 and len(orig) == ncols:
            c0_txt = re.sub(r"\s+", " ", ((cell_map.get((r, 0)) or {}).get("text") or "")).strip()
            if (
                c0_txt
                and not re.search(r"\d", c0_txt)
                and all(not ((cell_map.get((r, c)) or {}).get("text") or "").strip() for c in range(1, ncols))
            ):
                banner_txt = c0_txt
        if (
            banner_txt
            and len(banner_txt) <= _SECTION_BANNER_RULES["max_chars"]
            and len(banner_txt.split()) <= _SECTION_BANNER_RULES["max_words"]
            and not banner_txt.endswith(".")
            and banner_txt[0] not in _SECTION_BANNER_RULES["footnote_marks"]
            and not is_non_result_row(banner_txt)
            and not _SECTION_NOTE_PREFIX.match(banner_txt)
        ):
            candidate_banners[r] = banner_txt

    banner_data_counts: dict[int, int] = {br: 0 for br in candidate_banners}
    cur_br: int | None = None
    for r in range(body_start, nrows):
        if r in candidate_banners:
            cur_br = r
        elif cur_br is not None and r in cand_rows:
            banner_data_counts[cur_br] += 1
    valid = {br: txt for br, txt in candidate_banners.items() if banner_data_counts.get(br, 0) > 0}
    return valid if len(valid) >= 2 else {}


def table_row_sections(
    table: dict[str, Any],
    h_rows: int,
    cell_map: Mapping[tuple[int, int], dict[str, Any]],
    misaligned: Mapping[int, str],
    cand_rows: set[int],
) -> dict[int, str]:
    """Return the section each body row sits under, for tables that have section rows.

    A refused row or a lone cell that is not a section row ends the current section, because
    the rows below it may belong to a group whose section line could not be read.
    """
    banners = table_section_banners(table, h_rows, cell_map, misaligned, cand_rows)
    if not banners:
        return {}
    ncols = int(table["columns"])
    body_start = int(table.get("body_start", h_rows))
    origin_count: dict[int, int] = {}
    for c in table["cells"]:
        origin_count[int(c["row"])] = origin_count.get(int(c["row"]), 0) + 1
    sections: dict[int, str] = {}
    cur = ""
    for r in range(body_start, int(table["rows"])):
        if r in banners:
            cur = banners[r]
            continue
        if r in misaligned or (origin_count.get(r, 0) == 1 and r not in cand_rows):
            cur = ""
            continue
        if cur:
            sections[r] = cur
    return sections


def _extract_stub_row_parts(
    table: dict[str, Any],
    h_rows: int,
    stub_cols: list[int],
    cell_map: Mapping[tuple[int, int], dict[str, Any]],
    misaligned: Mapping[int, str],
    *,
    include_all_grid_rows: bool = False,
) -> tuple[dict[int, list[str]], dict[int, str | None], list[tuple[int, tuple[str, ...]]]]:
    """Compute per-row stub label parts with right-column/banner/misaligned carry resets."""
    row_parts_by_row: dict[int, list[str]] = {}
    row_unresolved_by_row: dict[int, str | None] = {}
    all_rows_tuples: list[tuple[int, tuple[str, ...]]] = []
    ncols = int(table["columns"])
    nrows = int(table["rows"])
    body_start = int(table.get("body_start", h_rows))
    if not stub_cols or ncols <= 1:
        return row_parts_by_row, row_unresolved_by_row, all_rows_tuples

    origin_by_row: dict[int, list[dict[str, Any]]] = {}
    for c in table["cells"]:
        origin_by_row.setdefault(int(c["row"]), []).append(c)

    carry = [""] * len(stub_cols)
    # True for a label column whose group label may have been printed in a refused row.
    carry_refused = [False] * len(stub_cols)
    row_norm_keys: dict[int, tuple[str, ...]] = {}
    for r in range(body_start, nrows):
        orig = origin_by_row.get(r, [])
        all_header = bool(orig) and all(bool(c.get("header")) for c in orig)
        max_cs = max((int(c.get("column_span", 1)) for c in orig), default=0)
        banner = len(orig) == 1 and (max_cs >= ncols or not any(read_cell_value(c["text"]) is not None for c in orig))
        if all_header or banner:
            carry = [""] * len(stub_cols)
            carry_refused = [False] * len(stub_cols)
            continue
        if r in misaligned:
            if include_all_grid_rows:
                # A refused row still occupies a place in the table. List it as printed and as it
                # would read with the labels above filled down, so a count of rows that could
                # carry a given label never misses it.
                raw_parts = tuple(
                    (cell_map.get((r, sc)) or {}).get("text", "").strip()
                    for sc in stub_cols
                )
                filled_parts = tuple(p or carry[i] for i, p in enumerate(raw_parts))
                for variant in dict.fromkeys((raw_parts, filled_parts)):
                    clean = tuple(p for p in variant if p)
                    if clean:
                        all_rows_tuples.append((r, clean))
            carry = [""] * len(stub_cols)
            carry_refused = [True] * len(stub_cols)
            continue
        if len(stub_cols) == 1:
            c0 = cell_map.get((r, stub_cols[0]))
            raw0 = c0["text"].strip() if c0 and c0.get("text") else ""
            if include_all_grid_rows and raw0:
                all_rows_tuples.append((r, (raw0,)))
            continue
        parts: list[str] = []
        for idx_sc, sc in enumerate(stub_cols):
            c_sc = cell_map.get((r, sc))
            raw_txt = c_sc["text"].strip() if c_sc and c_sc.get("text") else ""
            if raw_txt:
                carry[idx_sc] = raw_txt
                carry_refused[idx_sc] = False
                for j in range(idx_sc + 1, len(stub_cols)):
                    carry[j] = ""
                    carry_refused[j] = False
            elif carry_refused[idx_sc]:
                row_unresolved_by_row[r] = "group_label_row_refused"
            parts.append(carry[idx_sc])
        row_parts_by_row[r] = parts
        row_norm_keys[r] = tuple(re.sub(r"\s+", " ", p).strip().lower() for p in parts)
        if include_all_grid_rows:
            clean_parts = tuple(p for p in parts if p)
            if clean_parts:
                all_rows_tuples.append((r, clean_parts))

    if len(stub_cols) >= 2:
        norm_counts: dict[tuple[str, ...], int] = {}
        for nk in row_norm_keys.values():
            if any(nk):
                norm_counts[nk] = norm_counts.get(nk, 0) + 1
        for r, nk in row_norm_keys.items():
            if any(nk) and norm_counts.get(nk, 0) >= 2:
                row_unresolved_by_row.setdefault(r, "duplicate_row_label")
    return row_parts_by_row, row_unresolved_by_row, all_rows_tuples


def _table_selectors(
    table: dict[str, Any],
    h_rows: int,
    cell_map: Mapping[tuple[int, int], dict[str, Any]],
    misaligned: Mapping[int, str],
    *,
    result_cells: list[tuple[int, int, list[str], str]],
    row_parts_by_row: dict[int, list[str]] | None,
    row_unresolved_by_row: dict[int, str | None],
) -> dict[str, Any]:
    """Decide what the locators of one table's result cells need to name one cell each.

    `result_cells` is (row, column, header path, row label) per cell that yields a candidate.
    The section goes into the row selector of a row whose label is also printed under another
    section, and the group headers into the column selector of a column whose leaf heading
    another result column shares. Elsewhere the selectors keep their short form. A row marked
    as a repeated label is resolved when its section makes it the only such row; the marker is
    cleared in `row_unresolved_by_row`.
    """
    cand_rows = {r for r, _, _, _ in result_cells}
    row_sections = table_row_sections(table, h_rows, cell_map, misaligned, cand_rows)

    def norm(text: str) -> str:
        return re.sub(r"\s+", " ", text).strip().lower()

    row_keys: dict[int, tuple[str, ...]] = {}
    for r, _, _, row_label in result_cells:
        if r in row_keys:
            continue
        parts = row_parts_by_row.get(r) if row_parts_by_row is not None else None
        row_keys[r] = tuple(norm(p) for p in parts) if parts is not None else (norm(row_label),)
    rows_by_key: dict[tuple[str, ...], list[int]] = {}
    for r, key in row_keys.items():
        if any(key):
            rows_by_key.setdefault(key, []).append(r)
    rows_needing_section: set[int] = set()
    for rows in rows_by_key.values():
        if len(rows) < 2:
            continue
        sections_here = [norm(row_sections.get(r, "")) for r in rows]
        for r, sec in zip(rows, sections_here):
            if not sec:
                continue
            rows_needing_section.add(r)
            if sections_here.count(sec) == 1 and row_unresolved_by_row.get(r) == "duplicate_row_label":
                row_unresolved_by_row[r] = None

    col_paths: dict[int, list[str]] = {}
    for _, col, path, _ in result_cells:
        col_paths.setdefault(col, [lvl.strip() for lvl in path if lvl.strip()])
    leaf_counts: dict[str, int] = {}
    for levels in col_paths.values():
        if levels:
            leaf_counts[norm(levels[-1])] = leaf_counts.get(norm(levels[-1]), 0) + 1
    column_selectors = {
        col: " | ".join(levels)
        for col, levels in col_paths.items()
        if len(levels) > 1 and leaf_counts[norm(levels[-1])] > 1
    }
    return {
        "row_sections": row_sections,
        "rows_needing_section": rows_needing_section,
        "column_selectors": column_selectors,
    }


def grid_row_label_tuples_by_row(
    table: dict[str, Any],
    metric_labels: dict[str, list[str]] | None = None,
) -> list[tuple[int, tuple[str, ...]]]:
    """Return (grid row, ordered stub-label tuple) for every non-header, non-banner row of a parsed grid table."""
    ml = metric_labels if metric_labels is not None else load_scheme_labels("metric", REPO_ROOT)
    h_rows, headers, _, _ = _headers_of(table)
    cell_map = _grid_cell_map(table)
    misaligned = _misaligned_body_rows(table, h_rows, cell_map, headers)
    stub_cols = table_stub_columns(table, ml, cell_map=cell_map)
    _, _, all_rows = _extract_stub_row_parts(
        table, h_rows, stub_cols, cell_map, misaligned, include_all_grid_rows=True
    )
    return all_rows


def grid_row_label_tuples(
    table: dict[str, Any],
    metric_labels: dict[str, list[str]] | None = None,
) -> list[tuple[str, ...]]:
    """Return ordered stub-label tuples for every non-header, non-banner row in a parsed grid table."""
    return [parts for _, parts in grid_row_label_tuples_by_row(table, metric_labels)]


def sheet_row_label_tuples(
    sheet: dict[str, Any],
    metric_labels: dict[str, list[str]] | None = None,
) -> list[tuple[str, ...]]:
    """Return stub-label tuples for every non-empty body row in a sheet grid descriptor."""
    ml = metric_labels if metric_labels is not None else load_scheme_labels("metric", REPO_ROOT)
    cmap = _grid_cell_map(sheet)
    stub_cols = table_stub_columns(sheet, ml, cell_map=cmap)
    if not stub_cols:
        return []
    body_start = int(sheet.get("body_start", sheet.get("header_rows", 1)))
    nrows = int(sheet.get("rows", 0))
    rows_out: list[tuple[str, ...]] = []
    for r in range(body_start, nrows):
        parts = tuple(
            ((cmap.get((r, sc)) or {}).get("text") or "").strip()
            for sc in stub_cols
        )
        clean = tuple(p for p in parts if p)
        if clean:
            rows_out.append(clean)
    return rows_out


def extract_markup_candidates(
    *,
    raw_bytes: bytes,
    copy_kind: str,
    source_id: str,
    obj_sha: str,
    root: Path,
    store_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    markup, enc = decode_text_bytes(raw_bytes)
    is_html = copy_kind == "html"
    skip = HTML_SKIP if is_html else XML_SKIP
    bfn = html_boundary if is_html else xml_boundary
    text_norm = "html-text@1" if is_html else "europepmc-fulltext-xml@1"
    media_type = "text/html" if is_html else "application/xml"

    # Compute raw scan and tidy layer text matching xmlLayer / htmlLayer exactly.
    raw_text = scan_raw(markup, skip, bfn)
    layer_text, _ = tidy_traced(raw_text)
    layer_bytes = layer_text.encode("utf-8")
    layer_sha = sha256_bytes(layer_bytes)

    grid, grid_check_text = grid_of(markup, copy_kind, layer_sha)
    if grid_check_text != layer_text:
        raise RuntimeError(f"grid scan drifted from text layer for {source_id}")

    index = LayerTextIndex(layer_text, layer_sha, text_norm)
    grid_bytes = serialise_grid(grid).encode("utf-8") if grid["tables"] else None
    grid_sha = sha256_bytes(grid_bytes) if grid_bytes is not None else None

    decider = build_decider(root, records=store_records)
    candidates: list[dict[str, Any]] = []
    misaligned_rows: list[dict[str, Any]] = []
    for table in sorted(grid["tables"], key=lambda t: t["index"]):
        h_rows, headers, h_source, h_rule = _headers_of(table)
        t_label = table["label"]["text"] if table.get("label") else ""
        caption = table["caption"]["text"] if table.get("caption") else ""
        label_col = 0 if table["columns"] > 1 else -1
        cell_map = _grid_cell_map(table)
        misaligned = _misaligned_body_rows(table, h_rows, cell_map, headers)
        for mr in sorted(misaligned):
            misaligned_rows.append({"table_index": table["index"], "row": mr, "reason": misaligned[mr]})

        col_cand_counts: dict[int, int] = {}
        for cell in table["cells"]:
            if cell["header"] or cell["row"] < h_rows or cell["row"] in misaligned:
                continue
            if cell["column"] == label_col:
                continue
            if cell["start"] is None or cell["end"] is None:
                continue
            if read_cell_value(cell["text"]) is None:
                continue
            col_cand_counts[int(cell["column"])] = col_cand_counts.get(int(cell["column"]), 0) + 1

        stub_cols = table_stub_columns(table, decider.metrics, col_cand_counts=col_cand_counts, cell_map=cell_map)
        row_parts_by_row: dict[int, list[str]] = {}
        row_unresolved_by_row: dict[int, str | None] = {}
        if label_col >= 0 and len(stub_cols) >= 2:
            row_parts_by_row, row_unresolved_by_row, _ = _extract_stub_row_parts(
                table, h_rows, stub_cols, cell_map, misaligned, include_all_grid_rows=False
            )

        row_labels = []
        for r in range(h_rows, table["rows"]):
            if r in misaligned:
                continue
            lbl_cell = cell_map.get((r, label_col)) if label_col >= 0 else None
            row_labels.append(lbl_cell["text"].strip() if lbl_cell else "")
        head_leaves = [(heading_levels(lvls)[0] if heading_levels(lvls) else "") for lvls in headers]
        orientation = orientation_of(decider, row_labels, head_leaves)
        metric_context = table_metric_context(decider.metrics, [*head_leaves, *row_labels])

        def read_result_cell(cell: dict[str, Any]) -> tuple[Any, list[str], list[str], dict[str, Any] | None, str] | None:
            if cell["header"] or cell["row"] < h_rows:
                return None
            if cell["column"] == label_col:
                return None
            if cell["start"] is None or cell["end"] is None:
                return None
            if cell["row"] in misaligned:
                return None
            path = headers[cell["column"]] if cell["column"] < len(headers) else []
            levels = heading_levels(path)
            label_cell = cell_map.get((cell["row"], label_col)) if label_col >= 0 else None
            row_label = label_cell["text"].strip() if label_cell else ""
            parsed = read_cell_value(cell["text"])
            if parsed is None and names_resource_metric(decider.metrics, [*levels, row_label], metric_context):
                parsed = read_cell_value(cell["text"], resource_units=True)
            if parsed is None:
                return None
            return parsed, path, levels, label_cell, row_label

        ordered_cells = sorted(table["cells"], key=lambda c: (c["row"], c["column"]))
        result_cells = [(cell, read) for cell in ordered_cells if (read := read_result_cell(cell)) is not None]
        selectors = _table_selectors(
            table,
            h_rows,
            cell_map,
            misaligned,
            result_cells=[(int(cell["row"]), int(cell["column"]), read[1], read[4]) for cell, read in result_cells],
            row_parts_by_row=row_parts_by_row if len(stub_cols) >= 2 else None,
            row_unresolved_by_row=row_unresolved_by_row,
        )

        for cell, read in result_cells:
            parsed, path, levels, label_cell, row_label = read
            num_val, spread = parsed

            h_row = _header_row_for(table, h_rows, cell["column"], cell_map) if h_rows > 0 else None
            header_cell = cell_map.get((h_row, cell["column"])) if h_row is not None else None
            assess_text = caption if caption else t_label

            in_rows = orientation == "systems_in_rows"
            fields, undecided = decide_cell(
                decider,
                metric_levels=levels if in_rows else ([] if not row_label else [row_label]),
                metric_read_from="column_header" if in_rows else "row_label",
                metric_context=metric_context,
                system_text=row_label if in_rows else (levels[0] if levels else ""),
                system_read_from="row_label" if in_rows else "column_header",
                assessment_text=assess_text,
                assessment_read_from="caption" if caption else "table_label",
                printed_value=cell["text"],
                header_present=(len(levels) > 0) if in_rows else bool(row_label),
                header_reason="no_header_marked" if h_source == "none" else "header_blank",
            )
            span = index.span_of_points(cell["start"], cell["end"])
            r_span = (
                index.span_of_points(label_cell["start"], label_cell["end"])
                if label_cell and label_cell["start"] is not None and label_cell["end"] is not None
                else None
            )
            c_span = (
                index.span_of_points(header_cell["start"], header_cell["end"])
                if header_cell and header_cell["start"] is not None and header_cell["end"] is not None
                else None
            )
            candidates.append(
                build_candidate(
                    source_id=source_id,
                    layer_sha256=layer_sha,
                    normaliser=text_norm,
                    route="grid_cell",
                    grid_layer_sha256=grid_sha,
                    anchor={"kind": "table", "index": table["index"], "label": t_label, "caption": caption},
                    position={"row": cell["row"], "column": cell["column"], "basis": "grid"},
                    row_label=row_label,
                    row_label_parts=row_parts_by_row.get(cell["row"]) if len(stub_cols) >= 2 else ([row_label] if row_label.strip() else []),
                    row_label_unresolved=row_unresolved_by_row.get(cell["row"]) if len(stub_cols) >= 2 else None,
                    row_section=selectors["row_sections"].get(cell["row"]),
                    section_in_row_selector=cell["row"] in selectors["rows_needing_section"],
                    column_selector=selectors["column_selectors"].get(cell["column"]),
                    column_header=path,
                    header_source=h_source,
                    header_rule=h_rule,
                    fields=fields,
                    printed_value=cell["text"],
                    numeric_value=num_val,
                    uncertainty_printed=spread,
                    span=span,
                    row_label_span=r_span,
                    column_header_span=c_span,
                    address=None,
                    undecided=undecided,
                )
            )

    layer_entries = [
        {
            "bytes": len(layer_bytes),
            "container_path": None,
            "derivation": f"{text_norm} decode {enc} then tags" if is_html else text_norm,
            "derived_from": obj_sha,
            "encoding": "utf-8",
            "identity": obj_sha == layer_sha,
            "layer_sha256": layer_sha,
            "media_type": media_type,
            "metrics": {"characters": len(layer_text)},
            "normaliser": text_norm,
            "object_sha256": obj_sha,
            "sanity": "pass",
            "sanity_reasons": [],
            "source_ids": [source_id],
            "store": "local-cache",
            "tool": text_norm,
            "tool_version": text_norm.split("@")[1],
            "visibility": "restricted",
        }
    ]
    if grid_bytes is not None and grid_sha is not None:
        layer_entries.append(
            {
                "bytes": len(grid_bytes),
                "container_path": None,
                "derivation": f"{grid['normaliser']} over {layer_sha}",
                "derived_from": obj_sha,
                "encoding": "utf-8",
                "identity": False,
                "layer_sha256": grid_sha,
                "media_type": "application/x-ndjson",
                "metrics": {"characters": len(grid_bytes.decode("utf-8"))},
                "normaliser": grid["normaliser"],
                "object_sha256": obj_sha,
                "sanity": "pass",
                "sanity_reasons": [],
                "source_ids": [source_id],
                "store": "local-cache",
                "tool": grid["normaliser"],
                "tool_version": "1",
                "visibility": "restricted",
            }
        )

    return {
        "layer_text": layer_text,
        "layer_sha256": layer_sha,
        "grid_sha256": grid_sha,
        "grid_bytes": grid_bytes,
        "layer_entries": layer_entries,
        "tables": len(grid["tables"]),
        "candidates": candidates,
        "misaligned_rows": misaligned_rows,
    }


_A1_REF_RE = re.compile(r"^\$?([A-Za-z]{1,7})\$?([0-9]{1,7})$")
_SHEET_BLOCK_RE = re.compile(r"^\f# sheet\t([0-9]+)\t([^\t\n]*)\t([^\n]*)$")
_MAX_LEADING_HEADER_SCAN = 20


def column_label(column: int) -> str:
    """Convert a 1-based column index to its OOXML A1 column letters."""
    if column < 1:
        return ""
    out = ""
    n = column
    while n > 0:
        n -= 1
        out = chr(65 + (n % 26)) + out
        n //= 26
    return out


def parse_a1_reference(reference: str) -> tuple[int, int] | None:
    """Parse an A1 cell reference into 1-based (row, column), or None if invalid."""
    m = _A1_REF_RE.match(reference.strip())
    if not m:
        return None
    col = 0
    for ch in m.group(1).upper():
        col = col * 26 + (ord(ch) - 64)
    row = int(m.group(2))
    if row <= 0 or col <= 0:
        return None
    return row, col


def escape_sheet_cell(value: str) -> str:
    """Escape tabs, newlines, backslashes, and control characters matching sheet.ts."""
    out: list[str] = []
    for ch in value:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\f":
            out.append("\\f")
        elif code < 0x20 or code == 0x7F:
            out.append(f"\\x{code:02x}")
        else:
            out.append(ch)
    return "".join(out)


def unescape_sheet_cell(field: str) -> str:
    """Reverse escape_sheet_cell matching sheet.ts."""
    if "\\" not in field:
        return field
    out: list[str] = []
    i = 0
    n = len(field)
    while i < n:
        if field[i] != "\\":
            out.append(field[i])
            i += 1
            continue
        if i + 1 >= n:
            out.append("\\")
            break
        nxt = field[i + 1]
        if nxt == "\\":
            out.append("\\")
            i += 2
        elif nxt == "t":
            out.append("\t")
            i += 2
        elif nxt == "n":
            out.append("\n")
            i += 2
        elif nxt == "r":
            out.append("\r")
            i += 2
        elif nxt == "f":
            out.append("\f")
            i += 2
        elif nxt == "x" and i + 3 < n and re.match(r"^[0-9a-f]{2}$", field[i + 2 : i + 4]):
            out.append(chr(int(field[i + 2 : i + 4], 16)))
            i += 4
        else:
            out.append("\\")
            i += 1
    return "".join(out)


def _xml_text_skipping_phonetic(elem: ET.Element) -> str:
    """Collect `<t>` text descendants under an XML node while skipping phonetic runs (`rPh`)."""
    local = elem.tag.split("}", 1)[-1]
    if local in ("rPh", "phoneticPr"):
        return ""
    if local == "t":
        parts = [elem.text or ""]
        for ch in elem:
            parts.append(_xml_text_skipping_phonetic(ch))
            if ch.tail:
                parts.append(ch.tail)
        return "".join(parts)
    parts = []
    for ch in elem:
        parts.append(_xml_text_skipping_phonetic(ch))
    return "".join(parts)


def ooxml_sheet_tsv(raw_bytes: bytes) -> str:
    """Render an XLSX package to ooxml-sheet-tsv@1 text matching shared/archive/layers/office/sheet.ts."""
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        parts_lower = {name.lower(): name for name in zf.namelist()}

        def read_part(path_str: str) -> str | None:
            actual = parts_lower.get(path_str.lower())
            if not actual:
                return None
            return zf.read(actual).decode("utf-8", errors="replace")

        strings: list[str] = []
        sst_text = read_part("xl/sharedStrings.xml")
        if sst_text is not None:
            sst_root = ET.fromstring(sst_text)
            for si in sst_root:
                if si.tag.split("}", 1)[-1] == "si":
                    strings.append(_xml_text_skipping_phonetic(si))

        wb_text = read_part("xl/workbook.xml")
        if wb_text is None:
            return ""
        rel_map: dict[str, str] = {}
        rels_text = read_part("xl/_rels/workbook.xml.rels")
        if rels_text is not None:
            rels_root = ET.fromstring(rels_text)
            for rel in rels_root:
                if rel.tag.split("}", 1)[-1].lower() == "relationship":
                    rid = rel.attrib.get("Id") or rel.attrib.get("id")
                    tgt = rel.attrib.get("Target") or rel.attrib.get("target")
                    if rid and tgt:
                        rel_map[rid] = tgt

        wb_root = ET.fromstring(wb_text)
        sheets_meta: list[tuple[str, str]] = []
        for el in wb_root.iter():
            if el.tag.split("}", 1)[-1] == "sheet":
                name = el.attrib.get("name") or f"sheet{len(sheets_meta) + 1}"
                rid = next((v for k, v in el.attrib.items() if k.split("}", 1)[-1] == "id"), None)
                tgt = rel_map.get(rid) if rid else None
                if tgt is None:
                    sh_path = f"xl/worksheets/sheet{len(sheets_meta) + 1}.xml"
                elif tgt.startswith("/"):
                    sh_path = tgt.lstrip("/")
                else:
                    sh_path = f"xl/{tgt}"
                sheets_meta.append((name, sh_path))

        out_parts: list[str] = []
        for idx, (sh_name, sh_path) in enumerate(sheets_meta, 1):
            sh_text = read_part(sh_path)
            by_row: dict[int, dict[int, str]] = {}
            last_row = 0
            last_col = 0
            if sh_text is not None:
                sroot = ET.fromstring(sh_text)
                row_num = 0
                for row_el in sroot.iter():
                    if row_el.tag.split("}", 1)[-1] != "row":
                        continue
                    r_attr = row_el.attrib.get("r")
                    row_num = int(r_attr) if r_attr and r_attr.isdigit() and int(r_attr) > 0 else row_num + 1
                    col_num = 0
                    for c_el in row_el:
                        if c_el.tag.split("}", 1)[-1] != "c":
                            continue
                        ref = c_el.attrib.get("r")
                        parsed_ref = parse_a1_reference(ref) if ref else None
                        if parsed_ref:
                            row_num, col_num = parsed_ref
                        else:
                            col_num += 1
                        ctype = c_el.attrib.get("t", "")
                        val = ""
                        for child in c_el:
                            ctag = child.tag.split("}", 1)[-1]
                            if ctag == "v":
                                raw_v = child.text or ""
                                if ctype == "s":
                                    if raw_v.isdigit() and 0 <= int(raw_v) < len(strings):
                                        val = strings[int(raw_v)]
                                else:
                                    val = raw_v
                                break
                            elif ctag == "is":
                                val = _xml_text_skipping_phonetic(child)
                                break
                        if val != "":
                            by_row.setdefault(row_num, {})[col_num] = val
                            if row_num > last_row:
                                last_row = row_num
                            if col_num > last_col:
                                last_col = col_num
            rng = "empty" if last_row == 0 else f"A1:{column_label(last_col)}{last_row}"
            out_parts.append(f"\f# sheet\t{idx}\t{escape_sheet_cell(sh_name)}\t{rng}\n")
            for r in range(1, last_row + 1):
                rmap = by_row.get(r)
                if not rmap:
                    out_parts.append("\n")
                    continue
                width = max(rmap.keys())
                fields = [escape_sheet_cell(rmap.get(c, "")) for c in range(1, width + 1)]
                out_parts.append("\t".join(fields) + "\n")
        return "".join(out_parts)


def _sheet_blocks(index: LayerTextIndex) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for line_no, line in enumerate(index.lines):
        m = _SHEET_BLOCK_RE.match(line)
        if not m:
            continue
        if blocks:
            blocks[-1]["rows"] = line_no - blocks[-1]["header_line"] - 1
        blocks.append(
            {
                "index": int(m.group(1)),
                "name": unescape_sheet_cell(m.group(2)),
                "range": m.group(3),
                "header_line": line_no,
                "rows": 0,
            }
        )
    if blocks:
        trailing = len(index.lines) - 1 if len(index.lines) > 0 and index.lines[-1] == "" else len(index.lines)
        blocks[-1]["rows"] = trailing - blocks[-1]["header_line"] - 1
    return blocks


def _fields_of_line(index: LayerTextIndex, line: int) -> list[dict[str, Any]]:
    text = index.lines[line] if 0 <= line < len(index.lines) else ""
    base = index.points[line] if 0 <= line < len(index.points) else 0
    fields: list[dict[str, Any]] = []
    pos = 0
    while True:
        tab = text.find("\t", pos)
        end = len(text) if tab < 0 else tab
        fields.append({"text": text[pos:end], "from": base + pos, "to": base + end})
        if tab < 0:
            return fields
        pos = tab + 1


def _detect_sheet_structure(
    index: LayerTextIndex,
    block: dict[str, Any],
    metric_labels: dict[str, list[str]],
) -> dict[str, Any]:
    val_of = lambda f: "" if f is None else unescape_sheet_cell(f["text"])
    r1_fields = _fields_of_line(index, block["header_line"] + 1)
    r1_text = [val_of(f).strip() for f in r1_fields]
    non_empty1 = sum(1 for t in r1_text if t)

    header_row = 1
    header_source = "first_row"
    header_rule: str | None = None
    caption = ""
    headings = r1_fields
    heading_text = r1_text

    if non_empty1 <= 1 and block["rows"] >= 2:
        scan_limit = min(block["rows"] - 1, _MAX_LEADING_HEADER_SCAN)
        for r in range(2, scan_limit + 1):
            flds = _fields_of_line(index, block["header_line"] + r)
            texts = [val_of(f).strip() for f in flds]
            if sum(1 for t in texts if t) < 2:
                continue
            has_body_num = False
            for br in range(r + 1, block["rows"] + 1):
                bf = _fields_of_line(index, block["header_line"] + br)
                for col_i in range(2, len(bf) + 1):
                    if read_cell_value(val_of(bf[col_i - 1])) is not None:
                        has_body_num = True
                        break
                if has_body_num:
                    break
            if not has_body_num:
                continue
            header_row = r
            header_source = "inferred"
            header_rule = "leading_title_skip@1"
            headings = flds
            heading_text = texts
            for tr in range(1, header_row):
                tf = _fields_of_line(index, block["header_line"] + tr)
                first_txt = next((val_of(f).strip() for f in tf if val_of(f).strip()), "")
                if first_txt:
                    caption = first_txt
                    break
            break

    stub_cols: list[int] = []
    if len(heading_text) > 1:
        heading_context = table_metric_context(metric_labels, heading_text)
        stub_cols.append(1)
        for col_i in range(2, len(heading_text) + 1):
            hdr = heading_text[col_i - 1]
            if hdr and resolve_metric_heading(metric_labels, hdr, context_metrics=heading_context)[0] is not None:
                break
            non_empty_col = 0
            numeric_col = 0
            for r in range(header_row + 1, block["rows"] + 1):
                bf = _fields_of_line(index, block["header_line"] + r)
                val = val_of(bf[col_i - 1]).strip() if col_i - 1 < len(bf) else ""
                if val:
                    non_empty_col += 1
                    if read_cell_value(val) is not None:
                        numeric_col += 1
                        break
            if numeric_col == 0 and non_empty_col > 0:
                stub_cols.append(col_i)
            else:
                break

    return {
        "header_row": header_row,
        "header_source": header_source,
        "header_rule": header_rule,
        "caption": caption,
        "headings": headings,
        "heading_text": heading_text,
        "stub_cols": stub_cols,
    }


def sheet_grids_of(raw_bytes: bytes, root: Path) -> list[dict[str, Any]]:
    """Build grid-compatible descriptors for sheets in an XLSX file, for kb/promote.py."""
    layer_text = ooxml_sheet_tsv(raw_bytes)
    if not layer_text:
        return []
    layer_sha = sha256_bytes(layer_text.encode("utf-8"))
    index = LayerTextIndex(layer_text, layer_sha, "ooxml-sheet-tsv@1")
    metric_labels = load_scheme_labels("metric", root)
    val_of = lambda f: "" if f is None else unescape_sheet_cell(f["text"])
    grids: list[dict[str, Any]] = []

    for block in _sheet_blocks(index):
        if block["rows"] < 1:
            continue
        struct = _detect_sheet_structure(index, block, metric_labels)
        header_row = struct["header_row"]
        heading_text = struct["heading_text"]
        stub_cols = struct["stub_cols"]
        multi_stub = len(stub_cols) >= 2
        row_width = len(heading_text)
        row_fields_by_r: dict[int, list[str]] = {}
        for r in range(header_row + 1, block["rows"] + 1):
            flds = _fields_of_line(index, block["header_line"] + r)
            texts = [val_of(f).strip() for f in flds]
            row_fields_by_r[r] = texts
            if len(texts) > row_width:
                row_width = len(texts)

        headers = [[heading_text[c] if c < len(heading_text) else ""] for c in range(row_width)]
        cells: list[dict[str, Any]] = []
        for c in range(row_width):
            txt = heading_text[c] if c < len(heading_text) else ""
            cells.append(
                {
                    "row": header_row - 1,
                    "column": c,
                    "row_span": 1,
                    "column_span": 1,
                    "header": True,
                    "text": txt,
                    "start": 0 if txt else None,
                    "end": 1 if txt else None,
                }
            )

        last_stub0 = ""
        for r in range(header_row + 1, block["rows"] + 1):
            texts = row_fields_by_r[r]
            if not any(texts):
                last_stub0 = ""
                continue
            r_cells = list(texts)
            if stub_cols:
                s0 = texts[0] if texts else ""
                if s0:
                    if multi_stub:
                        last_stub0 = s0
                elif multi_stub and last_stub0:
                    if any((sc - 1 < len(texts) and texts[sc - 1]) for sc in stub_cols[1:]):
                        if not r_cells:
                            r_cells = [""]
                        r_cells[0] = last_stub0
            for c, txt in enumerate(r_cells):
                if txt:
                    cells.append(
                        {
                            "row": r - 1,
                            "column": c,
                            "row_span": 1,
                            "column_span": 1,
                            "header": False,
                            "text": txt,
                            "start": 0,
                            "end": 1,
                        }
                    )

        grids.append(
            {
                "index": block["index"],
                "label": {"text": block["name"]},
                "caption": {"text": struct["caption"]} if struct["caption"] else None,
                "header_rows": 1,
                "body_start": header_row,
                "rows": block["rows"],
                "columns": row_width,
                "headers": headers,
                "cells": cells,
            }
        )
    return grids


def extract_sheet_candidates(
    *,
    raw_bytes: bytes,
    source_id: str,
    obj_sha: str,
    root: Path,
    store_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Extract candidates from XLSX sheets matching shared/omics/extract/sheet-pass.ts."""
    layer_text = ooxml_sheet_tsv(raw_bytes)
    layer_bytes = layer_text.encode("utf-8")
    layer_sha = sha256_bytes(layer_bytes)
    text_norm = "ooxml-sheet-tsv@1"
    index = LayerTextIndex(layer_text, layer_sha, text_norm)
    decider = build_decider(root, records=store_records)
    val_of = lambda f: "" if f is None else unescape_sheet_cell(f["text"])
    candidates: list[dict[str, Any]] = []
    blocks = _sheet_blocks(index)

    for block in blocks:
        if block["rows"] < 1:
            continue
        struct = _detect_sheet_structure(index, block, decider.metrics)
        header_row = struct["header_row"]
        header_source = struct["header_source"]
        header_rule = struct["header_rule"]
        caption = struct["caption"]
        headings = struct["headings"]
        heading_text = struct["heading_text"]
        stub_cols = struct["stub_cols"]
        label_col = stub_cols[0] if stub_cols else -1
        multi_stub = len(stub_cols) >= 2

        resolved_row_labels: list[tuple[str, dict[str, Any] | None]] = []
        last_stub0_text = ""
        last_stub0_field: dict[str, Any] | None = None
        for r in range(header_row + 1, block["rows"] + 1):
            flds = _fields_of_line(index, block["header_line"] + r)
            if not any(val_of(f).strip() for f in flds):
                last_stub0_text = ""
                last_stub0_field = None
                resolved_row_labels.append(("", None))
                continue
            raw_field = flds[label_col - 1] if (label_col >= 1 and label_col - 1 < len(flds)) else None
            raw_text = val_of(raw_field).strip()
            if raw_text:
                if multi_stub:
                    last_stub0_text = raw_text
                    last_stub0_field = raw_field
                resolved_row_labels.append((raw_text, raw_field))
            elif multi_stub and last_stub0_text:
                has_sec = any(
                    sc - 1 < len(flds) and val_of(flds[sc - 1]).strip()
                    for sc in stub_cols[1:]
                )
                if has_sec:
                    resolved_row_labels.append((last_stub0_text, last_stub0_field))
                else:
                    resolved_row_labels.append(("", None))
            else:
                resolved_row_labels.append(("", None))

        resolved_row_labels_list = [rl for rl, _ in resolved_row_labels]
        orientation = orientation_of(decider, resolved_row_labels_list, heading_text)
        metric_context = table_metric_context(decider.metrics, [*heading_text, *resolved_row_labels_list])
        for r in range(header_row + 1, block["rows"] + 1):
            flds = _fields_of_line(index, block["header_line"] + r)
            row_label, label_span_field = resolved_row_labels[r - (header_row + 1)]
            for col_i in range(1, len(flds) + 1):
                if col_i == label_col:
                    continue
                fld = flds[col_i - 1]
                printed = val_of(fld)
                if not printed.strip():
                    continue
                heading = heading_text[col_i - 1] if col_i - 1 < len(heading_text) else ""
                parsed = read_cell_value(printed)
                if parsed is None and names_resource_metric(decider.metrics, [heading, row_label], metric_context):
                    parsed = read_cell_value(printed, resource_units=True)
                if parsed is None:
                    continue
                num_val, spread = parsed

                levels = heading_levels([heading]) if heading else []
                in_rows = orientation == "systems_in_rows"
                fields, undecided = decide_cell(
                    decider,
                    metric_levels=levels if in_rows else ([] if not row_label else [row_label]),
                    metric_read_from="column_header" if in_rows else "row_label",
                    metric_context=metric_context,
                    system_text=row_label if in_rows else heading,
                    system_read_from="row_label" if in_rows else "column_header",
                    assessment_text=block["name"],
                    assessment_read_from="sheet_name",
                    printed_value=printed,
                    header_present=(len(levels) > 0) if in_rows else bool(row_label),
                    header_reason="header_blank",
                )
                ref = f"{column_label(col_i)}{r}"
                h_fld = headings[col_i - 1] if col_i - 1 < len(headings) else None
                r_span = (
                    index.span_of_points(label_span_field["from"], label_span_field["to"])
                    if label_span_field is not None and label_span_field["to"] > label_span_field["from"]
                    else None
                )
                c_span = (
                    index.span_of_points(h_fld["from"], h_fld["to"])
                    if h_fld is not None and val_of(h_fld).strip()
                    else None
                )
                candidates.append(
                    build_candidate(
                        source_id=source_id,
                        layer_sha256=layer_sha,
                        normaliser=text_norm,
                        route="sheet_cell",
                        grid_layer_sha256=None,
                        anchor={"kind": "sheet", "index": block["index"], "label": block["name"], "caption": caption},
                        position={"row": r, "column": col_i, "basis": "a1"},
                        row_label=row_label,
                        column_header=[heading] if heading else [],
                        header_source=header_source,
                        header_rule=header_rule,
                        fields=fields,
                        printed_value=printed,
                        numeric_value=num_val,
                        uncertainty_printed=spread,
                        span=index.span_of_points(fld["from"], fld["to"]),
                        row_label_span=r_span,
                        column_header_span=c_span,
                        address={"kind": "sheet_cell", "value": ref, "raw": f"cell {ref}"},
                        undecided=undecided,
                    )
                )

    layer_entries = [
        {
            "bytes": len(layer_bytes),
            "container_path": None,
            "derivation": text_norm,
            "derived_from": obj_sha,
            "encoding": "utf-8",
            "identity": obj_sha == layer_sha,
            "layer_sha256": layer_sha,
            "media_type": "text/tab-separated-values",
            "metrics": {"characters": len(layer_text)},
            "normaliser": text_norm,
            "object_sha256": obj_sha,
            "sanity": "pass",
            "sanity_reasons": [],
            "source_ids": [source_id],
            "store": "local-cache",
            "tool": text_norm,
            "tool_version": text_norm.split("@")[1],
            "visibility": "restricted",
        }
    ]
    return {
        "layer_text": layer_text,
        "layer_sha256": layer_sha,
        "layer_entries": layer_entries,
        "tables": len(blocks),
        "candidates": candidates,
    }
