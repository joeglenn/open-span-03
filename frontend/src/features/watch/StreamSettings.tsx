import { useEffect, useImperativeHandle, useRef, useState, type Ref } from "react";

import { HighDetailSwitch } from "@/features/detail/HighDetailSwitch";
import { highDetailItems, type DetailChoice, type HighDetail, type SettingsItem } from "@/features/detail/highDetail";
import { PictureSizeChoice } from "@/features/picturesize/PictureSizeChoice";
import { pictureItems, type FrameSize } from "@/features/picturesize/pictureSize";
import { describeError } from "@/lib/api/messages";
import { RetentionSetting } from "@/features/storage/RetentionSetting";
import type { StreamStorage } from "@/features/storage/retention";

import { useWatchApi } from "./api-context";
import type { Stream, StreamStatus } from "./api/types";

export type StreamSettingsHandle = { reveal: () => void };

/**
 * Stream settings on the Watch view. High detail is safe on a running stream: it changes from
 * the next few beats, without a restart and without resetting the asks, states or events. How long
 * the stream keeps its history is here too (the same setting as on Monitors).
 * It shows the setting only; "using standard" is said by the header chip and one note.
 */
export function StreamSettings({
  stream,
  highDetail,
  frameSize,
  status,
  onChanged,
  onItems,
  handle,
  usage,
  coolingOffHours,
  unackedExtraDays,
}: {
  stream: Stream;
  highDetail: HighDetail | undefined | "loading";
  /** `frame_size` of the system status; undefined while it loads. */
  frameSize?: FrameSize | undefined;
  /** The stream's run, when there is one: the picture size it is running at. */
  status?: Pick<StreamStatus, "state" | "frame_side_in_effect" | "frame_side_notes"> | undefined;
  onChanged: () => void;
  /** Called with the notes and problems shown in these settings (the same ones that are drawn) whenever they change. */
  onItems?: (items: SettingsItem[]) => void;
  /** How long a shortened retention only counts on this install (system status). */
  coolingOffHours?: number | undefined;
  /** Days unacknowledged alerts are kept past the setting (system status `unacked_extra_days`). */
  unackedExtraDays?: number | undefined;
  /** `reveal()` scrolls these settings into view and moves focus to their heading. */
  handle?: Ref<StreamSettingsHandle>;
  /** The stream's disk use (system status), for the "keeping everything" note. */
  usage?: StreamStorage | undefined;
}) {
  const api = useWatchApi();
  const [setting, setSetting] = useState<DetailChoice>(stream.detail ?? "standard");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [size, setSize] = useState<number | null>(stream.frame_max_side ?? null);
  const [sizeBusy, setSizeBusy] = useState(false);
  const [sizeError, setSizeError] = useState<string | null>(null);
  const changeSize = async (next: number | null) => {
    setSizeBusy(true);
    setSizeError(null);
    const before = size;
    setSize(next);
    try {
      await api.updateStream(stream.id, { frame_max_side: next });
      onChanged();
    } catch (err) {
      setSize(before);
      const m = describeError(err);
      setSizeError(m.detail ? `${m.title}. ${m.detail}` : m.title);
    } finally {
      setSizeBusy(false);
    }
  };
  const running = status !== undefined && ["starting", "running", "degraded", "paused"].includes(status.state);
  const runningAt = running ? (status.frame_side_in_effect ?? undefined) : undefined;
  // What the latest run found out about the camera, running or not: its own picture was smaller.
  const smaller = status?.frame_side_notes?.includes("source_smaller") === true;
  // A picture smaller than the choice is what the model gets: the run's own notes then replace the
  // stream's guess about 16:9 frames ("more than half thrown away" is not true of a 640 px picture).
  const notes = smaller
    ? [...(stream.frame_side_notes ?? []).filter((n) => n === "capped_by_operator"), ...(status.frame_side_notes ?? [])]
    : stream.frame_side_notes;
  const change = async (on: boolean) => {
    const next: DetailChoice = on ? "high" : "standard";
    setBusy(true);
    setError(null);
    const before = setting;
    setSetting(next);
    try {
      await api.updateStream(stream.id, { detail: next });
      onChanged();
    } catch (err) {
      setSetting(before);
      const m = describeError(err);
      setError(m.detail ? `${m.title}. ${m.detail}` : m.title);
    } finally {
      setBusy(false);
    }
  };
  // The marker on the Asks heading reads this list; the notes below are drawn from the same functions.
  const items = [...highDetailItems({ highDetail, checked: setting === "high", error }), ...pictureItems({ notes, error: sizeError })];
  const key = items.map((i) => `${i.kind}:${i.id}`).join("|");
  useEffect(() => {
    onItems?.(items);
    // `key` stands for the list: a new array with the same items is not a change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, onItems]);
  useEffect(() => () => onItems?.([]), [onItems]);
  const section = useRef<HTMLElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  useImperativeHandle(handle, () => ({
    reveal: () => {
      const calm = typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      section.current?.scrollIntoView({ behavior: calm ? "auto" : "smooth", block: "start" });
      heading.current?.focus({ preventScroll: true });
    },
  }));
  return (
    <section ref={section} aria-labelledby="stream-settings-heading" className="scroll-mt-20 flex flex-col gap-3 rounded-lg border border-border bg-surface-1 p-4" data-testid="stream-settings">
      <h2
        id="stream-settings-heading"
        ref={heading}
        tabIndex={-1}
        className="w-fit rounded-md text-base font-semibold text-text focus:outline-2 focus:outline-offset-2 focus:outline-focus"
      >
        Stream settings
      </h2>
      <HighDetailSwitch
        checked={setting === "high"}
        onChange={(on) => {
          void change(on);
        }}
        highDetail={highDetail}
        busy={busy}
        error={error}
      />
      <PictureSizeChoice
        setting={size}
        onChange={(next) => {
          void changeSize(next);
        }}
        frameSize={frameSize}
        notes={notes}
        cameraSide={smaller ? (status.frame_side_in_effect ?? undefined) : undefined}
        inEffect={stream.frame_side_in_effect}
        detail={stream.detail_in_effect ?? "standard"}
        runningAt={runningAt}
        busy={sizeBusy}
        error={sizeError}
      />
      {/* Not one of `items`: keeping everything is a choice, and it never raises the settings marker. */}
      <RetentionSetting
        value={stream.retention_days}
        usage={usage}
        holdUntil={stream.retention_hold_until}
        coolingOffHours={coolingOffHours}
        unackedExtraDays={unackedExtraDays}
        onSave={async (days) => {
          try {
            await api.updateStream(stream.id, { retention_days: days });
          } catch (err) {
            const m = describeError(err);
            throw new Error(m.detail ? `${m.title}. ${m.detail}` : m.title, { cause: err });
          }
          onChanged();
        }}
      />
    </section>
  );
}
