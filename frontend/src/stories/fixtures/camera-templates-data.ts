/**
 * Sample camera templates for the stories and the component tests: the four built-in ones (in
 * short: the real asks live in the backend, services/camera_templates.py) and one of the user's own.
 */
import type { CameraTemplate } from "@/lib/api/types";

const NOTE = { type: "hysteresis", enter_p: 0.5, exit_p: 0.1, enter_beats: 1, exit_beats: 3, latch: false, exit_s: 4.5, stale_s: 10, sensitivity: "responsive" };
const ESC = { on_transition: true, low_confidence_streak: 5 };
const YES_NO = [
  { label: "A", key: "yes", description: "Yes." },
  { label: "B", key: "no", description: "No." },
  { label: "C", key: "abstain", description: "The frame does not show enough to tell." },
];

function bool(question: string, target: string | null, alert = false, hz = 1) {
  return {
    question,
    preview: `Yes/No · checks ${String(hz)}x/s${target ? ` · locates '${target}'` : ""}`,
    suggests_alert: alert,
    spec: {
      kind: "bool",
      probe: question,
      options: YES_NO,
      target,
      cadence_hz: hz,
      context: "frame",
      aggregate: NOTE,
      abstain_below: 0.55,
      escalate: ESC,
      alert: alert ? { on: "yes", min_duration_s: 2, cooldown_s: 120 } : null,
    },
  };
}

function count(question: string, target: string) {
  const options = [...Array.from({ length: 11 }, (_, n) => ({ label: "ABCDEFGHIJK"[n] ?? "Z", key: String(n), description: `${String(n)}.` })), { label: "L", key: "abstain", description: "The frame does not show enough to tell." }];
  return {
    question,
    preview: `Count 0-10 · checks 1x/s · locates '${target}'`,
    suggests_alert: false,
    spec: { kind: "count", probe: question, options, target, cadence_hz: 1, context: "frame", aggregate: { type: "median", window: 5 }, abstain_below: 0.55, escalate: ESC, alert: null },
  };
}

export const SAMPLE_CAMERA_TEMPLATES = [
  {
    id: "front-door",
    name: "Front door / entrance",
    description: "A camera looking at a door, porch or entrance hall from a short distance.",
    builtin: true,
    created_at: null,
    updated_at: null,
    asks: [bool("Is a person at the door?", "person", true, 2), count("How many people are in view?", "person"), bool("Is a package on the ground near the door?", "package")],
  },
  {
    id: "driveway",
    name: "Driveway / parking",
    description:
      "A camera over a driveway, a parking space or a small car park. These questions count every vehicle in the camera's view, including a street or car park in the background, so they suit a camera that sees only your own driveway.",
    builtin: true,
    created_at: null,
    updated_at: null,
    asks: [bool("Is a car in the driveway?", "car"), count("How many vehicles are in view?", "vehicle"), bool("Is a person in view?", "person", true, 2)],
  },
  {
    id: "yard",
    name: "Yard / wildlife feeder",
    description: "A camera looking at a garden, a yard or a bird and wildlife feeder.",
    builtin: true,
    created_at: null,
    updated_at: null,
    asks: [bool("Is an animal in view?", "animal"), count("How many animals are in view?", "animal"), bool("Is a person in view?", "person")],
  },
  {
    id: "shop-office",
    name: "Shop or office interior",
    description: "A camera inside a shop, a waiting room or an office, looking along the room.",
    builtin: true,
    created_at: null,
    updated_at: null,
    asks: [count("How many people are in view?", "person"), bool("Is anyone at the counter or desk?", "person"), bool("Is anyone in the room?", "person", true, 2), bool("Is someone waiting at the counter?", "person")],
  },
  {
    id: "u1",
    name: "Back garden",
    description: "The lawn and the shed.",
    builtin: false,
    created_at: "2026-12-10T09:00:00Z",
    updated_at: "2026-12-10T09:00:00Z",
    asks: [bool("Is the shed door open?", null), bool("Is a cat on the lawn?", "cat")],
  },
] as unknown as CameraTemplate[];
