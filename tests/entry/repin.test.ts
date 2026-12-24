import { beforeEach, describe, expect, it, vi } from "vitest";
import { folderWith, runScript } from "../helpers/run-script";

/** The store and the pin computation are stood in: these tests cover which claims the command
 * re-pins, what it refuses and what it records. */
const m = vi.hoisted(() => ({ claims: [] as any[], pins: {} as Record<string, unknown>, written: null as any, recorded: null as any }));
vi.mock("../../scripts/omics/records", () => ({
  readKind: (kind: string) => (kind === "claim" ? m.claims : kind === "protocol" ? [{ id: "protocol-1", kind: "protocol", attributes: {}, links: [] }] : []),
  writeKind: (kind: string, records: unknown[]) => void (m.written = { kind, records }),
  recordChanges: (ids: string[], inputs: string, review: string) => void (m.recorded = { ids, inputs, review }),
}));
vi.mock("../../shared/omics/use-cases", async (original) => ({
  ...(await original<typeof import("../../shared/omics/use-cases")>()),
  claimPins: (_records: unknown, claim: { id: string }) => m.pins[claim.id],
}));

const script = "scripts/omics/repin-use-cases.ts";
const claim = (id: string, field: unknown, over: object = {}) => ({ id, kind: "claim", status: "source_checked", links: [], source_ids: [], attributes: { field }, ...over });
const pin = (sha: string) => [{ id: "protocol-1", sha256: sha }];
const review = () => folderWith({ "review.md": "reviewed" });

beforeEach(() => {
  m.claims = [];
  m.pins = {};
  m.written = null;
  m.recorded = null;
});

describe("repin-use-cases.ts", () => {
  it("needs a review that exists, and takes named claims or --all, not both", async () => {
    const usage = "Usage: npm run use-cases:repin -- <review.md> [<claim-id>... | --all]";
    expect((await runScript(script, { cwd: review() })).err).toContain(usage);
    expect((await runScript(script, { cwd: review(), args: ["absent.md"] })).code).toBe(1);
    expect((await runScript(script, { cwd: review(), args: ["review.md", "--all", "c1"] })).err).toContain(usage);
  });

  it("refuses a named claim that is not a pinnable kind of claim or is not reviewed", async () => {
    m.claims = [claim("other", "description"), claim("unfielded", 7), claim("draft", "summary", { status: "candidate" })];
    for (const id of ["absent", "protocol-1", "other", "unfielded"]) {
      const run = await runScript(script, { cwd: review(), args: ["review.md", id] });
      expect(run.code).toBe(1);
      expect(run.err).toBe(`${id} is not a judgement, summary, baseline or protocol anchor claim.`);
    }
    const draft = await runScript(script, { cwd: review(), args: ["review.md", "draft"] });
    expect(draft.err).toBe("draft is candidate; review it before pinning.");
    expect(m.written).toBeNull();
  });

  it("by default pins only reviewed claims that have no pins yet", async () => {
    m.claims = [
      claim("new", "links:assessed_by:protocol-1"),
      claim("pinned", "summary", { attributes: { field: "summary", pins: pin("old") } }),
      claim("draft", "baseline", { status: "candidate" }),
      claim("unpinnable", "baseline"),
      claim("other", "description"),
    ];
    m.pins = { new: pin("a"), pinned: pin("b"), draft: pin("c") };
    const run = await runScript(script, { cwd: review(), args: ["review.md"] });
    expect(run.out).toBe("Pinned 1 claims against review.md.\n  new");
    expect(m.written.records.find((c: any) => c.id === "new").attributes.pins).toEqual(pin("a"));
    expect(m.written.records.find((c: any) => c.id === "pinned").attributes.pins).toEqual(pin("old"));
    expect(m.recorded).toEqual({ ids: ["new"], inputs: "shared/omics/use-cases.ts claimPins", review: "review.md" });
  });

  it("re-pins a named claim, or every reviewed one with --all, and leaves unchanged pins alone", async () => {
    m.claims = [claim("moved", "summary", { attributes: { field: "summary", pins: pin("old") } }), claim("same", "baseline", { status: "reproduced", attributes: { field: "baseline", pins: pin("kept") } })];
    m.pins = { moved: pin("new"), same: pin("kept") };
    expect((await runScript(script, { cwd: review(), args: ["review.md", "moved"] })).out).toBe("Pinned 1 claims against review.md.\n  moved");
    m.written = m.recorded = null;
    expect((await runScript(script, { cwd: review(), args: ["review.md", "--all"] })).out).toBe("Pinned 1 claims against review.md.\n  moved");
    m.pins = { moved: pin("old"), same: pin("kept") };
    m.written = m.recorded = null;
    expect((await runScript(script, { cwd: review(), args: ["review.md", "--all"] })).out).toBe("Pinned 0 claims against review.md.");
    expect(m.written).toBeNull();
    expect(m.recorded).toBeNull();
  });

  it("counts a protocol anchor claim as pinnable", async () => {
    const { ANCHOR_FIELDS } = await import("../../shared/omics/use-cases");
    m.claims = [claim("anchor", ANCHOR_FIELDS[0])];
    m.pins = { anchor: pin("a") };
    expect((await runScript(script, { cwd: review(), args: ["review.md", "anchor"] })).out).toContain("  anchor");
  });
});
