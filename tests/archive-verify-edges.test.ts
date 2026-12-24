import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, expect, it } from "vitest";
import { checkManifest, shardPath, upsertRow, verifyObjects } from "../scripts/archive/manifest";
import { objectPath, putObject } from "../scripts/archive/objects";
import { manifestRowSchema, visibilityOf, type ManifestRow } from "../shared/archive/schema";

/** `archive verify` on a cache that has gone wrong: an object whose size is not the one its row
 * records, an object that no longer expands, and a manifest shard that does not parse. */
const roots: string[] = [];
afterEach(() => roots.splice(0).forEach((root) => fs.rmSync(root, { recursive: true, force: true })));
const temporaryRoot = () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "archive-verify-"));
  roots.push(root);
  return root;
};
const row = (sha256: string, bytes: number): ManifestRow =>
  manifestRowSchema.parse({
    sha256, bytes, media_type: "text/plain", layer: "exact-bytes", origin: "https://example.org/one.txt", requested_url: null,
    first_seen_at: "2026-11-17T09:00:00Z", store: "local-cache", visibility: visibilityOf("t0-public"), archive_tier: "t0-public",
    observed_licence: null, exposure: "policy", derived_from: null, derivation: null, previous_path: null, source_ids: ["source-one"],
  });

it("counts an object as corrupt when its size is not the recorded one, and as missing when it no longer expands", async () => {
  const root = temporaryRoot();
  const sound = putObject(Buffer.from("sound bytes"), root).key;
  const wrongSize = putObject(Buffer.from("eleven bytes"), root).key;
  const broken = putObject(Buffer.from("bytes that will be damaged"), root).key;
  await upsertRow(row(sound, 11), root);
  await upsertRow(row(wrongSize, 99), root);
  await upsertRow(row(broken, 26), root);
  fs.writeFileSync(objectPath(broken, root), "not a gzip stream");

  const verified = verifyObjects(root);
  expect(verified).toMatchObject({ objects: 3, verified: 1, corrupt: [wrongSize], missing: [broken], removed: [] });
});

it("reports a manifest shard that does not parse, and checks the others", async () => {
  const root = temporaryRoot();
  const key = putObject(Buffer.from("sound bytes"), root).key;
  await upsertRow(row(key, 11), root);
  const other = key[0] === "0" ? "1" : "0";
  fs.mkdirSync(path.dirname(shardPath(other, root)), { recursive: true });
  fs.writeFileSync(shardPath(other, root), "{ this is not a manifest row\n");

  const checked = checkManifest(root);
  expect(checked.rows).toBe(1);
  expect(checked.problems).toHaveLength(1);
});
