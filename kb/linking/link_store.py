"""Reads the record store for the linking benchmark: which canonical entity each result belongs to.

A result links to one evaluation, and the evaluation to one system, one assessment and one data
record. Those are often written for one paper (a configuration, a protocol, a subset), so each is
followed to the record that other papers share: the model, method or pipeline a configuration
configures, the benchmark a protocol or task is part of, and the dataset.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SLOTS = ("system", "benchmark", "dataset")
SYSTEM_KINDS = {"model", "method", "pipeline", "service"}
SLOT_OF_KIND = {**dict.fromkeys(SYSTEM_KINDS, "system"), "benchmark": "benchmark", "dataset": "dataset"}
MAX_HOPS = 6
CITATION = re.compile(r"\(([^()]*\bet al\b[^()]*|[^()]*\b(19|20)\d\d[a-z]?)\)|\[[\d,\s–-]+\]")
TOKEN = re.compile(r"[a-z0-9]+")


def tokens(text: str) -> list[str]:
    """Lower-case words and numbers, with citations such as "(Smith et al. 2025)" and "[19]" removed."""
    return TOKEN.findall(CITATION.sub(" ", text).lower())


def norm(text: str) -> str:
    return " ".join(tokens(text))


def read_jsonl(paths) -> list[dict]:
    out = []
    for path in sorted(paths):
        for line in Path(path).read_text().splitlines():
            if line.strip():
                out.append(json.loads(line))
    return out


ARTICLE = re.compile(r"(pmc\d{5,})|arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})|doi\.org/(10\.\d{4,9}/[^\s?#]+)")


def work_keys(source: dict) -> set[str]:
    """What identifies the article a source record is a copy or a part of."""
    a = source.get("attributes") or {}
    keys = {str(a["doi"]).strip().lower()} if a.get("doi") else set()
    for pmc, arxiv, doi in ARTICLE.findall(str(a.get("url") or "").lower()):
        keys.add(pmc or (arxiv and "arxiv:" + arxiv) or doi.rstrip("/"))
    return keys


class Store:
    def __init__(self, root: Path = ROOT):
        data = root / "data"
        self.records = {r["id"]: r for r in read_jsonl(list((data / "entities").glob("*.jsonl"))
                                                         + list((data / "evidence/evaluations").glob("*.jsonl")))}
        self.results = read_jsonl((data / "evidence/results").glob("*.jsonl"))
        self.paper_of = self._papers()
        self.same = self._same()

    def _same(self) -> dict[str, str]:
        """Records of one slot with the same name are one entity: the store holds the same model
        under several ids. Each id is mapped to the smallest id that shares its name."""
        groups: dict[tuple, list[str]] = defaultdict(list)
        for r in self.records.values():
            slot = SLOT_OF_KIND.get(r["kind"])
            if slot and norm(r.get("name") or ""):
                groups[(slot, norm(r["name"]))].append(r["id"])
        return {i: min(ids) for ids in groups.values() for i in ids}

    def _papers(self) -> dict[str, str]:
        """Each source id mapped to its paper: sources that support the same result, are
        companions of one another, or carry the same DOI, PubMed Central or arXiv number (an article, its supplement
        files and a second capture of it) are one paper, named by the smallest id among them."""
        parent: dict[str, str] = {}

        def find(x):
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a, b):
            a, b = find(a), find(b)
            if a != b:
                parent[max(a, b)] = min(a, b)

        for r in self.results:
            ids = r.get("source_ids") or []
            for sid in ids:
                union(ids[0], sid)
        for r in self.records.values():
            if r["kind"] == "source":
                for link in r.get("links", []):
                    if link["relation"] == "companion_of" and link["target_id"] in self.records:
                        union(r["id"], link["target_id"])
        self.unit_of = {s: find(s) for s in list(parent)}  # the grouping before works were joined by DOI
        first: dict[str, str] = {}
        for r in self.records.values():
            for key in work_keys(r) if r["kind"] == "source" else ():
                union(first.setdefault(key, r["id"]), r["id"])
        return {s: find(s) for s in list(parent)}

    def parts(self, paper: str) -> set[str]:
        """The narrower groups (shared results or companion links only) that make up one paper."""
        if not hasattr(self, "_parts"):
            self._parts: dict[str, set[str]] = defaultdict(set)
            for source, whole in self.paper_of.items():
                self._parts[whole].add(self.unit_of.get(source, source))
        return self._parts.get(paper) or {paper}

    def supporters(self, rec: dict) -> set[str]:
        """The papers (or sources outside any paper) a record is written from. A record written
        from one paper with results and from files that carry none (a README, a data deposit) is
        that paper's own, so those files do not count as someone else's support."""
        if not hasattr(self, "_with_results"):
            self._with_results = {self.paper(r) for r in self.results}
        cited = {self.paper_of.get(s, s) for s in rec.get("source_ids") or []}
        papers = cited & self._with_results
        return papers if len(papers) == 1 else cited

    def link(self, rec: dict, *relations: str) -> dict | None:
        for relation in relations:
            for l in rec.get("links", []):
                if l["relation"] == relation and l["target_id"] in self.records:
                    return self.records[l["target_id"]]
        return None

    def system(self, rec: dict | None) -> str | None:
        for _ in range(MAX_HOPS):
            if rec is None:
                return None
            nxt = self.link(rec, "alias_of") or (self.link(rec, "configuration_of") if rec["kind"] == "configuration" else None)
            if nxt is None:
                return self.same.get(rec["id"], rec["id"]) if rec["kind"] in SYSTEM_KINDS else None
            rec = nxt
        return None

    def benchmark(self, rec: dict | None) -> str | None:
        for _ in range(MAX_HOPS):
            if rec is None:
                return None
            if rec["kind"] == "benchmark":
                return self.same.get(rec["id"], rec["id"])
            rec = self.link(rec, "part_of", "parent")
        return None

    def dataset(self, rec: dict | None) -> str | None:
        for _ in range(MAX_HOPS):
            if rec is None:
                return None
            if rec["kind"] == "dataset":
                nxt = self.link(rec, "same_data_as")
                if nxt is None or nxt["kind"] != "dataset":
                    return self.same.get(rec["id"], rec["id"])
                rec = nxt
            else:
                rec = self.link(rec, "same_data_as")
        return None

    def truth(self, result: dict) -> dict[str, str | None]:
        """The canonical system, benchmark and dataset of one result; None where the store names none."""
        evaluation = self.link(result, "evaluation")
        if evaluation is None:
            return dict.fromkeys(SLOTS)
        return {
            "system": self.system(self.link(evaluation, "system")),
            "benchmark": self.benchmark(self.link(evaluation, "assessment")),
            "dataset": self.dataset(self.link(evaluation, "data")),
        }

    def related(self, a: str, b: str) -> bool:
        """Two different records for versions of one thing: joined by a family, variant or
        uses_model link, or the name of one begins with the whole name of the other
        ("HyenaDNA" and "hyenadna-small-32k")."""
        ra, rb = self.records.get(a), self.records.get(b)
        if not ra or not rb or a == b:
            return False
        for x, y in ((ra, b), (rb, a)):
            for l in x.get("links", []):
                if l["relation"] in ("family", "variant_of", "uses_model") and self.same.get(l["target_id"], l["target_id"]) == y:
                    return True
        na, nb = tokens(ra.get("name") or ""), tokens(rb.get("name") or "")
        short, long = sorted((na, nb), key=len)
        squashed = "".join(short)
        return bool(short) and len(squashed) >= 4 and (long[:len(short)] == short or "".join(long).startswith(squashed))

    def paper(self, result: dict) -> str | None:
        ids = result.get("source_ids") or []
        return self.paper_of.get(ids[0]) if ids else None

    def reach(self) -> dict[str, set[str]]:
        """For each canonical entity, the papers whose results belong to it."""
        out: dict[str, set[str]] = defaultdict(set)
        for r in self.results:
            paper = self.paper(r)
            for entity in self.truth(r).values():
                if entity and paper:
                    out[entity].add(paper)
        return out
