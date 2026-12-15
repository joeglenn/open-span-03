import data from "./catalog.json";

/** A role the app needs a model for. */
export type Role = "fast" | "deep" | "embed" | "fast_hd" | "perception";

export type Reading = { asks: number; readingsPerSecond: number };
export type Cell = { label: string; percent: number };
export type Measured = {
  speed: { hardware: string; readings: Reading[] | null } | null;
  accuracy: { hardware: string; cells: Cell[] } | null;
  memory?: { hardware: string };
};
export type Suggestion = {
  id: string;
  name: string;
  tag: string;
  summary: string;
  quant: string;
  imageTokens: number | null;
  sizeGb: number;
  licence: string;
  pageUrl: string;
  files: { name: string; from: string; url: string }[];
  measured: Measured;
  serve: { args: string[]; notes: string[] };
};
export type Catalog = {
  version: number;
  note: string;
  llamaCppTested: string;
  suggestions: Record<Role, Suggestion[]>;
};

/** The suggested models, shipped as data (catalog.json); docs/models.md has the same figures. */
export const CATALOG = data as Catalog;

export function suggestionsFor(role: Role): Suggestion[] {
  return CATALOG.suggestions[role];
}

/** The `llama-server` command line as text to copy: one argument group per line. */
export function serveCommand(args: readonly string[]): string {
  const groups: string[] = [];
  for (let i = 0; i < args.length; i += 1) {
    const arg = args[i] ?? "";
    const next = args[i + 1];
    if (arg.startsWith("-") && next !== undefined && !next.startsWith("-")) {
      groups.push(`${arg} ${next}`);
      i += 1;
    } else {
      groups.push(arg);
    }
  }
  return ["llama-server", ...groups].join(" \\\n  ");
}
