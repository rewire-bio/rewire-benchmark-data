"""The names a matcher may look a mention up in, with this paper's own records hidden.

Each canonical entity is known by its name, its reported name, the names of records that are an
alias of it and, for a system, the names of the configurations other papers wrote for it. Every
name remembers which papers it comes from, so a query from one paper sees only names that at least
one other paper or source supplies.
"""
from __future__ import annotations

import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from link_store import SLOT_OF_KIND, SYSTEM_KINDS, Store, norm, tokens  # noqa: E402,F401

SLOT_KINDS = {"system": SYSTEM_KINDS, "benchmark": {"benchmark"}, "dataset": {"dataset"}}
BRACKETED = re.compile(r"\(([A-Za-z][A-Za-z0-9-]{1,11})\)")
PLAIN = re.compile(r"[A-Z]?[a-z]+")
# The closing version of a name: "2" of Kraken2, " v2" of Nucleotide Transformer v2, "-1.5" of a release.
VERSION = re.compile(r"[\s_-]*[vV]?\d+(\.\d+)*[a-z]?$")


def short_forms(name: str) -> set[str]:
    """Abbreviations a paper may print in place of a name: one given in brackets ("Activity-by-Contact
    (ABC)" gives "abc") and the capitals and digits of the name ("AlphaFold 3" gives "af3")."""
    out = {m.lower().replace("-", "") for m in BRACKETED.findall(name)}
    initials = "".join(re.findall(r"[A-Z0-9]", name)).lower()
    if 2 <= len(initials) <= 8 and not initials.isdigit():
        out.add(initials)
    return {x for x in out if len(x) >= 2}


class Catalogue:
    def __init__(self, store: Store, reach: dict[str, set[str]]):
        self.reach = reach
        self.kind = {}
        self.name_of: dict[str, str] = {}
        # slot -> normalised name -> entity id -> papers that supply the name
        self.names: dict[str, dict[str, dict[str, set[str]]]] = {s: defaultdict(lambda: defaultdict(set)) for s in SLOT_KINDS}
        slot_of = SLOT_OF_KIND
        for rec in store.records.values():
            entity = rec["id"] if rec["kind"] in slot_of else None
            papers = store.supporters(rec)
            if rec["kind"] == "configuration":
                entity = store.system(rec)
            elif entity:
                canonical = getattr(store, slot_of[rec["kind"]])(rec)
                papers |= reach.get(canonical, set()) if canonical else set()
                entity = canonical
            if not entity or entity not in store.records:
                continue
            slot = slot_of[store.records[entity]["kind"]]
            self.kind[entity] = store.records[entity]["kind"]
            self.name_of[entity] = store.records[entity].get("name") or ""
            own = set(tokens(store.records[entity].get("name") or ""))
            own_squashed = "".join(tokens(store.records[entity].get("name") or ""))
            first = (tokens(store.records[entity].get("name") or "") or [""])[0]
            for name in (rec.get("name"), (rec.get("attributes") or {}).get("reported_name")):
                key = norm(name or "")
                # A configuration is often named after its data or setting ("K562"). Its name
                # counts as a name of the system only when it shares a word with the system's own
                # name or starts with it ("DNABERT2 117M" for "DNABERT-2").
                shares = any(len(t) >= 3 and t in own for t in key.split()) or (
                    len(own_squashed) >= 4 and key.replace(" ", "").startswith(own_squashed))
                # One plain word out of the middle of the system's name ("Coverage" for "Fragment
                # coverage (fragment midpoint counts)") is a measure or a feature, not its name. A
                # word written as a name is ("AVI", "GATK", "DeepSets").
                inside = bool(PLAIN.fullmatch((name or "").strip())) and key in own and key != first
                if rec["kind"] == "configuration" and (not shares or inside):
                    continue
                if len(key) >= 2:
                    self.names[slot][key][entity] |= papers
        # slot -> short form -> entity id -> papers; read only by `lookup_short`, so the exact matchers do not change
        self.short: dict[str, dict[str, dict[str, set[str]]]] = {s: defaultdict(lambda: defaultdict(set)) for s in SLOT_KINDS}
        for slot, names in self.names.items():
            for entities in names.values():
                for entity, papers in entities.items():
                    for form in short_forms(store.records[entity].get("name") or ""):
                        self.short[slot][form][entity] |= papers
        self.squashed = {s: defaultdict(set) for s in SLOT_KINDS}
        for slot, names in self.names.items():
            for key in names:
                if len(key) >= 5:
                    self.squashed[slot][key.replace(" ", "")].add(key)
        self.longest = {s: max((len(k.split()) for k in self.names[s]), default=1) for s in SLOT_KINDS}

    def lookup(self, slot: str, name: str, paper: str) -> dict[str, int]:
        """Entities another paper or source knows by this name, with how many papers support each."""
        return {e: len(self.reach.get(e, set()) - {paper}) for e, papers in self.names[slot].get(name, {}).items() if papers - {paper}}

    def lookup_squashed(self, slot: str, name: str, paper: str) -> dict[str, int]:
        """The same, comparing names with their spaces removed."""
        out: dict[str, int] = {}
        for key in self.squashed[slot].get(name.replace(" ", ""), ()):
            out.update(self.lookup(slot, key, paper))
        return out

    def lookup_short(self, slot: str, word: str, paper: str) -> dict[str, int]:
        """Entities whose name abbreviates to this word, or to it with one character left out
        ("rf2na" for "RosettaFoldNA"), again only where another paper supplies the name."""
        word = word.lower()
        forms = {word} | ({word[:i] + word[i + 1:] for i in range(len(word))} if len(word) >= 5 else set())
        out: dict[str, int] = {}
        for form in forms:
            for entity, papers in self.short[slot].get(form, {}).items():
                if papers - {paper}:
                    out[entity] = len(self.reach.get(entity, set()) - {paper})
        return out

    def lookup_stem(self, slot: str, word: str, paper: str) -> dict[str, int]:
        """Entities whose name without its closing version is this word, or abbreviates to it:
        "kraken" finds Kraken2 and "nt" finds Nucleotide Transformer v2. A paper often prints a
        versioned system by its family name."""
        if not hasattr(self, "_stems"):
            self._stems = {s: defaultdict(lambda: defaultdict(set)) for s in SLOT_KINDS}
            for slot_, names in self.names.items():
                for entities in names.values():
                    for entity, papers in entities.items():
                        name = self.name_of.get(entity) or ""
                        stem = VERSION.sub("", name)
                        if stem == name:
                            continue
                        initials = "".join(re.findall(r"[A-Z]", stem)).lower()
                        for form in {"".join(tokens(stem))} | ({initials} if len(initials) >= 2 else set()):
                            if len(form) >= 2:
                                self._stems[slot_][form][entity] |= papers
        return {
            entity: len(self.reach.get(entity, set()) - {paper})
            for entity, papers in self._stems[slot].get(word.lower(), {}).items()
            if papers - {paper}
        }

    def _grams(self, slot: str) -> dict[str, set[str]]:
        """Three-letter pieces of every name with its spaces removed, built on first use."""
        if not hasattr(self, "_gram_index"):
            self._gram_index = {}
        if slot not in self._gram_index:
            index: dict[str, set[str]] = defaultdict(set)
            for key in self.names[slot]:
                for gram in grams(key.replace(" ", "")):
                    index[gram].add(key)
            self._gram_index[slot] = index
        return self._gram_index[slot]

    def lookup_similar(self, slot: str, text: str, paper: str, least: float = 0.6) -> dict[str, float]:
        """Entities with a name spelled nearly like this text: the share of three-letter pieces the
        two have in common (Dice), so "unirep evotune" finds "Unirep evotuned" and "ntv2 250m"
        finds "NT-v2 250M". Only names another paper supplies count."""
        if not hasattr(self, "_similar"):
            self._similar = {}
        if (slot, text) not in self._similar:
            mine = grams(text.replace(" ", ""))
            shared: dict[str, int] = defaultdict(int)
            index = self._grams(slot)
            for gram in mine if len(mine) >= 3 else ():
                for key in index.get(gram, ()):
                    shared[key] += 1
            scores = {key: 2 * n / (len(mine) + len(grams(key.replace(" ", "")))) for key, n in shared.items()}
            self._similar[(slot, text)] = {key: score for key, score in scores.items() if score >= 0.5}
        out: dict[str, float] = {}
        for key, score in self._similar[(slot, text)].items():
            if score >= least:
                for entity, papers in self.names[slot][key].items():
                    if papers - {paper}:
                        out[entity] = max(out.get(entity, 0.0), score)
        return out


def grams(text: str) -> set[str]:
    return {text[i:i + 3] for i in range(len(text) - 2)}
