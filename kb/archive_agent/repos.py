"""Code repositories a paper names in its own full text, with their relation to the paper.

Every GitHub, GitLab, Bitbucket and Codeberg repository the full text names is a candidate. A candidate
must resolve (which also drops links a PDF line break cut short or ran into the next word). The model
then marks each one `own` (the paper's code, data or models, as its availability statement or text
presents them) or `mentioned` (a tool it used, cited or compared against). Without a model, a
repository named in an availability statement or after "our code" counts as own.
"""
from __future__ import annotations

import io
import json
import os
import re

from . import net

REPO = re.compile(r"(?:https?://)?(?:www\.)?(github\.com|gitlab\.com|bitbucket\.org|codeberg\.org)/"
                  r"([A-Za-z0-9][A-Za-z0-9_.-]*)/([A-Za-z0-9_.-]+)", re.I)
# Path owners that are site pages, not accounts.
NOT_OWNERS = {"orgs", "topics", "features", "sponsors", "about", "marketplace", "explore", "settings", "login",
              "site", "pricing", "collections", "trending", "apps", "users", "search", "notifications", "help"}
AVAILABILITY = re.compile(r"(code|data|software|materials?|resource)s?\s*availability|availability\s*(of|and)\s*"
                          r"(data|code|software|implementation)|data\s*and\s*code\s*availability", re.I)
OWN_CUE = re.compile(r"\bour\s*(code|software|method|tool|package|pipeline|model|implementation|scripts?|"
                     r"repository|library|framework)|\b(we|this study)\s*(provide|release|make|have made|developed)\b",
                     re.I)
ARTICLE_ROLES = ("article-pdf", "article-xml", "article-html", "preprint")
MAX_CANDIDATES = 40
SYSTEM = (
    "You read excerpts of a scientific paper. Each numbered excerpt names a code repository. Decide for each "
    "whether it is the paper's OWN repository (code, data, models or analysis the paper's authors released for "
    "this work, such as one in a code or data availability statement or introduced with 'our code') or only "
    "MENTIONED (a tool, library, dataset or method by others that the paper used, cited or compared against). "
    "A repository the paper gives as the place where this work's own code, data, scripts or configurations "
    "are available is OWN, even when it hosts an earlier project. A repository the paper only used, adapted, "
    "built on, or gives as where another method's code is available is MENTIONED. "
    'Reply with JSON only: {"own": [numbers of the own repositories]}.')


def text_of(raw: bytes) -> tuple[str, list[str]]:
    """(plain text, link targets) of one full-text file."""
    if raw[:5].lower().startswith(b"%pdf"):
        try:
            import pdfplumber
            with pdfplumber.open(io.BytesIO(raw)) as pdf:
                pages = pdf.pages[:60]
                text = "\n".join(p.extract_text() or "" for p in pages)
                links = [h.get("uri") or "" for p in pages for h in (p.hyperlinks or [])]
            return text, links
        except Exception:
            return "", []
    s = raw.decode("utf-8", "replace")
    links = re.findall(r"(?:href|xlink:href)\s*=\s*[\"']([^\"']+)", s)
    text = re.sub(r"<[^>]+>", " ", s).replace("&amp;", "&")
    return re.sub(r"[ \t]+", " ", text), links


def normalise(host: str, owner: str, name: str) -> str | None:
    owner, name = owner.strip("."), re.sub(r"\.git$", "", name.rstrip(".,;:)]}>'\"-"), flags=re.I)
    if not name or owner.lower() in NOT_OWNERS or name.lower() in {"issues", "pulls", "wiki", "releases"}:
        return None
    return f"https://{host.lower()}/{owner.lower()}/{name.lower()}"


def own_by_rule(text: str, at: int) -> bool:
    before = text[max(0, at - 300):at]
    if OWN_CUE.search(re.split(r"(?<=[.;])\s", before)[-1]):
        return True
    back = text[max(0, at - 1200):at]
    heads = list(AVAILABILITY.finditer(back))
    return bool(heads) and not re.search(r"\n\s*(references|acknowledg|author contributions|funding)",
                                         back[heads[-1].end():], re.I)


def candidates(text: str, links: list[str]) -> dict[str, dict]:
    """url -> {context, alternatives, rule_own}. A line break right after a slash is joined first.
    alternatives are other spellings to try when the url does not resolve: the name with the next line's
    word joined on (a PDF line break inside the name), or cut at a full stop (words run into it)."""
    flat = re.sub(r"/\s*\n\s*", "/", text)
    found: dict[str, dict] = {}
    for m in REPO.finditer(flat):
        url = normalise(*m.groups())
        if not url:
            continue
        alts = []
        cont = re.match(r"[ \t]*\n\s*([A-Za-z0-9_-]{2,30})(?=[\s.,;)]|$)", flat[m.end():m.end() + 40])
        if cont:
            alts.append(url + cont.group(1).lower())
        if "." in m.group(3).strip("."):
            alts.append(normalise(m.group(1), m.group(2), m.group(3).split(".")[0]))
        c = {"context": re.sub(r"\s+", " ", flat[max(0, m.start() - 400):m.end() + 120]),
             "alternatives": [a for a in alts if a], "rule_own": own_by_rule(flat, m.start())}
        prev = found.get(url)
        if not prev or (c["rule_own"] and not prev["rule_own"]):
            found[url] = c
    for link in links:
        m = REPO.search(link or "")
        url = m and normalise(*m.groups())
        if url and url not in found:
            found[url] = {"context": link, "alternatives": [], "rule_own": False}
    return found


def resolves(url: str, get=net.get) -> str | None:
    """The repository's canonical URL if it exists, else None."""
    try:
        status, _, _, final = get(url, accept="text/html", timeout=20, retries=1)
    except Exception:
        return None
    if status != 200:
        return None
    m = REPO.search(final or url)
    return (normalise(*m.groups()) if m else None) or url


def gather(files: list[dict]) -> dict[str, dict]:
    seen: dict[str, dict] = {}
    for f in files:
        if f.get("role") in ARTICLE_ROLES:
            for url, c in candidates(*text_of(f["raw"])).items():
                if url not in seen or (c["rule_own"] and not seen[url]["rule_own"]):
                    seen[url] = c
    return seen


def checked(cands: dict[str, dict], get=net.get) -> dict[str, dict]:
    """Candidates that resolve, keyed by canonical url."""
    out: dict[str, dict] = {}
    for url, c in list(cands.items())[:MAX_CANDIDATES]:
        final = resolves(url, get)
        for alt in c["alternatives"]:
            if final:
                break
            final = resolves(alt, get)
        if final and (final not in out or (c["rule_own"] and not out[final]["rule_own"])):
            out[final] = c
    return out


def prompt(title: str, cands: dict[str, dict]) -> str:
    lines = [f"Paper: {title}", ""]
    for i, (url, c) in enumerate(cands.items(), 1):
        lines.append(f"[{i}] {url}\n...{c['context']}...\n")
    return "\n".join(lines)


def classify(title: str, cands: dict[str, dict], llm, max_tokens: int = 800, strict: bool = False) -> tuple[set[str], str]:
    """(own urls, how). The model decides; the rule stands in when there is no model."""
    urls = list(cands)
    if llm is not None and getattr(llm, "available", False) and urls:
        try:
            reply = llm.ask_json(SYSTEM, prompt(title, cands), max_tokens=max_tokens)
            nums = {int(n) for n in reply.get("own") or [] if str(n).isdigit()}
            return {urls[n - 1] for n in nums if 0 < n <= len(urls)}, "model"
        except Exception:
            if strict:
                raise
    return {u for u, c in cands.items() if c["rule_own"]}, "rule"


# Three cheap models from different families vote; on the dev papers the vote beat each one alone and
# varied less between runs. ARCHIVE_AGENT_REPO_MODELS overrides, comma separated.
VOTERS = ("deepseek/deepseek-chat", "openai/gpt-5.6-luna", "google/gemini-3.5-flash-lite")


def vote(title: str, cands: dict[str, dict], llm, voters=None) -> tuple[set[str], str]:
    """Own urls by majority of the voter models, each billed to llm's spend and cap. A voter that fails
    gives the rule's answer, so the vote still has three ballots."""
    if llm is None or not getattr(llm, "available", False) or not cands or not hasattr(llm, "api_key"):
        return classify(title, cands, llm)
    names = voters or [m for m in os.environ.get("ARCHIVE_AGENT_REPO_MODELS", "").split(",") if m] or VOTERS
    ballots, hows = [], set()
    for name in names:
        sub = type(llm)(cap_usd=max(0.0, llm.cap_usd - llm.spent_usd), model=name, api_key=llm.api_key,
                        post=llm._post)
        own, how = classify(title, cands, sub)
        llm.spent_usd += sub.spent_usd
        llm.calls += sub.calls
        ballots.append(own)
        hows.add(how)
    return {u for u in cands if sum(u in b for b in ballots) * 2 > len(ballots)}, "vote" if hows == {"model"} else "vote+rule"


def find(files: list[dict], title: str, llm=None, get=net.get) -> list[dict]:
    """[{url, relation}] for the repositories the paper's full-text files name, own first."""
    cands = checked(gather(files), get)
    own, how = vote(title, cands, llm)
    return sorted(({"url": u, "relation": "own" if u in own else "mentioned", "by": how} for u in cands),
                  key=lambda r: (r["relation"] != "own", r["url"]))


if __name__ == "__main__":  # pragma: no cover
    import sys
    from pathlib import Path
    fs = [{"role": "article-pdf", "raw": Path(p).read_bytes()} for p in sys.argv[1:]]
    print(json.dumps(find(fs, ""), indent=1))
