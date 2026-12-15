import type { AskSpec } from "@/features/watch/api/types";
import { defaultAggregate } from "@/features/watch/spec";

export function boolSpec(overrides: Partial<AskSpec> = {}): AskSpec {
  return {
    kind: "bool",
    probe: "Is there a person in this frame?",
    options: [
      { label: "A", key: "yes", description: "" },
      { label: "B", key: "no", description: "" },
      { label: "C", key: "abstain", description: "" },
    ],
    target: "person",
    cadence_hz: 2,
    context: "frame",
    aggregate: defaultAggregate("hysteresis"),
    abstain_below: 0.55,
    escalate: { on_transition: true, low_confidence_streak: 5 },
    alert: null,
    ...overrides,
  };
}
