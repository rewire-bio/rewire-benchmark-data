export type Ordered = [string, boolean][];
export interface Fixture { generated_by: string; node: string; icu: string; unicode: string; locale_compare: Ordered; numeric: Ordered }
export const fixtureFile: string;
export const hanFile: string;
export const cases: string[];
export function format(fixture: Fixture): string;
export function build(): { fixture: Fixture; han: string };
