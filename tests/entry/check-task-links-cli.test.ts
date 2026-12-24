import fs from "node:fs";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { baselineFile, storeProtocols } from "../../scripts/omics/check-task-links";
import { folderWith, runScript } from "../helpers/run-script";

/** The task-link ratchet as a command, on a store of four protocols written here. */
const made: string[] = [];
afterEach(() => {
  for (const dir of made.splice(0)) fs.rmSync(dir, { recursive: true, force: true });
});
const protocol = (id: string, extra: Record<string, unknown> = {}) => JSON.stringify({ id, kind: "protocol", links: [], attributes: {}, ...extra });
function store(baseline: string[] | null): string {
  const root = folderWith({
    "data/entities/protocols.jsonl": [
      protocol("protocol-linked", { links: [{ relation: "evaluates_task", target_id: "task-a" }] }),
      protocol("protocol-exempt", { attributes: { task_link_exemption: "One table of one paper." } }),
      protocol("protocol-old"),
      JSON.stringify({ id: "task-a", kind: "task" }),
    ].join("\n") + "\n",
    "data/entities/protocols-2.jsonl": `${protocol("protocol-new")}\n`,
    "data/entities/models.jsonl": `${JSON.stringify({ id: "model-a", kind: "model" })}\n`,
    ...(baseline ? { [baselineFile]: JSON.stringify({ protocols: baseline }) } : {}),
  });
  made.push(root);
  return root;
}
const run = (root: string, args: string[] = []) => runScript("scripts/omics/check-task-links.ts", { cwd: root, args });
const listed = (root: string) => JSON.parse(fs.readFileSync(path.join(root, baselineFile), "utf8"));

describe("the task-link check", () => {
  it("reads the protocols of every protocols file and nothing else", () => {
    expect(storeProtocols(store(null)).map((p) => p.id)).toEqual(["protocol-new", "protocol-linked", "protocol-exempt", "protocol-old"]);
  });

  it("passes when the list holds exactly the unlinked protocols", async () => {
    const passed = await run(store(["protocol-new", "protocol-old"]));
    expect(passed.out).toBe("4 protocols checked; 2 still have no task link.");
    expect(passed.code).toBeNull();
  });

  it("fails on an unlinked protocol outside the list and on a listed one that is now linked", async () => {
    const failed = await run(store(["protocol-old", "protocol-linked"]));
    expect(failed.code).toBe(1);
    expect(failed.err.split("\n")).toEqual([
      "protocol-new has no evaluates_task, part_of or parent link; add one, or a task_link_exemption saying why",
      `protocol-linked is in ${baselineFile} but is now linked, exempt or gone; remove it (npm run check:task-links -- --write)`,
    ]);
  });

  it("--write shrinks the list, starts one where there is none, and refuses to grow it", async () => {
    const shrinking = store(["protocol-new", "protocol-old", "protocol-linked"]);
    expect((await run(shrinking, ["--write"])).out).toBe(`Wrote 2 unlinked protocols to ${baselineFile}.`);
    expect(listed(shrinking).protocols).toEqual(["protocol-new", "protocol-old"]);
    expect(listed(shrinking).note).toContain("issue #208");

    const fresh = store(null);
    fs.mkdirSync(path.join(fresh, path.dirname(baselineFile)), { recursive: true });
    expect((await run(fresh, ["--write"])).code).toBeNull();
    expect(listed(fresh).protocols).toEqual(["protocol-new", "protocol-old"]);

    const growing = store(["protocol-old"]);
    const refused = await run(growing, ["--write"]);
    expect(refused.code).toBe(1);
    expect(refused.err).toBe("Refusing to grow the list; link these instead:\n  protocol-new");
    expect(listed(growing).protocols).toEqual(["protocol-old"]);
  });
});
