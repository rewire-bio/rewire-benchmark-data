"""Which names of a database denote the same thing, said pair by pair for a person to check.

The database joins the spellings of a name that differ only in case, spaces and punctuation. This
joins the ones spelling cannot: a formula and its abbreviation, a long form and a short one.

It is done in two steps so that the same names give the same answer on every run, and a paper added
later changes only the answers its names touch. Code lists the pairs worth asking about
(`candidates`): names of one kind that share words, a beginning or a citation, a short form and what it could
shorten, a pair a paper defines, and a pair a knowledge base of other papers counts as one name.
Then each name is put to a session with the names it might be the same as, in a fixed order, and
the session says which are (`task`); an answer is stored under the name and its list, so it is asked
once. The pairs said to be the same are closed into groups. The groups are proposals:
`pipeline curate` writes them to a file a person can edit, and the database is built from that file.
"""

from __future__ import annotations

import hashlib
import http.client
import re
import urllib.error
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from kb.pipeline.agent import blocks
from kb.pipeline.agent.harness import Runner, Task
from kb.pipeline.agent.tools import Transcript

PROMPT = Path(__file__).with_name("same.md")
NUDGE = (
    "You stopped before answering. Call same with the listed names that denote the same thing (none: an empty list)."
)
NAMES = 300  # names of one kind that are looked at, the most printed first
PARTNERS = 40  # names one name is put beside in a session
RARE = 4  # a word in at most this many names of a kind is worth a look when two names share it
BEGINNING = 5  # letters two names begin with alike to be worth a look
SAME_ARGS = {
    "type": "object",
    "properties": {"names": {"type": "array", "items": {"type": "string"}}, "why": {"type": "string"}},
    "required": ["names", "why"],
}
WORD = re.compile(r"[^\W_]+")
CITED = re.compile(
    r"[(\[]([^()\[\]]*\b(?:1[89]|20)\d\d[a-z]?)[)\]]\W*$"
)  # a bracket that ends the name and holds a year
SKIPPED = {"et", "al", "the", "of", "and"}

Kinds = dict[str, list[dict[str, Any]]]


def words(name: str) -> list[str]:
    return [w for w in WORD.findall(name.casefold()) if w not in SKIPPED]


def shortens(short: str, long: str) -> bool:
    """Whether the letters of `short` are in `long` in order, from its first letter on."""
    rest = iter(long)
    return short[:1] == long[:1] and all(letter in rest for letter in short)


def cited(name: str) -> str:
    """The citation a name ends with, as its letters and digits, or nothing."""
    found = CITED.search(name)
    return "".join(WORD.findall(found.group(1).casefold())) if found else ""


def worth_asking(a: str, b: str, rare: set[str], defined: set[tuple[str, str]], known: dict[str, str]) -> bool:
    """Whether two names of one kind might denote one thing, by spelling, a definition or the knowledge base."""
    wa, wb = words(a), words(b)
    ja, jb = "".join(wa), "".join(wb)
    if not ja or not jb:
        return False
    if (ja, jb) in defined or (jb, ja) in defined or (a in known and known.get(a) == known.get(b)):
        return True
    if set(wa) <= set(wb) or set(wb) <= set(wa) or set(wa) & set(wb) & rare:
        return True
    if (ja[:BEGINNING] == jb[:BEGINNING] and min(len(ja), len(jb)) >= BEGINNING) or cited(a) == cited(b) != "":
        return True
    initials_a, initials_b = "".join(w[0] for w in wa), "".join(w[0] for w in wb)
    for short, long, initials in ((ja, jb, initials_b), (jb, ja, initials_a)):
        if len(short) < len(long) and short.isalpha() and (initials.startswith(short) or shortens(short, long)):
            return True
    return False


def candidates(
    kinds: Kinds, defined: list[tuple[str, str]], known: dict[str, dict[str, str]]
) -> list[tuple[str, str, list[str]]]:
    """(kind, name, the later names it might be the same as), in the order of the kind and of the names."""
    spelled = {("".join(words(s)), "".join(words(long))) for s, long in defined}
    out = []
    for kind, listed in sorted(kinds.items()):
        names = sorted(n["name"] for n in listed[:NAMES])
        counted = Counter(w for n in names for w in set(words(n)))
        rare = {w for w, n in counted.items() if n <= RARE and not w.isdigit() and len(w) > 2}
        for i, name in enumerate(names):
            beside = [b for b in names[i + 1 :] if worth_asking(name, b, rare, spelled, known.get(kind, {}))]
            if beside:
                out.append((kind, name, beside[:PARTNERS]))
    return out


def task(kind: str, name: str, beside: list[str], evidence: list[str], where: tuple[str, ...] | list[str] = ()) -> Task:
    """The session for one name. Its answer is {"names": the listed names that are the same thing, "why"}."""
    from claude_agent_sdk import tool

    answers: list[dict] = []
    transcript = Transcript()

    @tool("same", "Say which of the listed names denote the same thing as the name (none: an empty list).", SAME_ARGS)
    async def same(args: dict) -> dict:
        given = args.get("names")
        names = list(dict.fromkeys(str(n) for n in given)) if isinstance(given, list) else None
        unknown = [n for n in names or [] if n not in beside]
        if names is None or unknown:
            text = (
                f"Refused: {'not listed: ' + ', '.join(unknown) if unknown else 'names is a list of names as listed'}"
            )
        else:
            answers[:] = [{"names": names, "why": " ".join(str(args.get("why", "")).split())}]
            text = "Recorded."
        transcript.add("same", args, text)
        return {"content": [{"type": "text", "text": text}]}

    lines = [f"Kind: {kind}", f"Name: {name}", "", "Names it might be the same as:", *(f"- {b}" for b in beside)]
    lines += ["", "What is known about these names:", *(f"- {e}" for e in evidence)] if evidence else []
    lines += ["", "Where the names are printed:", *(f"- {w}" for w in where)] if where else []
    prompt = "\n".join(lines)
    key = hashlib.sha256(prompt.encode()).hexdigest()
    return Task(PROMPT.read_text(), prompt, [same], answers, {"names": key}, NUDGE, [], transcript,
                answer_tool="same")  # fmt: skip


def known_names(kinds: Kinds, knowledge: Any) -> tuple[dict[str, dict[str, str]], dict[str, list[str]]]:
    """What a knowledge base says of each name (operation corpus_name of the read API): the key it
    counts the name under, by kind, and a line of evidence for each name it knows."""
    keys: dict[str, dict[str, str]] = {}
    said: dict[str, list[str]] = {}
    for kind, listed in sorted(kinds.items()) if knowledge else []:
        unreachable = False
        for name in sorted(n["name"] for n in listed[:NAMES]):
            try:
                found = knowledge.call("corpus_name", {"name": name})
            except urllib.error.HTTPError as error:
                if error.code == 404:
                    continue
                unreachable = True
                break
            except (urllib.error.URLError, OSError, http.client.HTTPException):
                unreachable = True
                break
            except Exception:  # a name the knowledge base does not hold
                continue
            if not found.get("key"):
                continue
            keys.setdefault(kind, {})[name] = found["key"]
            long = [f["long"] for f in found.get("long_forms", [])[:3]]
            other = [s["text"] for s in found.get("spellings", []) if s["text"] != name][:4]
            parts = [f"printed in {found.get('papers', 0)} papers there"]
            parts += [f"papers spell it out as {', '.join(long)}"] if long else []
            parts += [f"also written {', '.join(other)}"] if other else []
            said[name] = [f"{name}: {'; '.join(parts)}"]
        if unreachable:
            break
    return keys, said


def groups(kinds: Kinds, defined: list[tuple[str, str]], runner: Runner, knowledge: Any = None) -> list[dict[str, Any]]:
    """The groups of names that denote one thing."""
    keys, said = known_names(kinds, knowledge)
    asked = candidates(kinds, defined, keys)

    def evidence(names: list[str]) -> list[str]:
        held = {"".join(words(n)) for n in names}
        lines = [f"a paper defines {s} as {long}" for s, long in defined
                 if "".join(words(s)) in held or "".join(words(long)) in held]  # fmt: skip
        return lines + [line for n in names for line in said.get(n, [])]

    places = {(kind, n["name"]): n.get("seen", []) for kind, listed in kinds.items() for n in listed}

    def one(ask: tuple[str, str, list[str]]) -> list[dict]:
        kind, name, beside = ask
        where = [f"{n}: {line}" for n in [name, *beside] for line in places.get((kind, n), [])]
        return runner.run(task(kind, name, beside, evidence([name, *beside]), where))["answers"]

    with ThreadPoolExecutor(max_workers=blocks.AT_ONCE) as pool:
        answers = list(pool.map(one, asked))
    head: dict[tuple[str, str], tuple[str, str]] = {}
    why: dict[tuple[str, str], str] = {}

    def top(node: tuple[str, str]) -> tuple[str, str]:
        while head.get(node, node) != node:
            node = head[node]
        return node

    for (kind, name, _), answer in zip(asked, answers, strict=True):
        for other in answer[0]["names"] if answer else []:
            head.setdefault((kind, name), (kind, name))
            head[top((kind, other))] = top((kind, name))
            why.setdefault(top((kind, name)), answer[0]["why"])
    out = []
    for kind, listed in sorted(kinds.items()):
        members: dict[tuple[str, str], list[str]] = {}
        for n in listed:  # the most printed first: a group goes by its most printed name
            if (kind, n["name"]) in head:
                members.setdefault(top((kind, n["name"])), []).append(n["name"])
        out += [{"kind": kind, "names": names, "why": why.get(root, "")} for root, names in members.items()]
    return out
