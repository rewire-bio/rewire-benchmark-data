# The archival agent

Give it a paper's title, DOI, arXiv id, PMC id, ACL Anthology id or PMLR id. It finds the paper, downloads its files and puts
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
   With no full text at all, the agent looks the DOI up in DeepDyve (`DEEPDYVE_API_KEY`). Its API gives
   metadata only, so nothing is downloaded from it. The run writes `for-you-to-download.md`: each paper
   with no full text, its DeepDyve page, and the open copies that refused a script (Cloudflare checks
   on Europe PMC, ChemRxiv, Cell and Science; sign-in redirects on Genome Research). Those often open
   in a person's browser; the agent does not try to get past them.
   With no full text from the open sources, the agent searches the web for `"title" pdf`, as a
   person would, through OpenRouter's web plugin (about 1 cent). It takes the first PDF whose first
   page names the paper's DOI (or its preprint's), or, with no DOI there, most of a title of four
   or more long words. A PDF that names another DOI is refused: lab pages often host a later review.
   The browser waits once when a site answers 429, and stops after three steps in a row that change nothing.
   **Code repositories** (`repos.py`): every GitHub, GitLab, Bitbucket and Codeberg link in the
   article's full text that resolves (which drops links a PDF line break cut short). The model marks
   each `own` (the paper's own code, data or models) or `mentioned` (a tool it used or cited); with no
   model, one in an availability statement or after "our code" is own. Only the links are kept: the
   repositories are not archived.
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

Model comparison, 18 Dec 2026, on the 79 dev papers. With the open sources on, all five cheap open
models tried found every paper, its full text and its verified supplements, for under 7 cents a run.
`eval.py run --browser-only` leaves the open sources and the web search out, so the browser tier and its model do all
the finding; that is the run that tells models apart. Full text found, browser only:

| Model | Full text | Spend (USD) |
|---|---|---|
| z-ai/glm-5.3-flash | 0.582 | 0.51 |
| deepseek/deepseek-v4.1-flash-1214 | 0.570 | 0.10 |
| qwen/qwen4-35b-a3b | 0.570 | 0.05 |
| deepseek/deepseek-chat | 0.557 | 0.09 |
| minimax/minimax-m3.1-flash | 0.557 | 0.45 |

The spread is 44 to 46 papers of 79, too small to call a winner from one run each. On the
39 test papers Qwen4 and DeepSeek chat scored the same on every metric. The default stays DeepSeek.

## As a pipeline stage

Stage 1 of the pipeline is one command per paper:

    python kb/archive_agent/agent.py stage --paper doi:10.1101/gr.3715005 --out OUT [--upload] [--works data/archive/works.jsonl]

It writes `OUT/manifest.json`: `status` (`archived`, `skipped`, `not_found`, `error`), `work_id`,
`aliases`, `title`, `upload` (the inbox prefix), `files` (bucket `key`, `role`, `sha256`, `bytes`,
`url`, `licence`), `keys` actually copied (with `--upload`, through the aws CLI and the `R2_*`
variables, `upload.json` last), `deepdyve` and `blocked` links when nothing was found, and
`spend_usd`, and `code_repositories` (`url`, `relation` own or mentioned, `by` model or rule). For a
paper already archived (`skipped`) it reads the open full text again for its repositories alone and
writes an upload with no files, only `code_repositories`; `--no-repos` turns that off. The exit code
is 1 only on an error. The stage's eval is
`python kb/archive_agent/eval.py run --split dev` (or `test`), described below.

## The inbox contract

`upload.json`: `work_id` (`doi:`, `arxiv:`, `pmc:` or null), `title`, `requested_by`, `notify_url`, and
`files`: `name`, `url`, `retrieved_at`, `role_hint` (`article-pdf`, `article-xml`, `article-html`,
`preprint`, `supplement`, `other`), `licence`, `licence_evidence`, and, when the paper names any,
`code_repositories`: `url`, `relation`. Written last. The archive keeps them on the work's RO-Crate
root: `codeRepository` lists the own ones, `rw:codeRepositories` all of them. An upload may have no
files and only `code_repositories` for a work the archive already holds.

## Secrets

`R2_*` (set), `OPENROUTER_API_KEY`, `UNPAYWALL_EMAIL`, `DEEPDYVE_API_KEY`, optional `ARCHIVE_NOTIFY_TOKEN`.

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

## Code repository reference

`eval-set/repos.jsonl` lists, for each eval paper, the repositories its full text names that resolve,
split into `own` and `mentioned` by a vote of three strong models from different families (Claude
Sonnet 5.5, GPT-5.6 Terra Pro, Gemini 3.8 Flash), with each model's votes. They agreed on 113 of the
117 repositories any of them called own; a hand check of 20 dev papers agreed with every label. The
eval scores the agent's own repositories against it: `repo_own_recall`, `repo_own_precision` and
`repo_papers_exact`. 18 Dec 2026, three cheap models voting:

| Split | Own repos | Recall | Precision |
|---|---:|---:|---:|
| dev (79 papers) | 78 | 0.987 | 1.000 |
| test (39 papers) | 36 | 1.000 | 0.973 |

Papers archived before the finder existed get their links from `backfill_repos.py` (workflow
`archive-repo-links.yml`, by hand, dry run by default). It reads each paper's archived article, runs the
finder without a model (a repository in an availability statement or after "our code" is own, any other
mentioned) and puts the links a work does not record yet in an inbox upload with no files; the next
archive build adds them. A recorded link keeps its relation.

`python kb/archive_agent/eval.py roles` checks that every verified supplement the archive index holds
is labelled `supplement` (extraction reads only those); CI runs it.

## Verified supplements

The archive holds supplements for only some papers that have them, so scoring the agent against it
undercounts what it should find. `eval-set/supplements.jsonl` is the reference instead: for each eval
paper, every supplementary file the publisher, PMC or the preprint server offers, each fetched and
hashed (sha256, bytes), with its URLs, which source listed it, whether the archive holds it, and the
data and code links in the paper's availability statements. `supplement_truth.py` builds it:

    python kb/archive_agent/supplement_truth.py harvest --out /tmp/supp [--preprint-pages rxiv.jsonl]
    python kb/archive_agent/supplement_truth.py report

Sources: the PMC open-access bucket (JATS `supplementary-material`, files beside the XML), the Europe
PMC supplement bundle, the publisher's article page, the bioRxiv/medRxiv supplementary-material page,
and arXiv ancillary files. Pages behind a bot check (Oxford Academic, Elsevier, PNAS, Science, Wiley,
ASM) are recorded as `blocked`; for those papers the PMC copy is the reference. bioRxiv and medRxiv
answer 429 to cloud hosts, so their pages were read in a browser and passed in with `--preprint-pages`.
Europe PMC rebuilds its zip on each request: an archived bundle counts as holding today's members when
it has the same size.

`eval.py` scores against it as well as against the archive: `supplement_papers_verified` (papers where
the agent got every listed file) and `supplement_files_verified` (share of listed files it got, by
sha256 or file name; the Europe PMC bundle counts for every PMC supplement), plus
`supplement_extra_files` (agent supplements matching nothing listed).

`.github/workflows/archive-supplements.yml` puts the listed files the archive lacks into the inbox:
it fetches each again, keeps it only if the sha256 matches, and writes one upload per paper.
