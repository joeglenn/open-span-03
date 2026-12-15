import { Plus, Trash2 } from "lucide-react";
import { useId, useMemo } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import type { TimeWindow, Weekday } from "@/lib/api/types";
import { timeZones } from "@/lib/format";
import { cn } from "@/lib/utils";

import { MAX_WINDOWS, newWindow, WEEKDAYS, type ScheduleDraft } from "./schedule";

/**
 * When a monitor watches: always, or day + time windows in a time zone. Errors come
 * from `validateSchedule` and sit next to their window.
 */
export function ScheduleEditor({
  value,
  onChange,
  errors,
}: {
  value: ScheduleDraft;
  onChange: (next: ScheduleDraft) => void;
  errors: { windows: Record<number, string>; schedule?: string | undefined };
}) {
  const id = useId();
  const zones = useMemo(() => {
    const all = timeZones();
    return all.includes(value.timezone) ? all : [value.timezone, ...all];
  }, [value.timezone]);

  const setWindow = (i: number, patch: Partial<TimeWindow>) => {
    onChange({ ...value, windows: value.windows.map((w, j) => (j === i ? { ...w, ...patch } : w)) });
  };
  const toggleDay = (i: number, day: Weekday) => {
    const w = value.windows[i];
    if (!w) return;
    const days = new Set(w.days ?? []);
    if (days.has(day)) days.delete(day);
    else days.add(day);
    setWindow(i, { days: [...days] });
  };

  return (
    <fieldset className="flex flex-col gap-4" aria-describedby={errors.schedule ? `${id}-err` : undefined}>
      <legend className="mb-2 text-sm font-medium text-text">Schedule</legend>
      <div className="flex flex-wrap gap-4" role="radiogroup" aria-label="When it watches">
        {(["always", "windows"] as const).map((mode) => (
          <label key={mode} className="flex items-center gap-2 text-sm text-text">
            <input
              type="radio"
              name={`${id}-mode`}
              value={mode}
              checked={value.mode === mode}
              className="size-4 accent-accent"
              onChange={() => {
                onChange({ ...value, mode, windows: mode === "windows" && !value.windows.length ? [newWindow()] : value.windows });
              }}
            />
            {mode === "always" ? "Always" : "On days and times"}
          </label>
        ))}
      </div>

      {value.mode === "windows" ? (
        <>
          <div className="flex max-w-sm flex-col gap-2">
            <label htmlFor={`${id}-tz`} className="text-sm font-medium text-text">
              Time zone
            </label>
            <Select
              id={`${id}-tz`}
              value={value.timezone}
              onChange={(e) => {
                onChange({ ...value, timezone: e.target.value });
              }}
            >
              {zones.map((z) => (
                <option key={z} value={z}>
                  {z}
                </option>
              ))}
            </Select>
          </div>
          <ol className="flex flex-col gap-3" aria-label="Windows">
            {value.windows.map((w, i) => {
              const err = errors.windows[i];
              const errId = `${id}-w${String(i)}-err`;
              return (
                <li
                  key={i}
                  className={cn("flex flex-col gap-3 rounded-md border bg-surface-0 p-3", err ? "border-alert-fg" : "border-border")}
                >
                  <div className="flex flex-col gap-3">
                    <div className="flex flex-wrap gap-1" role="group" aria-label={`Days of window ${String(i + 1)}`}>
                      {WEEKDAYS.map((d) => {
                        const on = (w.days ?? []).includes(d.key);
                        return (
                          <button
                            key={d.key}
                            type="button"
                            aria-pressed={on}
                            title={d.long}
                            onClick={() => {
                              toggleDay(i, d.key);
                            }}
                            className={cn(
                              "h-8 w-11 rounded-md border text-xs font-medium transition-colors duration-fast ease-out",
                              on ? "border-accent/60 bg-accent-soft text-text" : "border-border text-muted hover:text-text",
                            )}
                          >
                            {d.short}
                          </button>
                        );
                      })}
                    </div>
                    <div className="flex items-center gap-2">
                      <label className="sr-only" htmlFor={`${id}-w${String(i)}-start`}>
                        Window {i + 1} starts
                      </label>
                      <Input
                        id={`${id}-w${String(i)}-start`}
                        type="time"
                        className="h-8 w-36 font-mono tabular-nums"
                        value={w.start}
                        aria-invalid={err ? true : undefined}
                        aria-describedby={err ? errId : undefined}
                        onChange={(e) => {
                          setWindow(i, { start: e.target.value });
                        }}
                      />
                      <span className="text-sm text-muted" aria-hidden="true">
                        to
                      </span>
                      <label className="sr-only" htmlFor={`${id}-w${String(i)}-end`}>
                        Window {i + 1} ends
                      </label>
                      <Input
                        id={`${id}-w${String(i)}-end`}
                        type="time"
                        className="h-8 w-36 font-mono tabular-nums"
                        value={w.end}
                        aria-invalid={err ? true : undefined}
                        aria-describedby={err ? errId : undefined}
                        onChange={(e) => {
                          setWindow(i, { end: e.target.value });
                        }}
                      />
                      {w.end && w.start && w.end < w.start ? <span className="text-xs text-muted">next day</span> : null}
                      <Button
                        size="icon-sm"
                        variant="ghost"
                        className="ml-auto"
                        aria-label={`Remove window ${String(i + 1)}`}
                        title="Remove window"
                        onClick={() => {
                          onChange({ ...value, windows: value.windows.filter((_, j) => j !== i) });
                        }}
                      >
                        <Trash2 aria-hidden="true" />
                      </Button>
                    </div>
                  </div>
                  {err ? (
                    <p id={errId} role="alert" className="text-sm text-alert-fg">
                      {err}
                    </p>
                  ) : null}
                </li>
              );
            })}
          </ol>
          <div>
            <Button
              size="sm"
              variant="secondary"
              disabled={value.windows.length >= MAX_WINDOWS}
              onClick={() => {
                onChange({ ...value, windows: [...value.windows, newWindow()] });
              }}
            >
              <Plus aria-hidden="true" /> Add a window
            </Button>
          </div>
          <p className="text-xs text-muted">
            An end at or before the start runs into the next day. Daylight saving follows the time zone.
          </p>
        </>
      ) : null}
      {errors.schedule ? (
        <p id={`${id}-err`} role="alert" className="text-sm text-alert-fg">
          {errors.schedule}
        </p>
      ) : null}
    </fieldset>
  );
}
