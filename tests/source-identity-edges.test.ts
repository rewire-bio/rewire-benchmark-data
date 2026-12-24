import { describe, expect, it } from "vitest";
import { validateSourceIdentity } from "../shared/omics/source-identity";

/** The identity check on records the store does not hold: a label with no identity, and an
 * unresolved identity that names a method all the same. */
describe("a record's source identity", () => {
  const identity = (over: Record<string, unknown> = {}) => ({
    status: "unresolved",
    label_form: "author_surname",
    display_name: "Method of Smith (unresolved)",
    identity: null,
    configuration: null,
    basis: "The paper names the method only by its author.",
    source_ids: ["source-1"],
    source_locator: "Table 1",
    known_details: [],
    unknown: [{ label: "Method", note: "The paper does not say which method this is." }],
    original_name: "Smith",
    original_description: "",
    review: { method: "automated_source_review", date: "2026-12-24", note: "Read against the table." },
    ...over,
  });
  const record = (attributes: Record<string, unknown>, name = "Method of Smith (unresolved)") => ({ id: "method-1", kind: "method", name, links: [], attributes });
  const records = new Map([["source-1", { id: "source-1", kind: "source", name: "Paper", links: [], attributes: {} }]]);
  const check = (subject: ReturnType<typeof record>) => () => validateSourceIdentity(subject as never, records as never);

  it("accepts an unresolved identity that keeps the printed label and names no method", () => {
    expect(check(record({ source_label: "Smith", source_identity: identity() }))).not.toThrow();
  });

  it("refuses a label with no identity, and an identity with no label", () => {
    expect(check(record({ source_label: "Smith" }))).toThrow("Invalid source identity on method-1: label and identity must appear together");
    expect(check(record({ source_identity: identity() }))).toThrow("label and identity must appear together");
  });

  it("refuses an unresolved identity that names a method, or whose name drops the printed label", () => {
    const message = "an unresolved identity must retain the source label and name no method";
    expect(check(record({ source_label: "Smith", source_identity: identity({ identity: "Ridge regression" }) }))).toThrow(message);
    const renamed = identity({ display_name: "An unnamed method" });
    expect(check(record({ source_label: "Smith", source_identity: renamed }, "An unnamed method"))).toThrow(message);
  });

  it("refuses a resolved identity with no method name", () => {
    expect(check(record({ source_label: "Smith", source_identity: identity({ status: "resolved" }) }))).toThrow("a resolved identity needs a method name");
  });
});
