/*
 * The mock's stand-in for POST /asks/compile: the plan's heuristic step only
 * ("Is/Are/Has" -> bool, "How many" -> count, "Which/What/Where" -> choice).
 * The real compiler (backend) also asks the deep model to refine the spec.
 */
import { defaultAggregate, relabel } from "../../spec";
import type { AskOption, AskSpec } from "../types";

const STOP = new Set([
  "a", "an", "the", "any", "some", "there", "this", "that", "in", "on", "at", "of", "to", "is", "are", "was",
  "has", "have", "does", "do", "can", "will", "someone", "anyone", "somebody", "he", "she", "they", "it",
  "both", "frame", "scene", "image", "video", "stream", "right", "now", "currently", "visible",
]);

const CHOICES: Record<string, string[]> = {
  vehicle: ["none", "motorbike", "tricycle", "car", "bicycle", "bus", "truck"],
  below: ["forest", "water", "field", "road", "buildings", "clouds"],
  weather: ["clear", "cloudy", "rain", "snow", "fog"],
  color: ["red", "blue", "green", "white", "black", "other"],
  colour: ["red", "blue", "green", "white", "black", "other"],
};

const PLURALS: Record<string, string> = { people: "person", men: "man", women: "woman", children: "child", mice: "mouse" };

function singular(word: string): string {
  if (PLURALS[word]) return PLURALS[word];
  if (word.endsWith("ies")) return `${word.slice(0, -3)}y`;
  if (word.endsWith("s") && !word.endsWith("ss")) return word.slice(0, -1);
  return word;
}

function words(question: string): string[] {
  return question
    .toLowerCase()
    .replace(/[?!.,;:]/g, " ")
    .split(/\s+/)
    .filter(Boolean);
}

/** What the ask is about: the noun phrase after the verb, without filler words. */
function guessTarget(question: string): string | null {
  const w = words(question);
  const ing = w.findIndex((x) => x.endsWith("ing") && x.length > 4);
  const after = ing >= 0 ? w.slice(ing + 1) : w;
  const phrase: string[] = [];
  for (const x of after) {
    if (STOP.has(x)) {
      if (phrase.length) break;
      continue;
    }
    phrase.push(x);
  }
  if (ing < 0 && phrase.length > 1 && /(ed|open|closed|empty|full|busy)$/.test(phrase[phrase.length - 1] ?? "")) {
    phrase.pop();
  }
  return phrase.slice(0, 3).join(" ") || null;
}

function option(key: string, description = ""): AskOption {
  return { label: "A", key, description };
}

function base(question: string): Omit<AskSpec, "kind" | "options" | "aggregate" | "target" | "cadence_hz"> {
  const probe = question.trim().replace(/\?*$/, "?");
  return {
    probe: probe.length > 500 ? probe.slice(0, 500) : probe,
    context: "frame",
    abstain_below: 0.55,
    escalate: { on_transition: true, low_confidence_streak: 5 },
    alert: null,
  };
}

export function heuristicCompile(question: string): AskSpec {
  const q = question.trim();
  const lower = q.toLowerCase();
  const w = words(q);
  if (lower.startsWith("how many")) {
    const noun = w.slice(2).find((x) => !STOP.has(x));
    return {
      ...base(q),
      kind: "count",
      options: relabel(
        ["0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11_plus", "abstain"].map((k) => option(k)),
      ),
      aggregate: defaultAggregate("median"),
      target: noun ? singular(noun) : null,
      cadence_hz: 1,
    };
  }
  if (/^(which|what|where)\b/.test(lower)) {
    const key = w.find((x) => CHOICES[x]) ?? (lower.includes("below") ? "below" : undefined);
    const keys = (key ? CHOICES[key] : undefined) ?? ["none", "person", "vehicle", "animal", "other"];
    const noun = w.find((x) => CHOICES[x] && x !== "below");
    return {
      ...base(q),
      kind: "choice",
      options: relabel(keys.map((k) => option(k)).concat(option("abstain"))),
      aggregate: defaultAggregate("majority"),
      target: noun ?? null,
      cadence_hz: 1,
    };
  }
  return {
    ...base(q),
    kind: "bool",
    options: relabel([
      option("yes", "The answer is yes."),
      option("no", "The answer is no."),
      option("abstain", "The frame does not show enough to tell."),
    ]),
    aggregate: defaultAggregate("hysteresis"),
    target: guessTarget(q),
    cadence_hz: 2,
  };
}
