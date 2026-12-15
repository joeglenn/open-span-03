/* The yes/no debounce settings (docs/asks.md): drawer, what is sent, and the `unknown` state. */
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { AskCard } from "@/components/ask-card/AskCard";
import { formatNoReading } from "@/components/ask-card/format";
import { AdvancedDrawer } from "@/features/watch/AdvancedDrawer";
import type { AskSpec } from "@/features/watch/api/types";
import { stateView } from "@/features/events/feed";
import { defaultHysteresis, exitsByCount, forSave, hasEditedBeats, validateSpec } from "@/features/watch/spec";
import { LiveStore } from "@/features/watch/store/liveStore";
import { Track } from "@/features/watch/store/track";

import { boolSpec } from "./fixtures";

function open(spec: AskSpec, onSave = vi.fn(() => Promise.resolve())) {
  render(<AdvancedDrawer open onOpenChange={vi.fn()} title="Edit" question="Is there a person?" spec={spec} onSave={onSave} />);
  return onSave;
}

describe("debounce defaults and validation", () => {
  it("a new yes/no ask uses seconds and sends no beat counts", () => {
    const a = defaultHysteresis();
    expect(a).toEqual({ type: "hysteresis", enter_p: 0.5, exit_p: 0.1, exit_s: 4.5, stale_s: 10, sensitivity: "responsive", latch: false });
    const sent = forSave(boolSpec({ aggregate: { ...a, enter_beats: 1, exit_beats: 3 } }));
    expect(sent.aggregate).not.toHaveProperty("enter_beats");
    expect(sent.aggregate).not.toHaveProperty("exit_beats");
  });

  it("keeps beat counts only for an ask that already has edited ones, or exits by count", () => {
    const edited = boolSpec({ aggregate: { ...defaultHysteresis(), exit_beats: 5 } });
    expect(hasEditedBeats(edited.aggregate)).toBe(true);
    expect(forSave(edited).aggregate).toMatchObject({ exit_beats: 5 });
    const counting = boolSpec({ aggregate: { type: "hysteresis", enter_p: 0.7, exit_p: 0.4, enter_beats: 2, exit_beats: 3, exit_s: null, latch: false } });
    expect(exitsByCount(counting.aggregate)).toBe(true);
    expect(forSave(counting).aggregate).toMatchObject({ enter_beats: 2, exit_beats: 3, exit_s: null });
  });

  it("checks exit_s and stale_s like the server (exit_s in (0, 300], stale_s in (0, 3600] or empty)", () => {
    const check = (patch: object) => validateSpec(boolSpec({ aggregate: { ...defaultHysteresis(), ...patch } }));
    expect(check({ exit_s: 0 })["aggregate.exit_s"]).toBeTruthy();
    expect(check({ exit_s: 301 })["aggregate.exit_s"]).toBeTruthy();
    expect(check({ exit_s: Number.NaN })["aggregate.exit_s"]).toBeTruthy();
    expect(check({ exit_s: 300 })["aggregate.exit_s"]).toBeUndefined();
    expect(check({ stale_s: 0 })["aggregate.stale_s"]).toBeTruthy();
    expect(check({ stale_s: 3601 })["aggregate.stale_s"]).toBeTruthy();
    expect(check({ stale_s: null })["aggregate.stale_s"]).toBeUndefined();
    expect(check({ exit_s: null, exit_beats: undefined })["aggregate.exit_beats"]).toBeTruthy();
    expect(check({ exit_s: null, exit_beats: 3 })["aggregate.exit_beats"]).toBeUndefined();
  });
});

describe("the ask drawer's debounce settings", () => {
  it("offers sensitivity in plain words, the exit delay in seconds and the no-clear-reading time", async () => {
    open(boolSpec());
    const settings = screen.getByTestId("debounce-settings");
    const sensitivity = within(settings).getByLabelText("Sensitivity");
    expect(sensitivity).toHaveValue("responsive");
    expect(settings).toHaveTextContent("switches on at the first clear yes reading");
    await userEvent.selectOptions(sensitivity, "strict");
    expect(settings).toHaveTextContent("three clear yes readings in a row");
    expect(settings).toHaveTextContent("misses more real events");
    expect(within(settings).getByLabelText("Switch off after (seconds)")).toHaveValue(4.5);
    expect(within(settings).getByLabelText("No clear reading after (seconds)")).toHaveValue(10);
  });

  it("keeps the raw numbers in a closed disclosure, without beat counts for a new ask", async () => {
    open(boolSpec());
    const raw = screen.getByTestId("debounce-raw");
    expect(raw).not.toHaveAttribute("open");
    await userEvent.click(within(raw).getByText("The raw numbers"));
    expect(within(raw).getByLabelText("Enter at confidence")).toHaveValue(0.5);
    expect(within(raw).getByLabelText("Exit at confidence")).toHaveValue(0.1);
    expect(within(raw).queryByLabelText("Readings to enter")).toBeNull();
    expect(raw).toHaveTextContent("Beat counts are not sent");
  });

  it("saves the new fields and no beat counts", async () => {
    const onSave = open(boolSpec({ aggregate: { ...defaultHysteresis(), enter_beats: 1, exit_beats: 3 } }));
    await userEvent.selectOptions(screen.getByLabelText("Sensitivity"), "strict");
    const exit = screen.getByLabelText("Switch off after (seconds)");
    await userEvent.clear(exit);
    await userEvent.type(exit, "8");
    await userEvent.clear(screen.getByLabelText("No clear reading after (seconds)"));
    await userEvent.click(screen.getByRole("button", { name: /^Save/ }));
    const spec = (onSave.mock.calls[0] as unknown as [string, AskSpec])[1];
    expect(spec.aggregate).toMatchObject({ sensitivity: "strict", exit_s: 8, stale_s: null });
    // The drawer hands the spec over; the Watch view drops the default beat counts (forSave).
    expect(forSave(spec).aggregate).not.toHaveProperty("exit_beats");
  });

  it("an ask that exits by count says so, keeps its numbers, and can move to seconds", async () => {
    const stored = boolSpec({ aggregate: { type: "hysteresis", enter_p: 0.7, exit_p: 0.4, enter_beats: 2, exit_beats: 5, exit_s: null, stale_s: 10, sensitivity: "responsive", latch: false } });
    open(stored);
    const note = screen.getByTestId("exit-by-count-note");
    expect(note).toHaveTextContent("after a number of readings (5 in a row)");
    expect(screen.queryByLabelText("Switch off after (seconds)")).toBeNull();
    await userEvent.click(screen.getByText("The raw numbers"));
    expect(screen.getByLabelText("Readings to enter")).toHaveValue(2);
    expect(screen.getByLabelText("Readings to exit (when counting)")).toHaveValue(5);
    expect(screen.getByTestId("edited-beats-note")).toHaveTextContent("kept and sent as they are");
    await userEvent.click(within(note).getByRole("button", { name: "Use the delay in seconds instead" }));
    expect(screen.getByLabelText("Switch off after (seconds)")).toHaveValue(4.5);
  });

  it("shows the server's limit next to a bad exit delay", async () => {
    open(boolSpec());
    const exit = screen.getByLabelText("Switch off after (seconds)");
    await userEvent.clear(exit);
    await userEvent.type(exit, "400");
    await userEvent.click(screen.getByRole("button", { name: /^Save/ }));
    expect(await screen.findByText(/Use seconds above 0, up to 300/)).toBeInTheDocument();
  });
});

describe("the unknown state", () => {
  const base = { question: "Is there a person?", index: 1, sparkline: [], rate: 2, target: null, enabled: true, onToggle: vi.fn(), onEdit: vi.fn(), onDelete: vi.fn() };

  it("an ask card says how long there was no clear reading, not 'unsure' and not an error", () => {
    render(<AskCard {...base} answer={{ tone: "no", text: "No", confidence: 0.9 }} noReadingS={14} />);
    const chip = screen.getByTestId("no-reading");
    expect(chip).toHaveTextContent("No clear reading for 14 s");
    expect(screen.queryByText("Unsure")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(chip).toHaveAttribute("title", expect.stringContaining("nothing is wrong"));
  });

  it("formats the time", () => {
    expect(formatNoReading(9.6)).toBe("10 s");
    expect(formatNoReading(80)).toBe("1 min 20 s");
    expect(formatNoReading(120)).toBe("2 min");
  });

  it("an off card is Off, and without unknown the answer shows", () => {
    const { rerender } = render(<AskCard {...base} enabled={false} answer={null} noReadingS={30} />);
    expect(screen.queryByTestId("no-reading")).toBeNull();
    rerender(<AskCard {...base} answer={{ tone: "yes", text: "Yes", confidence: 0.9 }} noReadingS={null} />);
    expect(screen.getByText("Yes")).toBeInTheDocument();
  });

  it("the track counts seconds from the stale time plus the stretch of unknown beats, and a clear beat ends it", () => {
    const track = new Track(100);
    track.insert(1_000, "no", 0.95, false);
    track.insert(11_000, "no", 0.3, false, true);
    track.insert(13_000, "no", 0.3, false, true);
    track.insert(15_000, "yes", 0.9, false);
    expect(track.noReadingS(0, 10)).toBeNull();
    expect(track.noReadingS(1, 10)).toBe(10);
    expect(track.noReadingS(2, 10)).toBe(12);
    expect(track.noReadingS(3, 10)).toBeNull();
    expect(track.keyAt(1)).toBeNull(); // drawn hollow
  });

  it("the live store takes the unknown state from a beat and from the REST series", () => {
    const store = new LiveStore();
    const beat = (t: number, state: string) => ({
      type: "beat" as const,
      t_ms: t,
      wall_time: "",
      effective_hz: 2,
      asks: [{ ask_id: "a", answer: "no", confidence: 0.4, state, carried: false, probs: {} }],
      loc: [],
      events: [],
    });
    store.ingest(beat(1_000, "off"));
    store.ingest(beat(11_500, "unknown"));
    store.ingest(beat(14_000, "unknown"));
    expect(store.at("a", 14_000)?.noReadingS).toBe(12.5);
    expect(store.at("a", 14_000, 20)?.noReadingS).toBe(22.5);
    expect(store.at("a", 1_000)?.noReadingS).toBeNull();
    store.ingestPage(
      { run_id: "r", from_ms: 0, to_ms: 3_000, step_ms: 1_000, series: [{ ask_id: "b", t_ms: [0, 1_000], answer: ["no", "no"], confidence: [0.9, 0.5], carried: [false, false], state: ["off", "unknown"] }] },
      "history",
    );
    expect(store.at("b", 1_000)?.noReadingS).toBe(10);
  });

  it("an event into unknown reads 'No clear reading', other abstentions 'Unsure'", () => {
    expect(stateView({ kind: "state_change", to_state: "unknown" }).text).toBe("No clear reading");
    expect(stateView({ kind: "state_change", to_state: "abstain" }).text).toBe("Unsure");
  });
});
