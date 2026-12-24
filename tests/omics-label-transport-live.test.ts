import { describe, expect, it, vi } from "vitest";

const made = vi.hoisted(() => ({ options: [] as Record<string, unknown>[], sent: [] as Record<string, unknown>[] }));
vi.mock("@anthropic-ai/sdk", () => ({
  default: class {
    constructor(options: Record<string, unknown>) {
      made.options.push(options);
    }
    messages = {
      create: async (body: Record<string, unknown>) => {
        made.sent.push(body);
        return { content: [{ type: "text", text: "the answer" }] };
      },
    };
  },
}));

import { KEY_VARIABLE, liveTransport, recordedTransport, requestDigest, type LabelRequest } from "../shared/omics/extract/label/transport";

const request: LabelRequest = { model: "m", effort: "low", max_tokens: 10, system: "s", question: "q", schema: {} };

/** The live transport with the client package standing in, and a recording that holds a whole
 * reply rather than its text. */
describe("the label transport", () => {
  it("makes its own client from the key, and fills in what the reply leaves out", async () => {
    const answer = await liveTransport({ env: { [KEY_VARIABLE]: "a-key" } })(request);
    expect(made.options).toEqual([{ apiKey: "a-key", maxRetries: 3, timeout: 300000 }]);
    expect(made.sent[0]).toMatchObject({ model: "m", max_tokens: 10 });
    expect(answer).toEqual({ text: "the answer", model: "m", input_tokens: null, output_tokens: null });
  });

  it("says the client package is missing when it cannot be loaded", async () => {
    vi.resetModules();
    vi.doMock("@anthropic-ai/sdk", () => {
      throw new Error("no such package");
    });
    const fresh = await import("../shared/omics/extract/label/transport");
    await expect(fresh.liveTransport({ env: { [KEY_VARIABLE]: "a-key" } })(request)).rejects.toThrow(
      "The label stage needs the @anthropic-ai/sdk package, which is not installed here: ",
    );
    vi.doUnmock("@anthropic-ai/sdk");
  });

  it("refuses a key that is only spaces", async () => {
    await expect(liveTransport({ env: { [KEY_VARIABLE]: "  " } })(request)).rejects.toThrow(`${KEY_VARIABLE} is not set`);
  });

  it("gives back a recorded reply that carries its own model and token counts", async () => {
    const held = { text: "recorded", model: "another-model", input_tokens: 7, output_tokens: 2 };
    expect(await recordedTransport({ [requestDigest(request)]: held })(request)).toBe(held);
  });
});
