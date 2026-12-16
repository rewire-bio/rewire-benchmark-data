import { keepOrder } from "../scripts/agents/reviewer.mjs";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import {
  KIND_FIELDS, SOURCE_FIELDS, buildBatch, doiOf, fetchSource, pageText, sourceBlocks, fetchableUrl, htmlTitle, isChallengePage, main, publicationStatusOf, renderSkipComment,
  proposalSchema, screenEntities, urlsInText, verifiedValue, versionOf, withSourceUrls, exitCodeFor,
  UPDATE_FIELDS, buildUpdate, parseUpdateMarker, renderChangeTable,
} from "../scripts/agents/intake.mjs";
import { changeOps, fieldDiff } from "../scripts/agents/kg.mjs";
import { createHash } from "node:crypto";
import { Usage } from "../scripts/agents/discovery.mjs";
import { intakeProblems } from "../scripts/agents/intake-check";

// The intake agent (#255). Everything here runs without an API key, network or the record store:
// the dry run reads the issue, proposal, verification and fetched sources from
// tests/agents-intake-fixtures and its store names from the fixture entities. The workflow's pull
// request dry run is what runs records -- add on the real store.
const FIXTURES = "tests/agents-intake-fixtures";
const now = () => new Date("2026-11-19T09:00:00Z");
const quiet = () => {};
const roots: string[] = [];
const tempRoot = () => {
  const root = mkdtempSync(join(tmpdir(), "intake-"));
  roots.push(root);
  return root;
};
afterEach(() => {
  for (const root of roots.splice(0)) rmSync(root, { recursive: true, force: true });
});

const dryRun = (root: string) =>
  main(["--dry-run", "--store-dir", `${FIXTURES}/entities`, "--root", root, "--no-store-checks"], {}, { now, log: quiet });

/** Attribute names declared per kind in shared/omics/attribute-registry.ts. */
function declared(kind: string): string[] {
  const text = readFileSync("shared/omics/attribute-registry.ts", "utf8");
  const block = new RegExp(`\\n  ${kind}: \\{([^}]*)\\}`).exec(text)?.[1] ?? "";
  return [...block.matchAll(/^\s+([a-z0-9_]+):/gm)].map((m) => m[1]);
}

describe("record shapes", () => {
  it("only writes attributes the registry declares for each kind", () => {
    const fixed = ["source_locator", "review", "missing_metadata"];
    for (const [kind, spec] of Object.entries(KIND_FIELDS)) {
      const fields = [...spec.text, ...fixed, ...(spec.tier ? ["depth_tier"] : []), ...(spec.provenance ? ["provenance_note"] : []),
        ...(spec.limitations ? ["limitations"] : []), ...(spec.repository ? ["repository"] : [])];
      expect(fields.filter((f) => !declared(kind).includes(f)), kind).toEqual([]);
    }
    expect(SOURCE_FIELDS.filter((f) => !declared("source").includes(f))).toEqual([]);
  });

  it("gives a depth tier to exactly the kinds that declare one", () => {
    for (const [kind, spec] of Object.entries(KIND_FIELDS)) expect(spec.tier, kind).toBe(declared(kind).includes("depth_tier"));
  });
});

describe("dry run", () => {
  it("adds the verified entities and their sources, and drops duplicates and unopenable sources", async () => {
    const root = tempRoot();
    const result = await dryRun(root);
    expect(result.outcome).toBe("ready: pull request not opened in this mode");
    expect(result.entities.map((e: { id: string }) => e.id)).toEqual([
      "intake-9999-20261119-model-helixgram-fixture",
      "intake-9999-20261119-dataset-helixgram-fixture-pretraining-corpus",
    ]);
    expect(result.dropped.map((d: { name: string; reason: string }) => `${d.name}: ${d.reason}`)).toEqual([
      'ESM-2: already in the store as discovery-model-esm-2 ("esm 2")',
      "Helixgram fixture splice benchmark: no primary source could be opened: https://example.org/helixgram-fixture/splice-benchmark (HTTP 403)",
    ]);
    const written = readFileSync(join(root, result.batchDir, "batch.jsonl"), "utf8").trim().split("\n").map((l) => JSON.parse(l));
    expect(written.map((r) => r.kind).sort()).toEqual(["dataset", "model", "source", "source"]);
    expect(intakeProblems(written)).toEqual([]);
    // The release refuses a model without entity_level; the intake check says so before records add.
    const bare = written.map((r) => (r.kind === "model" ? { ...r, attributes: { ...r.attributes, entity_level: undefined } } : r))
      .map((r) => JSON.parse(JSON.stringify(r)));
    expect(intakeProblems(bare).some((p: string) => p.includes("Model needs explicit entity_level"))).toBe(true);
  });

  it("keeps only confirmed fields and records the rest as missing", async () => {
    const result = await dryRun(tempRoot());
    const model = result.records.find((r: { kind: string }) => r.kind === "model");
    expect(model.attributes.access).toBe("Weights and code on GitHub"); // corrected by the verifier
    expect(model.attributes.licence).toBeUndefined(); // unsupported
    expect(model.attributes.missing_metadata).toEqual({ licence: { reason: "unextracted", note: expect.stringContaining("Not confirmed") } });
    expect(model.attributes.depth_tier).toBe(1);
    expect(model.attributes.entity_level).toBe("checkpoint");
    expect(model.status).toBe("discovered");
    expect(model.links).toEqual([]);
    const dataset = result.records.find((r: { kind: string }) => r.kind === "dataset");
    expect(dataset.attributes.depth_tier).toBeUndefined();
    expect(dataset.attributes.version).toBeUndefined();
  });

  it("dates every review with reviewed_at only", async () => {
    const result = await dryRun(tempRoot());
    for (const r of result.records.filter((r: { kind: string }) => r.kind !== "source")) {
      expect(r.attributes.review.reviewed_at).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/);
      expect(r.attributes.review).not.toHaveProperty("date");
    }
  });

  it("hashes sources with the script, gives them the citing entities' facets and no licence", async () => {
    const result = await dryRun(tempRoot());
    const sources = result.records.filter((r: { kind: string }) => r.kind === "source");
    expect(sources).toHaveLength(2);
    for (const s of sources) {
      expect(s.attributes.artifact_sha256).toMatch(/^[0-9a-f]{64}$/);
      expect(s.attributes.retrieved_at).toMatch(/Z$/);
      expect(s.attributes.version).toBeTruthy();
      expect(s.attributes).not.toHaveProperty("licence");
      expect(s.facets.areas).toEqual(["dna-genomes"]);
    }
  });
});

describe("screening and verification", () => {
  const storeNames = new Map([["esm 2", "discovery-model-esm-2"]]);
  const entity = (extra: Record<string, unknown>) => ({ kind: "model", name: "New model", aliases: [], areas: ["dna-genomes"], source_urls: [], ...extra });

  it("drops an unknown kind, a store alias or a repeat, and keeps an entity with no area for the verifier", () => {
    const { keep, dropped } = screenEntities({ entities: [
      entity({ name: "No area", areas: [] }), entity({ kind: "evaluation", name: "E" }), entity({ name: "Other", aliases: ["ESM-2"] }), entity({}), entity({}),
    ] }, { storeNames });
    expect(keep.map((e) => e.name)).toEqual(["No area", "New model"]);
    expect(dropped.map((d: { reason: string }) => d.reason)).toEqual([
      "not a model, method, benchmark or dataset (evaluation)",
      'already in the store as discovery-model-esm-2 ("esm 2")',
      "proposed twice in this issue",
    ]);
  });

  it("stores a supported value, a corrected value, and nothing else", () => {
    const verdict = { fields: [
      { field: "version", verdict: "supported", value: "", locator: "p1" },
      { field: "access", verdict: "corrected", value: "Open", locator: "p2" },
      { field: "licence", verdict: "unsupported", value: "MIT", locator: "" },
    ] };
    expect(verifiedValue(verdict, "version", "v2")).toEqual({ value: "v2", locator: "p1" });
    expect(verifiedValue(verdict, "access", "Closed")).toEqual({ value: "Open", locator: "p2" });
    expect(verifiedValue(verdict, "licence", "MIT")).toBeNull();
    expect(verifiedValue(verdict, "training_data", "x")).toBeNull();
    expect(verifiedValue(verdict, "version", "")).toBeNull();
  });

  it("drops an entity whose description the verifier did not confirm", () => {
    const sources = new Map([["https://example.org/a", { id: "s1" }]]);
    const built = buildBatch({
      entities: [entity({ description: "Does things.", source_urls: ["https://example.org/a"] })],
      verification: { entities: [{ name: "New model", keep: true, reason: "", fields: [{ field: "description", verdict: "unsupported", value: "", locator: "" }] }] },
      sources, batch: "b", issue: 1, runDate: "2026-11-19", reviewedAt: "2026-11-19T00:00:00Z", reviewModel: "claude-sonnet-5-5", runUrl: "",
    });
    expect(built.records).toEqual([]);
    expect(built.dropped[0].reason).toBe("verification did not confirm the description");
  });

  it("reuses a stored source instead of adding a second record for the same URL", () => {
    const sources = new Map([["https://example.org/a", { id: "existing-source" }]]);
    const built = buildBatch({
      entities: [entity({ description: "Does things.", source_urls: ["https://example.org/a"] })],
      verification: { entities: [{ name: "New model", keep: true, reason: "", fields: [{ field: "description", verdict: "supported", value: "", locator: "Abstract" }, { field: "areas", verdict: "supported", value: "", locator: "Abstract" }] }] },
      sources, batch: "b", issue: 1, runDate: "2026-11-19", reviewedAt: "2026-11-19T00:00:00Z", reviewModel: "claude-opus-5-5", runUrl: "",
    });
    expect(built.records.map((r: { kind: string }) => r.kind)).toEqual(["model"]);
    expect(built.records[0].source_ids).toEqual(["existing-source"]);
    expect(built.records[0].attributes.review.reviewer).toEqual(["claude"]); // a fallback model is not claude-sonnet
  });

  it("drops an entity whose areas the verifier did not confirm, because they set the depth tier", () => {
    const sources = new Map([["https://example.org/a", { id: "s1" }]]);
    const built = buildBatch({
      entities: [entity({ description: "Does things.", source_urls: ["https://example.org/a"] })],
      verification: { entities: [{ name: "New model", keep: true, reason: "", fields: [{ field: "description", verdict: "supported", value: "", locator: "Abstract" }] }] },
      sources, batch: "b", issue: 1, runDate: "2026-11-19", reviewedAt: "2026-11-19T00:00:00Z", reviewModel: "claude-sonnet-5-5", runUrl: "",
    });
    expect(built.records).toEqual([]);
    expect(built.dropped[0].reason).toContain("did not confirm an area");
  });

  it("matches verdicts to entities by the script's key, even when the verifier respells the name", async () => {
    const result = await dryRun(tempRoot());
    // The fixture verifier calls the corpus "Helixgram Fixture Pre-training Corpus".
    expect(result.entities.map((e: { name: string }) => e.name)).toContain("Helixgram fixture pretraining corpus");
  });

  it("takes source names, versions and publication status from the URL and the bytes, not the model", () => {
    expect(versionOf("https://arxiv.org/abs/2611.01234v2", "2026-11-19")).toBe("arXiv 2611.01234v2");
    expect(versionOf("https://www.biorxiv.org/content/10.1101/2026.01.15.599999v3.full", "2026-11-19")).toBe("10.1101/2026.01.15.599999 version 3");
    expect(versionOf(`https://github.com/a/b/tree/${"a".repeat(40)}`, "2026-11-19")).toBe(`Commit ${"a".repeat(40)}`);
    expect(versionOf("https://example.org/page", "2026-11-19")).toBe("As served on 2026-11-19; the page may change");
    expect(publicationStatusOf("https://www.biorxiv.org/content/x")).toBe("preprint");
    expect(publicationStatusOf("https://huggingface.co/org/model")).toBe("official_project_source");
    expect(publicationStatusOf("https://doi.org/10.1/x")).toBe("");
    expect(htmlTitle("<html><head><title>\n A &amp; B \u2014 page </title>")).toBe("A & B, page");
  });

  it("falls back to the proposal's sources, then to the issue's URLs, when the draft cites none for an entity", () => {
    const body = "README: https://github.com/a/b/blob/abc/README.md. Card: https://huggingface.co/A/m (gated). Post https://www.linkedin.com/posts/x and #1 https://github.com/a/b/issues/3";
    expect(urlsInText(body)).toEqual(["https://github.com/a/b/blob/abc/README.md", "https://huggingface.co/A/m"]);
    const [own, listed] = withSourceUrls([entity({ source_urls: ["https://example.org/own"] }), entity({ source_urls: [] })], { sources: [{ url: "https://example.org/listed" }] }, body);
    expect(own.source_urls).toEqual(["https://example.org/own"]);
    expect(listed.source_urls).toEqual(["https://example.org/listed"]);
    expect(withSourceUrls([entity({ source_urls: [] })], { sources: [] }, body)[0].source_urls).toEqual(urlsInText(body));
  });

  it("resolves short source references to the full URLs that contain them", () => {
    const body = "README https://github.com/mulinlab/hEVO/blob/eac1314/README.md and https://pmc.ncbi.nlm.nih.gov/articles/PMC13738607/ and https://huggingface.co/MulinLab/hEVO-base-o";
    const proposal = { sources: [{ url: "github.com/mulinlab/hEVO" }, { url: "PMC13738607" }] };
    const [a, b] = withSourceUrls([entity({ source_urls: ["MulinLab/hEVO-base-o"] }), entity({ source_urls: ["PMC13738607"] })], proposal, body);
    expect(a.source_urls).toEqual(["https://huggingface.co/MulinLab/hEVO-base-o"]);
    expect(b.source_urls).toEqual(["https://pmc.ncbi.nlm.nih.gov/articles/PMC13738607/"]);
  });

  it("gives models and benchmarks the entity_level the release requires, with a default when none is valid", () => {
    const sources = new Map([["https://example.org/a", { id: "s1" }]]);
    const fields = [{ field: "description", verdict: "supported", value: "", locator: "Abstract" }, { field: "areas", verdict: "supported", value: "", locator: "Abstract" }];
    const built = buildBatch({
      entities: [
        entity({ key: "e1", description: "Does things.", entity_level: "suite", source_urls: ["https://example.org/a"] }),
        entity({ key: "e2", kind: "benchmark", name: "New bench", description: "Scores things.", entity_level: "", source_urls: ["https://example.org/a"] }),
        entity({ key: "e3", kind: "method", name: "New method", description: "Ranks things.", entity_level: "family", source_urls: ["https://example.org/a"] }),
      ],
      verification: { entities: [
        { key: "e1", name: "New model", keep: true, reason: "", fields },
        { key: "e2", name: "New bench", keep: true, reason: "", fields: [...fields, { field: "entity_level", verdict: "corrected", value: "challenge", locator: "p1" }] },
        { key: "e3", name: "New method", keep: true, reason: "", fields: [...fields, { field: "entity_level", verdict: "unsupported", value: "", locator: "" }] },
      ] },
      sources, batch: "b", issue: 1, runDate: "2026-11-19", reviewedAt: "2026-11-19T00:00:00Z", reviewModel: "claude-sonnet-5-5", runUrl: "",
    });
    const level = (kind: string) => built.records.find((r: { kind: string }) => r.kind === kind).attributes.entity_level;
    expect(level("model")).toBe("family"); // "suite" is not a model level
    expect(level("benchmark")).toBe("challenge");
    expect(level("method")).toBe("method"); // the verifier rejected "family"
  });

  it("drops a source about a sibling entity, adds the right one, and takes a corrected name", () => {
    const base = "https://huggingface.co/Lab/model-base";
    const large = "https://huggingface.co/Lab/model-large";
    const readme = "https://github.com/lab/model/blob/abc/README.md";
    const sources = new Map([[base, { id: "src-base" }], [large, { id: "src-large" }], [readme, { id: "src-readme" }]]);
    const fields = [{ field: "description", verdict: "supported", value: "", locator: "card" }, { field: "areas", verdict: "supported", value: "", locator: "card" },
      { field: "name", verdict: "corrected", value: "Model-Large", locator: "card title" }];
    const built = buildBatch({
      entities: [entity({ key: "e1", name: "Model large", description: "Embeds DNA.", source_urls: [readme, base] })],
      verification: { entities: [{ key: "e1", name: "Model large", keep: true, reason: "", fields, wrong_sources: [base], better_sources: [`${large}/`] }] },
      sources, batch: "b", issue: 1, runDate: "2026-11-19", reviewedAt: "2026-11-19T00:00:00Z", reviewModel: "claude-sonnet-5-5", runUrl: "",
    });
    expect(built.records[0].source_ids).toEqual(["src-readme", "src-large"]);
    expect(built.records[0].name).toBe("Model-Large");
    expect(built.records[0].id).toBe("b-model-model-large");
  });

  it("prefixes colliding descriptions of differently named models with their names", () => {
    const sources = new Map([["https://example.org/a", { id: "s1" }]]);
    const fields = [{ field: "description", verdict: "supported", value: "", locator: "card" }, { field: "areas", verdict: "supported", value: "", locator: "card" }];
    const built = buildBatch({
      entities: [
        entity({ key: "e1", name: "M-base", description: "A DNA language model.", source_urls: ["https://example.org/a"] }),
        entity({ key: "e2", name: "M-large", description: "A DNA language model.", source_urls: ["https://example.org/a"] }),
      ],
      verification: { entities: [{ key: "e1", name: "M-base", keep: true, reason: "", fields }, { key: "e2", name: "M-large", keep: true, reason: "", fields }] },
      sources, batch: "b", issue: 1, runDate: "2026-11-19", reviewedAt: "2026-11-19T00:00:00Z", reviewModel: "claude-sonnet-5-5", runUrl: "",
    });
    expect(built.records.map((r: { description: string }) => r.description).sort()).toEqual(["M-base: A DNA language model.", "M-large: A DNA language model."]);
  });

  it("takes the areas of an entity the draft left without any from the verifier", () => {
    const sources = new Map([["https://example.org/a", { id: "s1" }]]);
    const built = buildBatch({
      entities: [entity({ key: "e1", areas: [], description: "Does things.", source_urls: ["https://example.org/a"] })],
      verification: { entities: [{ key: "e1", name: "New model", keep: true, reason: "", fields: [
        { field: "description", verdict: "supported", value: "", locator: "card" },
        { field: "areas", verdict: "corrected", value: "dna-genomes", locator: "card" },
      ] }] },
      sources, batch: "b", issue: 1, runDate: "2026-11-19", reviewedAt: "2026-11-19T00:00:00Z", reviewModel: "claude-sonnet-5-5", runUrl: "",
    });
    expect(built.records[0].facets.areas).toEqual(["dna-genomes"]);
    expect(built.records[0].attributes.depth_tier).toBe(1);
  });

  it("restricts the draft's source URLs to the URLs in the issue", () => {
    const urls = ["https://github.com/a/b/blob/abc/README.md", "https://huggingface.co/A/m"];
    const schema = proposalSchema(urls);
    expect(schema.properties.entities.items.properties.source_urls.items.enum).toEqual(urls);
    expect(schema.properties.sources.items.properties.url.enum).toEqual(urls);
    expect(proposalSchema([]).properties.sources.items.properties.url).toEqual({ type: "string" });
  });

  it("gives the verifier the text of the bytes the script hashed", async () => {
    const html = '<html><head><title>T</title><style>.x{}</style></head><body><nav>menu</nav><article><h1>hEVO</h1><p>Base checkpoint &amp; 87.1M</p><script>x()</script></article></body></html>';
    expect(pageText(html, "text/html")).toBe("hEVO\nBase checkpoint & 87.1M");
    expect(pageText('{"gated":"manual"}', "application/json")).toBe('{"gated":"manual"}');
    expect(pageText("%PDF-1.7", "application/pdf")).toBe("");
    expect(pageText("x".repeat(50), "text/plain", 10)).toBe("xxxxxxxxxx\n[truncated at 10 characters]");
    const fetchImpl = (async () => new Response(html, { status: 200, headers: { "content-type": "text/html" } })) as unknown as typeof fetch;
    expect((await fetchSource("https://github.com/a/b", { fetchImpl })).text).toContain("Base checkpoint");
    expect(sourceBlocks([{ url: "https://a.org", text: "t" }, { url: "https://b.org", text: "" }])).toBe('<source url="https://a.org">\nt\n</source>');
  });

  it("refuses a bot check page served with HTTP 200", async () => {
    expect(isChallengePage("Checking your browser - reCAPTCHA", "")).toBe(true);
    expect(isChallengePage("hEVO: a DNA model", "<p>Results</p>")).toBe(false);
    expect(isChallengePage("Model card", "<p>Without approval the download returns access denied.</p><div class=g-recaptcha></div>")).toBe(false);
    const fetchImpl = (async () => new Response("<html><title>Just a moment...</title></html>", { status: 200, headers: { "content-type": "text/html" } })) as unknown as typeof fetch;
    expect((await fetchSource("https://pmc.ncbi.nlm.nih.gov/articles/PMC1/", { fetchImpl })).error).toContain("bot check page");
  });

  it("fetches only public http(s) URLs and reads bare DOIs", () => {
    expect(fetchableUrl("https://www.biorxiv.org/content/10.1101/2026.01.01.1v1")).toBe(true);
    for (const bad of ["file:///etc/passwd", "http://localhost:8080/", "http://169.254.169.254/latest", "https://user:pw@example.org/", "http://[::1]/", "https://intranet/"])
      expect(fetchableUrl(bad), bad).toBe(false);
    expect(doiOf("https://doi.org/10.64898/2026.09.24.753155")).toBe("10.64898/2026.09.24.753155");
    expect(doiOf("https://example.org/page")).toBe("");
  });

  it("explains a skip on the issue in plain words", () => {
    const text = renderSkipComment({ kind: "sources", detail: "https://x.org: HTTP 403", usage: new Usage(), runUrl: "https://run" });
    expect(text).toContain("no primary source could be opened");
    expect(text).toContain("remove and re-add the `entity-request` label");
    expect(text).not.toMatch(/[–—]/);
  });
});

describe("live run with fakes", () => {
  const fixture = (name: string) => JSON.parse(readFileSync(`${FIXTURES}/${name}`, "utf8"));

  function fakes({ pulls = [] as unknown[] } = {}) {
    const calls: string[] = [];
    const comments: string[] = [];
    const created: Record<string, unknown>[] = [];
    const structured = [fixture("proposal.json"), fixture("verification.json")];
    const anthropic = {
      beta: { messages: { stream: (req: { model: string }) => ({ finalMessage: async () => {
        calls.push(`research ${req.model}`);
        return { model: req.model, stop_reason: "end_turn", content: [{ type: "text", text: "notes" }], usage: { input_tokens: 1000, output_tokens: 100 } };
      } }) } },
      messages: { create: async (req: { model: string }) => {
        calls.push(`structure ${req.model}`);
        return { stop_reason: "end_turn", content: [{ type: "text", text: JSON.stringify(structured.shift()) }], usage: { input_tokens: 500, output_tokens: 200 } };
      } },
    };
    const github = {
      getIssue: async () => fixture("issue.json"),
      pullsFor: async () => pulls,
      createPull: async (_repo: string, pull: Record<string, unknown>) => {
        created.push(pull);
        return { html_url: "https://github.com/rewire-bio/rewire-benchmark-data/pull/1" };
      },
      comment: async (_repo: string, _n: number, body: string) => {
        comments.push(body);
      },
    };
    const fetches = fixture("fetches.json");
    const fetchImpl = async (url: string) =>
      fetches[url]?.error ? new Response("no", { status: 403 }) : new Response(`bytes of ${url}`, { status: 200, headers: { "content-type": "text/html; charset=utf-8" } });
    const commands: string[] = [];
    const run = (cmd: string, args: string[]) => {
      commands.push([cmd, ...args].join(" "));
      return { ok: true, output: "ok" };
    };
    return { calls, comments, created, commands, deps: { anthropic, github, fetch: fetchImpl, run, now, log: quiet } };
  }

  const env = { ANTHROPIC_API_KEY: "test", GITHUB_REPOSITORY: "rewire-bio/rewire-benchmark-data", GITHUB_RUN_ID: "42" };

  it("uses Haiku to draft and structure and Sonnet only to verify, then checks, pushes, opens the pull request and comments", async () => {
    const f = fakes();
    const result = await main(["--issue", "9999", "--store-dir", `${FIXTURES}/entities`, "--root", tempRoot()], env, f.deps);
    expect(f.calls).toEqual(["research claude-haiku-5-5", "structure claude-haiku-5-5", "research claude-sonnet-5-5", "structure claude-haiku-5-5"]);
    expect(f.commands.map((c) => c.split(" ").slice(0, 6).join(" "))).toEqual([
      "npx tsx scripts/agents/intake-check.ts data/omics/intake-9999-20261119/batch.jsonl",
      "npm run -s records -- add",
      "npm run -s records -- check",
      // records add ran on the store as a check; the pull request carries the batch folder alone,
      // with pending.json, and the store goes back as the base branch has it.
      "git restore --staged --worktree --source HEAD -- data/entities data/provenance",
      "git clean -fdq -- data/entities data/provenance",
      "git ls-remote --exit-code --heads origin refs/heads/intake/issue-9999",
      "git checkout -B intake/issue-9999",
      "git restore --staged --worktree --source HEAD -- data/entities data/provenance",
      "git clean -fdq -- data/entities data/provenance",
      "git add -- data/omics/intake-9999-20261119",
      expect.stringMatching(/^git commit -m Add Helixgram fixture/),
      // The fake finds an old branch on the remote, so it is deleted before the push.
      "git push origin --delete refs/heads/intake/issue-9999",
      "git push --force origin HEAD:refs/heads/intake/issue-9999",
    ].map((c) => (typeof c === "string" ? c.split(" ").slice(0, 6).join(" ") : c)));
    expect(f.created[0]).toMatchObject({ head: "intake/issue-9999", base: "main" });
    // The fixture issue is tier 1, whose evaluations wait for #274, so the pull request does not close it.
    expect(String(f.created[0].body)).toContain("Refs #9999");
    expect(String(f.created[0].body)).not.toContain("Closes #9999");
    expect(String(f.created[0].body)).toContain("actions/runs/42");
    expect(String(f.created[0].body)).toContain("This pull request changes no store file");
    expect(f.comments).toHaveLength(1);
    expect(f.comments[0]).toContain("pull/1");
    expect(result.outcome).toBe("opened");
    expect(result.usage.total()).toBeGreaterThan(0);
  });

  it("opens nothing and comments the failure when a store check fails", async () => {
    const f = fakes();
    f.deps.run = (cmd: string, args: string[]) => {
      f.commands.push([cmd, ...args].join(" "));
      return args.includes("add") ? { ok: false, output: "Batch cannot replace or duplicate record: x" } : { ok: true, output: "" };
    };
    const result = await main(["--issue", "9999", "--store-dir", `${FIXTURES}/entities`, "--root", tempRoot()], env, f.deps);
    expect(result.outcome).toBe("failed: records add");
    expect(f.created).toEqual([]);
    expect(f.commands.some((c) => c.startsWith("git"))).toBe(false);
    expect(f.comments[0]).toContain("Batch cannot replace or duplicate record");
  });

  it("pushes without deleting when no old branch exists, and exits 1 when the push is refused", async () => {
    const f = fakes();
    f.deps.run = (cmd: string, args: string[]) => {
      f.commands.push([cmd, ...args].join(" "));
      if (args[0] === "ls-remote") return { ok: false, output: "" };
      if (args[0] === "push") return { ok: false, output: "refusing to allow a GitHub App to create or update workflow" };
      return { ok: true, output: "" };
    };
    const result = await main(["--issue", "9999", "--store-dir", `${FIXTURES}/entities`, "--root", tempRoot()], env, f.deps);
    expect(f.commands.filter((c) => c.startsWith("git push"))).toEqual(["git push --force origin HEAD:refs/heads/intake/issue-9999"]);
    expect(result.outcome).toBe("failed: git push");
    expect(f.created).toEqual([]);
    expect(exitCodeFor(result.outcome)).toBe(1);
  });

  it("exits 0 for outcomes that are not failures", () => {
    for (const outcome of ["opened", "skipped: duplicate", "ready: pull request not opened in this mode", "no key", undefined])
      expect(exitCodeFor(outcome)).toBe(0);
    expect(exitCodeFor("failed: records check")).toBe(1);
  });

  it("drafts again when the draft proposes nothing for a reason other than scope, and never calls that out of scope", async () => {
    const f = fakes();
    const structured = [
      { decision: "cannot_draft", skip_reason: "every fetch failed", entities: [], sources: [] },
      { decision: "cannot_draft", skip_reason: "every fetch failed", entities: [], sources: [] },
    ];
    f.deps.anthropic.messages.create = async () => ({ stop_reason: "end_turn", content: [{ type: "text", text: JSON.stringify(structured.shift()) }], usage: { input_tokens: 1, output_tokens: 1 } });
    const result = await main(["--issue", "9999", "--store-dir", `${FIXTURES}/entities`, "--root", tempRoot()], env, f.deps);
    expect(result.outcome).toContain("the draft proposed no entity twice");
    expect(f.comments[0]).toContain("a model call failed");
    expect(f.comments[0]).not.toContain("out of scope");
  });

  it("comments on the issue when the run throws", async () => {
    const f = fakes();
    f.deps.github.createPull = async () => {
      throw new Error("POST /pulls: 422 Validation Failed");
    };
    await expect(main(["--issue", "9999", "--store-dir", `${FIXTURES}/entities`, "--root", tempRoot()], env, f.deps)).rejects.toThrow("422");
    expect(f.comments[0]).toContain("422 Validation Failed");
  });

  it("skips with a comment when a pull request for the issue already exists, before any model call", async () => {
    const f = fakes({ pulls: [{ state: "open", html_url: "https://github.com/x/y/pull/7" }] });
    const result = await main(["--issue", "9999"], env, f.deps);
    expect(result.outcome).toContain("existing pull request");
    expect(f.calls).toEqual([]);
    expect(f.comments[0]).toContain("already exists");
  });

  it("writes nothing to GitHub in report-only mode", async () => {
    const f = fakes();
    const result = await main(["--issue", "9999", "--report-only", "--store-dir", `${FIXTURES}/entities`, "--root", tempRoot()], env, f.deps);
    expect(result.outcome).toBe("ready: pull request not opened in this mode");
    expect(f.created).toEqual([]);
    expect(f.comments).toEqual([]);
    expect(f.commands.some((c) => c.startsWith("git"))).toBe(false);
    expect(result.pull.title).toContain("Helixgram fixture");
  });

  it("passes without a key and does nothing", async () => {
    const result = await main(["--issue", "1"], {}, { now, log: quiet });
    expect(result.outcome).toBe("no key");
  });
});

// Entity-update issues from the monthly entity sweep (#257). The fixture is the real SpliceAI
// record, whose GitHub repository its owner archived, and the issue the sweep files for it.
describe("entity-update issues", () => {
  const UPDATE = `${FIXTURES}/update`;
  const fixture = (name: string) => JSON.parse(readFileSync(`${UPDATE}/${name}`, "utf8"));
  const record = JSON.parse(readFileSync(`${UPDATE}/entities/models.jsonl`, "utf8").split("\n")[0]);
  const evidence = "https://github.com/Illumina/SpliceAI";

  it("reads the sweep's marker and only the fields the registry declares per kind", () => {
    expect(parseUpdateMarker(fixture("issue.json").body)).toMatchObject({ record_id: "discovery-model-spliceai", action: "update", evidence: [evidence] });
    expect(parseUpdateMarker("no marker")).toBeNull();
    expect(parseUpdateMarker("<!-- entity-update: [1] -->")).toBeNull();
    for (const [kind, fields] of Object.entries(UPDATE_FIELDS)) {
      const names = declared(kind);
      for (const f of fields) expect(names, `${kind}.${f}`).toContain(f);
    }
  });

  it("writes only verified values, appends the evidence source and says what changed", () => {
    const sources = new Map([[evidence, { id: "update-1-source-x", record: { id: "update-1-source-x", kind: "source", attributes: { url: evidence } } }], ["https://x.org/a", { error: "HTTP 403" }]]);
    const verification = { fields: [
      { field: "access", verdict: "corrected", value: "Archived on GitHub.", locator: `${evidence}: banner` },
      { field: "version", verdict: "unsupported", value: "", locator: "" },
    ] };
    const built = buildUpdate({ record, fields: { access: "archived", version: "v9", training_data: "x" }, verification, sources, issue: 1, runDate: "2026-12-01" });
    expect(built.kept).toEqual(["access"]);
    expect(built.record.attributes.access).toBe("Archived on GitHub.");
    expect(built.record.attributes.version).toBeUndefined();
    expect(built.record.id).toBe(record.id);
    expect(built.record.status).toBe(record.status);
    expect(built.record.source_ids).toEqual([...record.source_ids, "update-1-source-x"]);
    expect(built.record.attributes.source_locator).toContain("Updated from issue #1");
    expect(buildUpdate({ record, fields: { access: "x" }, verification, sources, issue: 7, runDate: "2026-12-01", repo: "rewire-bio/next-store" }).record.attributes.source_locator).toContain("issue rewire-bio/next-store#7");
    expect(built.records.map((r: { id: string }) => r.id)).toEqual(["update-1-source-x"]);
    expect(built.records[0].facets.areas).toEqual(record.facets.areas);
    expect(built.dropped.map((d: { reason: string }) => d.reason)).toEqual([
      "the verification pass did not confirm the proposed value",
      "the intake agent does not update training_data on a model",
    ]);
    // Nothing verified: no record.
    expect(buildUpdate({ record, fields: { access: "x" }, verification: { fields: [] }, sources, issue: 1, runDate: "2026-12-01" }).record).toBeNull();
  });

  it("drops a missing_metadata entry for a field it fills", () => {
    const withMissing = { ...record, attributes: { ...record.attributes, missing_metadata: { version: { reason: "unextracted" } } } };
    const built = buildUpdate({ record: withMissing, fields: { version: "v2" }, verification: { fields: [{ field: "version", verdict: "supported", value: "", locator: "README" }] }, sources: new Map(), issue: 1, runDate: "2026-12-01" });
    expect(built.record.attributes.version).toBe("v2");
    expect(built.record.attributes.missing_metadata).toBeUndefined();
  });

  const sha = (text: string) => createHash("sha256").update(text).digest("hex");
  const baseLine = readFileSync(`${UPDATE}/entities/models.jsonl`, "utf8").split("\n")[0];

  it("turns the edit into draft_change operations that keep every other key in place", () => {
    const changed = { ...record, source_ids: [...record.source_ids, "s-new"], attributes: { ...record.attributes, access: "archived", version: "v2" } };
    delete (changed.attributes as Record<string, unknown>).missing_metadata;
    const ops = changeOps(record, changed);
    expect(ops.map((o: { path: string }) => o.path)).toContain("/attributes/access");
    expect(ops).toContainEqual({ path: "/attributes/version", value: "v2" });
    expect(ops).toContainEqual({ path: "/source_ids", value: changed.source_ids });
    expect(fieldDiff(record, record)).toEqual([]);
    // Applying the ops in order to the parsed base line gives the edit, byte for byte.
    const applied = JSON.parse(baseLine);
    for (const op of ops) {
      const keys = op.path.slice(1).split("/");
      const parent = keys.slice(0, -1).reduce((o: Record<string, unknown>, k: string) => o[k] as Record<string, unknown>, applied);
      if ("remove" in op) delete parent[keys.at(-1)!];
      else parent[keys.at(-1)!] = op.value;
    }
    expect(JSON.stringify(applied)).toBe(JSON.stringify(changed));
  });

  it("dry run: writes the changes file and the receipt, and would open a pull request that closes the issue", async () => {
    const root = tempRoot();
    const result = await main(["--dry-run", "--fixtures", UPDATE, "--store-dir", `${UPDATE}/entities`, "--root", root, "--no-store-checks"], {}, { now, log: quiet });
    expect(result.outcome).toBe("ready: pull request not opened in this mode");
    expect(result.pull.title).toBe("Update SpliceAI: access from #9998");
    expect(result.pull.body).toContain("Closes #9998");
    expect(result.pull.body).not.toMatch(/[\u2013\u2014]/);
    const dir = join(root, "data/omics/update-9998-20261119");
    const text = readFileSync(join(dir, "changes.jsonl"), "utf8");
    const line = JSON.parse(text);
    expect(Object.keys(line)).toEqual(["id", "base_sha256", "sha256", "record"]);
    expect(line.base_sha256).toBe(sha(baseLine));
    expect(line.sha256).toBe(sha(JSON.stringify(line.record)));
    expect(line.record.attributes.access).toContain("archived (read-only)");
    // Untouched keys keep their committed order; only the changed ones differ.
    expect(Object.keys(line.record)).toEqual(Object.keys(record));
    expect(Object.keys(line.record.attributes).filter((k) => k in record.attributes)).toEqual(Object.keys(record.attributes).filter((k) => k in line.record.attributes));
    const paths = fieldDiff(record, line.record).map((f: { path: string }) => f.path);
    expect(paths).toEqual(expect.arrayContaining(["/attributes/access", "/attributes/source_locator", "/source_ids"]));
    const receipt = JSON.parse(readFileSync(join(dir, "review.json"), "utf8"));
    expect(receipt.scope).toContain("Fields access of discovery-model-spliceai");
    expect(receipt.files["changes.jsonl"]).toBe(sha(text));
    expect(receipt.changes[0]).toMatchObject({ id: "discovery-model-spliceai", base_sha256: sha(baseLine), made_by: "intake script (KG server not available)" });
    expect(result.pull.body).toContain("| `/attributes/access` | ");
    expect(result.pull.body).toContain("intake script wrote the changes file itself");
    // The fixture issue gives no base_sha256, so the pull request says what the change was made against.
    expect(result.pull.body).toContain(`The issue gives no base_sha256, so nothing shows discovery-model-spliceai is still the record the issue was written against; the change was made against the line the store holds now (SHA-256 ${sha(baseLine)})`);
    // The script's own changes line passes the reviewer's key-order check.
    expect(JSON.stringify(keepOrder(JSON.parse(baseLine), line.record))).toBe(JSON.stringify(line.record));
    // The evidence URL is new to the fixture store, so it becomes a source record.
    expect(readFileSync(join(dir, "batch.jsonl"), "utf8")).toContain(evidence);
  });

  it("live with fakes: Sonnet verifies, the checks and records -- change run, then it pushes and opens the pull request", async () => {
    const calls: string[] = [];
    const commands: string[] = [];
    const created: Record<string, unknown>[] = [];
    const anthropic = {
      beta: { messages: { stream: (req: { model: string }) => ({ finalMessage: async () => {
        calls.push(`research ${req.model}`);
        return { model: req.model, stop_reason: "end_turn", content: [{ type: "text", text: "notes" }], usage: { input_tokens: 1000, output_tokens: 100 } };
      } }) } },
      messages: { create: async (req: { model: string }) => {
        calls.push(`structure ${req.model}`);
        return { stop_reason: "end_turn", content: [{ type: "text", text: JSON.stringify(fixture("verification.json")) }], usage: { input_tokens: 500, output_tokens: 200 } };
      } },
    };
    const github = {
      getIssue: async () => fixture("issue.json"),
      pullsFor: async () => [],
      createPull: async (_repo: string, pull: Record<string, unknown>) => {
        created.push(pull);
        return { html_url: "https://github.com/rewire-bio/rewire-benchmark-data/pull/2" };
      },
      comment: async () => {},
    };
    const fetchImpl = async () => new Response("This repository was archived by the owner.", { status: 200, headers: { "content-type": "text/html" } });
    const run = (cmd: string, args: string[]) => {
      commands.push([cmd, ...args].join(" "));
      // No branch left by an earlier run.
      if (args[0] === "ls-remote") return { ok: false, output: "" };
      return { ok: true, output: "ok" };
    };
    const root = tempRoot();
    const env = { ANTHROPIC_API_KEY: "test", GITHUB_REPOSITORY: "rewire-bio/rewire-benchmark-data" };
    const result = await main(["--issue", "9998", "--store-dir", `${UPDATE}/entities`, "--root", root], env, { anthropic, github, fetch: fetchImpl, run, now, log: quiet });
    expect(calls).toEqual(["research claude-sonnet-5-5", "structure claude-haiku-5-5"]);
    expect(commands.map((c) => (c.startsWith("git commit") ? c.split(" ").slice(0, 5).join(" ") : c))).toEqual([
      "npx tsx scripts/agents/intake-check.ts data/omics/update-9998-20261119/changes.jsonl data/omics/update-9998-20261119/batch.jsonl",
      "npm run -s records -- add data/omics/update-9998-20261119/batch.jsonl data/omics/update-9998-20261119",
      "npm run -s records -- change data/omics/update-9998-20261119/review.json data/omics/update-9998-20261119 --changes data/omics/update-9998-20261119/changes.jsonl",
      "npm run -s records -- check",
      "git ls-remote --exit-code --heads origin refs/heads/intake/issue-9998",
      "git checkout -B intake/issue-9998",
      "git add -- data/omics/update-9998-20261119 data/entities data/provenance",
      expect.stringMatching(/^git commit -m Update SpliceAI/),
      "git push --force origin HEAD:refs/heads/intake/issue-9998",
    ]);
    // The script no longer edits the store in place: records -- change --changes writes it.
    expect(existsSync(join(root, "data/entities/models.jsonl"))).toBe(false);
    expect(String(created[0].body)).toContain("Closes #9998");
    expect(result.outcome).toBe("opened");
  });

  it("goes through the KG server's draft_change when it is available", async () => {
    const calls: unknown[][] = [];
    // A stand-in for rdf-kg-mcp: it applies the changes to the committed line as draft_change does.
    const kg = {
      stats: { calls: {}, ms: 0 },
      upsert: async (r: { id: string }) => { calls.push(["upsert", r.id]); return { status: "added", problems: [], warnings: [] }; },
      change: async (id: string, ops: { path: string; value?: unknown; remove?: boolean }[], base: string) => {
        calls.push(["change", id, base]);
        const out = JSON.parse(baseLine);
        for (const op of ops) {
          const keys = op.path.slice(1).split("/");
          const parent = keys.slice(0, -1).reduce((o: Record<string, unknown>, k: string) => o[k] as Record<string, unknown>, out);
          if (op.remove) delete parent[keys.at(-1)!];
          else parent[keys.at(-1)!] = op.value;
        }
        kg.changed = out;
        return { status: "changed", sha256: sha(JSON.stringify(out)), fields: fieldDiff(JSON.parse(baseLine), out), problems: [], warnings: [] };
      },
      changed: null as unknown,
      exportBatch: async () => ({ exported: true, batch: "", changes: `${JSON.stringify({ id: record.id, base_sha256: sha(baseLine), sha256: sha(JSON.stringify(kg.changed)), record: kg.changed })}\n` }),
      close: async () => {},
    };
    const root = tempRoot();
    const result = await main(["--dry-run", "--fixtures", UPDATE, "--store-dir", `${UPDATE}/entities`, "--root", root, "--no-store-checks"], {}, { now, log: quiet, kg });
    expect(calls.map((c) => c[0])).toEqual(["upsert", "change"]);
    expect(calls[1]).toEqual(["change", "discovery-model-spliceai", sha(baseLine)]);
    expect(result.change.via).toBe("rdf-kg-mcp draft_change");
    expect(result.pull.body).not.toContain("differs from the edit");
    const text = readFileSync(join(root, "data/omics/update-9998-20261119/changes.jsonl"), "utf8");
    expect(JSON.parse(text).record.attributes.access).toContain("archived (read-only)");

    // A base the server refuses (the record changed) stops the run with a comment, not a pull request.
    const stale = { ...kg, change: async () => { throw new Error("draft_change: base_sha256 abc... does not match the committed line of discovery-model-spliceai"); } };
    const refused = await main(["--dry-run", "--fixtures", UPDATE, "--store-dir", `${UPDATE}/entities`, "--root", tempRoot(), "--no-store-checks"], {}, { now, log: quiet, kg: stale });
    expect(refused.outcome).toBe("skipped: record changed");
    expect(refused.comment).toContain("the record changed after the change was proposed");
  });

  it("skips an update whose sweep digest is not the stored record's", async () => {
    const issue = fixture("issue.json");
    const marker = parseUpdateMarker(issue.body)!;
    const body = issue.body.replace(/<!-- entity-update: \{[\s\S]*?\} -->/, `<!-- entity-update: ${JSON.stringify({ ...marker, base_sha256: sha("an older line") })} -->`);
    const github = { getIssue: async () => ({ ...issue, body }), pullsFor: async () => [], comment: async () => {} };
    const anthropic = { beta: { messages: { stream: () => { throw new Error("no model call expected"); } } }, messages: { create: () => { throw new Error("no model call expected"); } } };
    const result = await main(["--issue", "9998", "--report-only", "--store-dir", `${UPDATE}/entities`, "--root", tempRoot()], { ANTHROPIC_API_KEY: "test" }, { anthropic, github, now, log: quiet, kg: null });
    expect(result.outcome).toBe("skipped: record changed");
    expect(result.comment).toContain(sha(baseLine));
  });

  it("renders the field-level diff as a table", () => {
    const table = renderChangeTable({ id: "x", base_sha256: "a", sha256: "b", via: "test", fields: [{ path: "/attributes/access", change: "added", after: "a | b" }, { path: "/attributes/old", change: "removed", before: { k: 1 } }] });
    expect(table).toContain("| `/attributes/access` | added | (none) | a / b |");
    expect(table).toContain('| `/attributes/old` | removed | {"k":1} | (none) |');
  });

  it("asks to re-add the entity-update label when it skips an update issue", () => {
    const text = renderSkipComment({ kind: "record", detail: "No model", usage: new Usage(), label: "entity-update" });
    expect(text).toContain("the record to update is not in the store");
    expect(text).toContain("remove and re-add the `entity-update` label");
  });
});
