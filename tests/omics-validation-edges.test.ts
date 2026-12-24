import { describe, expect, it } from "vitest";
import { sourceUrl, validateSnapshot } from "../shared/omics/validation";

/** The address rule for a source, and a snapshot whose records cannot be brought to the
 * current shapes. */
describe("a source URL", () => {
  it.each([
    "ftp://example.org/paper.pdf",
    "https://user:secret@example.org/paper",
    "https://user@example.org/paper",
    "http://127.0.0.1/paper",
    "http://[::1]/paper",
    "http://localhost/paper",
    "http://intranet/paper",
    "https://files.internal/paper",
    "https://printer.local/paper",
    "https://app.localhost/paper",
  ])("refuses %s", (address) => {
    const parsed = sourceUrl.safeParse(address);
    expect(parsed.success).toBe(false);
    expect(parsed.error!.issues[0].message).toBe("Use a public HTTP(S) source URL without credentials.");
  });

  it("accepts a public address", () => {
    expect(sourceUrl.parse("https://doi.org/10.1000/example")).toBe("https://doi.org/10.1000/example");
  });
});

describe("a snapshot with malformed records", () => {
  it("is refused by the schema, not by the step that brings records to the current shapes", () => {
    const attempt = () => validateSnapshot({ schema_version: "1.1", release_id: "r", released_at: "2026-12-24T00:00:00Z", coverage: {}, records: [null, 7] });
    expect(attempt).toThrow();
    expect(attempt).not.toThrow(TypeError);
  });
});
