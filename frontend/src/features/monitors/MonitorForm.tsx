import { useId, useRef, useState, type SyntheticEvent } from "react";

import { ProblemAlert } from "@/components/ProblemAlert";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { Select } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { api, ApiError } from "@/lib/api/client";
import { describeError, fieldErrors } from "@/lib/api/messages";
import type { Monitor } from "@/lib/api/types";
import { localTimeZone } from "@/lib/format";
import { HighDetailSwitch } from "@/features/detail/HighDetailSwitch";
import { PictureSizeChoice } from "@/features/picturesize/PictureSizeChoice";
import type { FrameSize } from "@/features/picturesize/pictureSize";
import type { DetailChoice, HighDetail } from "@/features/detail/highDetail";
import { linkProblemText } from "@/features/webcams/linkAdvice";
import { LinkField } from "@/features/webcams/LinkField";
import { useLinkCheck } from "@/features/webcams/useLinkCheck";

import { kindOfUrl } from "./camera";
import { CADENCE_PRESETS, cadenceTruth, switchOn } from "./health";
import { draftOf, toSchedule, validateSchedule, type ScheduleDraft } from "./schedule";
import { ScheduleEditor } from "./ScheduleEditor";
import { RemovalConfirm } from "@/features/storage/RemovalConfirm";
import {
  holdNote,
  keepingNote,
  keepsLine,
  parseRetention,
  removalNotice,
  retentionHint,
  RETENTION_LABEL,
  shortens,
  type RemovalNotice,
  type StreamStorage,
} from "@/features/storage/retention";

const CAMERA_SCHEMES = /^(rtsps?|https?):\/\//i;

type Errors = { name?: string; uri?: string; retention?: string; form?: string };

/**
 * Add a camera, or edit a monitor. The camera URL is write-only: it is sent to the
 * server once and never shown again (the server only says `has_uri`); editing can
 * replace it, never read it.
 */
export function MonitorForm({
  open,
  onClose,
  monitor,
  onSaved,
  takenNames,
  streamDetail = "standard",
  highDetail = "loading",
  frameSize,
  usage,
  coolingOffHours,
  unackedExtraDays,
}: {
  open: boolean;
  onClose: () => void;
  /** null: add a camera. */
  monitor: Monitor | null;
  onSaved: (streamId: string) => void;
  takenNames: readonly string[];
  /** The stream's `detail` setting and what is in effect (monitors do not carry it: the page reads the stream). */
  streamDetail?: DetailChoice;
  highDetail?: HighDetail | undefined | "loading";
  /** `frame_size` of the system status: the default picture size, the cap and the steps. */
  frameSize?: FrameSize | undefined;
  /** The stream's disk use from the system status (its measured growth a day), when there is one. */
  usage?: StreamStorage | undefined;
  /** How long a shortened retention only counts on this install (system status). */
  coolingOffHours?: number | undefined;
  /** Days unacknowledged alerts are kept past the setting (system status `unacked_extra_days`). */
  unackedExtraDays?: number | undefined;
}) {
  const id = useId();
  const editing = monitor !== null;
  const [name, setName] = useState(monitor?.name ?? "");
  const [uri, setUri] = useState("");
  // The switch stands where the row's does; only a change of it is sent (`enabled: false` stops a run started by hand).
  const [wasOn] = useState(() => monitor === null || switchOn(monitor));
  const [enabled, setEnabled] = useState(wasOn);
  const byHand = monitor !== null && wasOn && !monitor.enabled;
  const [retention, setRetention] = useState(monitor?.retention_days ? String(monitor.retention_days) : "");
  const [cadence, setCadence] = useState(monitor?.cadence_preset ?? "balanced");
  const [wasSchedule] = useState<ScheduleDraft>(() => draftOf(monitor?.schedule, localTimeZone()));
  const [schedule, setSchedule] = useState(wasSchedule);
  // A run started by hand follows no schedule: a new one counts only with the monitor on, as the switch shows it.
  const startsSchedule = byHand && enabled && JSON.stringify(toSchedule(schedule)) !== JSON.stringify(toSchedule(wasSchedule));
  const [errors, setErrors] = useState<Errors>({});
  const [scheduleErrors, setScheduleErrors] = useState<ReturnType<typeof validateSchedule>>({ windows: {} });
  const [busy, setBusy] = useState(false);
  const [anyway, setAnyway] = useState(false);
  // null: not moved. The stream may load after the form opened, so its setting is not copied.
  const [chosenHigh, setHigh] = useState<boolean | null>(null);
  const high = chosenHigh ?? streamDetail === "high";
  const [size, setSize] = useState<number | null>(monitor?.frame_max_side ?? null);
  // A save that removes history waits for a second, explicit step (RemovalConfirm).
  const [confirm, setConfirm] = useState<RemovalNotice | null>(null);
  const link = useLinkCheck(uri);
  // Under the field: what the setting does, or (empty) a calm note on what keeping everything costs.
  const parsedRetention = parseRetention(retention);
  const retentionNote = parsedRetention.error
    ? null
    : (keepingNote(parsedRetention.value, usage) ?? keepsLine(parsedRetention.value));
  const problemShown = link.state.kind === "result" && !link.state.result.ok;
  const formRef = useRef<HTMLFormElement>(null);
  const focusField = (field: string) => {
    const el = formRef.current?.elements.namedItem(field);
    if (el instanceof HTMLElement) el.focus();
  };

  const presets: readonly { key: string; label: string }[] = CADENCE_PRESETS.some((p) => p.key === cadence)
    ? CADENCE_PRESETS
    : [...CADENCE_PRESETS, { key: cadence, label: cadence }];

  const check = (): Errors => {
    const e: Errors = {};
    const trimmed = name.trim();
    if (!trimmed) e.name = "Give the camera a name.";
    else if (trimmed !== monitor?.name && takenNames.includes(trimmed)) e.name = `A stream named “${trimmed}” exists already.`;
    const u = uri.trim();
    if (!editing && !u) e.uri = "Enter the camera's address.";
    else if (u && !CAMERA_SCHEMES.test(u)) e.uri = "The address starts with rtsp://, rtsps://, http:// or https://.";
    if (retention.trim()) {
      const n = Number(retention);
      if (!Number.isInteger(n) || n < 1 || n > 36500) e.retention = "Whole days from 1 to 36500, or empty to keep everything.";
    }
    return e;
  };

  const submit = async (event: SyntheticEvent | null, confirmed = false) => {
    event?.preventDefault();
    const e = check();
    const se = validateSchedule(schedule);
    setErrors(e);
    setScheduleErrors(se);
    if (Object.keys(e).length || Object.keys(se.windows).length || se.schedule) {
      if (Object.keys(e).length) focusField(e.name ? "name" : e.uri ? "uri" : "retention");
      return;
    }
    setBusy(true);
    if (uri.trim()) {
      // The link is checked first (docs/webcams.md): passes, could not run (warn), or a problem.
      const checked = await link.ensure();
      if (checked.kind === "invalid") {
        setErrors({ uri: checked.message });
        setBusy(false);
        focusField("uri");
        return;
      }
      // "limited" (too many checks just now) is a check that could not run: it never blocks adding.
      // The server applies its own address rules when the stream is created.
      if (checked.kind === "result" && !checked.result.ok && !anyway) {
        const text = checked.result.problem ? linkProblemText(checked.result.problem) : null;
        setErrors({ uri: `${text?.sentence ?? "This link cannot be watched right now."} Fix the link, or tick “Add it anyway”.` });
        setBusy(false);
        focusField("uri");
        return;
      }
    }
    const retentionDays = retention.trim() ? Number(retention) : null;
    // Only a value the user changed is sent: a form opened before the setting was changed elsewhere
    // (the Watch view) must not put the old value back when it is saved for another reason.
    const retentionChanged = !monitor || retentionDays !== (monitor.retention_days ?? null);
    if (monitor && retentionChanged && !confirmed && shortens(monitor.retention_days, retentionDays) && retentionDays !== null) {
      setBusy(false);
      setConfirm(removalNotice(retentionDays, new Date(), coolingOffHours, unackedExtraDays));
      return;
    }
    setConfirm(null);
    let streamId = monitor?.stream_id ?? null;
    try {
      if (!monitor) {
        const kind = kindOfUrl(uri) ?? "rtsp";
        const created = await api.post("/api/v1/streams", {
          body: { name: name.trim(), kind, uri: uri.trim(), cadence_preset: cadence, retention_days: retentionDays, ...(high ? { detail: "high" as const } : {}), ...(size !== null ? { frame_max_side: size } : {}) },
        });
        streamId = created.id;
      } else {
        const patch: { name?: string; uri?: string; detail?: DetailChoice } = {};
        // Follows `streamDetail` until the switch is moved, so an untouched one is never sent.
        if ((high ? "high" : "standard") !== streamDetail) patch.detail = high ? "high" : "standard";
        if (name.trim() !== monitor.name) patch.name = name.trim();
        if (uri.trim()) patch.uri = uri.trim();
        if (Object.keys(patch).length) {
          await api.patch("/api/v1/streams/{stream_id}", { path: { stream_id: monitor.stream_id }, body: patch });
        }
      }
      if (!streamId) return;
      await api.patch("/api/v1/streams/{stream_id}/monitor", {
        path: { stream_id: streamId },
        body: {
          ...(!monitor || enabled !== wasOn || startsSchedule ? { enabled } : {}),
          schedule: toSchedule(schedule),
          cadence_preset: cadence,
          ...(retentionChanged ? { retention_days: retentionDays } : {}),
          ...(size !== (monitor?.frame_max_side ?? null) ? { frame_max_side: size } : {}),
        },
      });
      setUri("");
      onSaved(streamId);
    } catch (err) {
      const fields = fieldErrors(err, ["uri", "name", "retention_days", "schedule"]);
      const next: Errors = {};
      // The server says "uri"; the form says "address".
      if (fields.uri) next.uri = fields.uri.replace(/\b([Tt]he) uri\b/g, "$1 address").replace(/\buri\b/g, "address");
      if (fields.name) next.name = fields.name;
      if (fields.retention_days) next.retention = fields.retention_days;
      if (err instanceof ApiError && err.code === "resource.conflict") next.name = describeError(err).detail ?? describeError(err).title;
      if (fields.schedule) setScheduleErrors({ windows: {}, schedule: fields.schedule });
      if (!Object.keys(next).length && !fields.schedule) {
        const m = describeError(err);
        next.form = m.detail ? `${m.title}. ${m.detail}` : m.title;
        if (streamId && !monitor) next.form += " The camera was added; open it again to finish.";
      }
      setErrors(next);
      if (next.uri) focusField("uri");
      else if (next.name) focusField("name");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      labelledBy={`${id}-title`}
      className="m-auto max-h-[calc(100dvh-2rem)] w-[min(44rem,calc(100vw-2rem))] overflow-y-auto rounded-lg border border-border bg-surface-1"
      testId="monitor-form"
    >
      <form
        ref={formRef}
        noValidate
        className="flex flex-col gap-6 p-6"
        onSubmit={(e) => {
          void submit(e);
        }}
      >
        <div className="flex flex-col gap-1">
          <h2 id={`${id}-title`} className="text-base font-semibold text-text">
            {editing ? `Edit ${monitor.name}` : "Add a camera"}
          </h2>
          <p className="text-sm text-muted">
            {editing
              ? "Changes apply at once. A running camera picks up a new address when it next connects."
              : "An RTSP or HTTP camera (HLS, MJPEG) that Open-Span-03 watches by itself, on a schedule."}
          </p>
        </div>

        <div className="grid grid-cols-1 gap-4">
          <Field label="Name" error={errors.name}>
            {(control) => (
              <Input
                {...control}
                name="name"
                value={name}
                maxLength={200}
                autoComplete="off"
                onChange={(e) => {
                  setName(e.target.value);
                }}
              />
            )}
          </Field>
        </div>

        <div className="flex flex-col gap-3">
          <LinkField
            label={editing ? "Replace the camera address" : "Camera address or link"}
            value={uri}
            onChange={(v) => {
              setUri(v);
              setAnyway(false);
            }}
            state={link.state}
            onCheck={() => {
              void link.checkNow();
            }}
            error={errors.uri}
            hint={
              editing
                ? monitor.kind === "rtsp" || monitor.kind === "http"
                  ? "Saved and hidden. Leave empty to keep it; a new one replaces it."
                  : undefined
                : "An RTSP, HLS or MJPEG address, a YouTube Live link or a webcam page. Stored encrypted and never shown again."
            }
            placeholder={editing ? "•••••••• (saved)" : undefined}
          />
          {problemShown ? (
            <label className="flex items-center gap-3 text-sm text-text">
              <input
                type="checkbox"
                className="size-4 accent-[var(--color-accent)]"
                checked={anyway}
                onChange={(e) => {
                  setAnyway(e.target.checked);
                }}
              />
              <span>Add it anyway <span className="text-muted">(it shows this reason until the feed works)</span></span>
            </label>
          ) : null}
        </div>

        <HighDetailSwitch checked={high} onChange={setHigh} highDetail={highDetail} />

        <PictureSizeChoice
          setting={size}
          onChange={setSize}
          frameSize={frameSize}
          inEffect={monitor?.frame_side_in_effect}
          detail={high ? "high" : "standard"}
        />

        <label className="flex items-center gap-3 text-sm text-text">
          <Switch
            checked={enabled}
            onChange={(e) => {
              setEnabled(e.target.checked);
            }}
          />
          <span>
            Monitor on{" "}
            <span className="text-muted">
              {startsSchedule
                ? "(started by hand; saving makes it follow the schedule, which stops it outside its times)"
                : byHand
                  ? "(started by hand; off stops it)"
                  : "(watches inside its schedule; off stops it)"}
            </span>
          </span>
        </label>

        <ScheduleEditor value={schedule} onChange={setSchedule} errors={scheduleErrors} />

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <Field label={RETENTION_LABEL} error={errors.retention} hint={retentionHint(coolingOffHours, unackedExtraDays)}>
            {(control) => (
              <Input
                {...control}
                name="retention"
                inputMode="numeric"
                className="font-mono tabular-nums"
                value={retention}
                placeholder="forever"
                onChange={(e) => {
                  setRetention(e.target.value);
                  setConfirm(null);
                }}
              />
            )}
          </Field>
          <Field label="Cadence preset" hint={cadenceTruth(monitor).note}>
            {(control) => (
              <Select
                {...control}
                value={cadence}
                onChange={(e) => {
                  setCadence(e.target.value);
                }}
              >
                {presets.map((p) => (
                  <option key={p.key} value={p.key}>
                    {p.label}
                  </option>
                ))}
              </Select>
            )}
          </Field>
        </div>
        {retentionNote ? (
          <p className="-mt-3 text-xs text-muted" data-testid="retention-note">
            {retentionNote}
          </p>
        ) : null}
        {holdNote(monitor?.retention_hold_until) ? (
          <p className="-mt-2 text-xs text-text" data-testid="retention-hold">
            {holdNote(monitor?.retention_hold_until)}
          </p>
        ) : null}
        {confirm ? (
          <RemovalConfirm
            notice={confirm}
            busy={busy}
            onConfirm={() => {
              void submit(null, true);
            }}
            onCancel={() => {
              setConfirm(null);
              focusField("retention");
            }}
          />
        ) : null}

        {errors.form ? <ProblemAlert title="Not saved">{errors.form}</ProblemAlert> : null}

        <div className="flex justify-end gap-3">
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" disabled={busy || confirm !== null}>
            {busy ? "Saving…" : editing ? "Save" : "Add camera"}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
