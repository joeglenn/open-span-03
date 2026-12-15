/*
 * AskSpec rules on the client: the same checks and clamps as
 * backend/src/openspan03/domain/asks.py and aggregation.py, so the Advanced drawer
 * shows a problem next to its field before anything is sent.
 */
import type { Aggregate, AskKind, AskOption, AskSpec, HysteresisAggregate } from "./api/types";

export const MIN_CADENCE_HZ = 0.2;
export const MAX_CADENCE_HZ = 5;
export const MIN_OPTIONS = 2;
export const MAX_OPTIONS = 24;
export const OPTION_KEY = /^[a-z0-9][a-z0-9_+-]{0,39}$/;
export const DEFAULT_WINDOW_S = 30;
export const DEFAULT_EXIT_S = 4.5;
export const DEFAULT_STALE_S = 10;
export const MAX_EXIT_S = 300;
export const MAX_STALE_S = 3600;
/** The server's own defaults for the beat counts (an ask at these values has nothing edited). */
const DEFAULT_ENTER_BEATS = 1;
const DEFAULT_EXIT_BEATS = 3;
export const MAX_WINDOW_S = 600;
export const LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ";

const AGGREGATES_FOR_KIND: Record<AskKind, Aggregate["type"][]> = {
  bool: ["hysteresis"],
  choice: ["majority"],
  count: ["median"],
  window: ["hysteresis", "majority"],
};

export function aggregatesFor(kind: AskKind): Aggregate["type"][] {
  return AGGREGATES_FOR_KIND[kind];
}

/** The yes/no debounce a new ask starts with. */
export function defaultHysteresis(): HysteresisAggregate {
  return { type: "hysteresis", enter_p: 0.5, exit_p: 0.1, exit_s: DEFAULT_EXIT_S, stale_s: DEFAULT_STALE_S, sensitivity: "responsive", latch: false };
}

export function defaultAggregate(type: Aggregate["type"]): Aggregate {
  switch (type) {
    case "hysteresis":
      // docs/asks.md: enter at one reading, exit after seconds of confident no, `unknown` after
      // 10 s without a usable reading. No beat counts: they would switch the exit back to counting.
      return defaultHysteresis();
    case "majority":
      return { type, window: 5, min_votes: 3 };
    case "median":
      return { type, window: 5 };
  }
}

/** The backend's cadence clamp; undefined where the backend rejects the value. */
export function clampCadence(hz: number): number | undefined {
  if (!Number.isFinite(hz) || hz <= 0) return undefined;
  return Math.min(MAX_CADENCE_HZ, Math.max(MIN_CADENCE_HZ, hz));
}

/** Give options the letters A, B, C... in list order. */
export function relabel(options: AskOption[]): AskOption[] {
  return options.map((option, i) => ({ ...option, label: LETTERS[i] ?? "Z" }));
}

/** Field path (e.g. "options.1.key") to a message. Empty when the spec is valid. */
export type SpecErrors = Record<string, string>;

const isInt = (n: number) => Number.isInteger(n);

function validateAggregate(kind: AskKind, aggregate: Aggregate, errors: SpecErrors): void {
  if (!AGGREGATES_FOR_KIND[kind].includes(aggregate.type)) {
    errors.aggregate = `The ${aggregate.type} aggregate does not fit a ${kind} ask.`;
    return;
  }
  switch (aggregate.type) {
    case "hysteresis": {
      const { enter_p, exit_p, enter_beats, exit_beats, exit_s, stale_s } = aggregate;
      if (!(enter_p >= 0 && enter_p <= 1)) errors["aggregate.enter_p"] = "Use a value from 0 to 1.";
      if (!(exit_p >= 0 && exit_p <= 1)) errors["aggregate.exit_p"] = "Use a value from 0 to 1.";
      if (!errors["aggregate.enter_p"] && !errors["aggregate.exit_p"] && !(exit_p < enter_p)) {
        errors.aggregate = "The exit threshold must be below the enter threshold.";
      }
      if (enter_beats !== undefined && (!isInt(enter_beats) || enter_beats < 1)) errors["aggregate.enter_beats"] = "Use a whole number, at least 1.";
      if (exit_s === null || exit_s === undefined) {
        // Exit by count of readings: the beat count is the setting.
        if (exit_beats === undefined || !isInt(exit_beats) || exit_beats < 1) errors["aggregate.exit_beats"] = "Use a whole number, at least 1.";
      } else {
        if (!(exit_s > 0 && exit_s <= MAX_EXIT_S)) errors["aggregate.exit_s"] = `Use seconds above 0, up to ${String(MAX_EXIT_S)}.`;
        if (exit_beats !== undefined && (!isInt(exit_beats) || exit_beats < 1)) errors["aggregate.exit_beats"] = "Use a whole number, at least 1.";
      }
      if (stale_s !== null && stale_s !== undefined && !(stale_s > 0 && stale_s <= MAX_STALE_S)) {
        errors["aggregate.stale_s"] = `Use seconds above 0, up to ${String(MAX_STALE_S)}, or leave it empty for never.`;
      }
      break;
    }
    case "majority": {
      if (!isInt(aggregate.window) || aggregate.window < 1) {
        errors["aggregate.window"] = "Use a whole number, at least 1.";
      } else if (!isInt(aggregate.min_votes) || aggregate.min_votes < 1 || aggregate.min_votes > aggregate.window) {
        errors["aggregate.min_votes"] = `Use a whole number from 1 to ${aggregate.window}.`;
      }
      break;
    }
    case "median": {
      if (!isInt(aggregate.window) || aggregate.window < 1) errors["aggregate.window"] = "Use a whole number, at least 1.";
      break;
    }
  }
}

export function validateSpec(spec: AskSpec): SpecErrors {
  const errors: SpecErrors = {};
  const probe = spec.probe.trim();
  if (!probe) errors.probe = "Write the question the model is asked.";
  else if (probe.length > 500) errors.probe = "Use at most 500 characters.";

  if (spec.target !== null) {
    const target = spec.target.trim();
    if (!target) errors.target = "Name what it locates, or turn locating off.";
    else if (target.length > 200) errors.target = "Use at most 200 characters.";
  }

  if (!Number.isFinite(spec.cadence_hz) || spec.cadence_hz < MIN_CADENCE_HZ || spec.cadence_hz > MAX_CADENCE_HZ) {
    errors.cadence_hz = `Use ${MIN_CADENCE_HZ} to ${MAX_CADENCE_HZ} checks per second.`;
  }

  const n = spec.options.length;
  if (n < MIN_OPTIONS || n > MAX_OPTIONS) {
    errors.options = `An ask needs ${MIN_OPTIONS} to ${MAX_OPTIONS} options.`;
  }
  const seenLabels = new Set<string>();
  const seenKeys = new Set<string>();
  spec.options.forEach((option, i) => {
    if (!/^[A-Z]$/.test(option.label)) errors[`options.${i}.label`] = "Use one letter, A to Z.";
    else if (seenLabels.has(option.label)) errors[`options.${i}.label`] = "Letters must be unique.";
    seenLabels.add(option.label);
    if (!OPTION_KEY.test(option.key)) {
      errors[`options.${i}.key`] = "Use lowercase letters, digits, _ + or -, starting with a letter or digit (max 40).";
    } else if (seenKeys.has(option.key)) {
      errors[`options.${i}.key`] = "Keys must be unique.";
    }
    seenKeys.add(option.key);
    if (option.description.length > 300) errors[`options.${i}.description`] = "Use at most 300 characters.";
  });
  if (!errors.options && spec.kind === "bool" && !(seenKeys.has("yes") && seenKeys.has("no"))) {
    errors.options = "A yes/no ask needs options with the keys yes and no.";
  }

  validateAggregate(spec.kind, spec.aggregate, errors);

  if (!(spec.abstain_below >= 0 && spec.abstain_below <= 1)) errors.abstain_below = "Use a value from 0 to 1.";
  const streak = spec.escalate.low_confidence_streak;
  if (!isInt(streak) || streak < 1) errors["escalate.low_confidence_streak"] = "Use a whole number, at least 1.";

  if (spec.latch) {
    if (spec.kind !== "bool") errors.latch = "Only yes/no asks latch.";
    else if (!(spec.aggregate.type === "hysteresis" && spec.aggregate.latch)) {
      errors.latch = "A latch needs the hysteresis aggregate with Latch on.";
    }
    if (spec.latch.after && spec.latch.after === spec.latch.on) errors["latch.after"] = "Pick the other answer.";
  }
  if (spec.window_s !== undefined && spec.window_s !== null) {
    if (spec.kind !== "window") errors.window_s = "Only window asks have a window.";
    else if (!(spec.window_s > 0 && spec.window_s <= MAX_WINDOW_S)) errors.window_s = `Use more than 0 and at most ${MAX_WINDOW_S} seconds.`;
  }
  if ((spec.notes ?? "").length > 500) errors.notes = "Use at most 500 characters.";

  if (spec.alert) {
    if (!seenKeys.has(spec.alert.on)) errors["alert.on"] = "Pick one of the option keys.";
    if (!(spec.alert.min_duration_s >= 0)) errors["alert.min_duration_s"] = "Use 0 or more seconds.";
    if (!(spec.alert.cooldown_s >= 0)) errors["alert.cooldown_s"] = "Use 0 or more seconds.";
  }
  return errors;
}

/** "2x/s", "2.1x/s", or "every 4 s" below once a second. */
export function formatRate(hz: number): string {
  if (hz >= 1) return `${Number(hz.toFixed(1))}x/s`;
  if (hz <= 0) return "paused";
  return `every ${Number((1 / hz).toFixed(1))} s`;
}

function fmt(n: number): string {
  return String(Number(n.toFixed(1)));
}

function cadenceText(hz: number): string {
  return hz >= 1 ? `checks ${fmt(hz)}x/s` : `checks every ${fmt(1 / hz)} s`;
}

/**
 * The compiler's preview, the same text as backend domain.ask_rules.preview_line:
 * "Yes/No · checks 2x/s · locates 'person'". Used for specs edited in the drawer; the
 * compile response carries the server's own line.
 */
export function previewLine(spec: AskSpec, locates = true): string {
  const keys = spec.options.map((o) => o.key).filter((k) => k !== "abstain");
  let head: string;
  if (spec.kind === "count") {
    const numbers = keys.filter((k) => /^\d+$/.test(k)).map(Number).sort((a, b) => a - b);
    head = numbers.length ? `Count ${numbers[0] ?? 0}-${numbers[numbers.length - 1] ?? 0}` : "Count";
  } else if (keys.every((k) => k === "yes" || k === "no")) {
    head = "Yes/No";
  } else {
    head = `One of ${keys.length}`;
  }
  if (spec.latch) head += ", latched";
  if (spec.kind === "window" && spec.window_s) head += ` over a ${fmt(spec.window_s)} s window`;
  const parts = [head, cadenceText(spec.cadence_hz)];
  if (spec.target && locates) parts.push(`locates '${spec.target}'`);
  return parts.join(" · ");
}

/** Keep a spec consistent when its kind changes: matching aggregate and options. */
export function withKind(spec: AskSpec, kind: AskKind): AskSpec {
  const aggregate: Aggregate = aggregatesFor(kind).includes(spec.aggregate.type)
    ? spec.aggregate
    : defaultAggregate(aggregatesFor(kind)[0] ?? "hysteresis");
  let options = spec.options;
  if (kind === "bool" && !(options.some((o) => o.key === "yes") && options.some((o) => o.key === "no"))) {
    options = relabel([
      { label: "A", key: "yes", description: "" },
      { label: "B", key: "no", description: "" },
      { label: "C", key: "abstain", description: "The frame does not show enough to tell." },
    ]);
  }
  const alert = spec.alert && options.some((o) => o.key === spec.alert?.on) ? spec.alert : null;
  const next: AskSpec = { ...spec, kind, aggregate, options, alert };
  if (kind !== "bool") delete next.latch;
  if (kind === "window") next.window_s = spec.window_s ?? DEFAULT_WINDOW_S;
  else delete next.window_s;
  return next;
}

/** A yes/no ask that exits by count of readings (an ask edited before `exit_s` existed). */
export function exitsByCount(aggregate: Aggregate): boolean {
  return aggregate.type === "hysteresis" && (aggregate.exit_s === null || aggregate.exit_s === undefined);
}

/** Beat counts that differ from the server's defaults: the user's own numbers. */
export function hasEditedBeats(aggregate: Aggregate): boolean {
  if (aggregate.type !== "hysteresis") return false;
  return (
    (aggregate.enter_beats !== undefined && aggregate.enter_beats !== DEFAULT_ENTER_BEATS) ||
    (aggregate.exit_beats !== undefined && aggregate.exit_beats !== DEFAULT_EXIT_BEATS)
  );
}

/**
 * What goes to the server: a yes/no ask that exits by seconds does not send `enter_beats`
 * and `exit_beats` unless they were edited (the stored values stay as they are). An ask
 * that exits by count keeps both: they are its setting.
 */
export function forSave(spec: AskSpec): AskSpec {
  const aggregate = spec.aggregate;
  if (aggregate.type !== "hysteresis" || exitsByCount(aggregate) || hasEditedBeats(aggregate)) return spec;
  const rest: HysteresisAggregate = { ...aggregate };
  delete rest.enter_beats;
  delete rest.exit_beats;
  return { ...spec, aggregate: rest };
}
