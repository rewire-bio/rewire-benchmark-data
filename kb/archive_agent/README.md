# The archival agent

Give it a paper's title, DOI, arXiv id or PMC id. It finds the paper, downloads its files and puts
them in the bucket's `inbox/`, then says it is done. Design: https://claude.ai/artifact/CgBy74QCS4iTr4rip8KGAx

## How to ask

- Run `.github/workflows/archive-agent.yml` by hand with one request per line.
- `repository_dispatch` of type `archive-paper` with
  `{"papers": ["..."], "notify_url": "https://...", "requested_by": "...", "cap_usd": 1}`.
- Label an issue `archive-paper`; each line of its body is a request, and the run comments back.

Locally (writes to a folder, not the bucket):

    pip install -r kb/archive_agent/requirements.txt && python -m playwright install chromium
    python kb/works/build.py > /dev/null
    OPENROUTER_API_KEY=... python kb/archive_agent/agent.py fetch --papers papers.txt --out /tmp/agent \
        --works data/archive/works.jsonl

## What it does

1. **Resolve** (`resolve.py`). An id is used as given. A title is searched in Crossref, OpenAlex,
   Europe PMC and arXiv; hits with the same normalised title are merged into one paper. The best hit
   is taken if its title matches at 0.90 or more and beats the next by 0.10; otherwise the model picks
   among the close hits, or says none. `work_id` follows `kb/works/build.py` `work_key`.
2. **Skip** a work that `data/archive/works.jsonl` already holds with a full text.
3. **Open sources** (`sources.py`, no model): NCBI's PMC Open Access bucket (PDF, JATS XML and every
   supplement of an open-access PMC article); Europe PMC XML, PDF and supplements; bioRxiv and medRxiv
   API; arXiv; Unpaywall (needs `UNPAYWALL_EMAIL`); OpenAlex; Zenodo.
4. **Browser** (`browser.py`): if there is still no article PDF, the model drives headless Chromium
   from the paper's DOI page. It sees page text and numbered links and answers follow, download,
   save_page or done. On every page it opens, links that are supplementary files on the usual
   publisher sites (Springer Nature ESM, Elsevier mmcN, bioRxiv media-N, /doi/suppl/, data files) are
   downloaded by code without asking the model. It cannot type, sign in or pass a captcha. 25 steps and 0.10 USD per paper at most.
5. **Check** (`check.py`): every download goes through the thresholds of `kb/works/check_bytes.py`,
   so a landing page or bot check never counts as the article.
6. **Write** `inbox/<yyyy-mm-dd>/gha-<run_id>-<n>/`: the files, `agent-log.json` (every step, sha256 of
   each file), then `upload.json`.
7. **Notify**: POST the results to `notify_url` (bearer `ARCHIVE_NOTIFY_TOKEN` if set) and send a
   `repository_dispatch` of type `archive-inbox` listing the uploads, for the ingest job.

## The model

OpenRouter, model `deepseek/deepseek-chat` unless the repository variable `ARCHIVE_AGENT_MODEL` says
otherwise. The model only chooses; the harness fetches every byte, so a model's refusals do not
matter. Spend is capped per run (`cap_usd`, default 1) and per paper; OpenRouter reports each call's
cost, and a reply without one is priced high so the cap still holds.

## The inbox contract

`upload.json`: `work_id` (`doi:`, `arxiv:`, `pmc:` or null), `title`, `requested_by`, `notify_url`, and
`files`: `name`, `url`, `retrieved_at`, `role_hint` (`article-pdf`, `article-xml`, `article-html`,
`preprint`, `supplement`, `other`), `licence`, `licence_evidence`. Written last.

## Secrets

`R2_*` (set), `OPENROUTER_API_KEY`, `UNPAYWALL_EMAIL`, optional `ARCHIVE_NOTIFY_TOKEN`.

## Benchmark

`bench.py` (or the workflow's `benchmark` input) samples papers the archive already holds with a full
text, looks up each one's published title, and gives the agent the title only. It reports how often
the agent found the same work, got a full text, got each of the archive's file roles, and fetched a
byte-identical file. Nothing is uploaded.

## The eval

`eval.py` scores the agent on a frozen set of archived papers (`eval-set/papers.jsonl`): every
archived paper with supplements, and as many again without, each with its published title and the
sha256 of its archived files. Two in three are `dev`, the papers to improve the agent against; the
rest are `test`, held out and checked only after a change. The agent gets the title only.

`.github/workflows/archive-agent-eval.yml` runs it on pull requests that touch the agent (dev
papers, compared with main), on main and nightly (dev and test). Results are kept in the bucket
per agent version (`derived/agent-eval/<version>/results.jsonl`, version = hash of the agent's code),
so a run only fetches papers not yet scored at that version.

    python kb/archive_agent/eval.py run --split dev --limit 40 --results r.jsonl --out /tmp/eval
