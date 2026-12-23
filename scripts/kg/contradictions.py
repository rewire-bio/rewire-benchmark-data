"""Find results from one study that disagree with results from other studies.

OWL 2 RL cannot compare numbers, so this runs after inference, over the asserted graph and the
inferred links, and writes its facts to the derived graph. Each fact is an rb:Discrepancy, a
SEPIO assertion (made by an ECO automatic assertion until a reviewer decides) that one study's
results disagree with other studies' results for the same systems. A discrepancy is a lead to
investigate. Nothing here changes a record's status or value.

Rules, with thresholds in data/ontology/discrepancy-rules.json (version 4,
docs/design/discrepancy-rules-v4.html):

  ordering reversal  At least two other studies agree on which of systems A and B is better;
                     this study says the opposite. Each study counts once: its comparisons of
                     the pair become one verdict (A, B or split) before studies are counted.
  two-study conflict Only two studies give a verdict on the pair, and they disagree. There is
                     no consensus to stand out from, so neither is named the outlier.
  gap outlier        In a group of at least three studies of one metric on one protocol or task,
                     with a reference system that every study in the group measured (a named
                     baseline if there is one), this study's median relative difference between a
                     system and the reference lies outside the range of the others by more than a
                     margin. A group without such a reference is skipped.

A comparison is two systems' values in one group of results from one study: same protocol,
dataset, metric, unit, qualifier, split and direction. A model's candidates in a group are its
configurations still tied after most results in this group, most results in the whole study and
larger model parameter count. A comparison has an answer only when every candidate pair gives the
same answer (all one way, or all ties); one whose answer depends on the variant counts in a
study's verdict as favouring neither model. So a study takes a side on two models only when that
holds for at least three quarters of its comparisons of them whichever variant of each tool is
picked. Copied results (an rb:originalEvaluation link, or origin
paper_compilation) are left out, so a compilation never counts as a second study. Sources that
share a result are one study, and so are sources with one DOI (a paper and its supplement),
files from one GitHub repository, and sources joined by rb:companionOf (a paper's repository,
leaderboard, supplement or other version).

Configurations are compared as the model or method they configure (rb:configurationOf, then
rb:family). The vocabulary keeps those links out of inference because results roll up only
when a claim backs the link; here an unbacked link is still used, and the discrepancy says so
with rb:identityBasis "unreviewed", because a lead is worth raising before identity review. A
configuration with a combination rule (a union, intersection or vote over other systems) is its
own system and is never compared with one of its members.

Each finding has a scope: same-protocol, same-task, different-task, or unknown when a compared
protocol has no task, benchmark or suite link. Severity is capped by the scope, limited to medium
unless at least three consensus studies agree, and lowered a step each for unreviewed identity
and for studies that used different model sizes. A finding's listing is public (same-protocol or
same-task, or under active review) or review (for curation only).

Results a reviewer has marked disputed, and results covered by a source's evidence_concerns
entry, are left out, so a confirmed error stops firing once it is recorded. A settled discrepancy
that no longer fires is kept as a resolved finding (rb:ResolvedDiscrepancy), with its follow-up
actions, so what was done about it stays visible.

A discrepancy's ID hashes a canonical key: rule, compared systems (after configuration, family
and alias resolution), anchor, metric and outlier study key, or for a two-study conflict both
study keys. Only the gap rule has an anchor and a metric; the ordering rules pool every comparison
of their two systems, so both are null. The
study key is the lowest DOI among the study's sources, else the lowest repository URL, else the
source retrieved first (tie-break: ID). None of these change when a source joins the study.
"""

from __future__ import annotations

import hashlib
import json
import re
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

import rdflib
from rdflib import RDF, RDFS, XSD, Literal, URIRef

ROOT = Path(__file__).resolve().parents[2]
RULES = ROOT / "data" / "ontology" / "discrepancy-rules.json"
LABELLED = ROOT / "scripts" / "kg" / "fixtures" / "labelled-findings.json"
# Labels whose findings must stay visible: present, and public while they are live.
MUST_STAY_VISIBLE = ("real-error", "lead")

RB = rdflib.Namespace("https://benchmarks.rewire.it/vocab#")
DCT = rdflib.Namespace("http://purl.org/dc/terms/")
MLS_HAS_VALUE = URIRef("http://www.w3.org/ns/mls#hasValue")
SCHEMA_URL = URIRef("https://schema.org/url")
# A GitHub repository, whether a file is linked through github.com or raw.githubusercontent.com.
REPOSITORY = re.compile(r"^https?://(?:github\.com|raw\.githubusercontent\.com)/([^/]+)/([^/#?]+)", re.I)
ID = "https://benchmarks.rewire.it/id/"
VOCAB = "https://benchmarks.rewire.it/vocab/"
concept = lambda scheme, key: URIRef(f"{VOCAB}{scheme}/{key}")

HIGHER, LOWER, UNKNOWN = (concept("direction", k) for k in ("higher", "lower", "unknown"))
# One concept for every measure a source defines that the vocabulary does not hold: its results
# are different measures, so they are never compared.
NOT_COMPARABLE = concept("metric", "source-defined-measure")
COPIED_ORIGIN = concept("origin", "paper_compilation")
CHECKED = {concept("status", "source_checked"), concept("status", "reproduced")}
AUTOMATIC = URIRef("http://purl.obolibrary.org/obo/ECO_0000203")
MANUAL = URIRef("http://purl.obolibrary.org/obo/ECO_0000218")
DISPUTED = concept("status", "disputed")
# A model size in a configuration's name or attributes: 650M, 1.6B, 15 billion.
SIZE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(k|m|b|t|thousand|million|billion|trillion)(?![a-z])", re.I)
SIZE_UNITS = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "billion": 1e9, "t": 1e12, "trillion": 1e12}
CONTEXT_LENGTH_NUMBERS = frozenset({"1", "2", "4", "8", "16", "32", "131", "160", "450"})
CONTEXT_LENGTH_AFTER = re.compile(r"^\s*(?:[-_,;()]|\s)*(?:bp|nt|tokens?|base|seqlen|long\s+sequence|sequence\s+length)\b", re.I)
COUNT_WORDS_AFTER = re.compile(r"^\s*(?:[a-z0-9-]+\s+){0,4}(?:cells|transcriptomes|species|mammals)\b", re.I)


def is_non_parameter_size(text: str, match: re.Match[str]) -> bool:
    """Reject thousands or millions tokens that name context lengths, counts or identifiers rather than parameter counts."""
    number, unit = match.group(1), match.group(2).lower()
    before, after = text[:match.start()], text[match.end():]
    if unit == "k" and after and (after[0].isdigit() or after[0] == "_"):
        return True
    if unit == "m" and re.search(r"phylop[-_\s]*$", before, re.I):
        return True
    if unit in ("m", "million") and COUNT_WORDS_AFTER.match(after):
        return True
    if unit in ("k", "m"):
        if re.search(r"seqlen[-_\s]*$", before, re.I) or CONTEXT_LENGTH_AFTER.match(after):
            return True
        # Distinguish sequence-window tags on DNA/RNA models from genuine K/M parameter counts (such as HyenaDNA-436K or ViroHyena-1M).
        if unit == "k" and number in CONTEXT_LENGTH_NUMBERS and re.search(r"\b(?:hyena(?:dna)?|caduceus|evo[- ]*1(?:\.\d+)?|lamar)\b", text, re.I):
            return True
        if unit == "m" and number == "1" and re.search(r"\bhyenadna\b", text, re.I):
            return True
    return False
# A finding a reviewer is working on stays on the public list whatever its scope.
PUBLIC_STATES = ("investigating", "reported-upstream", "awaiting-correction", "confirmed-error")
REVIEW_FIELD = "discrepancy_review"
BASELINE_FIELD = "baseline"
# Working states say what has been done; the terminal three settle the discrepancy.
WORKING_STATES = ("investigating", "reported-upstream", "awaiting-correction")
TERMINAL_STATES = ("explained", "confirmed-error", "false-positive")
STATES = {"open", *WORKING_STATES, *TERMINAL_STATES}
# The resolution a review claim carries: our analysis, what we raised upstream, what we await.
# Property names are the ones the attribute registry generates for the same claim attributes.
RESOLUTION = {
    "investigation_url": (RB.investigationUrl, "iri"),
    "report_url": (RB.reportUrl, "iri"),
    "reported_on": (RB.reportedOn, "date"),
    "upstream_response": (RB.upstreamResponse, "text"),
    "awaiting": (RB.awaiting, "text"),
    "expected_by": (RB.expectedBy, "date"),
    "next_check": (RB.nextCheck, "date"),
    "resolved_by": (RB.resolvedBy, "iris"),
    "rationale": (RB.rationale, "text"),
}
SEVERITY = ["low", "medium", "high"]
# The most comparisons listed per study in discrepancies.json; comparisons_total gives the full count.
MAX_STUDY_COMPARISONS = 200
# Follow-up action types (data/vocab/discrepancy-action.ttl).
ACTIONS = ("investigated", "contacted-authors", "reported-upstream", "awaiting-correction", "reran",
           "corrected-records", "closed")
# The fields of one follow-up action in discrepancies.json, in order.
ACTION_FIELDS = ("revision", "claim_id", "action", "state", "date", "rationale", "investigation_url", "report_url",
                 "upstream_response", "awaiting", "expected_by", "next_check", "resolved_by")
# What a result's value rests on, for scoped evidence concerns (shared/omics/concerns.ts).
EVALUATION_PATH = (RB.testedSystem, RB.testedOn, RB.dataset)

# Every predicate the derived graph may use. check_derived refuses anything else.
DERIVED_PREDICATES = {
    RDF.type, RDFS.label, RB.discrepancyRule, RB.assertionMethod, RB.reviewState, RB.reviewClaim,
    RB.comparedSystem, RB.consensusHigher, RB.referenceSystem, RB.outlierSource, RB.consensusSource,
    RB.outlierResult, RB.consensusResult, RB.discrepancyScope, RB.identityBasis, RB.severity,
    RB.outlierComparisons, RB.outlierReversals, RB.consensusComparisons, RB.consensusAgreements,
    RB.outlierGap, RB.consensusGapMin, RB.consensusGapMax, RB.discrepancySummary,
    RB.partySource, RB.partyResult, RB.consensusStudies, RB.consensusStudyAgreements, RB.listing,
    RB.variantMismatch, RB.unlinkedProtocol,
    RB.discrepancyKey, RB.previousIds, RB.hasAction, RB.actionType, RB.actionDate, RB.actionUrl,
    RB.actionRevision, RB.resultingState,
    *(prop for prop, _ in RESOLUTION.values()),
}


def load_rules(path: Path = RULES) -> dict:
    return json.loads(path.read_text("utf-8"))


def outcome(value_a: Decimal, value_b: Decimal, higher_is_better: bool, tolerance: float) -> str | None:
    """"a" or "b" for the better value, or None for a tie within tolerance of the larger magnitude."""
    scale = max(abs(value_a), abs(value_b))
    if scale == 0 or abs(value_a - value_b) / scale <= Decimal(str(tolerance)):
        return None
    return "a" if (value_a > value_b) == higher_is_better else "b"


@dataclass(frozen=True)
class Comparison:
    """Two systems' best values in one group of one study's results."""
    study: URIRef
    protocol: URIRef | None
    metric: URIRef | None
    a: URIRef
    b: URIRef
    value_a: Decimal
    value_b: Decimal
    higher_is_better: bool
    results_a: tuple[URIRef, ...]
    results_b: tuple[URIRef, ...]
    reviewed: bool
    dataset: URIRef | None = None
    unit: URIRef | None = None
    qualifier: str = ""
    split: str = ""
    aggregation: str = ""
    conditions: str = ""
    # The tested systems (configurations, or the model itself) whose rows the values come from.
    config_a: URIRef | None = None
    config_b: URIRef | None = None
    # False when either system had several tied configurations in this group; the values are then
    # one candidate's and only the win, loss or tie (the same for every candidate pair) is meaningful.
    single: bool = True

    def better(self, tolerance: float) -> URIRef | None:
        """The better system, or None for a tie within tolerance of the larger magnitude."""
        side = outcome(self.value_a, self.value_b, self.higher_is_better, tolerance)
        return None if side is None else self.a if side == "a" else self.b

    def relative_gap(self, reference: URIRef) -> float | None:
        """(system - reference) / |reference|, signed so that positive means the other system is
        better than the reference."""
        mine, theirs = (self.value_b, self.value_a) if reference == self.a else (self.value_a, self.value_b)
        if theirs == 0:
            return None
        gap = float((mine - theirs) / abs(theirs))
        return gap if self.higher_is_better else -gap


# Keys of a structured scoring condition that describe the submission, the system's own
# configuration or the result's own counts, rather than how the test was scored.
IGNORED_CONDITION_KEYS = frozenset({
    "participant_id", "submission", "submission_id", "submission_date", "team_id", "model_name_reported", "low_id",
    "configuration", "features", "scaling",
    "tp", "fp", "fn", "n_called_dup", "n_called_del", "classification", "clashes",
})


def condition_key(value) -> str:
    """The scoring conditions as compared: a dict without IGNORED_CONDITION_KEYS, else scalar/JSON text."""
    if value is None:
        return ""
    if isinstance(value, dict):
        filtered = {k: v for k, v in value.items() if k not in IGNORED_CONDITION_KEYS}
        return json.dumps(filtered, sort_keys=True, separators=(",", ":"), ensure_ascii=False) if filtered else ""
    if isinstance(value, str):
        return value
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def parse_conditions(raw) -> str:
    if raw is None:
        return ""
    text = str(raw)
    try:
        return condition_key(json.loads(text))
    except ValueError:
        return text


def local(node: URIRef | None) -> str | None:
    return None if node is None else str(node).removeprefix(ID)


def finding_key(rule: str, systems: list[URIRef], anchor: URIRef | None, metric: URIRef | None,
                outlier_study: str | None = None, studies: list[str] | None = None) -> dict:
    """The canonical key a discrepancy's ID hashes. Systems are resolved model or method IRIs;
    the metric is a concept key. An outlier finding names its outlier study; a two-study conflict,
    which has no outlier, names both studies instead."""
    key = {"rule": rule, "systems": sorted(local(s) for s in systems), "anchor": local(anchor),
           "metric": str(metric).rsplit("/", 1)[-1] if metric is not None else None}
    if studies is not None:
        key["studies"] = sorted(studies)
    else:
        key["outlier_study"] = outlier_study
    return key


def identifier(key: dict) -> str:
    canonical = json.dumps(key, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return f"discrepancy-{hashlib.sha256(canonical.encode()).hexdigest()[:16]}"


@dataclass
class Finding:
    """A discrepancy. For an outlier finding, `comparisons` are the outlier study's and `consensus`
    the other studies'. A two-study conflict has no outlier: `parties` are its two studies, in
    study-key order, and `comparisons` and `consensus` hold the first's and the second's."""
    rule: str
    a: URIRef
    b: URIRef
    outlier: URIRef | None
    comparisons: list[Comparison]
    consensus: list[Comparison]
    numbers: dict = field(default_factory=dict)
    higher: URIRef | None = None
    reference: URIRef | None = None
    anchor: URIRef | None = None
    metric: URIRef | None = None
    # Every comparison of the two systems the rule looked at, ties included, and (gap rule) each
    # study's median relative gap to the reference. The per-study breakdown is built from these.
    pool: list[Comparison] = field(default_factory=list)
    gaps: dict[URIRef, float] = field(default_factory=dict)
    parties: tuple[URIRef, ...] = ()
    # Study to the system its comparisons favour, or None for a split (ordering rules only).
    verdicts: dict[URIRef, URIRef | None] = field(default_factory=dict)


class Index:
    """Lookups over the asserted graph and inferred links that the rules need."""

    def __init__(self, asserted: rdflib.Graph, inferred: set[tuple], ontology: rdflib.Graph):
        self.g = asserted
        self.ontology = ontology
        self.within: dict[URIRef, set] = defaultdict(set)
        for s, p, o in inferred:
            if p == RB.within:
                self.within[s].add(o)
        for s, o in asserted.subject_objects(RB.within):
            self.within[s].add(o)
        self.backed = self._backed_links()
        self.study = self._studies()
        self.study_keys = self._study_keys()
        self.excluded = self._excluded()
        self.baselines = self._baselines()
        self.undecided: Counter = Counter()

    def label(self, node: URIRef) -> str:
        return str(self.g.value(node, RDFS.label) or str(node).removeprefix(ID))

    def _backed_links(self) -> set[tuple]:
        """(configuration, field) pairs backed by a checked claim, e.g. links:configuration_of:<id>."""
        backed = set()
        for claim, value in self.g.subject_objects(RB.claimField):
            if str(value).startswith("links:") and self.g.value(claim, RB.status) in CHECKED:
                for subject in self.g.objects(claim, RB.subject):
                    backed.add((subject, str(value)))
        return backed

    def _studies(self) -> dict[URIRef, URIRef]:
        """Sources that appear together on a result, share a DOI, or are files in one GitHub
        repository are one study, named by its first source."""
        parent: dict[URIRef, URIRef] = {}

        def find(node: URIRef) -> URIRef:
            parent.setdefault(node, node)
            while parent[node] != node:
                parent[node] = parent[parent[node]]
                node = parent[node]
            return node

        def union(a: URIRef, b: URIRef) -> None:
            first, second = sorted((find(a), find(b)))
            parent[second] = first

        for result in self.g.subjects(RDF.type, RB.Result):
            sources = sorted(self.g.objects(result, DCT.source))
            for other in sources[1:]:
                union(sources[0], other)
            for source in sources:
                find(source)
        publications: dict[str, URIRef] = {}
        for source in sorted(parent):
            keys = []
            if (doi := self.g.value(source, RB.doi)) is not None:
                keys.append(f"doi:{str(doi).lower()}")
            if match := REPOSITORY.match(str(self.g.value(source, SCHEMA_URL) or "")):
                keys.append("github:" + "/".join(match.groups()).lower().removesuffix(".git"))
            for key in keys:
                union(publications.setdefault(key, source), source)
        # A repository, leaderboard, supplement or other version of a paper is one study with it.
        for source, paper in self.g.subject_objects(RB.companionOf):
            union(source, paper)
        return {source: find(source) for source in parent}

    def _study_keys(self) -> dict[URIRef, str]:
        """study -> its stable key: lowest DOI, else lowest repository URL, else the source
        retrieved first (tie-break: ID)."""
        members: dict[URIRef, list[URIRef]] = defaultdict(list)
        for source, study in self.study.items():
            members[study].append(source)
        keys = {}
        for study, sources in members.items():
            dois = sorted(re.sub(r"^https?://(dx\.)?doi\.org/", "", str(d).strip(), flags=re.I).lower()
                          for s in sources for d in self.g.objects(s, RB.doi))
            repositories = sorted(
                "https://github.com/" + "/".join(match.groups()).lower().removesuffix(".git")
                for s in sources if (match := REPOSITORY.match(str(self.g.value(s, SCHEMA_URL) or ""))))
            if dois:
                keys[study] = f"doi:{dois[0]}"
            elif repositories:
                keys[study] = f"repository:{repositories[0]}"
            else:
                first = min(sources, key=lambda s: (self.g.value(s, RB.retrievedAt) is None,
                                                    str(self.g.value(s, RB.retrievedAt) or ""), str(s)))
                keys[study] = f"source:{local(first)}"
        return keys

    def _excluded(self) -> dict[URIRef, str]:
        """result -> why it is left out: "disputed" (its status), or "concern" (a source's
        evidence_concerns entry covers it; the logic of shared/omics/concerns.ts)."""
        whole_sources, targets = set(), set()
        for source, value in self.g.subject_objects(RB.evidenceConcerns):
            try:
                entries = json.loads(str(value))
            except ValueError:
                continue
            for entry in entries if isinstance(entries, list) else [entries]:
                # A plain-text entry, the form older records use, covers the whole source.
                if isinstance(entry, str) and entry.strip():
                    whole_sources.add(source)
                    continue
                if not isinstance(entry, dict):
                    continue
                scoped = entry.get("applies_to")
                if isinstance(scoped, list) and scoped:
                    targets |= {URIRef(ID + str(target)) for target in scoped}
                else:
                    whole_sources.add(source)
        excluded = {}
        for result in self.g.subjects(RDF.type, RB.Result):
            if self.g.value(result, RB.status) == DISPUTED:
                excluded[result] = "disputed"
                continue
            evaluations = set(self.g.objects(result, RB.evaluation))
            # A source-wide concern covers results that cite the source or whose evaluation does.
            cited = set(self.g.objects(result, DCT.source))
            for evaluation in evaluations:
                cited |= set(self.g.objects(evaluation, DCT.source))
            if whole_sources & cited:
                excluded[result] = "concern"
                continue
            if not targets:
                continue
            path = {result}
            for evaluation in evaluations:
                path.add(evaluation)
                for prop in EVALUATION_PATH:
                    path |= set(self.g.objects(evaluation, prop))
                for assessment in self.g.objects(evaluation, RB.testedOn):
                    path |= set(self.g.objects(assessment, RB.partOf))
            if path & targets:
                excluded[result] = "concern"
        return excluded

    def _baselines(self) -> set[URIRef]:
        """Systems named as a baseline: what a baseline record is implemented by, and the methods a
        use case's baseline claim names (issue #121)."""
        named = set(self.g.objects(None, RB.implementedBy))
        for claim, value in self.g.subject_objects(RB.claimField):
            if str(value) == BASELINE_FIELD:
                named |= set(self.g.objects(claim, RB.methodIds))
        return {resolved[0] for system in named if (resolved := self.identity(system))}

    def identity(self, system: URIRef) -> tuple[URIRef, bool] | None:
        """The model or method a tested system stands for, and whether that link is reviewed."""
        if system is None:
            return None
        if (system, RDF.type, RB.Configuration) not in self.g:
            target = self.g.value(system, RB.aliasOf)
            return (target or system), True
        # A union, intersection or vote over other systems is a system of its own: two different
        # combinations of callers are not one method, whatever they are a configuration of.
        if (system, RB.combinationRule, None) in self.g:
            return system, True
        options = []
        for relation, name in ((RB.configurationOf, "configuration_of"), (RB.family, "family")):
            for target in sorted(self.g.objects(system, relation)):
                reviewed = (system, f"links:{name}:{str(target).removeprefix(ID)}") in self.backed
                options.append((not reviewed, name != "configuration_of", str(target), target, reviewed))
        if not options:
            return None
        *_, target, reviewed = min(options)
        # Configurations of two records for the same model compare as one system.
        return self.g.value(target, RB.aliasOf) or target, reviewed

    def anchors(self, protocol: URIRef | None) -> set:
        """The protocol, everything it sits within, and the tasks that any of those evaluate (a
        protocol of a benchmark measures the task the benchmark evaluates), with what they sit
        within."""
        if protocol is None:
            return set()
        found = {protocol, *self.within.get(protocol, ())}
        for node in list(found):
            for task in self.g.objects(node, RB.evaluatesTask):
                found |= {task, *self.within.get(task, ())}
        return found

    def unlinked(self, protocol: URIRef | None) -> bool:
        """True when nothing places the protocol in a task, benchmark or suite (issue #208)."""
        return protocol is None or self.anchors(protocol) == {protocol}

    def members(self, system: URIRef) -> set[URIRef]:
        """The systems a combined configuration combines (its uses_model links), resolved."""
        if (system, RB.combinationRule, None) not in self.g:
            return set()
        return {resolved[0] for member in self.g.objects(system, RB.usesModel) if (resolved := self.identity(member))}

    def size(self, system: URIRef | None) -> float | None:
        """A configuration's model size, read from its name, version or checkpoint (650M, 1.6B)."""
        if system is None:
            return None
        for prop in (RDFS.label, RB.modelVersion, RB.checkpoint, RB.reportedName):
            for value in self.g.objects(system, prop):
                text = str(value)
                for match in SIZE.finditer(text):
                    if not is_non_parameter_size(text, match):
                        return float(match.group(1)) * SIZE_UNITS[match.group(2).lower()]
        return None

    def direction(self, result: URIRef) -> bool | None:
        metric = self.g.value(result, RB.metric)
        if metric == NOT_COMPARABLE:
            return None  # whatever direction the result stores
        direction = self.g.value(result, RB.metricDirection)
        if direction in (None, UNKNOWN):
            direction = self.ontology.value(metric, RB.defaultDirection) if metric is not None else None
        return True if direction == HIGHER else False if direction == LOWER else None


def comparisons(index: Index, tolerance: float | None = None) -> list[Comparison]:
    """Every pair of systems in every group of one study's results. A model's candidates in a group
    are its tested configurations still tied after, in order: most results in this group, most
    results in the whole study, larger model parameter count. A comparison counts only when its
    answer does not depend on the candidate: A is better only if every candidate of A beats every
    candidate of B, a tie only if every candidate pair ties; otherwise the comparison is left out
    and counted in `index.undecided`, which the verdict counts as favouring neither system. With
    several candidates the values shown are the first candidate's by IRI, the
    results are every candidate's, and `single` is false so the gap rule, which reads values, skips
    it. A combined system is never compared with one of its own members. (issue #204)."""
    g = index.g
    rows = []
    for result in g.subjects(RDF.type, RB.Result):
        if result in index.excluded:
            continue
        evaluation = g.value(result, RB.evaluation)
        value = g.value(result, MLS_HAS_VALUE)
        sources = sorted(g.objects(result, DCT.source))
        higher = index.direction(result)
        if evaluation is None or value is None or not sources or higher is None:
            continue
        if g.value(evaluation, RB.origin) == COPIED_ORIGIN or (evaluation, RB.originalEvaluation, None) in g:
            continue
        tested = g.value(evaluation, RB.testedSystem)
        resolved = index.identity(tested)
        if resolved is None:
            continue
        try:
            number = Decimal(str(value))
        except InvalidOperation:
            continue
        protocol = g.value(evaluation, RB.testedOn)
        aggregation = str(g.value(result, RB.aggregation) or "")
        conditions = parse_conditions(g.value(result, RB.scoringConditions))
        key = (
            index.study[sources[0]], protocol, g.value(evaluation, RB.dataset), g.value(result, RB.metric),
            g.value(result, RB.unit), str(g.value(result, RB.metricQualifier) or ""),
            str(g.value(result, RB.split) or ""), aggregation, conditions, higher,
        )
        rows.append((key, resolved[0], tested, number, result, resolved[1]))

    counts: dict[tuple, Counter] = defaultdict(Counter)
    study_counts: dict[tuple, Counter] = defaultdict(Counter)
    for key, system, tested, *_ in rows:
        counts[(key, system)][tested] += 1
        study_counts[(key[0], system)][tested] += 1
    candidates: dict[tuple, set] = {}
    for (key, system), tested in counts.items():
        study_count = study_counts[(key[0], system)]
        rank = {t: (-tested[t], -study_count[t], -(index.size(t) or 0)) for t in tested}
        top = min(rank.values())
        candidates[(key, system)] = {t for t, r in rank.items() if r == top}
    groups: dict[tuple, dict] = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for key, system, tested, number, result, reviewed in rows:
        if tested in candidates[(key, system)]:
            groups[key][system][tested].append((number, result, reviewed))

    if tolerance is None:
        tolerance = load_rules()["tie_tolerance"]
    index.undecided = Counter()
    found = []
    for key, by_system in groups.items():
        study, protocol, dataset, metric, unit, qualifier, split, aggregation, conditions, higher = key
        options = {}
        for system, by_tested in by_system.items():
            options[system] = []
            for tested in sorted(by_tested, key=str):
                items = by_tested[tested]
                value = (max if higher else min)(number for number, _, _ in items)
                options[system].append((tested, value, tuple(sorted(r for n, r, _ in items if n == value)),
                                        all(rev for _, _, rev in items)))
        for a in sorted(options):
            for b in sorted(options):
                if a < b and b not in index.members(a) and a not in index.members(b):
                    sides = {outcome(va, vb, higher, tolerance) for _, va, _, _ in options[a] for _, vb, _, _ in options[b]}
                    if len(sides) != 1:
                        index.undecided[(study, a, b)] += 1
                        continue
                    (ta, va, _, _), (tb, vb, _, _) = options[a][0], options[b][0]
                    ra = tuple(r for _, _, results, _ in options[a] for r in results)
                    rb_ = tuple(r for _, _, results, _ in options[b] for r in results)
                    reviewed = all(rev for *_, rev in options[a] + options[b])
                    found.append(Comparison(study, protocol, metric, a, b, va, vb, higher, ra, rb_, reviewed,
                                            dataset, unit, qualifier, split, aggregation, conditions,
                                            ta, tb, len(options[a]) == 1 and len(options[b]) == 1))
    return found


def verdicts(items: list[Comparison], rules: dict, undecided: Counter | None = None) -> dict[URIRef, URIRef | None]:
    """Each study's answer for one pair of systems: the system that scored better in at least the
    verdict share of its comparisons, or None for a split. The share counts, in its denominator,
    the comparisons left out because their answer depends on which tied configuration is picked
    (`undecided`, keyed by study and pair), so a study takes a side only when that side holds for
    the share of all its comparisons whichever variant is picked. A study with fewer untied
    comparisons than the minimum gives no verdict and is left out."""
    r, tolerance = rules["verdict"], rules["tie_tolerance"]
    by_study: dict = defaultdict(list)
    for c in items:
        if (winner := c.better(tolerance)) is not None:
            by_study[c.study].append(winner)
    pair = (items[0].a, items[0].b) if items else None
    found = {}
    for study, winners in by_study.items():
        if len(winners) < r["min_comparisons"]:
            continue
        top, count = Counter(winners).most_common(1)[0]
        total = len(winners) + (undecided or {}).get((study, *pair), 0)
        found[study] = top if count / total >= r["consistency"] else None
    return found


def ordering_reversals(pairs: dict, index: Index, rules: dict) -> list[Finding]:
    """Ordering findings, counted in studies rather than rows (issues #201, #205). With three or more
    studies taking a side, a study is an outlier when the others (at least the minimum number of
    studies) agree with each other at the consensus share and it says the opposite. With exactly
    two studies that disagree there is no consensus to stand out from, so they make one two-study
    conflict with no outlier.

    Only a study that takes a side counts (rules version 5). A split study has no opinion to be an
    outlier from and none to add to a consensus, so it neither forms a party nor sits in the
    consensus denominator: counting it there read "no opinion" as "disagrees", and one split study
    arriving could silence a disagreement between two others that had not changed."""
    r = rules["ordering_reversal"]
    tolerance = rules["tie_tolerance"]
    findings = []
    for (a, b), items in pairs.items():
        verdict = verdicts(items, rules, index.undecided)
        decided = {s: v for s, v in verdict.items() if v is not None}
        decisive = lambda study: [c for c in items if c.study == study and c.better(tolerance)]
        if len(decided) == 2:
            first, second = sorted(decided, key=lambda study: index.study_keys[study])
            if decided[first] != decided[second]:
                mine, theirs = decisive(first), decisive(second)
                findings.append(Finding(
                    "two-study-conflict", a, b, None, mine, theirs, pool=items, parties=(first, second), verdicts=verdict,
                    numbers={"studies": 2},
                ))
            continue
        for study in sorted(decided):
            others = {s: v for s, v in decided.items() if s != study}
            if len(others) < r["min_consensus_studies"]:
                continue
            for_a = sum(1 for v in others.values() if v == a)
            for_b = sum(1 for v in others.values() if v == b)
            if for_a == for_b:
                continue
            higher = a if for_a > for_b else b
            agreements = max(for_a, for_b)
            if agreements / len(others) < r["consensus_consistency"] or decided[study] == higher:
                continue
            mine = decisive(study)
            consensus = [c for c in items if c.study in others and c.better(tolerance)]
            findings.append(Finding(
                "ordering-reversal", a, b, study, mine, consensus, higher=higher, pool=items, verdicts=verdict,
                numbers={"outlier_comparisons": len(mine),
                         "outlier_reversals": sum(1 for c in mine if c.better(tolerance) != higher),
                         "consensus_comparisons": len(consensus),
                         "consensus_agreements": sum(1 for c in consensus if c.better(tolerance) == higher),
                         "consensus_studies": len(others), "consensus_study_agreements": agreements},
            ))
    return findings


def anchor_rank(index: Index, anchor: URIRef) -> tuple:
    """Most specific first: a protocol, then a task, then a benchmark or suite; then by IRI."""
    kind = 0 if (anchor, RDF.type, RB.Protocol) in index.g else 1 if (anchor, RDF.type, RB.Task) in index.g else 2
    return kind, str(anchor)


def gap_outliers(found: list[Comparison], index: Index, rules: dict) -> list[Finding]:
    """Per comparison group (a protocol, or a task or benchmark it sits within, and one metric),
    take a reference system every study in the group measured, preferring a named baseline. For
    each other system, compare each study's median relative gap to the reference with the other
    studies'. A pair and study that fire on several anchors keep the most specific one. Only
    comparisons with one candidate configuration per system are used, since a gap reads a value."""
    r = rules["gap_outlier"]
    groups: dict[tuple, list[Comparison]] = defaultdict(list)
    for c in found:
        if not c.single:
            continue
        for anchor in index.anchors(c.protocol):
            groups[(anchor, c.metric)].append(c)
    best: dict[tuple, Finding] = {}
    for (anchor, metric), items in sorted(groups.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]))):
        measured: dict[URIRef, set] = defaultdict(set)
        for c in items:
            measured[c.study] |= {c.a, c.b}
        if len(measured) < r["min_studies"]:
            continue
        shared = set.intersection(*measured.values())
        if not shared:
            continue
        reference = min(shared, key=lambda s: (s not in index.baselines, str(s)))
        for system in sorted(shared - {reference}):
            pair = [c for c in items if {c.a, c.b} == {system, reference}]
            gaps: dict[URIRef, list[float]] = defaultdict(list)
            for c in pair:
                gap = c.relative_gap(reference)
                if gap is not None:
                    gaps[c.study].append(gap)
            if len(gaps) < r["min_studies"]:
                continue
            medians = {study: statistics.median(values) for study, values in gaps.items()}
            for study, median in sorted(medians.items()):
                rest = [m for s, m in medians.items() if s != study]
                low, high = min(rest), max(rest)
                miss = max(low - median, median - high)
                if miss <= r["margin"]:
                    continue
                key = (system, reference, metric, study)
                if key in best and anchor_rank(index, best[key].anchor) <= anchor_rank(index, anchor):
                    continue
                best[key] = Finding(
                    "gap-outlier", system, reference, study,
                    [c for c in pair if c.study == study], [c for c in pair if c.study != study],
                    reference=reference, anchor=anchor, metric=metric, pool=pair, gaps=medians,
                    numbers={"outlier_gap": median, "consensus_gap_min": low, "consensus_gap_max": high},
                )
    return [best[k] for k in sorted(best, key=lambda k: tuple(str(x) for x in k))]


def scope(finding: Finding, index: Index) -> tuple[str, list[URIRef]]:
    """Whether the two sides measured the same protocol, the same task, different tasks, or cannot
    be told apart because a protocol on either side has no task, benchmark or suite link (issue
    #208). Returns the scope and the unlinked protocols."""
    mine = {c.protocol for c in finding.comparisons}
    theirs = {c.protocol for c in finding.consensus}
    unlinked = sorted({p for p in mine | theirs if p is not None and index.unlinked(p)})
    if mine & theirs - {None}:
        return "same-protocol", unlinked
    near = set().union(*(index.anchors(p) for p in mine)) & set().union(*(index.anchors(p) for p in theirs))
    if near:
        return "same-task", unlinked
    if unlinked or None in mine | theirs:
        return "unknown", unlinked
    return "different-task", unlinked


def variant_mismatch(finding: Finding, index: Index) -> bool:
    """True when, for either system, the studies used configurations of different recorded sizes."""
    for system in (finding.a, finding.b):
        sizes = set()
        for c in finding.comparisons + finding.consensus:
            tested = c.config_a if system == c.a else c.config_b
            if (size := index.size(tested)) is not None:
                sizes.add(size)
        if len(sizes) > 1:
            return True
    return False


def severity(finding: Finding, where: str, reviewed: bool, mismatch: bool, rules: dict) -> str:
    """The highest level the scope allows, limited to medium unless enough independent studies form
    the consensus (always for the gap rule and two-study conflicts), then a step down each for
    unreviewed identity and a variant mismatch. Nothing steps a finding up."""
    r = rules["severity"]
    level = SEVERITY.index(r["cap_by_scope"][where])
    strong = (finding.rule == "ordering-reversal"
              and finding.numbers["consensus_studies"] >= r["high_min_consensus_studies"])
    if not strong:
        level = min(level, SEVERITY.index("medium"))
    level -= (not reviewed) + mismatch
    return SEVERITY[max(0, level)]


def listing(where: str, state: str) -> str:
    """public: shown on the contested page by default. review: listed for curation."""
    return "public" if where in ("same-protocol", "same-task") or state in PUBLIC_STATES else "review"


def concept_key(node: URIRef | None) -> str | None:
    return None if node is None else str(node).rsplit("/", 1)[-1]


def comparison_json(c: Comparison, tolerance: float) -> dict:
    better = c.better(tolerance)
    return {
        "protocol": local(c.protocol), "dataset": local(c.dataset), "metric": concept_key(c.metric),
        "unit": concept_key(c.unit), "qualifier": c.qualifier or None, "split": c.split or None,
        "values": {local(c.a): float(c.value_a), local(c.b): float(c.value_b)},
        # The first of the results that share a system's best value.
        "results": {local(c.a): local(c.results_a[0]), local(c.b): local(c.results_b[0])},
        "higher": local(better),
    }


def studies_json(f: Finding, index: Index, tolerance: float) -> list[dict]:
    """Every study that compared the finding's two systems: the outlier first (or a conflict's two
    parties), then the others by number of comparisons (most first) and key. For an ordering
    finding this includes a study whose comparisons are all ties or too few for a verdict, which
    consensus_sources leaves out. Each study names its verdict and the configuration it used for
    each system."""
    by_study: dict[URIRef, list[Comparison]] = defaultdict(list)
    for c in f.pool:
        by_study[c.study].append(c)
    studies = []
    for study, items in by_study.items():
        items.sort(key=lambda c: tuple(str(x or "") for x in (c.protocol, c.dataset, c.metric, c.unit, c.qualifier, c.split, c.aggregation, c.conditions)))
        winners = Counter(c.better(tolerance) for c in items)
        gap = f.gaps.get(study)
        used = {local(f.a): local(items[0].config_a if items[0].a == f.a else items[0].config_b),
                local(f.b): local(items[0].config_b if items[0].a == f.a else items[0].config_a)}
        studies.append({
            "key": index.study_keys[study],
            "role": "party" if study in f.parties else "outlier" if study == f.outlier else "consensus",
            "verdict": (local(f.verdicts[study]) if f.verdicts[study] else "split") if study in f.verdicts else None,
            "configurations": used,
            "source_ids": sorted(local(s) for s, member in index.study.items() if member == study),
            "higher": {local(f.a): winners[f.a], local(f.b): winners[f.b]},
            "ties": winners[None],
            "gap": round(gap, 4) if gap is not None else None,
            "comparisons_total": len(items),
            "comparisons": [comparison_json(c, tolerance) for c in items[:MAX_STUDY_COMPARISONS]],
        })
    studies.sort(key=lambda s: (s["role"] == "consensus", -s["comparisons_total"], s["key"]))
    return studies


@dataclass
class Reviews:
    """Accepted discrepancy_review claims, as follow-up actions grouped by the discrepancy they
    decide after previous_ids are mapped forward."""
    actions: dict[str, list[dict]]
    previous: dict[str, list[str]]
    problems: list[str]


def reviews(index: Index) -> Reviews:
    """Checked discrepancy_review claims. Each claim is one action; a later step is a new claim
    with a higher revision, so the actions of one discrepancy ordered by revision are its history
    and the last one is where it stands. A claim's previous_ids map those IDs forward to its
    discrepancy_id, for every claim that names them."""
    g = index.g
    claims = []
    for claim, value in g.subject_objects(RB.claimField):
        if str(value) != REVIEW_FIELD or g.value(claim, RB.status) not in CHECKED:
            continue
        target = g.value(claim, RB.discrepancyId)
        state = str(g.value(claim, RB.value) or "")
        if target is None or state not in STATES:
            continue
        action = g.value(claim, RB.action)
        fields = {name: g.value(claim, prop) for name, (prop, _) in RESOLUTION.items()}
        fields["resolved_by"] = sorted(g.objects(claim, RB.resolvedBy))
        claims.append({
            "claim": claim, "target": str(target), "state": state, "revision": int(g.value(claim, RB.revision) or 0),
            "action": str(action).rsplit("/", 1)[-1] if action is not None else None,
            # The action's date: the claim's date attribute, else the day it was reported upstream.
            "date": g.value(claim, RB.date) or fields["reported_on"], "fields": fields,
            "previous_ids": sorted(str(p) for p in g.objects(claim, RB.previousIds)),
        })
    forward: dict[str, str] = {}
    problems = []
    for c in sorted(claims, key=lambda c: str(c["claim"])):
        for old in c["previous_ids"]:
            if forward.setdefault(old, c["target"]) != c["target"]:
                problems.append(f"{local(c['claim'])}: previous ID {old} is mapped to both {forward[old]} and {c['target']}")

    def resolve(identifier: str) -> str:
        seen = {identifier}
        while identifier in forward:
            identifier = forward[identifier]
            if identifier in seen:
                problems.append(f"previous_ids form a cycle through {identifier}")
                break
            seen.add(identifier)
        return identifier

    actions: dict[str, list[dict]] = defaultdict(list)
    for c in claims:
        actions[resolve(c["target"])].append(c)
    previous: dict[str, list[str]] = defaultdict(list)
    for old in sorted(forward):
        previous[resolve(old)].append(old)
    for target, items in actions.items():
        items.sort(key=lambda c: (c["revision"], str(c["claim"])))
        revisions = [c["revision"] for c in items]
        for revision in sorted({n for n in revisions if revisions.count(n) > 1}):
            problems.append(f"{target}: more than one accepted review claim has revision {revision}")
        # A date is the day the step was taken, so it cannot fall before an earlier revision's.
        dated = [c for c in items if c["date"] is not None]
        for earlier, later in zip(dated, dated[1:]):
            if str(later["date"]) < str(earlier["date"]):
                problems.append(f"{target}: revision {later['revision']} is dated {later['date']}, before revision "
                                f"{earlier['revision']} ({earlier['date']})")
    return Reviews(dict(actions), dict(previous), problems)


def action_json(c: dict) -> dict:
    fields = c["fields"]
    text = lambda name: str(fields[name]) if fields.get(name) is not None else None
    return {
        "revision": c["revision"], "claim_id": local(c["claim"]), "action": c["action"], "state": c["state"],
        "date": str(c["date"]) if c["date"] is not None else None,
        "rationale": text("rationale"), "investigation_url": text("investigation_url"), "report_url": text("report_url"),
        "upstream_response": text("upstream_response"), "awaiting": text("awaiting"),
        "expected_by": text("expected_by"), "next_check": text("next_check"),
        "resolved_by": [local(t) for t in fields["resolved_by"]],
    }


def review_triples(node: URIRef, history: list[dict], previous: list[str], triples: set[tuple]) -> dict:
    """Add a discrepancy's review statements to `triples`: its previous IDs, the latest claim and
    its resolution, and one follow-up action per revision. Returns the resolution as JSON."""
    triples |= {(node, RB.previousIds, Literal(old)) for old in previous}
    resolution: dict = {}
    if history:
        review = history[-1]
        triples.add((node, RB.reviewClaim, review["claim"]))
        for name, (prop, kind) in RESOLUTION.items():
            value = review["fields"].get(name)
            if not value:
                continue
            if kind == "iris":
                triples |= {(node, prop, target) for target in value}
                resolution[name] = [local(t) for t in value]
                continue
            triples.add((node, prop, value if kind == "iri" else
                         Literal(str(value), datatype=XSD.date) if kind == "date" else Literal(str(value))))
            resolution[name] = str(value)
    for c in history:
        action = URIRef(f"{node}/action/{c['revision']}")
        fields = c["fields"]
        url = fields.get("report_url") or fields.get("investigation_url")
        triples |= {
            (node, RB.hasAction, action), (action, RDF.type, RB.FollowUpAction),
            (action, RB.actionRevision, Literal(c["revision"], datatype=XSD.integer)),
            (action, RB.reviewClaim, c["claim"]),
            (action, RB.resultingState, concept("discrepancy-state", c["state"])),
        }
        if c["action"]:
            triples.add((action, RB.actionType, concept("discrepancy-action", c["action"])))
        if c["date"] is not None:
            triples.add((action, RB.actionDate, Literal(str(c["date"]), datatype=XSD.date)))
        if url is not None:
            triples.add((action, RB.actionUrl, url))
        if fields.get("next_check") is not None:
            triples.add((action, RB.nextCheck, Literal(str(fields["next_check"]), datatype=XSD.date)))
    return resolution


def claimed_systems(index: Index, history: list[dict]) -> list[URIRef]:
    """The models or methods a discrepancy's review claims are about: the tested systems of their
    subject results and evaluations, resolved like compared systems. Empty if there are more than two."""
    g = index.g
    systems = set()
    for c in history:
        for subject in g.objects(c["claim"], RB.subject):
            if (subject, RDF.type, RB.Result) in g:
                evaluations = list(g.objects(subject, RB.evaluation))
            elif (subject, RDF.type, RB.Evaluation) in g:
                evaluations = [subject]
            else:
                continue
            for evaluation in evaluations:
                if resolved := index.identity(g.value(evaluation, RB.testedSystem)):
                    systems.add(resolved[0])
    return sorted(systems) if len(systems) <= 2 else []


def resolved_finding(target: str, history: list[dict], previous: list[str], index: Index,
                     triples: set[tuple]) -> dict:
    """A settled discrepancy the rules no longer find (its results were disputed, say), kept so that
    its follow-up stays visible. Nothing records the rule, key or severity it last fired with, so
    the rule and key are null and the severity is low."""
    node = URIRef(ID + target)
    review = history[-1]
    systems = claimed_systems(index, history)
    names = " and ".join(index.label(s) for s in systems)
    label = f"{names}: resolved" if names else "Resolved discrepancy"
    rationale = review["fields"].get("rationale")
    summary = str(rationale) if rationale else f"Settled as {review['state']}; the rules no longer find this discrepancy."
    triples |= {
        (node, RDF.type, RB.Discrepancy), (node, RDF.type, RB.ResolvedDiscrepancy), (node, RDFS.label, Literal(label)),
        (node, RB.assertionMethod, MANUAL), (node, RB.reviewState, concept("discrepancy-state", review["state"])),
        (node, RB.severity, Literal("low")), (node, RB.discrepancySummary, Literal(summary)),
    }
    triples |= {(node, RB.comparedSystem, s) for s in systems}
    resolution = review_triples(node, history, previous, triples)
    return {
        "id": target, "resolved": True, "rule": None, "label": label, "summary": summary, "severity": "low",
        "scope": None, "identity_basis": None, "review_state": review["state"], "review_claim": local(review["claim"]),
        "listing": "public", "variant_mismatch": False, "unlinked_protocols": [],
        "settled": True, "resolution": resolution, "systems": [local(s) for s in systems],
        "consensus_higher": None, "reference_system": None,
        "outlier_sources": [], "consensus_sources": [], "outlier_results": [], "consensus_results": [],
        "party_sources": [], "party_results": [], "numbers": {}, "previous_ids": previous, "key": None, "studies": [],
        "actions": [action_json(c) for c in history],
    }


@dataclass
class Derived:
    triples: set[tuple]
    report: list[dict]
    excluded: dict[str, int]
    # Accepted review claims whose discrepancy is no longer derived, directly or through
    # previous_ids. A settled one is retired: a confirmed error stops firing once its results
    # are disputed. It stays in the report and the derived graph as a resolved finding
    # (resolved_finding). Any other fails the build (check_reviews).
    retired: list[str]
    problems: list[str]


def derive(asserted: rdflib.Graph, inferred: set[tuple], ontology: rdflib.Graph,
           rules: dict | None = None) -> Derived:
    """The derived graph's statements, and the same discrepancies as JSON-ready dicts."""
    rules = rules or load_rules()
    index = Index(asserted, inferred, ontology)
    found = comparisons(index, rules["tie_tolerance"])
    pairs: dict[tuple, list[Comparison]] = defaultdict(list)
    for c in found:
        pairs[(c.a, c.b)].append(c)
    findings = ordering_reversals(pairs, index, rules) + gap_outliers(found, index, rules)
    decided = reviews(index)

    triples: set[tuple] = set()
    report = []
    for f in findings:
        if f.rule == "two-study-conflict":
            key = finding_key(f.rule, [f.a, f.b], None, None, studies=[index.study_keys[p] for p in f.parties])
        else:
            key = finding_key(f.rule, [f.a, f.b], f.anchor, f.metric, index.study_keys[f.outlier])
        identifier_ = identifier(key)
        node = URIRef(ID + identifier_)
        history = decided.actions.get(identifier_, [])
        review = history[-1] if history else None
        claim = review["claim"] if review else None
        state = review["state"] if review else "open"
        where, unlinked = scope(f, index)
        reviewed = all(c.reviewed for c in f.comparisons + f.consensus)
        mismatch = variant_mismatch(f, index)
        severity_ = severity(f, where, reviewed, mismatch, rules)
        listing_ = listing(where, state)
        members = lambda studies: sorted(s for s, study in index.study.items() if study in studies)
        results = lambda items: sorted({r for c in items for r in c.results_a + c.results_b})
        if f.rule == "two-study-conflict":
            outlier_sources, consensus_sources, outlier_results, consensus_results = [], [], [], []
            party_sources, party_results = members(set(f.parties)), results(f.comparisons + f.consensus)
        else:
            outlier_sources = members({f.outlier})
            consensus_sources = members({c.study for c in f.consensus})
            outlier_results, consensus_results = results(f.comparisons), results(f.consensus)
            party_sources, party_results = [], []
        name_a, name_b = index.label(f.a), index.label(f.b)
        n = f.numbers
        tolerance = rules["tie_tolerance"]
        if f.rule == "two-study-conflict":
            kind = RB.TwoStudyConflict
            first, second = (index.label(p) for p in f.parties)
            label = f"{name_a} and {name_b}: {first} and {second} disagree"
            parts = []
            for party, items in zip(f.parties, (f.comparisons, f.consensus)):
                winner = f.verdicts[party]
                loser = f.b if winner == f.a else f.a
                wins = sum(1 for c in items if c.better(tolerance) == winner)
                parts.append(f"{index.label(party)} ranks {index.label(winner)} above {index.label(loser)} in {wins} of {len(items)} comparisons")
            summary = "; ".join(parts) + ". No other study gives a verdict, so neither is the outlier."
        elif f.rule == "ordering-reversal":
            study = index.label(f.outlier)
            top, bottom = (name_a, name_b) if f.higher == f.a else (name_b, name_a)
            kind = RB.OrderingReversal
            label = f"{name_a} and {name_b}: {study} reverses the order"
            summary = (f"{study} ranks {bottom} above {top} in {n['outlier_reversals']} of {n['outlier_comparisons']} "
                       f"comparisons; {n['consensus_study_agreements']} of {n['consensus_studies']} other studies rank "
                       f"{top} above {bottom}.")
        else:
            study = index.label(f.outlier)
            kind = RB.GapOutlier
            label = f"{name_a} relative to {name_b}: {study} is outside the range of other studies"
            summary = (f"On {index.label(f.anchor)}, {study} reports {name_a} at a median relative difference of "
                       f"{n['outlier_gap']:+.2f} from {name_b}; other studies report {n['consensus_gap_min']:+.2f} to "
                       f"{n['consensus_gap_max']:+.2f}.")
        triples |= {
            (node, RDF.type, RB.Discrepancy), (node, RDF.type, kind), (node, RDFS.label, Literal(label)),
            (node, RB.discrepancyRule, concept("discrepancy-rule", f.rule)),
            (node, RB.assertionMethod, MANUAL if claim else AUTOMATIC),
            (node, RB.reviewState, concept("discrepancy-state", state)),
            (node, RB.comparedSystem, f.a), (node, RB.comparedSystem, f.b),
            (node, RB.discrepancyScope, Literal(where)),
            (node, RB.identityBasis, Literal("reviewed" if reviewed else "unreviewed")),
            (node, RB.severity, Literal(severity_)),
            (node, RB.listing, Literal(listing_)),
            (node, RB.variantMismatch, Literal(mismatch)),
            (node, RB.discrepancySummary, Literal(summary)),
            (node, RB.discrepancyKey, Literal(json.dumps(key, sort_keys=True, ensure_ascii=False))),
        }
        previous = decided.previous.get(identifier_, [])
        resolution = review_triples(node, history, previous, triples)
        triples |= {(node, RB.outlierSource, s) for s in outlier_sources}
        triples |= {(node, RB.consensusSource, s) for s in consensus_sources}
        triples |= {(node, RB.outlierResult, r) for r in outlier_results}
        triples |= {(node, RB.consensusResult, r) for r in consensus_results}
        triples |= {(node, RB.partySource, s) for s in party_sources}
        triples |= {(node, RB.partyResult, r) for r in party_results}
        triples |= {(node, RB.unlinkedProtocol, p) for p in unlinked}
        if f.rule == "ordering-reversal":
            triples.add((node, RB.consensusHigher, f.higher))
            for name, prop in (("outlier_comparisons", RB.outlierComparisons), ("outlier_reversals", RB.outlierReversals),
                               ("consensus_comparisons", RB.consensusComparisons),
                               ("consensus_agreements", RB.consensusAgreements),
                               ("consensus_studies", RB.consensusStudies),
                               ("consensus_study_agreements", RB.consensusStudyAgreements)):
                triples.add((node, prop, Literal(n[name], datatype=XSD.integer)))
        elif f.rule == "gap-outlier":
            triples.add((node, RB.referenceSystem, f.reference))
            for name, prop in (("outlier_gap", RB.outlierGap), ("consensus_gap_min", RB.consensusGapMin),
                               ("consensus_gap_max", RB.consensusGapMax)):
                triples.add((node, prop, Literal(Decimal(f"{n[name]:.4f}"), datatype=XSD.decimal)))
        locals_ = lambda nodes: [local(x) for x in nodes]
        report.append({
            "id": identifier_, "resolved": False, "rule": f.rule, "label": label, "summary": summary, "severity": severity_,
            "scope": where, "identity_basis": "reviewed" if reviewed else "unreviewed", "review_state": state,
            "listing": listing_, "variant_mismatch": mismatch, "unlinked_protocols": locals_(unlinked),
            "review_claim": local(claim) if claim else None,
            "settled": state in TERMINAL_STATES,
            # next_check is a date, not a flag: a consumer decides what is overdue when it reads
            # this, so the same release always produces the same bytes.
            "resolution": resolution,
            "systems": locals_([f.a, f.b]),
            "consensus_higher": local(f.higher) if f.higher else None,
            "reference_system": local(f.reference) if f.reference else None,
            "outlier_sources": locals_(outlier_sources), "consensus_sources": locals_(consensus_sources),
            "outlier_results": locals_(outlier_results), "consensus_results": locals_(consensus_results),
            "party_sources": locals_(party_sources), "party_results": locals_(party_results),
            "numbers": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in n.items()},
            "previous_ids": previous,
            "key": key,
            "studies": studies_json(f, index, rules["tie_tolerance"]),
            "actions": [action_json(c) for c in history],
        })
    report.sort(key=lambda d: (-SEVERITY.index(d["severity"]), d["rule"], d["id"]))
    derived_ids = {d["id"] for d in report}
    retired, problems = [], list(decided.problems)
    for target, history in sorted(decided.actions.items()):
        if target in derived_ids:
            continue
        names = ", ".join(local(c["claim"]) for c in history)
        if history[-1]["state"] in TERMINAL_STATES:
            retired.append(target)
            report.append(resolved_finding(target, history, decided.previous.get(target, []), index, triples))
        else:
            problems.append(f"review claim(s) {names} name {target}, which is not derived and is not settled; "
                            "if its ID changed, list the old ID in a claim's previous_ids")
    # Resolved findings go after the live ones, which keep their order.
    report.sort(key=lambda d: d["resolved"])
    excluded = Counter(index.excluded.values())
    return Derived(triples, report, {"disputed": excluded["disputed"], "concern": excluded["concern"]}, retired, problems)


def split_study_candidates(asserted: rdflib.Graph, inferred: set[tuple], ontology: rdflib.Graph) -> list[dict]:
    """Benchmarks whose results come from both a study keyed by DOI and one keyed by a repository
    or a single source: perhaps a paper and its own repository or leaderboard that a companion_of
    link should join (issue #207). A report for curators; nothing is changed or failed."""
    index = Index(asserted, inferred, ontology)
    by_benchmark: dict[URIRef, set[URIRef]] = defaultdict(set)
    for c in comparisons(index):
        for anchor in index.anchors(c.protocol):
            if (anchor, RDF.type, RB.Benchmark) in index.g:
                by_benchmark[anchor].add(c.study)
    found = []
    for benchmark, studies in sorted(by_benchmark.items()):
        keys = sorted(index.study_keys[s] for s in studies)
        papers = [k for k in keys if k.startswith("doi:")]
        others = [k for k in keys if not k.startswith("doi:")]
        if papers and others:
            found.append({"benchmark": local(benchmark), "paper_studies": papers, "other_studies": others})
    return found


def labelled_outcomes(report: list[dict], path: Path = LABELLED) -> tuple[list[dict], list[str]]:
    """What became of each hand-reviewed finding (scripts/kg/fixtures/labelled-findings.json), and
    problems for a real error or lead that is missing or left off the public listing."""
    labelled = json.loads(path.read_text("utf-8"))["findings"]
    by_id = {}
    for d in report:
        for identifier_ in [d["id"], *d.get("previous_ids", [])]:
            by_id.setdefault(identifier_, d)
    outcomes, problems = [], []
    for entry in labelled:
        found = [by_id[i] for i in entry["ids"] if i in by_id]
        unique = list({d["id"]: d for d in found}.values())
        outcomes.append({"label": entry["label"], "name": entry["name"], "ids": entry["ids"],
                         "findings": [{"id": d["id"], "rule": d["rule"], "severity": d["severity"], "scope": d["scope"],
                                       "listing": d["listing"], "resolved": d["resolved"]} for d in unique]})
        if entry["label"] not in MUST_STAY_VISIBLE:
            continue
        if not unique:
            problems.append(f"{entry['name']} ({entry['label']}) no longer has a finding; list its old ID in previous_ids "
                            "or settle its review")
        for d in unique:
            if not d["resolved"] and d["listing"] != "public":
                problems.append(f"{entry['name']} ({entry['label']}) is {d['id']} on the {d['listing']} listing, not public")
    return outcomes, problems


def check_derived(triples: set[tuple]) -> list[str]:
    """Problems with the derived statements: subjects that are not discrepancies, or predicates
    outside the discrepancy terms (so no record status, value or link can be derived here)."""
    problems = []
    for s, p, _ in sorted(triples):
        if not str(s).startswith(f"{ID}discrepancy-"):
            problems.append(f"derived statement about a record: {s}")
        if p not in DERIVED_PREDICATES:
            problems.append(f"derived statement uses {p}")
    return problems[:20]
