import { describe, expect, it } from "vitest";

import { answerView } from "@/features/watch/answers";
import {
  aggregatesFor,
  clampCadence,
  defaultAggregate,
  formatRate,
  previewLine,
  relabel,
  validateSpec,
} from "@/features/watch/spec";

import { boolSpec } from "./fixtures";

describe("validateSpec mirrors the backend rules", () => {
  it("accepts a good spec", () => {
    expect(validateSpec(boolSpec())).toEqual({});
  });

  it("checks cadence bounds 0.2-5 Hz", () => {
    expect(validateSpec(boolSpec({ cadence_hz: 0.1 })).cadence_hz).toMatch(/0\.2 to 5/);
    expect(validateSpec(boolSpec({ cadence_hz: 5.5 })).cadence_hz).toMatch(/0\.2 to 5/);
    expect(validateSpec(boolSpec({ cadence_hz: Number.NaN })).cadence_hz).toBeDefined();
    expect(validateSpec(boolSpec({ cadence_hz: 0.2 })).cadence_hz).toBeUndefined();
    expect(validateSpec(boolSpec({ cadence_hz: 5 })).cadence_hz).toBeUndefined();
  });

  it("needs 2 to 24 options", () => {
    const one = boolSpec({ options: [{ label: "A", key: "yes", description: "" }] });
    expect(validateSpec(one).options).toMatch(/2 to 24/);
    const many = Array.from({ length: 25 }, (_, i) => ({ label: "A", key: `k${i}`, description: "" }));
    expect(validateSpec(boolSpec({ kind: "choice", options: many, aggregate: defaultAggregate("majority") })).options).toMatch(
      /2 to 24/,
    );
  });

  it("checks option keys, labels and uniqueness", () => {
    const spec = boolSpec({
      options: [
        { label: "A", key: "yes", description: "" },
        { label: "A", key: "No way", description: "" },
        { label: "c", key: "yes", description: "x".repeat(301) },
      ],
    });
    const errors = validateSpec(spec);
    expect(errors["options.1.key"]).toMatch(/lowercase/);
    expect(errors["options.1.label"]).toMatch(/unique/);
    expect(errors["options.2.label"]).toMatch(/A to Z/);
    expect(errors["options.2.key"]).toMatch(/unique/);
    expect(errors["options.2.description"]).toMatch(/300/);
  });

  it("needs yes and no keys for bool asks", () => {
    const spec = boolSpec({
      options: [
        { label: "A", key: "on", description: "" },
        { label: "B", key: "off", description: "" },
      ],
    });
    expect(validateSpec(spec).options).toMatch(/yes.*no/);
  });

  it("checks the aggregate fits the kind and is consistent", () => {
    expect(validateSpec(boolSpec({ aggregate: defaultAggregate("median") })).aggregate).toMatch(/does not fit/);
    const bad = { ...defaultAggregate("hysteresis"), enter_p: 0.3, exit_p: 0.4 };
    expect(validateSpec(boolSpec({ aggregate: bad })).aggregate).toMatch(/exit/);
    const beats = { ...defaultAggregate("hysteresis"), enter_beats: 0 };
    expect(validateSpec(boolSpec({ aggregate: beats }))["aggregate.enter_beats"]).toMatch(/at least 1/);
    const majority = { type: "majority" as const, window: 3, min_votes: 4 };
    const choice = boolSpec({
      kind: "choice",
      aggregate: majority,
      options: [
        { label: "A", key: "car", description: "" },
        { label: "B", key: "bus", description: "" },
      ],
    });
    expect(validateSpec(choice)["aggregate.min_votes"]).toMatch(/1 to 3/);
    expect(aggregatesFor("window")).toEqual(["hysteresis", "majority"]);
  });

  it("checks latch, window and notes like the backend", () => {
    const hysteresis = defaultAggregate("hysteresis");
    expect(validateSpec(boolSpec({ latch: { on: "yes" } })).latch).toMatch(/Latch on/);
    const latched = { ...hysteresis, latch: true } as typeof hysteresis;
    expect(validateSpec(boolSpec({ latch: { on: "yes", after: "yes" }, aggregate: latched }))["latch.after"]).toBeDefined();
    expect(validateSpec(boolSpec({ latch: { on: "no", after: "yes" }, aggregate: latched }))).toEqual({});
    expect(validateSpec(boolSpec({ window_s: 30 })).window_s).toMatch(/Only window/);
    expect(validateSpec(boolSpec({ kind: "window", window_s: 700 })).window_s).toMatch(/600/);
    expect(validateSpec(boolSpec({ notes: "x".repeat(501) })).notes).toBeDefined();
  });

  it("checks probe, target, abstain, escalation and alert", () => {
    const errors = validateSpec(
      boolSpec({
        probe: " ",
        target: "",
        abstain_below: 1.2,
        escalate: { on_transition: true, low_confidence_streak: 0 },
        alert: { on: "maybe", min_duration_s: -1, cooldown_s: -2 },
      }),
    );
    expect(Object.keys(errors).sort()).toEqual(
      [
        "abstain_below",
        "alert.cooldown_s",
        "alert.min_duration_s",
        "alert.on",
        "escalate.low_confidence_streak",
        "probe",
        "target",
      ].sort(),
    );
  });

  it("clamps cadence like the backend", () => {
    expect(clampCadence(9)).toBe(5);
    expect(clampCadence(0.05)).toBe(0.2);
    expect(clampCadence(2)).toBe(2);
    expect(clampCadence(-1)).toBeUndefined();
    expect(clampCadence(Number.POSITIVE_INFINITY)).toBeUndefined();
  });

  it("relabels options A, B, C in order", () => {
    const options = relabel([
      { label: "X", key: "a", description: "" },
      { label: "Y", key: "b", description: "" },
    ]);
    expect(options.map((o) => o.label)).toEqual(["A", "B"]);
  });
});

describe("previewLine", () => {
  it("says what the ask does in one line", () => {
    expect(previewLine(boolSpec())).toBe("Yes/No · checks 2x/s · locates 'person'");
    expect(previewLine(boolSpec({ target: null, cadence_hz: 0.5 }))).toBe("Yes/No · checks every 2 s");
    const count = boolSpec({
      kind: "count",
      aggregate: defaultAggregate("median"),
      target: "animal",
      cadence_hz: 1,
      options: ["0", "1", "2"].map((key, i) => ({ label: "ABC"[i] ?? "A", key, description: "" })),
    });
    expect(previewLine(count)).toBe("Count 0-2 · checks 1x/s · locates 'animal'");
    const choice = boolSpec({
      kind: "choice",
      aggregate: defaultAggregate("majority"),
      target: "vehicle",
      options: ["none", "motorbike", "tricycle", "car", "bus"].map((key, i) => ({
        label: "ABCDE"[i] ?? "A",
        key,
        description: "",
      })),
    });
    expect(previewLine(choice)).toBe("One of 5 · checks 2x/s · locates 'vehicle'");
    const latched = boolSpec({ latch: { on: "yes" }, aggregate: { ...defaultAggregate("hysteresis"), latch: true } as never });
    expect(previewLine(latched)).toBe("Yes/No, latched · checks 2x/s · locates 'person'");
    const window = boolSpec({ kind: "window", window_s: 30, cadence_hz: 0.2, target: null });
    expect(previewLine(window)).toBe("Yes/No over a 30 s window · checks every 5 s");
  });

  it("formats rates", () => {
    expect(formatRate(2.1)).toBe("2.1x/s");
    expect(formatRate(5)).toBe("5x/s");
    expect(formatRate(0.25)).toBe("every 4 s");
  });
});

describe("answerView", () => {
  it("never relies on colour alone: every tone has words", () => {
    const spec = boolSpec();
    expect(answerView(spec, "yes")).toEqual({ tone: "yes", text: "Yes" });
    expect(answerView(spec, "no")).toEqual({ tone: "no", text: "No" });
    expect(answerView(spec, null)).toEqual({ tone: "unsure", text: "Unsure" });
    expect(answerView(spec, "abstain")).toEqual({ tone: "unsure", text: "Unsure" });
    const alert = boolSpec({ alert: { on: "yes", min_duration_s: 2, cooldown_s: 60 } });
    expect(answerView(alert, "yes")).toEqual({ tone: "alert", text: "Yes" });
  });

  it("shows values for counts and categories", () => {
    const count = boolSpec({ kind: "count", aggregate: defaultAggregate("median") });
    expect(answerView(count, "2")).toEqual({ tone: "yes", text: "2" });
    expect(answerView(count, "11_plus")).toEqual({ tone: "yes", text: "11+" });
    expect(answerView(count, "waiting")).toEqual({ tone: "unsure", text: "Waiting" });
    expect(answerView(count, "0")).toEqual({ tone: "no", text: "0" });
    const choice = boolSpec({ kind: "choice", aggregate: defaultAggregate("majority") });
    expect(answerView(choice, "none")).toEqual({ tone: "no", text: "None" });
    expect(answerView(choice, "street_light")).toEqual({ tone: "yes", text: "Street light" });
  });
});
