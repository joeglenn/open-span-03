/*
 * The mock API's scripted answers: a pure function of (ask, media time), so any
 * range can be served over "REST" and the "socket" agrees with it. Each ask starts
 * with a short intro (no, then yes after 3 s: an event within seconds of adding it),
 * then follows hashed blocks. Raw answers get noise, abstentions and carried beats.
 */
import { zlibStore, toBase64 } from "@/components/video-stage/heatmap";

import type { AskBeat, AskSpec, BeatEvent, BeatLocalization, Box } from "../types";

export const BEAT_MS = 200;
export const ENGINE_HZ = 1000 / BEAT_MS;
const INTRO_NO_MS = 3_000;
const INTRO_YES_MS = 9_000;

export type ScriptAsk = {
  id: string;
  spec: AskSpec;
  createdAt: number;
  enabled: boolean;
  seed: number;
  /** From this media time on there is no usable reading: the ask's state is `unknown` (scenario `unknown`). */
  blindFromMs?: number;
};

export function seedOf(text: string): number {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

/** Deterministic 0..1 from two integers. */
export function hash01(seed: number, n: number): number {
  let x = (seed ^ Math.imul(n | 0, 0x9e3779b1)) >>> 0;
  x = Math.imul(x ^ (x >>> 16), 0x85ebca6b);
  x = Math.imul(x ^ (x >>> 13), 0xc2b2ae35);
  x ^= x >>> 16;
  return (x >>> 0) / 4294967296;
}

function answerKeys(spec: AskSpec): string[] {
  return spec.options.map((o) => o.key).filter((k) => k !== "abstain");
}

function blockMs(spec: AskSpec): number {
  return spec.kind === "count" ? 4_000 : spec.kind === "choice" ? 5_000 : 6_000;
}

/** The "true" option key at media time t (what the aggregate settles on). */
export function truthAt(ask: ScriptAsk, t: number): string {
  const keys = answerKeys(ask.spec);
  const first = keys[0] ?? "no";
  const second = keys[1] ?? first;
  const age = t - ask.createdAt;
  const yesKey = ask.spec.kind === "bool" ? "yes" : ask.spec.kind === "count" ? (keys[2] ?? second) : second;
  const noKey = ask.spec.kind === "bool" ? "no" : ask.spec.kind === "count" ? (keys[1] ?? first) : first;
  if (age < INTRO_NO_MS) return noKey;
  if (age < INTRO_YES_MS) return yesKey;
  const block = Math.floor(t / blockMs(ask.spec));
  const h = hash01(ask.seed, block);
  switch (ask.spec.kind) {
    case "bool":
    case "window":
      return h < 0.42 ? yesKey : noKey;
    case "count": {
      const max = Math.min(keys.length - 1, 4);
      return keys[Math.min(max, Math.floor(h * (max + 1)))] ?? first;
    }
    case "choice": {
      if (h < 0.45 || keys.length < 2) return first;
      const rest = keys.length - 1;
      return keys[1 + Math.min(rest - 1, Math.floor(hash01(ask.seed + 7, block) * rest))] ?? first;
    }
  }
}

export function stateOf(ask: ScriptAsk, key: string): string {
  if (ask.spec.kind === "bool") return key === "yes" ? "on" : "off";
  return key;
}

function isPresent(ask: ScriptAsk, key: string): boolean {
  if (ask.spec.kind === "count") return key !== "0";
  return !(key === "no" || key === "none");
}

/** The beat at or before t on which this ask was last evaluated (its cadence). */
export function evaluatedAt(ask: ScriptAsk, t: number): number {
  const beat = Math.floor(t / BEAT_MS);
  const cadence = Math.min(ENGINE_HZ, Math.max(0.2, ask.spec.cadence_hz));
  const e = Math.floor((beat * cadence) / ENGINE_HZ);
  return Math.ceil((e * ENGINE_HZ) / cadence) * BEAT_MS;
}

export function decisionAt(ask: ScriptAsk, t: number): AskBeat {
  const evalT = Math.max(ask.createdAt, evaluatedAt(ask, t));
  const beat = Math.floor(evalT / BEAT_MS);
  const truth = truthAt(ask, evalT);
  const noise = hash01(ask.seed + 1, beat);
  const carried = evalT !== t;
  if (ask.blindFromMs !== undefined && t >= ask.blindFromMs) {
    return { ask_id: ask.id, answer: null, confidence: 0.2, state: "unknown", carried: false, probs: {} };
  }
  if (noise < 0.035) {
    const confidence = 0.3 + 0.2 * hash01(ask.seed + 3, beat);
    return { ask_id: ask.id, answer: null, confidence, state: stateOf(ask, truthAt(ask, t)), carried, probs: {} };
  }
  const confidence = Math.min(0.99, 0.6 + 0.38 * hash01(ask.seed + 2, beat));
  return {
    ask_id: ask.id,
    answer: truth,
    confidence,
    state: stateOf(ask, truthAt(ask, t)),
    carried,
    probs: { [truth]: confidence },
  };
}

/** State changes in (fromMs, toMs]: wherever the truth differs from the beat before. */
export function eventsIn(ask: ScriptAsk, fromMs: number, toMs: number): BeatEvent[] {
  const out: BeatEvent[] = [];
  const block = blockMs(ask.spec);
  const candidates = new Set<number>([ask.createdAt + INTRO_NO_MS, ask.createdAt + INTRO_YES_MS]);
  const firstBlock = Math.ceil(Math.max(fromMs, ask.createdAt + INTRO_YES_MS) / block);
  for (let b = firstBlock; b * block <= toMs; b++) candidates.add(b * block);
  for (const t of [...candidates].sort((a, b) => a - b)) {
    if (t <= fromMs || t > toMs || t <= ask.createdAt) continue;
    const before = truthAt(ask, t - BEAT_MS);
    const now = truthAt(ask, t);
    if (before === now) continue;
    const alert = ask.spec.alert?.on === now;
    out.push({ id: `${ask.id}-${t}`, ask_id: ask.id, kind: alert ? "alert" : "state_change", to: stateOf(ask, now), t_ms: t });
  }
  return out;
}

const GRID_W = 32;
const GRID_H = 18;

export type SubjectShape = "person" | "vehicle";

const VEHICLE_WORDS = /vehicle|car|motorbike|tricycle|bus|truck|bicycle|bike/;
const PERSON_WORDS = /person|people|she|he|man|woman|child|hand|food|camera|face/;

/** What the scene draws for a target; null for fixed things (lights, the street). */
export function shapeFor(target: string | null): SubjectShape | null {
  if (!target) return null;
  if (VEHICLE_WORDS.test(target)) return "vehicle";
  if (PERSON_WORDS.test(target)) return "person";
  return null;
}

/** Where the ask's subjects are at time t, as frame fractions (shared with the scene). */
export function subjectsAt(ask: ScriptAsk, t: number): { x: number; y: number; shape: SubjectShape }[] {
  const truth = truthAt(ask, t);
  const shape = shapeFor(ask.spec.target);
  if (!shape || !isPresent(ask, truth)) return [];
  const n = ask.spec.kind === "count" ? Math.max(1, Math.min(4, Number(truth) || 1)) : 1;
  const s = (ask.seed % 1000) / 160;
  if (shape === "vehicle") {
    // Crosses the frame on the road, left to right, every 8 s.
    return [{ x: 0.08 + 0.84 * (((t + ask.seed) % 8_000) / 8_000), y: 0.8, shape }];
  }
  return Array.from({ length: n }, (_, i) => ({
    x: 0.5 + 0.34 * Math.sin(t / 4100 + s + i * 1.9),
    y: 0.6 + 0.14 * Math.sin(t / 2900 + s * 2 + i * 1.3),
    shape,
  }));
}

export function localizationAt(ask: ScriptAsk, t: number): BeatLocalization | null {
  const subjects = subjectsAt(ask, t);
  if (!subjects.length) return null;
  const grid = new Uint8Array(GRID_W * GRID_H);
  const boxes: Box[] = [];
  for (const { x, y, shape } of subjects) {
    const cy = shape === "vehicle" ? y - 0.02 : y - 0.06;
    const sx = shape === "vehicle" ? 0.55 : 1;
    const sy = shape === "vehicle" ? 1.4 : 0.6;
    for (let gy = 0; gy < GRID_H; gy++) {
      for (let gx = 0; gx < GRID_W; gx++) {
        const dx = ((gx + 0.5) / GRID_W - x) * sx;
        const dy = ((gy + 0.5) / GRID_H - cy) * sy;
        const v = Math.round(255 * Math.exp(-(dx * dx + dy * dy) / (2 * 0.06 * 0.06)));
        const i = gy * GRID_W + gx;
        grid[i] = Math.max(grid[i] ?? 0, v);
      }
    }
    const clamp = (v: number) => Math.min(1, Math.max(0, v));
    boxes.push(
      shape === "vehicle"
        ? [clamp(x - 0.09), clamp(y - 0.09), clamp(x + 0.09), clamp(y + 0.04)]
        : [clamp(x - 0.06), clamp(y - 0.24), clamp(x + 0.06), clamp(y + 0.12)],
    );
  }
  // Tracked like the detector would: a person keeps its number; each vehicle crossing is
  // a new object with a new number.
  const crossing = Math.floor((t + ask.seed) / 8_000);
  const tracks = boxes.map((box, i) => ({
    id: subjects[i]?.shape === "vehicle" ? crossing + 1 : i + 1,
    box,
    score: 0.8,
  }));
  return {
    ask_id: ask.id,
    w: GRID_W,
    h: GRID_H,
    grid: toBase64(zlibStore(grid)),
    boxes,
    tracks,
    count: ask.spec.kind === "count" ? subjects.length : null,
    source: "detector",
    t_ms: t,
  };
}
