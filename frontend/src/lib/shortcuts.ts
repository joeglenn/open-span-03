/*
 * The keyboard shortcuts that exist, in one table. The handlers (Watch view, decision
 * ribbon, app shell) find their command with `matchShortcut` and the help dialog lists
 * this same table, so the list cannot drift from what the keys do.
 */

export type Scope = "global" | "watch" | "ribbon";

export type ShortcutId =
  | "help"
  | "play-pause"
  | "seek-back"
  | "seek-forward"
  | "zoom-out"
  | "zoom-in"
  | "toggle-ask"
  | "ribbon-back"
  | "ribbon-forward"
  | "ribbon-back-big"
  | "ribbon-forward-big"
  | "ribbon-start"
  | "ribbon-live";

export type Binding = {
  /** `KeyboardEvent.key` values; letters match either case. */
  key?: readonly string[];
  /** `KeyboardEvent.code` (layout independent), for keys that print different characters. */
  code?: RegExp;
  /** true: Shift is needed; false: Shift must not be held; undefined: either. */
  shift?: boolean;
  /** How the key is written in the help. */
  label: string;
};

export type Shortcut = {
  id: ShortcutId;
  scope: Scope;
  description: string;
  bindings: readonly Binding[];
};

export const SHORTCUTS: readonly Shortcut[] = [
  { id: "help", scope: "global", description: "Show this list", bindings: [{ key: ["?"], label: "?" }] },
  {
    id: "play-pause",
    scope: "watch",
    description: "Play or pause (a live stream stops following)",
    bindings: [{ key: [" "], label: "Space" }, { key: ["k"], label: "K" }],
  },
  { id: "seek-back", scope: "watch", description: "Back 5 seconds", bindings: [{ key: ["j"], label: "J" }] },
  { id: "seek-forward", scope: "watch", description: "Forward 5 seconds", bindings: [{ key: ["l"], label: "L" }] },
  { id: "zoom-out", scope: "watch", description: "Zoom the ribbon out", bindings: [{ key: ["["], label: "[" }] },
  { id: "zoom-in", scope: "watch", description: "Zoom the ribbon in", bindings: [{ key: ["]"], label: "]" }] },
  {
    id: "toggle-ask",
    scope: "watch",
    description: "Turn ask 1 to 9 on or off (it restarts the run, so it needs Shift)",
    bindings: [{ code: /^Digit[1-9]$/, shift: true, label: "Shift + 1 … 9" }],
  },
  { id: "ribbon-back", scope: "ribbon", description: "Back 1 second", bindings: [{ key: ["ArrowLeft"], shift: false, label: "←" }] },
  { id: "ribbon-forward", scope: "ribbon", description: "Forward 1 second", bindings: [{ key: ["ArrowRight"], shift: false, label: "→" }] },
  { id: "ribbon-back-big", scope: "ribbon", description: "Back 10 seconds", bindings: [{ key: ["ArrowLeft"], shift: true, label: "Shift + ←" }] },
  { id: "ribbon-forward-big", scope: "ribbon", description: "Forward 10 seconds", bindings: [{ key: ["ArrowRight"], shift: true, label: "Shift + →" }] },
  { id: "ribbon-start", scope: "ribbon", description: "Jump to the start of the shown range", bindings: [{ key: ["Home"], label: "Home" }] },
  { id: "ribbon-live", scope: "ribbon", description: "Jump to the newest moment (Live)", bindings: [{ key: ["End"], label: "End" }] },
];

export const SCOPE_TITLE: Record<Scope, { title: string; note: string }> = {
  global: { title: "Anywhere", note: "Not while you are typing in a field." },
  watch: { title: "Watch view", note: "On the Live page, when no field or dialog has the focus." },
  ribbon: { title: "Decision ribbon", note: "Move the focus onto the ribbon first (Tab)." },
};

export type KeyInput = { key: string; code?: string; ctrl: boolean; meta: boolean; alt: boolean; shift?: boolean };

function bindingMatches(binding: Binding, input: KeyInput): boolean {
  if (binding.shift !== undefined && Boolean(input.shift) !== binding.shift) return false;
  if (binding.code?.test(input.code ?? "")) return true;
  const key = input.key.length === 1 ? input.key.toLowerCase() : input.key;
  return binding.key?.some((k) => (k.length === 1 ? k.toLowerCase() : k) === key) ?? false;
}

/**
 * The shortcut of `scope` that a key press triggers. Ctrl, Meta and Alt combinations
 * belong to the browser and the system: never matched. `digit` is 1-9 for a digit key.
 */
export function matchShortcut(scope: Scope, input: KeyInput): { shortcut: Shortcut; digit: number | null } | null {
  if (input.ctrl || input.meta || input.alt) return null;
  for (const shortcut of SHORTCUTS) {
    if (shortcut.scope !== scope) continue;
    if (shortcut.bindings.some((b) => bindingMatches(b, input))) {
      const digit = /^Digit([1-9])$/.exec(input.code ?? "");
      return { shortcut, digit: digit ? Number(digit[1]) : null };
    }
  }
  return null;
}

/**
 * Keys that belong to the focused element: anything typed into a field, a menu or a
 * dialog, and space on a control (it presses buttons and ticks boxes).
 */
export function ownsKey(target: EventTarget | null, key: string): boolean {
  if (!(target instanceof Element)) return false;
  if (target.closest("[role='dialog'], [role='alertdialog'], [role='menu'], [role='listbox'], dialog")) return true;
  const field = target.closest("input, textarea, select, [contenteditable='true'], [contenteditable='']");
  if (field) {
    const type = field instanceof HTMLInputElement ? field.type : "";
    return !["checkbox", "radio", "range", "button"].includes(type) || key === " ";
  }
  return key === " " && Boolean(target.closest("button, a[href], summary"));
}
