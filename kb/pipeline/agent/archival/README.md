# The archival agent on the Agent SDK

The redesign of `kb/archive_agent/` (review: https://claude.ai/artifact/UudsACQf78sMJXV1WEva7T).
One agent per paper on the Agent SDK harness (`kb/pipeline/agent/harness.py`). The model chooses
what to do; code does every download and every check.

| File | What it is |
| --- | --- |
| `workspace.py` | The paper's workspace and the tools' logic: find and choose the paper, list copies, open and read pages, fetch, submit, give up. The rules the agent cannot break live here. |
| `task.py` | The system prompt, the SDK tools over the workspace, `archive(request, runner, web)`. |
| `copies.py` | Every copy the open services know: the old agent's sources, PMC article pages, Crossref publisher links, every open OpenAlex location, Semantic Scholar, the DOI page; DataCite for deposits. |
| `identity.py` | Is a file this paper: DOI on its first page or JATS front matter, else most of a long title. |
| `pages.py` | A web page as the agent reads it: `citation_*` meta tags first, file links by number, text in parts. |
| `web.py` | Every byte comes through a `Web`, which records a tape and replays it offline. |
| `policy.py` | A fixed policy over the same tools with no model: the baseline. |
| `cases.py`, `cases/hard.jsonl` | The hard cases (the 18 papers called closed on 18 Dec, 49 data deposits, 7 broken ids) and the 118-paper regression set, with scoring. |

Run (no model = the baseline; `--live` fetches and records what is not on tape):

    uv run python -m kb.pipeline.agent.archival run --sets hard --split dev --tape ~/archival-tape --live --out runs/base
    uv run python -m kb.pipeline.agent.archival run --sets hard --split dev --provider local --model <ollama model> \
        --tape ~/archival-tape --out runs/r1

Baseline, 20 Dec 2026, live from a cloud container: the 18 "closed" papers 15 right (6 of the 9 with an
open copy found; the old agent found 0), deposits 47 of 49, broken ids 4 of 7 (the 3 repairable ones
need a model).

Not done yet: writing the inbox upload from a result (the old agent's `write_upload` fits), the
browser for pages that need JavaScript, web search, code repositories, and the switch in the pipeline.
