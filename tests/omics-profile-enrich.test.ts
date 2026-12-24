import { describe, expect, it } from "vitest";
import { enrichProfiles, profileSchema, validateProfileSources } from "../lib/omics-profile";
import { recordsById } from "./helpers/records";

/** Attaching reviewed profiles to records by exact ID. Provenance records name this function as
 * the way profiles reached the store, so it is kept and held to what it did. */
const model = recordsById.get("discovery-model-alphafold-3")!;
const profile = profileSchema.parse(model.attributes.profile);
const cited = [
  ...(profile.summary_source_ids ?? []),
  ...[...profile.facts, ...profile.sections, ...profile.strengths, ...profile.limitations].flatMap((claim) => claim.source_ids),
  ...(profile.diagram?.source_ids ?? []),
];
const sources = [...new Set(cited)].map((id) => recordsById.get(id)!);
const bare = { ...model, attributes: { ...model.attributes, profile: undefined } };

describe("profile enrichment", () => {
  it("attaches a profile to the record with its exact ID and leaves the others as they were", () => {
    const [enriched, ...others] = enrichProfiles([bare, ...sources], [{ id: model.id, profile }]);
    expect(enriched.attributes.profile).toEqual(profile);
    expect(others).toEqual(sources);
  });

  it("refuses a second profile for one record, a record that is no model or benchmark, and a missing source", () => {
    expect(() => enrichProfiles([bare, ...sources], [{ id: model.id, profile }, { id: model.id, profile }])).toThrow(`Duplicate profile ${model.id}`);
    expect(() => enrichProfiles(sources, [{ id: sources[0].id, profile }])).toThrow(`Profile has no model or benchmark: ${sources[0].id}`);
    expect(() => enrichProfiles(sources, [{ id: "nowhere", profile }])).toThrow("Profile has no model or benchmark: nowhere");
    expect(() => enrichProfiles([bare], [{ id: model.id, profile }])).toThrow("Profile cites missing source");
    expect(() => enrichProfiles([bare], [{ id: model.id, profile, extra: true }])).toThrow();
  });

  it("checks the sources of a profile that has no cited summary", () => {
    const byId = new Map(sources.map((source) => [source.id, source]));
    expect(() => validateProfileSources({ ...profile, summary_source_ids: undefined }, byId)).not.toThrow();
  });
});
