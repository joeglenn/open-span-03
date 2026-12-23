import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { describe, expect, it } from "vitest";

import { cameraTrouble, healthDetail, healthState, switchOn } from "@/features/monitors/health";
import { degradedWords, fallbackSentence, isLongReason, isNoteCode, reasonSentence, REASONS } from "@/features/monitors/reasonCodes";
import { LINK_CODES } from "@/features/webcams/linkAdvice";

/*
 * Every reason or note code the docs list must have a sentence in the frontend. The list is
 * parsed from the docs themselves (the repo is mounted at /src in the test container, so
 * `../docs` is next to `frontend/`): the `reason_code` and `notes` rows of docs/api.md, the
 * paragraph about `health.reason`, and the Reason column of docs/sources.md "States and
 * reasons" plus its "Coded reasons" table. A new code in those places fails this test until
 * `features/monitors/reasonCodes.ts` (or linkAdvice for page links) has a sentence for it.
 */
const docs = (name: string): string[] => readFileSync(resolve(process.cwd(), "..", "docs", name), "utf8").split("\n");

/** Words in those rows that are field names, not codes. */
const NOT_CODES = new Set(["degraded", "detail", "raw", "notes", "reason", "reason_code", "text", "running", "closed"]);

function tokens(line: string): string[] {
  return [...line.matchAll(/`([^`]+)`/g)].map((m) => m[1] ?? "").filter((t) => /^[a-z_<>]+$/.test(t) && !NOT_CODES.has(t));
}

export function documentedCodes(): string[] {
  const found = new Set<string>();
  const api = docs("api.md");
  api.forEach((line, i) => {
    if (line.startsWith("| `reason_code` |") || line.startsWith("| `notes` |")) tokens(line).forEach((t) => found.add(t));
    if (line.startsWith("`health.reason` is a short stable code")) {
      for (let j = i; (api[j] ?? "").trim() !== ""; j++) tokens(api[j] ?? "").forEach((t) => found.add(t));
    }
  });
  let inCoded = false;
  for (const line of docs("sources.md")) {
    if (line.startsWith("### ")) inCoded = line.startsWith("### Coded reasons");
    const state = /^\| `(?:degraded|failed|connecting|running)` \| ([^|]*)\|/.exec(line);
    if (state?.[1]) tokens(state[1]).forEach((t) => found.add(t));
    const coded = /^\| `([a-z_]+)` \|/.exec(line);
    if (inCoded && coded?.[1] && coded[1] !== "code") found.add(coded[1]);
  }
  return [...found].sort();
}

const hasSentence = (code: string): boolean => {
  if (code === "<stage>_restarting") return reasonSentence("prepare_restarting") !== null && reasonSentence("someother_restarting") !== null;
  return code in REASONS || LINK_CODES.has(code);
};

describe("reason codes in the docs", () => {
  const codes = documentedCodes();

  it("the parser finds the lists (not an empty pass)", () => {
    expect(codes.length).toBeGreaterThan(50);
    for (const c of ["auth_failed", "dns_timeout", "fast_endpoint_slow", "database_down", "deep_endpoint_slow", "disk_full", "feed_ended", "<stage>_restarting"]) {
      expect(codes).toContain(c);
    }
  });

  it("every documented code has a plain sentence", () => {
    const missing = codes.filter((c) => !hasSentence(c));
    expect(missing, `codes in docs/api.md or docs/sources.md with no sentence in the frontend: ${missing.join(", ")}`).toEqual([]);
  });

  it.each(["prepare_restarting", "beat_restarting", "source_restarting", "perception_restarting"])("%s: a restart of a named stage reads as one", (code) => {
    expect(reasonSentence(code)).toMatch(/restarting/);
    expect(degradedWords(code).lead).toBe("Restarting a step:");
  });
});

describe("how the new codes behave", () => {
  it("dns_timeout is the camera in trouble (retried with backoff), decided from the code", () => {
    expect(cameraTrouble("dns_timeout")).toBe(true);
    expect(healthState({ state: "degraded", reason: "dns_timeout" } as never).label).toBe("Degraded");
  });

  it("slowness and restarts are not the camera; database_down is shown whole", () => {
    for (const c of ["fast_endpoint_slow", "beat_restarting", "database_down", "disk_full", "deep_endpoint_slow"]) expect(cameraTrouble(c)).toBe(false);
    expect(isLongReason("database_down")).toBe(true);
    expect(isLongReason("fast_endpoint_slow")).toBe(false);
  });

  it("notes are quiet: still running", () => {
    expect(isNoteCode("deep_endpoint_slow")).toBe(true);
    expect(isNoteCode("disk_full")).toBe(true);
    expect(degradedWords("deep_endpoint_slow").lead).toBe("Still running:");
    expect(reasonSentence("deep_endpoint_slow")).toContain("some changes stand unconfirmed");
    expect(degradedWords("database_down").lead).toBe("Database away:");
    expect(degradedWords("fast_endpoint_slow").lead).toBe("Running slowly:");
    expect(degradedWords("beat_restarting").lead).toBe("Restarting a step:");
    expect(degradedWords("reduced").lead).toBe("Running with less:");
  });

  it("a code this build does not know shows the server's sentence, else nothing invented, and never throws", () => {
    expect(reasonSentence("a_code_a_newer_server_adds")).toBeNull();
    expect(fallbackSentence("a_code_a_newer_server_adds")).toBeNull();
    expect(healthDetail({ detail: "The server's own words.", reason: "a_code_a_newer_server_adds" })).toBe("The server's own words.");
    expect(degradedWords("a_code_a_newer_server_adds").lead).toBe("Running with less:");
    expect(isNoteCode("a_code_a_newer_server_adds")).toBe(false);
    expect(cameraTrouble("a_code_a_newer_server_adds")).toBe(false);
    expect(healthState({ state: "degraded", reason: "a_code_a_newer_server_adds" } as never).label).toBe("Running with less");
  });

  it("deep_endpoint_slow as the cause reads as a running stream with slow confirmations, not a missing part", () => {
    expect(healthState({ state: "degraded", reason: "deep_endpoint_slow" } as never).label).toBe("Running (deep model slow)");
    expect(reasonSentence("deep_endpoint_slow")).not.toMatch(/missing|not set up/);
    expect(reasonSentence("reduced")).not.toMatch(/missing/);
  });

  it("fast_endpoint_refused points to Settings > Models and is not the camera", () => {
    expect(reasonSentence("fast_endpoint_refused")).toMatch(/Settings > Models/);
    expect(cameraTrouble("fast_endpoint_refused")).toBe(false);
    expect(degradedWords("fast_endpoint_refused").lead).toBe("Model refusing requests:");
    expect(healthDetail({ detail: null, reason: "fast_endpoint_refused" })).toContain("refusing");
  });

  it("the server's own sentence wins; ours is only the fallback; the monitor's switches get none", () => {
    expect(healthDetail({ detail: "Alerts held: 3, lost: 0.", reason: "database_down" })).toBe("Alerts held: 3, lost: 0.");
    expect(healthDetail({ detail: null, reason: "fast_endpoint_slow" })).toContain("too slowly");
    expect(healthDetail({ detail: null, reason: "outside_schedule" })).toBeNull();
    expect(fallbackSentence("reduced")).toBeNull();
    expect(fallbackSentence(null)).toBeNull();
  });
});

describe("the Monitors switch", () => {
  const at = (enabled: boolean, state: string) => switchOn({ enabled, health: { state } } as never);
  it("is on for a monitor that is on, whatever its run does", () => {
    expect(at(true, "scheduled")).toBe(true);
    expect(at(true, "failed")).toBe(true);
  });
  it("is on for a stream started by hand while it runs, so one click turns it off", () => {
    expect(at(false, "running")).toBe(true);
    expect(at(false, "degraded")).toBe(true);
    expect(at(false, "starting")).toBe(true);
  });
  it("is off for a stream that is off or stopped", () => {
    expect(at(false, "off")).toBe(false);
    expect(at(false, "stopped")).toBe(false);
    expect(at(false, "failed")).toBe(false);
  });
});
