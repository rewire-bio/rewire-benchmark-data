import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { upsertRow } from "../scripts/archive/manifest";
import { routeChain } from "../scripts/archive/routes";
import { uploadObjects } from "../scripts/archive/upload";
import { manifestRowSchema, visibilityOf } from "../shared/archive/schema";
import type { CatalogueSnapshot } from "../shared/omics/catalogue-query";
import { createEvidenceIndex } from "../shared/omics/evidence-table";
import { buildShortlistIndex, shortlistFor } from "../shared/omics/extract/label/shortlist";
import { disambiguateHeadingLevels, lookupMetricKey } from "../shared/omics/extract/labels";

/** Fallbacks and tie-breaks of small rules that no other test reaches. */
describe("a metric heading", () => {
  it("takes the concept whose own key is the heading, when several concepts share the label", () => {
    const index = new Map([["auroc", ["auroc-macro", "auroc"]], ["f1", ["f1-macro", "f1-micro"]]]);
    expect(lookupMetricKey(index, "AUROC")).toEqual({ decided: "auroc", matches: 1 });
    expect(lookupMetricKey(index, "F1")).toEqual({ decided: null, matches: 2 });
  });

  it("reads ASW under Batch integration as batch ASW, even where another level names labels", () => {
    expect(disambiguateHeadingLevels(["ASW", "Batch integration", "cell type"])).toEqual({ printed: "Batch integration", decided: "scib-asw-batch" });
  });
});

describe("the keyword search shortlist", () => {
  it("breaks a tie between two cited records by id", () => {
    const records = ["b-cited", "a-cited"].map((id) => ({ id, kind: "protocol", name: "Nothing the caption prints", source_ids: ["source-1"] }));
    const table = { source_id: "source-1", anchor_text: "Variant effect", column_headers: ["AUROC"] };
    const shortlist = shortlistFor(buildShortlistIndex(records, []), table as never, { method: "search", max: 1 });
    expect(shortlist.ids).toEqual(["a-cited"]);
    expect(shortlist.held_back).toBe(1);
  });
});

describe("the preprint route", () => {
  it("reports why it could not ask, when neither server answered", async () => {
    const asked: string[] = [];
    const getJson = async (url: string) => (asked.push(url), { status: 0, body: null, transport: "timeout" as const });
    const preprint = routeChain.find((step) => step.route === "preprint")!;
    expect(await preprint.resolve({ url: "https://example.org/paid.pdf", doi: "10.1101/x", getJson } as never)).toEqual({ url: null, reason: "timeout" });
    expect(asked.map((url) => url.split("/")[4])).toEqual(["biorxiv", "medrxiv"]);
  });
});

describe("an upload", () => {
  const roots: string[] = [];
  afterEach(() => {
    vi.unstubAllGlobals();
    for (const root of roots.splice(0)) fs.rmSync(root, { recursive: true, force: true });
  });

  it("counts a row that must not be stored, and sends nothing for it", async () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "archive-upload-edges-"));
    roots.push(root);
    const sent: string[] = [];
    vi.stubGlobal("fetch", async (url: string) => (sent.push(url), { status: 200, ok: true }));
    await upsertRow(
      manifestRowSchema.parse({
        sha256: "a".repeat(64), bytes: 5, media_type: "application/pdf", layer: "exact-bytes", origin: "https://example.org/one.pdf",
        requested_url: null, first_seen_at: "2026-11-17T09:00:00Z", store: "local-cache", visibility: visibilityOf("t5-no-store"), archive_tier: "t5-no-store",
        observed_licence: null, exposure: "policy", derived_from: null, derivation: null, previous_path: null, source_ids: ["source-one"],
        removed_at: "2026-11-18T09:00:00Z", removed_reason: "rights holder request", removed_requester: "docs/reviews/2026-11-18.md",
      }),
      root,
    );
    const summary = await uploadObjects({ root, env: { R2_ACCOUNT_ID: "account", R2_ACCESS_KEY_ID: "key", R2_SECRET_ACCESS_KEY: "secret", R2_BUCKET: "archive" } });
    expect(summary).toMatchObject({ removed: 1, considered: 0, uploaded: 0 });
    expect(sent).toEqual([]);
  });
});

describe("a profile's introduction in the evidence table", () => {
  it("is not individually reviewed when it names no source of its own", () => {
    const profile = {
      summary: "A benchmark of variant effect predictors.", sections: [], facts: [], strengths: [], limitations: [], coverage: "limited", gaps: ["Results on the held-out split were not read."],
      review: { method: "automated_source_review", date: "2026-12-24", note: "Read against the paper." },
    };
    const record = { id: "benchmark-1", kind: "benchmark", name: "Benchmark", description: "", status: "source_checked", facets: {}, source_ids: [], links: [], attributes: { profile } };
    const snapshot = { schema_version: "1.1", release_id: "r", released_at: "2026-12-24T00:00:00Z", coverage: {}, records: [record] } as unknown as CatalogueSnapshot;
    const row = createEvidenceIndex(snapshot).forRecord("benchmark-1").find((held) => held.field_path === "attributes.profile.summary")!;
    expect(row).toMatchObject({ review_status: "not_individually_reviewed", value: profile.summary });
  });
});
