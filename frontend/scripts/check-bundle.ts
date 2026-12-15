/*
 * Fails a production build that still contains the mock Watch API (review finding M7:
 * `?mock=` must not be able to show invented answers inside the real app).
 *
 *   node scripts/check-bundle.ts [dist]          (run by `pnpm build`)
 *   node scripts/check-bundle.ts --expect-mock dist   (sanity check of a `build:mock` output)
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

import { findMockMarkers } from "./mock-markers.ts";

function files(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) =>
    entry.isDirectory() ? files(join(dir, entry.name)) : /\.(js|mjs|html)$/.test(entry.name) ? [join(dir, entry.name)] : [],
  );
}

const args = process.argv.slice(2);
const expectMock = args.includes("--expect-mock");
const dir = args.find((a) => !a.startsWith("--")) ?? "dist";
const found = new Map<string, string[]>();
const all = files(dir);
for (const file of all) {
  const names = findMockMarkers(readFileSync(file, "utf8"));
  if (names.length) found.set(file, names);
}

if (all.length === 0) {
  console.error(`check-bundle: no .js or .html files under ${dir}`);
  process.exit(1);
}
if (expectMock) {
  const ok = found.size > 0;
  console.log(`check-bundle: ${dir}: mock ${ok ? "present, as expected" : "MISSING from a mock build"}`);
  process.exit(ok ? 0 : 1);
}
for (const [file, names] of found) console.error(`check-bundle: ${file} contains ${names.join(", ")}`);
console.log(`check-bundle: ${String(all.length)} files under ${dir}, mock ${found.size ? "FOUND" : "absent"}`);
process.exit(found.size ? 1 : 0);
