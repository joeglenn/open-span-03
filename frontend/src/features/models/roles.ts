import type { Role } from "./catalog";

export type RoleInfo = {
  role: Role;
  title: string;
  /** What the role does, in one sentence. */
  does: string;
  /** What happens without it, in plain words. */
  without: string;
  placeholder: string;
};

/** The roles in page order. */
export const ROLES: readonly RoleInfo[] = [
  {
    role: "fast",
    title: "Fast model",
    does: "Looks at each picture and answers your questions about it; every answer comes from it.",
    without: "Nothing can be watched: streams will not start until this is set.",
    placeholder: "http://192.0.2.10:8101",
  },
  {
    role: "deep",
    title: "Deep model",
    does: "Turns your questions into asks, writes memory notes, and double-checks changes.",
    without: "Questions are turned into asks by built-in rules, there are no notes, and changes are not double-checked.",
    placeholder: "http://192.0.2.10:8102",
  },
  {
    role: "embed",
    title: "Embedding model",
    does: "Lets memory search find notes by meaning instead of only by the words you typed.",
    without: "Memory search matches words only.",
    placeholder: "http://192.0.2.10:8104",
  },
  {
    role: "fast_hd",
    title: "Fast model, high detail",
    does: "A second fast server that reads at more image detail, for streams you switch to High detail.",
    without: "Streams set to High detail use the fast model and say so.",
    placeholder: "http://192.0.2.10:8105",
  },
  {
    role: "perception",
    title: "Perception service",
    does: "Draws heatmaps and boxes that show where something is. It is an optional add-on with its own guide (docs/perception.md).",
    without: "Answers still work; there are no boxes or heatmaps, and asks do not claim to locate anything.",
    placeholder: "http://192.0.2.10:8103",
  },
];
