import { useState } from "react";

import { HighDetailSwitch } from "@/features/detail/HighDetailSwitch";
import type { DetailChoice, HighDetail } from "@/features/detail/highDetail";
import { PictureSizeChoice } from "@/features/picturesize/PictureSizeChoice";
import type { FrameSize } from "@/features/picturesize/pictureSize";
import { describeError } from "@/lib/api/messages";

import { useWatchApi } from "./api-context";
import type { Stream, StreamStatus } from "./api/types";

/**
 * Stream settings on the Watch view. High detail is safe on a running stream: it changes from
 * the next few beats, without a restart and without resetting the asks, states or events.
 * It shows the setting only; "using standard" is said by the header chip and one note.
 */
export function StreamSettings({
  stream,
  highDetail,
  frameSize,
  status,
  onChanged,
}: {
  stream: Stream;
  highDetail: HighDetail | undefined | "loading";
  /** `frame_size` of the system status; undefined while it loads. */
  frameSize?: FrameSize | undefined;
  /** The stream's run, when there is one: the picture size it is running at. */
  status?: Pick<StreamStatus, "state" | "frame_side_in_effect" | "frame_side_notes"> | undefined;
  onChanged: () => void;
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
  return (
    <section aria-labelledby="stream-settings-heading" className="flex flex-col gap-3 rounded-lg border border-border bg-surface-1 p-4" data-testid="stream-settings">
      <h2 id="stream-settings-heading" className="text-base font-semibold text-text">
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
    </section>
  );
}
