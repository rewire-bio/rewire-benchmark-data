"""Stable source keys and content-derived IDs for new catalogue records.

Usage for store audit:
    python3 kb/identity.py [--sources data/entities/sources.jsonl]
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import re
from typing import Any, Mapping
from urllib.parse import parse_qsl, unquote, urlencode, urlparse

ID_HEX_LENGTH = 20

TRACKING_PARAMS = frozenset({
    "fbclid",
    "gclid",
    "dclid",
    "gbraid",
    "wbraid",
    "msclkid",
    "mc_cid",
    "mc_eid",
    "igshid",
    "si",
    "trk",
    "usp",
    "ref_src",
    "ref_url",
    "_hsenc",
    "_hsmi",
    "mkt_tok",
    "vero_id",
    "oly_enc_id",
    "oly_anon_id",
    "__s",
    "spm",
})

_DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")
_RXIV_DOI_RE = re.compile(r"^(10\.(?:1101|64898)/\d{4}\.\d{2}\.\d{2}\.\d+?)(?:v(\d+))?$")
_ARXIV_DOI_RE = re.compile(r"^(10\.48550/arxiv\.(\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z-]+)?/\d{7}))(?:v(\d+))?$")
_HEX40_RE = re.compile(r"^[0-9a-f]{40}$", re.IGNORECASE)
_HEX40_SEARCH_RE = re.compile(r"\b([0-9a-f]{40})\b", re.IGNORECASE)
_ARXIV_URL_RE = re.compile(
    r"arxiv\.org/(?:abs|pdf|html|src|e-print)/(\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z-]+)?/\d{7})(v\d+)?(?:\.pdf)?(?:[?#].*)?$",
    re.IGNORECASE,
)
_ARXIV_API_RE = re.compile(
    r"export\.arxiv\.org/api/query\?[^#]*\bid_list=(\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z-]+)?/\d{7})(v\d+)?(?:[&#\s]|$)",
    re.IGNORECASE,
)
_RXIV_URL_RE = re.compile(
    r"(?:bio|med)rxiv\.org/content/(?:(?:bio|med)rxiv/)?(?:early/\d{4}/\d{2}/\d{2}/)?(10\.\d{4,9}/[^/?#\s]+?)(v\d+)?(?:\.(?:full(?:\.pdf)?(?:\+html)?|full-text|abstract|source\.xml|supplementary-material))?(?:[?#].*)?$",
    re.IGNORECASE,
)
_PREPRINT_URL_VER_RE = re.compile(
    r"(?:arxiv\.org/(?:abs|pdf|html|src|e-print)/[\w./-]+?|export\.arxiv\.org/api/query\?[^#]*\bid_list=[\w./-]+?|10\.(?:1101|64898)/\d{4}\.\d{2}\.\d{2}\.\d+?)(v\d+)(?:[.?/#&\s]|$)",
    re.IGNORECASE,
)


def _attrs_of(source: Mapping[str, Any]) -> Mapping[str, Any]:
    attrs = source.get("attributes")
    return attrs if isinstance(attrs, Mapping) else source


def _urls_of(attrs: Mapping[str, Any], order: tuple[str, ...]) -> list[str]:
    out: list[str] = []
    for field in order:
        value = attrs.get(field)
        if isinstance(value, str) and value.strip():
            out.append(value.strip())
    return out


def _is_tracking_param(name: str) -> bool:
    lower = name.lower()
    return lower.startswith("utm_") or lower in TRACKING_PARAMS


def normalise_address(url: str) -> str:
    """Normalise an HTTP(S) address by dropping scheme, host case, trailing slash, tracking parameters and fragment."""
    parsed = urlparse(url.strip())
    host = parsed.netloc.lower()
    scheme = parsed.scheme.lower()
    if host.endswith(":80") and scheme == "http":
        host = host[:-3]
    elif host.endswith(":443") and scheme == "https":
        host = host[:-4]
    path = parsed.path.rstrip("/")
    kept = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if not _is_tracking_param(k)]
    query = urlencode(sorted(kept))
    return f"{host}{path}" + (f"?{query}" if query else "")


def _extract_preprint_version(urls: list[str], version_text: Any) -> str | None:
    for url in urls:
        match = _PREPRINT_URL_VER_RE.search(url)
        if match:
            return match.group(1).lower()
    if not isinstance(version_text, str) or not version_text.strip():
        return None
    # Match explicit preprint version tokens ("v1", "version 2") before bare arXiv IDs ("2506.14796v1").
    match = re.search(r"\b(?:v|version\s*)(\d+)\b", version_text, re.IGNORECASE)
    if match:
        return f"v{match.group(1)}"
    match = re.search(r"\b\d{4}\.\d{4,5}(v\d+)\b", version_text, re.IGNORECASE)
    if match:
        return match.group(1).lower()
    return None


def _extract_doi_key(attrs: Mapping[str, Any]) -> str | None:
    raw = str(attrs.get("doi") or "").strip()
    urls = _urls_of(attrs, ("url", "artifact_url", "original_url"))
    if not raw:
        for url in urls:
            match = re.match(r"^https?://(?:dx\.)?doi\.org/(10\.\d{4,9}/\S+)$", url, re.IGNORECASE)
            if match:
                raw = unquote(match.group(1))
                break
    if not raw:
        return None
    doi = re.sub(r"^(?:https?://)?(?:dx\.)?doi\.org/", "", raw, flags=re.IGNORECASE)
    doi = re.sub(r"^doi:\s*", "", doi, flags=re.IGNORECASE).strip().lower().rstrip("/.")
    if not _DOI_RE.match(doi):
        return None
    rxiv = _RXIV_DOI_RE.match(doi)
    if rxiv:
        base, doi_ver = rxiv.group(1), rxiv.group(2)
        ver = f"v{doi_ver}" if doi_ver else _extract_preprint_version(urls, attrs.get("version"))
        return f"doi:{base}@{ver}" if ver else f"doi:{base}"
    arxiv = _ARXIV_DOI_RE.match(doi)
    if arxiv:
        base, _, doi_ver = arxiv.group(1), arxiv.group(2), arxiv.group(3)
        ver = f"v{doi_ver}" if doi_ver else _extract_preprint_version(urls, attrs.get("version"))
        return f"doi:{base}@{ver}" if ver else f"doi:{base}"
    return f"doi:{doi}"


def _extract_preprint_key(attrs: Mapping[str, Any]) -> str | None:
    urls = _urls_of(attrs, ("url", "artifact_url", "original_url"))
    version_text = attrs.get("version")
    for url in urls:
        for pattern in (_ARXIV_URL_RE, _ARXIV_API_RE):
            match = pattern.search(url)
            if match:
                arxiv_id = match.group(1).lower()
                ver = match.group(2).lower() if match.group(2) else _extract_preprint_version(urls, version_text)
                return f"arxiv:{arxiv_id}{ver}" if ver else f"arxiv:{arxiv_id}"
        match = _RXIV_URL_RE.search(url)
        if match:
            rxiv_id = match.group(1).lower()
            ver = match.group(2).lower() if match.group(2) else _extract_preprint_version(urls, version_text)
            return f"biorxiv:{rxiv_id}@{ver}" if ver else f"biorxiv:{rxiv_id}"
    return None


def _extract_repo_key(attrs: Mapping[str, Any]) -> str | None:
    urls = _urls_of(attrs, ("artifact_url", "url", "original_url"))
    for url in urls:
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        parts = [seg for seg in parsed.path.split("/") if seg]
        if host == "raw.githubusercontent.com" and len(parts) >= 3 and _HEX40_RE.match(parts[2]):
            sub = "/".join(parts[3:])
            return f"repo:github.com/{parts[0].lower()}/{parts[1].lower()}@{parts[2].lower()}" + (f"/{sub}" if sub else "")
        if host in ("github.com", "www.github.com") and len(parts) >= 4 and parts[2] in ("blob", "tree", "raw", "commit") and _HEX40_RE.match(parts[3]):
            repo = parts[1].lower().removesuffix(".git")
            sub = "/".join(parts[4:])
            return f"repo:github.com/{parts[0].lower()}/{repo}@{parts[3].lower()}" + (f"/{sub}" if sub else "")
        if host == "codeload.github.com" and len(parts) >= 4 and _HEX40_RE.match(parts[-1]):
            return f"repo:github.com/{parts[0].lower()}/{parts[1].lower()}@{parts[-1].lower()}"
        if host == "api.github.com" and len(parts) >= 3 and parts[0] == "repos":
            owner, repo = parts[1].lower(), parts[2].lower()
            query = dict(parse_qsl(parsed.query))
            if len(parts) >= 4 and parts[3] == "contents":
                ref = query.get("ref", "")
                if _HEX40_RE.match(ref):
                    sub = "/".join(parts[4:])
                    return f"repo:github.com/{owner}/{repo}@{ref.lower()}" + (f"/{sub}" if sub else "/__contents__")
            if len(parts) >= 6 and parts[3] == "git" and parts[4] == "trees":
                sha_part, _, tree_sub = parts[5].partition(":")
                if _HEX40_RE.match(sha_part):
                    return f"repo:github.com/{owner}/{repo}@{sha_part.lower()}/__tree__" + (f"/{tree_sub}" if tree_sub else "")
        if host in ("huggingface.co", "www.huggingface.co", "hf.co"):
            rest = list(parts)
            if rest and rest[0] == "api":
                rest = rest[1:]
            kind = "models"
            if rest and rest[0] in ("datasets", "spaces"):
                kind = rest[0]
                rest = rest[1:]
            elif rest and rest[0] == "models":
                rest = rest[1:]
            for idx, seg in enumerate(rest):
                if seg in ("resolve", "raw", "blob", "tree", "revision", "commit") and idx + 1 < len(rest) and _HEX40_RE.match(rest[idx + 1]):
                    repo_name = "/".join(rest[:idx]).lower()
                    sub = "/".join(rest[idx + 2:])
                    return f"repo:huggingface.co/{kind}/{repo_name}@{rest[idx + 1].lower()}" + (f"/{sub}" if sub else "")
        if host == "gitlab.com" or host.startswith("gitlab."):
            match = re.match(r"^/(.+?)/-/(?:raw|blob|tree|commit)/([0-9a-f]{40})(?:/(.*))?$", parsed.path, re.IGNORECASE)
            if match:
                sub = match.group(3) or ""
                return f"repo:{host}/{match.group(1).lower()}@{match.group(2).lower()}" + (f"/{sub}" if sub else "")
            api_match = re.match(r"^/api/v4/projects/([^/]+)/repository/files/([^/]+)/raw$", parsed.path, re.IGNORECASE)
            if api_match:
                ref = dict(parse_qsl(parsed.query)).get("ref", "")
                if _HEX40_RE.match(ref):
                    file_path = unquote(api_match.group(2))
                    proj = f"projects/{api_match.group(1)}"
                    for other_url in urls:
                        other_parsed = urlparse(other_url)
                        if other_parsed.netloc.lower() == host and "/api/" not in other_parsed.path:
                            proj = other_parsed.path.strip("/").lower()
                            break
                    return f"repo:{host}/{proj}@{ref.lower()}/{file_path}"
        if host in ("bitbucket.org", "www.bitbucket.org") and len(parts) >= 4 and parts[2] in ("src", "raw", "commits") and _HEX40_RE.match(parts[3]):
            sub = "/".join(parts[4:])
            return f"repo:bitbucket.org/{parts[0].lower()}/{parts[1].lower()}@{parts[3].lower()}" + (f"/{sub}" if sub else "")
        if host in ("codeberg.org", "www.codeberg.org") and len(parts) >= 5 and parts[2] in ("src", "raw") and parts[3] == "commit" and _HEX40_RE.match(parts[4]):
            sub = "/".join(parts[5:])
            return f"repo:codeberg.org/{parts[0].lower()}/{parts[1].lower()}@{parts[4].lower()}" + (f"/{sub}" if sub else "")

    # Hugging Face repository pages and API endpoints often record the revision SHA in `version`.
    version_text = str(attrs.get("version") or "")
    sha_match = _HEX40_SEARCH_RE.search(version_text)
    if sha_match:
        sha = sha_match.group(1).lower()
        for url in urls:
            parsed = urlparse(url)
            host = parsed.netloc.lower()
            parts = [seg for seg in parsed.path.split("/") if seg]
            if host in ("huggingface.co", "www.huggingface.co", "hf.co") and parts:
                rest = list(parts)
                is_api = False
                if rest and rest[0] == "api":
                    is_api = True
                    rest = rest[1:]
                kind = "models"
                if rest and rest[0] in ("datasets", "spaces"):
                    kind = rest[0]
                    rest = rest[1:]
                elif rest and rest[0] == "models":
                    rest = rest[1:]
                if len(rest) >= 2 and rest[0] != "collections":
                    repo_name = f"{rest[0].lower()}/{rest[1].lower()}"
                    suffix = "/__api__" if is_api else ""
                    return f"repo:huggingface.co/{kind}/{repo_name}@{sha}{suffix}"
    return None


def source_key_with_kind(source: Mapping[str, Any]) -> tuple[str, str]:
    """Return `(tier, key)` for a source record or attribute mapping.

    Precedence rule:
    1. A DOI with its version where the source has one (normalised: lower case,
       no resolver prefix; a bioRxiv or arXiv version suffix kept as the version).
    2. Else an arXiv or bioRxiv identifier with version.
    3. Else a repository address with a commit.
    4. Else a normalised address (scheme, host case, trailing slash, tracking
       parameters and fragment removed) with the content hash.
    """
    attrs = _attrs_of(source)
    doi_key = _extract_doi_key(attrs)
    if doi_key is not None:
        return "doi", doi_key
    preprint_key = _extract_preprint_key(attrs)
    if preprint_key is not None:
        return "preprint", preprint_key
    repo_key = _extract_repo_key(attrs)
    if repo_key is not None:
        return "repo", repo_key
    urls = _urls_of(attrs, ("artifact_url", "url", "original_url"))
    addr = normalise_address(urls[0]) if urls else ""
    content_hash = str(attrs.get("artifact_sha256") or "").strip().lower()
    key = f"url:{addr}#{content_hash}" if content_hash else f"url:{addr}"
    return "address_hash", key


def source_key(source: Mapping[str, Any]) -> str:
    """Return a source's stable identity key.

    Precedence rule:
    1. A DOI with its version where the source has one (normalised: lower case,
       no resolver prefix; a bioRxiv or arXiv version suffix kept as the version).
    2. Else an arXiv or bioRxiv identifier with version.
    3. Else a repository address with a commit.
    4. Else a normalised address (scheme, host case, trailing slash, tracking
       parameters and fragment removed) with the content hash.
    """
    return source_key_with_kind(source)[1]


def _digest_id(prefix: str, value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()[:ID_HEX_LENGTH]
    return f"{prefix}-{digest}"


def source_id(source: Mapping[str, Any] | str) -> str:
    """Derive a source record ID from its source key."""
    key = source if isinstance(source, str) else source_key(source)
    if not key:
        raise ValueError("source_key must be non-empty")
    return _digest_id("source", ["source", key])


def configuration_id(
    *,
    source_key: str,
    system_name: str,
    configuration_of: str = "",
    checkpoint: str = "",
    checkpoint_revision: str = "",
    version: str = "",
    configuration_type: str = "",
    training_setting: str = "",
    representation: str = "",
    head: str = "",
    reported_configuration: str = "",
    parameters: str = "",
) -> str:
    """Derive a configuration record ID from what was run and how it was configured.

    Included: source_key (scopes source-reported labels until grounding),
    configuration_of, system_name (as named in the source), checkpoint,
    checkpoint_revision, version, configuration_type, training_setting,
    representation, head, reported_configuration, parameters.
    Excluded: display name, description, status, facets, source_locator,
    provenance_note, review, missing_metadata, retrieved_at, batch, issue.
    """
    if not source_key or not system_name:
        raise ValueError("source_key and system_name are required for configuration_id")
    payload = [
        "configuration",
        source_key,
        configuration_of,
        system_name,
        checkpoint,
        checkpoint_revision,
        version,
        configuration_type,
        training_setting,
        representation,
        head,
        reported_configuration,
        parameters,
    ]
    return _digest_id("configuration", payload)


def protocol_id(
    *,
    source_key: str,
    procedure: str,
    dataset: str = "",
    benchmark_id: str = "",
    task_id: str = "",
    metric: str = "",
    metric_qualifier: str = "",
    unit: str = "",
    split: str = "",
    stratum: str = "",
) -> str:
    """Derive a protocol record ID from the source's test definition.

    Included: source_key, benchmark_id, task_id, dataset, procedure, metric,
    metric_qualifier, unit, split, stratum.
    Excluded: display name, description, status, facets, source_locator,
    comparison_panels, scope_limitations, review, missing_metadata, retrieved_at,
    batch, issue.
    """
    if not source_key or not procedure:
        raise ValueError("source_key and procedure are required for protocol_id")
    payload = [
        "protocol",
        source_key,
        benchmark_id,
        task_id,
        dataset,
        procedure,
        metric,
        metric_qualifier,
        unit,
        split,
        stratum,
    ]
    return _digest_id("protocol", payload)


def evaluation_id(*, protocol_id: str, configuration_id: str) -> str:
    """Derive an evaluation record ID from its protocol and configuration.

    Included: protocol_id and configuration_id.
    Excluded: display name, description, status, facets, origin, comparison,
    source_locator, review, missing_metadata, retrieved_at, batch, issue.
    """
    if not protocol_id or not configuration_id:
        raise ValueError("protocol_id and configuration_id are required for evaluation_id")
    return _digest_id("evaluation", ["evaluation", protocol_id, configuration_id])


def result_id(
    *,
    source_key: str,
    metric: str,
    system_name: str,
    locator: str = "",
    candidate_id: str = "",
) -> str:
    """Derive a result record ID from the source key, locator or candidate ID, metric and system as named.

    Included: source_key, candidate_id (when present) or locator, metric,
    system_name (as named in the source).
    Excluded: printed_value, numeric_value, uncertainty, review, status, name,
    description, facets, missing_metadata, retrieved_at, batch, issue.
    """
    if not source_key or not metric or not system_name:
        raise ValueError("source_key, metric, and system_name are required for result_id")
    if candidate_id:
        place: tuple[str, str] = ("candidate", candidate_id)
    elif locator:
        place = ("locator", locator)
    else:
        raise ValueError("either candidate_id or locator is required for result_id")
    return _digest_id("result", ["result", source_key, place[0], place[1], metric, system_name])


def audit_sources(sources_path: str = "data/entities/sources.jsonl") -> dict[str, Any]:
    """Compute source keys across the store and summarise key kinds and shared groups."""
    counts: collections.Counter[str] = collections.Counter()
    groups: dict[str, list[str]] = collections.defaultdict(list)
    total = 0
    with open(sources_path, encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            record = json.loads(line)
            total += 1
            kind, key = source_key_with_kind(record)
            counts[kind] += 1
            groups[key].append(record["id"])
    shared = {k: v for k, v in groups.items() if len(v) > 1}
    top20 = sorted(shared.items(), key=lambda item: (-len(item[1]), item[0]))[:20]
    return {
        "total": total,
        "counts_by_kind": dict(counts),
        "distinct_keys": len(groups),
        "shared_keys": len(shared),
        "records_in_shared_keys": sum(len(v) for v in shared.values()),
        "top_20_shared": [{"key": k, "count": len(v), "source_ids": v} for k, v in top20],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Audit source identity keys across the source store.")
    parser.add_argument("--sources", default="data/entities/sources.jsonl")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    summary = audit_sources(args.sources)
    if args.json:
        print(json.dumps(summary, indent=2))
        return
    print(f"Total sources: {summary['total']}")
    print(f"By kind: {summary['counts_by_kind']}")
    print(f"Distinct keys: {summary['distinct_keys']}")
    print(f"Shared keys: {summary['shared_keys']} ({summary['records_in_shared_keys']} records)")
    print("Top 20 shared groups:")
    for i, group in enumerate(summary["top_20_shared"], 1):
        print(f"  {i:2d}. {group['count']:2d}  {group['key']}  ({', '.join(group['source_ids'])})")


if __name__ == "__main__":
    main()
