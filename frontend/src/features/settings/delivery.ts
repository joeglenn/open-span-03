import { formatWhen } from "@/lib/format";
import { formatTimecode } from "@/lib/time";
import type { Delivery } from "@/lib/api/types";

export type LateAlert = { sentence: string; incident: string | null; decided: string | null };

/**
 * An alert that was held while the database was away and sent when it came back has
 * `payload.delayed: true` (docs/alerts.md, "When the database is away"). Its `t_media_ms` is the
 * incident's true start in the recording and `at` is when the alert was decided, which is later.
 * Returns null for every other delivery.
 */
export function lateAlert(d: Pick<Delivery, "event" | "payload">): LateAlert | null {
  if (d.event !== "alert" || d.payload.delayed !== true) return null;
  const t = d.payload.t_media_ms;
  const at = d.payload.at;
  return {
    sentence: "Sent late: the database was away.",
    incident: typeof t === "number" ? formatTimecode(t, false) : null,
    decided: typeof at === "string" ? formatWhen(at) : null,
  };
}
