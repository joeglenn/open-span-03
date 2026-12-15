/** Monitor schedules (docs/operations.md): `always`, or daily windows in an IANA time zone. */
import type { MonitorSchedule, TimeWindow, Weekday } from "@/lib/api/types";

export const WEEKDAYS: readonly { key: Weekday; short: string; long: string }[] = [
  { key: "mon", short: "Mon", long: "Monday" },
  { key: "tue", short: "Tue", long: "Tuesday" },
  { key: "wed", short: "Wed", long: "Wednesday" },
  { key: "thu", short: "Thu", long: "Thursday" },
  { key: "fri", short: "Fri", long: "Friday" },
  { key: "sat", short: "Sat", long: "Saturday" },
  { key: "sun", short: "Sun", long: "Sunday" },
];

export const WORKDAYS: Weekday[] = ["mon", "tue", "wed", "thu", "fri"];
export const MAX_WINDOWS = 32;
const HHMM = /^([01][0-9]|2[0-3]):[0-5][0-9]$/;

export type ScheduleDraft = { mode: "always" | "windows"; timezone: string; windows: TimeWindow[] };

export function draftOf(schedule: MonitorSchedule | null | undefined, fallbackZone: string): ScheduleDraft {
  return {
    mode: schedule?.mode === "windows" ? "windows" : "always",
    timezone: schedule?.timezone ?? fallbackZone,
    windows: (schedule?.windows ?? []).map((w) => ({ days: [...(w.days ?? [])], start: w.start, end: w.end })),
  };
}

export function newWindow(): TimeWindow {
  return { days: [...WORKDAYS], start: "07:00", end: "19:00" };
}

/** Per-window problems (index -> message) and a problem for the whole schedule. */
export function validateSchedule(draft: ScheduleDraft): { windows: Record<number, string>; schedule?: string } {
  const windows: Record<number, string> = {};
  if (draft.mode === "always") return { windows };
  if (!draft.windows.length) return { windows, schedule: "Add at least one window, or choose Always." };
  draft.windows.forEach((w, i) => {
    if (!w.days?.length) windows[i] = "Pick at least one day.";
    else if (!HHMM.test(w.start) || !HHMM.test(w.end)) windows[i] = "Times are HH:MM, 00:00 to 23:59.";
    else if (w.start === w.end) windows[i] = "Start and end are the same: this window would last a full day. Use Always for that.";
  });
  return { windows };
}

/** What the API stores: windows dropped for `always`, days in week order. */
export function toSchedule(draft: ScheduleDraft): MonitorSchedule {
  if (draft.mode === "always") return { mode: "always", timezone: draft.timezone, windows: [] };
  const order = WEEKDAYS.map((d) => d.key);
  return {
    mode: "windows",
    timezone: draft.timezone,
    windows: draft.windows.map((w) => ({
      days: [...(w.days ?? [])].sort((a, b) => order.indexOf(a) - order.indexOf(b)),
      start: w.start,
      end: w.end,
    })),
  };
}

/** "Mon–Fri", "Sat, Sun", "Every day" */
export function daysText(days: readonly Weekday[] | undefined): string {
  const set = new Set(days ?? []);
  if (set.size === 7) return "Every day";
  const on = WEEKDAYS.map((d) => set.has(d.key));
  const runs: string[] = [];
  let i = 0;
  while (i < 7) {
    if (!on[i]) {
      i += 1;
      continue;
    }
    let j = i;
    while (j + 1 < 7 && on[j + 1]) j += 1;
    const a = WEEKDAYS[i]?.short ?? "";
    const b = WEEKDAYS[j]?.short ?? "";
    runs.push(j - i >= 2 ? `${a}–${b}` : j > i ? `${a}, ${b}` : a);
    i = j + 1;
  }
  return runs.join(", ");
}

/** One line: "Always" or "Mon–Fri 07:00–19:00 (Europe/Berlin)". */
export function describeSchedule(schedule: MonitorSchedule | null | undefined): string {
  if (schedule?.mode !== "windows") return "Always";
  const parts = schedule.windows.map((w) => {
    const overnight = w.end <= w.start ? " (next day)" : "";
    return `${daysText(w.days)} ${w.start}–${w.end}${overnight}`;
  });
  return `${parts.join("; ") || "No windows"} (${schedule.timezone})`;
}
