# Cutting a release

A release is an immutable, content-addressed snapshot of every reviewed record. Its ID is `<date>-<hash>`, derived from the records, the `released_at` time in `data/omics/release-config.json` and the release coverage. The coverage includes hashes of some generator source files (for example `lib/baseline-coverage.ts` and the evidence-table and research modules in `shared/omics/`), so changing those files' bytes, even only an import path, changes the catalogue: the next automated release is cut even if no record changed. The coverage also lists a SHA-256 for each input file (`source_inputs`). The record store appears there as one logical file per kind plus `data/provenance/records.jsonl`, each hashed over its lines in ID order, so splitting store files into shards ([collection.md](collection.md#where-records-live)) does not change the ID; any change to a stored line does. The release notes (`changelog` in the receipt) are not part of the ID or the catalogue. The website pins one release. The repository keeps every release's receipt and the current website manifest; the release files themselves are published as assets of the release's `serving/<id>` GitHub release ([Release files](#release-files)).

## Automated releases

`.github/workflows/release.yml` starts on a push to `main`, beside "Benchmark data checks", and on demand (Actions, "Cut and publish a release"). It builds while the checks run and commits and publishes nothing until they have passed on the newest pushed commit the release was built from. The release finds its discrepancies from one database built from the store (`kb/migrate.py`, `kb/discrepancies.py`) and builds no knowledge-graph bundle; `kg-release.yml` builds the bundle that night and fails if the graph's discrepancies differ from the ones served. A manual run with `full_build` builds the bundle in the release instead. Evidence PRs leave `release-config.json` alone; the workflow cuts the release. It:

1. Runs `node scripts/release/next.mjs prepare`, which dates a candidate release now and writes into the release config the commit it is built from (`source_revision`) and the release notes.
2. Fetches the current release's files (`npm run release:fetch -- <id>`), then builds the candidate once with `npm run build:release`: the release, then the knowledge-graph bundle and its inference, then the prepared SQLite file with the inferred discrepancies, then the website package. Both serving builders write the prepared file; the one `SERVING_BUILDER` names at the top of `release.yml` (`kb`, for `kb/serving.py`, by default) is the one in `public/serving` that every later step checks and publishes ([serving-contract.md](serving-contract.md#which-file-ships)). Before the package, `npm run use-cases:check-pages` pages every use case to its last page at 20 and 100 evaluations per page from the prepared file, and stops the run if any page exceeds the website's 900,000-byte response budget. It prints each use case's fixed metadata and largest page. Pull requests run the same check on a release built from their commit.
3. Compares it with the current release, ignoring only the release ID and date (`next.mjs pending`). If nothing else differs, and the serving contract is unchanged, it stops: pushes that change no data cost one build.
4. Refuses a release that withholds or drops use-case mappings the current release serves, unless their judgement was excluded or superseded (`next.mjs withheld`); re-review and re-pin those relevance judgements first ([use-cases.md](use-cases.md)). Also refuses a release where a discrepancy ID from `serving/<previous>` (`public.omics.discrepancies.<previous>.json.gz`, or `catalogue-<previous>.sqlite` for earlier releases) stops being reported without a line in `kb/curation/discrepancy_ids_not_reported.jsonl`, or where a listed ID is reported again (`kb/check_discrepancy_ids.py`).
5. Compares the two builders' prepared files and stops on any difference in content other than `meta.generator_sha256` (`scripts/serving/ship.sh compare`). Checks the packaging (`npm run verify:package`: the receipt and manifest are committed, no release file is, and every file has the bytes the manifest lists) and the prepared file that ships against the live query engine (`npm run serving:parity`). Types, tests, the store check and SHACL already passed for this commit in "Benchmark data checks".
6. Commits the receipt, the website manifest and the release config to `main` as `Cut release <id>`, publishes `serving/<id>` tagged at that commit with the prepared SQLite file and the release files (`npm run serving:publish`), publishes the knowledge-graph bundle as `kg/<id>` (`npm run kg:publish`), and dispatches `data-release` to rewire-database. That starts its adopt-data-release workflow, which checks and deploys the release.

The build never changes an archived file: packaging (`scripts/package-website.mjs`) refuses to overwrite a file in `data/omics/releases/<id>/` with different bytes, and `serving:publish` never replaces a published asset; a published release file must have the bytes the committed manifest lists. There is no second build to confirm reproduction.

The dispatch needs the repository secret `WEBSITE_DISPATCH_TOKEN`: a fine-grained personal access token (or GitHub App token) for `rewire-bio/rewire-database` with Contents read and write. GitHub's workflow token cannot reach another repository. Without the secret the release is still published, and the workflow warns that the website must adopt it by hand.

### Merging while a release is being cut

Merge reviewed PRs whenever they are ready; there is no need to wait for a release run. Release runs share one concurrency group and queue rather than cancel. GitHub keeps one waiting run, so a run waiting behind the current one may be replaced by a newer one; that loses nothing, because each run builds `main` as it is when it starts. If a PR is merged while a release is being cut, the release push is rejected; the workflow merges the release commit into the new `main` and pushes again (up to five attempts, `scripts/release/commit.mjs`). It does not rebase: the release commit stays on the commit the release was built from, and `serving/<id>` and `kg/<id>` name it, so the shared code rewire-database copies from the tagged commit is the code the release was built with. `commit.mjs commit` checks the release commit before it pushes, so a commit that fails never reaches `main`. `commit.mjs verify` checks it again, and that it is on `main`, before anything is published, and checks both tags before the website is asked to adopt. The merged PR is not in that release, and the run its merge starts releases it next. A merge conflict, which only a hand-cut release merged at the same time can cause, fails the run.

Do not re-run a release run that started before #337 was merged (20 November 2026 or earlier), and do not start the workflow from a branch or tag that has the older workflow file. GitHub re-runs a run with the workflow file it first ran with, and that file rebases. Start a new run from `main` instead (Actions, "Cut and publish a release").

"Benchmark data checks" also accepts `merge_group` events, so a merge queue can be enabled for `main` in the repository settings. If it is, the release bot must be allowed to push to `main` directly.

### Failure alerts

`.github/workflows/pipeline-alert.yml` watches "Benchmark data checks", "Cut and publish a release" and the agent workflows (discovery, intake, the intake queue check, reviewer, disagreement watcher, weekly digest, and the monthly entity sweep once it is merged) on `main`, whether a run was scheduled, started by hand or started by another workflow. The intake and reviewer also count on the pull requests the intake opens from `intake/` branches; no other pull request run counts. A failed or timed-out run opens one issue labelled `pipeline-broken`, assigned to timini, with the run link and the log lines before the first error; a later failure updates the same issue and comments on it. The issue records each failing source and closes when every one has succeeded again. Skipped and cancelled runs change nothing, and so does a run that GitHub marks failed when its only unsuccessful job was cancelled (a job that hit its time limit still counts).

Once a day it also reads `release_id` from `https://benchmarks.rewirebio.io/deployment.json` and compares it with the newest `serving/` release. If the site serves an older release and the newest was published more than 24 hours ago, the same issue gets a `live-release` source, which clears when the site catches up. rewire-database runs the same script (`scripts/ops/pipeline-alert.mjs`, kept identical in both repositories) for its adoption and deploy workflows and files its own issue there.

To try it without writing anything, run the workflow by hand with `dry_run` set (the default), optionally with a `run_id`, or run `node scripts/ops/pipeline-alert.mjs run --run-id <id> --dry-run` locally with `GH_TOKEN` and `GITHUB_REPOSITORY` set.

### Release notes

`next.mjs prepare` lists every pull request merged on `main` (first-parent history) after the previous release's `source_revision`, one line each: its title and number (`scripts/release/changelog.mjs`). Commits pushed directly to `main`, such as release commits, are left out. Write PR titles so they read as release notes. The notes go in the receipt (`data/omics/releases/<id>.json`) only; nothing in `scripts/omics/release.ts` needs editing for a release.

## Knowledge graph

The release builds the knowledge-graph bundle before the prepared SQLite file, because the bundle's inference finds the discrepancies between studies that the prepared file serves ([discrepancies.md](discrepancies.md)). The release job therefore needs uv and Python, and takes 20 to 30 minutes longer than the catalogue alone. A failing graph build stops the release; nothing is published. `npm run build` still builds without the graph, for local work and checks; its prepared file then serves no discrepancies unless `public/kg/discrepancies.json` was built for the same release.

"Build and publish a knowledge-graph bundle" (`.github/workflows/kg-release.yml`) is now run only by hand: to publish a bundle for a release cut before this change, or to check that a published bundle reproduces. It checks out the commit `serving/<id>` was published from, rebuilds the catalogue and confirms it matches the receipt, builds the bundle (`npm run kg:bundle`), checks it with `npm run kg:verify` and publishes it as `kg/<id>`. An existing bundle is never replaced.

## Cutting a release by hand

Cut a release by hand when you want it reviewed as a pull request first:

1. On a branch from `main`, run `node scripts/release/next.mjs prepare`. It sets `released_at` to the current UTC time and writes `source_revision` and the release notes. Edit the notes if needed.
2. Build it and run the checks:

   ```sh
   npm run release:fetch
   npm run build:release
   npm test
   npm run typecheck
   git add -A data website
   npm run verify:package
   ```

   `release:fetch` downloads the current release's files, which the build checks withdrawn use-case mappings against and some tests read. The build writes the new release's receipt (`data/omics/releases/<release-id>.json`, the exact manifest bytes) and its gzipped files (`data/omics/releases/<release-id>/`), builds the prepared SQLite file in `public/serving/` (see [serving-contract.md](serving-contract.md)), and packages the website inputs (`website/manifest.json` and `website/files/`). It never overwrites existing bytes.
3. Open the PR with the config change, the receipt and `website/manifest.json`. The release files are ignored by Git and are not part of the PR. Review scientific changes separately from packaging. CI rebuilds the release and fails if the receipt or manifest differs from the PR's; they list the SHA-256 of every release file, so a match means the files were reproduced.
4. After merge, CI rebuilds the release, publishes the prepared file and release files (tag `serving/<release-id>`) publishes the bundle (tag `kg/<release-id>`) and dispatches `data-release` to the website, as for an automated release. The tags name the PR's merge commit on `main`. That is the commit CI rebuilt the release from in the same run, and the publish job runs only if the rebuild matched the committed receipt and manifest, so the tagged commit holds code that reproduces the release. `commit.mjs verify` does not apply to a hand-cut release: its `source_revision` is the branch commit `prepare` ran on, which this repository reads for the release notes only.
5. Once the release is live, record it with `npm run refresh -- record-publication` and `npm run refresh -- export` (see [refresh.md](refresh.md#review-prs-and-publication)).

Never edit a frozen release in place. Corrections always go into a new release.

## Release files

Git keeps each release's receipt (`data/omics/releases/<id>.json`) and the current `website/manifest.json`, which lists every website file with the SHA-256 and size of its expanded bytes. The files themselves, the release archive (`data/omics/releases/<id>/`) and the website package (`website/files/`), are build output and ignored by Git. `npm run serving:publish` uploads each file the manifest lists as an asset of the `serving/<id>` GitHub release, beside the prepared SQLite file. An asset is named after the file's manifest destination with `/` replaced by `.` and `.gz` appended, so `public/omics/releases/<id>/records.jsonl` is `public.omics.releases.<id>.records.jsonl.gz`. If a run fails partway, running `serving:publish` again uploads only the missing assets; `serving:publish -- --check` downloads every published file and checks it against the manifest.

### If publishing fails

The release workflow now handles this itself. It finds the kept files by artifact name. If publishing was refused with HTTP 403 because workflow files changed on `main` while the release was being cut, and rewire-bot may not write workflows, push the tag first as a person: `git push origin <release commit>:refs/tags/serving/<id>`; the next run checks that the tag names the release commit and publishes on it without naming a target. The publish step tries again as rewire-bot when the workflow's own token is refused, and every run starts by publishing an earlier release that was committed and not published, from the files the failed run kept. The steps below are for when that also fails, for example because the kept files have expired.

The release workflow pushes the release commit before it publishes, and the release files are not in Git, so a failed publish leaves `main` naming a release whose files exist nowhere public. The next release run then stops at `release:fetch` ("is neither a release asset nor in Git"), and the website is not asked to adopt it. Publish it by hand from the release commit:

```sh
git fetch origin main
git checkout <release commit>   # "Cut release <id>": the "Release commit <sha>" line in the failed run's commit step, not a merge of it into main
node scripts/release/commit.mjs verify HEAD   # stops here if this is not the commit the release was built on
gh run download <failed run id> -n unpublished-release   # the files the failed run built
RELEASE_TARGET_SHA=$(git rev-parse HEAD) npm run serving:publish
```

If the artifact has expired, rebuild instead of downloading it: `npm run release:fetch -- <previous id>` then `npm run build`, with Node 24 as in CI. That writes the TypeScript builder's prepared file; for a release published with `kb/serving.py`'s file, write it with Python 3.14 as in CI: `python3 kb/migrate.py --out kb/build/kb.sqlite`, `python3 kb/discrepancies.py --db kb/build/kb.sqlite --release <id> --out public/kg/discrepancies.json` and `python3 kb/serving.py --db kb/build/kb.sqlite --release-dir public/omics/releases/<id> --discrepancies public/kg/discrepancies.json --out public/serving/catalogue-<id>.sqlite`. A prepared file's bytes depend on the bundled SQLite of the Node or Python that wrote it, so a rebuild on another version can differ from the published file, and `serving:publish` then refuses it; the release files are compared by their expanded bytes, so any Node version reproduces them. Publish the bundle the same way (`RELEASE_TARGET_SHA=$(git rev-parse HEAD) npm run kg:publish`, from the same artifact's `public/kg`), then run "Adopt the newest data release" in rewire-database. The same command completes a `serving/<id>` release that has the prepared file but lacks some release files; the website refuses to adopt a release until it has them all.

rewire-database reads the manifest from Git at the pinned revision and downloads the assets, checking each against it ("Where the release files come from" in its `docs/hosting/benchmark-data-separation.md`). Downloads on the website redirect to the assets. Releases cut before the files left Git (up to `2026-10-14-87122402bd1c`) have one asset instead, `release-files-<id>.tar`, holding their files at the paths they had in Git. Those files are no longer in Git history, so the website cannot adopt or roll back to these releases.

`npm run release:fetch -- <id>` puts a published release's files in `data/omics/releases/<id>/`, each checked against the receipt: from the release assets, or from the release's `release-files-<id>.tar` for older releases. Without an ID it fetches the release `website/manifest.json` names, or the newest published release when that one is not published yet. The release workflow uses it for the previous release, which `next.mjs pending` and `withheld` compare against, and CI test jobs use it for tests that read the released catalogue. Delete old `data/omics/releases/<id>/` directories freely; they are only a local copy.
