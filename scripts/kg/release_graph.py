"""The release graph: what a release serves, stated about its records.

The asserted graph holds every public record. Whether a relevance judgement is shown as evidence
is decided when the release is built (shared/omics/use-cases.ts): a judgement is withheld when a
source it rests on is unchecked or carries an evidence concern, when a reviewed evaluation is no
longer eligible, or when pinned evidence changed since review. That decision is not a record
field, so a query over the records alone cannot reproduce it. This module copies it from the
release's use-cases.json into a graph of its own, so that a query and the website read the same
evidence:

  <judgement> rb:servedEvaluation          <evaluation>   an active direct or proxy judgement and each
                                                           evaluation the release serves for it
  <use case>  rb:servedBaseline            <method>       the use case's reviewed baseline methods
  <protocol>  rb:servedNullBaseline        <claim>        the protocol's reviewed null-baseline claim
  <protocol>  rb:servedConventionalBaseline <claim>       the protocol's reviewed conventional-baseline claim
  <protocol>  rb:servedExperimentalCeiling <claim>        the protocol's reviewed experimental-ceiling claim
  <record>    rb:runReceipt                <source>       the source of a run receipt on an executed,
                                                           full-protocol run-recipe instruction of the record

The release's boards (kb/board.py, docs/boards.md) are copied in the same way, as tables in the
RDF Data Cube vocabulary. A board is a qb:DataSet and each ranked row a qb:Observation:

  <board>     rb:boardUseCase              <use case>     the use case the board orders models for
  <board>, <row> rb:boardName                             the use case's title, the model's name. Not
                                                           rdfs:label: a label would put boards and rows
                                                           in the search index beside the records
  <row>       qb:dataSet                   <board>
  <row>       rb:boardModel                <model>        each record the row stands for
  <row>       rb:boardRow                                 the row's place in the table, 1 first
  <row>       rb:positionLow, rb:positionHigh             the range of positions the row holds
  <row>       rb:strength, rb:strengthLow, rb:strengthHigh
  <row>       rb:boardSource               <source>       each source of a study the row was compared in

The order is computed once, by kb/board.py from the database. Nothing here ranks anything: the
graph carries the rows the website shows.

Nothing here is inferred and no record's status, value or links are changed. A bundle built
without a release (release_id "unreleased") has run receipts only.
"""

from __future__ import annotations

import json
from urllib.parse import quote

import rdflib
from rdflib import RDF, XSD, Literal, URIRef

RB = rdflib.Namespace("https://benchmarks.rewire.it/vocab#")
ID = "https://benchmarks.rewire.it/id/"
ANCHOR_PREDICATES = {
    "null_baseline": RB.servedNullBaseline,
    "conventional_baseline": RB.servedConventionalBaseline,
    "experimental_ceiling": RB.servedExperimentalCeiling,
}
PREDICATES = {RB.servedEvaluation, RB.servedBaseline, *ANCHOR_PREDICATES.values(), RB.runReceipt}
QB = rdflib.Namespace("http://purl.org/linked-data/cube#")
BOARD = "https://benchmarks.rewire.it/board/"
BOARD_PREDICATES = {
    RB.boardUseCase, RB.boardModel, RB.boardSource, RB.boardMethod, RB.boardSummary, RB.boardBasis, RB.boardRow,
    RB.boardName, RB.boardStudyCount,
    RB.positionLow, RB.positionHigh, RB.strength, RB.strengthLow, RB.strengthHigh,
    RB.comparisonCount, RB.opponentCount, RB.studyCount, RB.comparisonGroupCount, RB.unrankedCount,
}


class ReleaseGraphError(Exception):
    pass


def run_receipts(asserted: rdflib.Graph) -> set[tuple]:
    """Run receipts as the website counts them (rewire-database lib/release-leaderboard.ts): the
    validation receipt of an executed instruction that covers the full protocol, whose source
    record is in the release."""
    triples: set[tuple] = set()
    for record, _, literal in asserted.triples((None, RB.runRecipes, None)):
        for recipe in json.loads(str(literal)):
            for step in recipe.get("instructions", []):
                receipt = step.get("validation_receipt") or {}
                source = URIRef(ID + str(receipt.get("source_id", "")))
                if (step.get("status") == "executed" and receipt.get("scope") == "full_protocol"
                        and (source, RDF.type, RB.Source) in asserted):
                    triples.add((record, RB.runReceipt, source))
    return triples


def served(asserted: rdflib.Graph, artifact: dict, release_id: str) -> set[tuple]:
    """Served evaluations and baselines from the release's use-case artifact. Fails if the
    artifact is for another release or names a record the asserted graph does not have."""
    if artifact.get("release_id") != release_id:
        raise ReleaseGraphError(f"use-cases.json is for release {artifact.get('release_id')}, not {release_id}")
    triples: set[tuple] = set()
    problems: list[str] = []

    def known(node: URIRef, kind: URIRef, what: str) -> bool:
        if (node, RDF.type, kind) in asserted:
            return True
        problems.append(f"{what} {str(node)[len(ID):]} is not in the asserted graph")
        return False

    for mapping in artifact.get("mappings", []):
        if mapping.get("lifecycle") != "active" or mapping.get("relevance") not in ("direct", "proxy"):
            continue
        judgement = URIRef(ID + mapping["id"])
        if not known(judgement, RB.RelevanceJudgement, "judgement"):
            continue
        if (judgement, RB.subject, URIRef(ID + mapping["use_case_id"])) not in asserted:
            problems.append(f"judgement {mapping['id']} is not about use case {mapping['use_case_id']}")
        for evaluation_id in mapping.get("evaluation_ids", []):
            evaluation = URIRef(ID + evaluation_id)
            if known(evaluation, RB.Evaluation, "evaluation"):
                triples.add((judgement, RB.servedEvaluation, evaluation))
        protocol_id = mapping.get("protocol_id")
        for field, predicate in ANCHOR_PREDICATES.items():
            anchor = mapping.get(field)
            if not anchor or not protocol_id:
                continue
            protocol = URIRef(ID + protocol_id)
            claim = URIRef(ID + anchor["claim_id"])
            if not (known(protocol, RB.Protocol, "protocol") and known(claim, RB.Claim, f"{field} claim")):
                continue
            if (claim, RB.subject, protocol) not in asserted:
                problems.append(f"anchor claim {anchor['claim_id']} is not about protocol {protocol_id}")
            for ref_id in [*anchor.get("method_ids", []), *anchor.get("evaluation_ids", []), *anchor.get("result_ids", [])]:
                if (URIRef(ID + ref_id), RDF.type, None) not in asserted:
                    problems.append(f"anchor {anchor['claim_id']} reference {ref_id} is not in the asserted graph")
            triples.add((protocol, predicate, claim))
    for use_case in artifact.get("use_cases", []):
        node = URIRef(ID + use_case["id"])
        method_ids = (use_case.get("baseline") or {}).get("method_ids", [])
        if method_ids and known(node, RB.UseCase, "use case"):
            for method_id in method_ids:
                method = URIRef(ID + method_id)
                if (method, RDF.type, None) in asserted:
                    triples.add((node, RB.servedBaseline, method))
                else:
                    problems.append(f"baseline method {method_id} is not in the asserted graph")
    if problems:
        raise ReleaseGraphError("use-cases.json does not match the asserted graph (run npm run omics:release so that both "
                                "come from the same records):\n  " + "\n  ".join(problems[:20]))
    return triples


def integer(value) -> Literal:
    return Literal(int(value), datatype=XSD.integer)


def decimal(value) -> Literal:
    # The number as the boards file prints it, so 0.895 does not become 0.89500000000000002.
    return Literal(format(value, "f") if isinstance(value, float) and "e" in repr(value) else str(value), datatype=XSD.decimal)


def boards(asserted: rdflib.Graph, boards_file: dict, release_id: str) -> tuple[set[tuple], dict]:
    """The release's boards as Data Cube tables. Fails if the file is for another release, if a
    row is malformed, or if a board's use case is not in the asserted graph. A row's record or
    source that the asserted graph does not have (a record that is not public) is left unlinked
    and counted."""
    if boards_file.get("release_id") != release_id:
        raise ReleaseGraphError(f"the boards file is for release {boards_file.get('release_id')}, not {release_id}")
    triples: set[tuple] = set()
    problems: list[str] = []
    counts = {"boards": 0, "board_rows": 0, "board_rows_without_a_record": 0, "board_sources_not_in_graph": 0}
    for board in boards_file.get("boards", []):
        slug = board["use_case"]
        use_case = URIRef(ID + board["use_case_id"])
        if (use_case, RDF.type, RB.UseCase) not in asserted:
            problems.append(f"board {slug}: use case {board['use_case_id']} is not in the asserted graph")
            continue
        node = URIRef(BOARD + quote(slug, safe=""))
        counts["boards"] += 1
        triples |= {
            (node, RDF.type, QB.DataSet), (node, RDF.type, RB.Board), (node, QB.structure, RB.boardStructure),
            (node, RB.boardName, Literal(board["title"])), (node, RB.boardUseCase, use_case),
            (node, RB.boardMethod, Literal(board["method"])), (node, RB.boardSummary, Literal(board["summary"])),
            (node, RB.boardStudyCount, integer(board["counts"]["studies"])),
            (node, RB.comparisonGroupCount, integer(board["counts"]["groups"])),
            (node, RB.unrankedCount, integer(len(board.get("not_ranked", [])))),
        }
        studies = board.get("studies", {})
        seen: set[str] = set()
        for number, row in enumerate(board.get("rows", []), start=1):
            low, high = row["positions"]
            strength_low, strength_high = row["interval"]
            if row["model_id"] in seen:
                problems.append(f"board {slug}: {row['model_id']} has two rows")
            seen.add(row["model_id"])
            if not 1 <= low <= high <= len(board["rows"]):
                problems.append(f"board {slug}: {row['model_id']} holds positions {low} to {high} of {len(board['rows'])}")
            observation = URIRef(f"{node}/{quote(row['model_id'], safe='')}")
            counts["board_rows"] += 1
            triples |= {
                (observation, RDF.type, QB.Observation), (observation, QB.dataSet, node),
                (observation, RB.boardName, Literal(row["name"])),
                (observation, RB.boardRow, integer(number)), (observation, RB.positionLow, integer(low)), (observation, RB.positionHigh, integer(high)),
                (observation, RB.strength, decimal(row["strength"])),
                (observation, RB.strengthLow, decimal(strength_low)), (observation, RB.strengthHigh, decimal(strength_high)),
                (observation, RB.comparisonCount, integer(row["comparisons"])),
                (observation, RB.opponentCount, integer(row["opponents"])),
                (observation, RB.studyCount, integer(len(row["studies"]))),
                (observation, RB.boardBasis, Literal(row["basis"])),
            }
            records = [URIRef(ID + r) for r in row["record_ids"] if (URIRef(ID + r), RDF.type, None) in asserted]
            if not records:
                counts["board_rows_without_a_record"] += 1
            triples |= {(observation, RB.boardModel, record) for record in records}
            for study in row["studies"]:
                if study not in studies:
                    problems.append(f"board {slug}: {row['model_id']} names study {study}, which the board does not list")
                for source_id in studies.get(study, {}).get("source_ids", []):
                    source = URIRef(ID + source_id)
                    if (source, RDF.type, RB.Source) in asserted:
                        triples.add((observation, RB.boardSource, source))
                    else:
                        counts["board_sources_not_in_graph"] += 1
    if problems:
        raise ReleaseGraphError("the boards file does not match the asserted graph:\n  " + "\n  ".join(problems[:20]))
    return triples, counts


def release_triples(asserted: rdflib.Graph, artifact: dict | None, release_id: str,
                    boards_file: dict | None = None) -> tuple[set[tuple], dict]:
    """The release graph and its counts. `artifact` is the release's use-cases.json, or None for a
    bundle built without a release. `boards_file` is the release's boards file, or None when the
    release has none."""
    receipts = run_receipts(asserted)
    use_cases = served(asserted, artifact, release_id) if artifact is not None else set()
    board_triples, board_counts = boards(asserted, boards_file, release_id) if boards_file is not None else (set(), {})
    evaluations = {(s, o) for s, p, o in use_cases if p == RB.servedEvaluation}
    anchor_predicates = set(ANCHOR_PREDICATES.values())
    return receipts | use_cases | board_triples, {
        **board_counts,
        "use_cases": artifact is not None,
        "served_judgements": len({s for s, _ in evaluations}),
        "served_evaluations": len(evaluations),
        "served_baselines": sum(p == RB.servedBaseline for _, p, _ in use_cases),
        "served_anchors": sum(p in anchor_predicates for _, p, _ in use_cases),
        "run_receipts": len(receipts),
    }
