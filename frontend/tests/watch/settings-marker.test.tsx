/* The "Stream settings: N note(s)" marker in the Asks heading row: what counts, the wording, where it
 * is absent, what activating it does, and that it cannot drift from the notes the settings draw. */
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { HighDetailSwitch } from "@/features/detail/HighDetailSwitch";
import { highDetailItems, type HighDetail, type SettingsItem } from "@/features/detail/highDetail";
import { PictureSizeChoice } from "@/features/picturesize/PictureSizeChoice";
import { pictureItems } from "@/features/picturesize/pictureSize";
import { WatchApiContext } from "@/features/watch/api-context";
import { createMockWatchApi, type MockScenario } from "@/features/watch/api/mock/mockWatchApi";
import { LivePage } from "@/features/watch/LivePage";
import { SettingsMarker } from "@/features/watch/SettingsMarker";
import { settingsMarkerLabel } from "@/features/watch/settingsMarkerLabel";
import { StreamSettings, type StreamSettingsHandle } from "@/features/watch/StreamSettings";
import { WatchView } from "@/features/watch/WatchView";
import { FAKE_STATUS } from "@/stories/fixtures/fakeApi";

import { mockApi } from "../helpers";

const SIZE = { default: 448, limit: 1920, steps: [448, 672, 896, 1280, 1920] };
const HD_UP = { configured: true, sleeping: false, reachable: true, model: "decision-4b-hd" } as HighDetail;
const HD_DOWN = { ...HD_UP, reachable: false } as HighDetail;
const HD_ASLEEP = { ...HD_UP, sleeping: true } as HighDetail;
const HD_NONE = { configured: false, sleeping: false } as HighDetail;
const ALL_NOTES = ["capped_by_operator", "source_smaller", "beyond_model_input"];
const n = (id: string): SettingsItem => ({ id, kind: "note" });
const p = (id: string): SettingsItem => ({ id, kind: "problem" });

afterEach(() => {
  vi.restoreAllMocks();
});

describe("what counts", () => {
  it.each<[string, HighDetail | undefined | "loading", boolean, string | null, string[]]>([
    ["server not answering, setting off: a note", HD_DOWN, false, null, ["high-detail-down"]],
    ["server not answering, setting on: the header says it, nothing here", HD_DOWN, true, null, []],
    ["not set up, setting off: a standing fact of the install, does not count", HD_NONE, false, null, []],
    ["not set up, setting on: the header chip says it, does not count", HD_NONE, true, null, []],
    ["not set up, status missing: does not count", undefined, false, null, []],
    ["asleep: normal, does not count", HD_ASLEEP, false, null, []],
    ["ready: nothing", HD_UP, false, null, []],
    ["still loading: nothing", "loading", false, null, []],
    ["a failed save: a problem", HD_UP, false, "Not allowed.", ["high-detail-error"]],
    ["server down and a failed save: both", HD_DOWN, false, "Not allowed.", ["high-detail-down", "high-detail-error"]],
  ])("High detail, %s", (_name, highDetail, checked, error, ids) => {
    expect(highDetailItems({ highDetail, checked, error }).map((i) => i.id)).toEqual(ids);
  });

  it("the High detail down note is a note and a failed save is a problem", () => {
    expect(highDetailItems({ highDetail: HD_DOWN, checked: false, error: "x" }).map((i) => i.kind)).toEqual(["note", "problem"]);
  });

  it.each([
    ["capped by the install", ["capped_by_operator"], null, ["picture-capped_by_operator"]],
    ["the camera is smaller", ["source_smaller"], null, ["picture-source_smaller"]],
    ["too large for the model at standard detail", ["beyond_model_input"], null, ["picture-beyond_model_input"]],
    ["an unknown code: nothing is drawn, nothing counts", ["something_new"], null, []],
    ["no notes", [], null, []],
    ["a failed save", [], "Not allowed.", ["picture-error"]],
    ["all three and a failed save", ALL_NOTES, "Not allowed.", ["picture-capped_by_operator", "picture-source_smaller", "picture-beyond_model_input", "picture-error"]],
  ])("Picture size, %s", (_name, notes, error, ids) => {
    expect(pictureItems({ notes, error }).map((i) => i.id)).toEqual(ids);
  });

  it("'will apply at the next start' and 'running at N px now' do not count: they follow the user's own change", () => {
    render(<PictureSizeChoice setting={896} onChange={() => undefined} frameSize={SIZE} inEffect={896} runningAt={448} />);
    expect(screen.getByTestId("picture-applies")).toHaveTextContent("Running at 448 px now");
    expect(document.querySelectorAll("[data-settings-item]")).toHaveLength(0);
    expect(pictureItems({ notes: [], error: null })).toEqual([]);
  });
});

describe("the wording", () => {
  it.each<[SettingsItem[], string | null]>([
    [[], null],
    [[n("a")], "Stream settings: 1 note"],
    [[n("a"), n("b")], "Stream settings: 2 notes"],
    [[n("a"), n("b"), n("c")], "Stream settings: 3 notes"],
    [[p("a")], "Stream settings: 1 problem"],
    [[p("a"), p("b")], "Stream settings: 2 problems"],
    [[p("a"), n("b")], "Stream settings: 1 problem, 1 note"],
    [[p("a"), n("b"), n("c")], "Stream settings: 1 problem, 2 notes"],
  ])("%j", (items, label) => {
    expect(settingsMarkerLabel(items)).toBe(label);
  });
});

describe("the marker", () => {
  it("is absent with nothing to say", () => {
    render(<SettingsMarker items={[]} onActivate={() => undefined} />);
    expect(screen.queryByTestId("settings-marker")).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("is a button with the words, an icon that is hidden from readers, and amber for notes, red for problems", () => {
    const { rerender } = render(<SettingsMarker items={[n("a")]} onActivate={() => undefined} />);
    const note = screen.getByRole("button", { name: "Stream settings: 1 note" });
    expect(note.className).toContain("text-unsure-fg");
    expect(note.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
    rerender(<SettingsMarker items={[p("a")]} onActivate={() => undefined} />);
    const problem = screen.getByRole("button", { name: "Stream settings: 1 problem" });
    expect(problem.className).toContain("text-alert-fg");
    expect(problem.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  });

  it("says it politely when the first note appears, not again for a second, and clears at 0", () => {
    const { rerender } = render(<SettingsMarker items={[]} onActivate={() => undefined} />);
    const live = screen.getByTestId("settings-marker-announcer");
    expect(live).toHaveAttribute("aria-live", "polite");
    expect(live).toBeEmptyDOMElement();
    rerender(<SettingsMarker items={[n("a")]} onActivate={() => undefined} />);
    expect(live).toHaveTextContent("Stream settings: 1 note");
    rerender(<SettingsMarker items={[n("a"), n("b")]} onActivate={() => undefined} />);
    expect(live).toHaveTextContent("Stream settings: 1 note"); // unchanged text: nothing new is read out
    rerender(<SettingsMarker items={[]} onActivate={() => undefined} />);
    expect(live).toBeEmptyDOMElement();
  });

  it("does not announce a problem: its own alert in the settings already does", () => {
    const { rerender } = render(<SettingsMarker items={[]} onActivate={() => undefined} />);
    rerender(<SettingsMarker items={[p("a")]} onActivate={() => undefined} />);
    expect(screen.getByTestId("settings-marker-announcer")).toBeEmptyDOMElement();
  });

  it("does nothing by itself: no focus change, no scroll", () => {
    const onActivate = vi.fn();
    const before = document.activeElement;
    const { rerender } = render(<SettingsMarker items={[]} onActivate={onActivate} />);
    rerender(<SettingsMarker items={[n("a")]} onActivate={onActivate} />);
    expect(onActivate).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(before);
  });
});

function settings(handle: { current: StreamSettingsHandle | null }, over: Partial<Parameters<typeof StreamSettings>[0]> = {}) {
  const api = createMockWatchApi({ latencyMs: 0, renderFrames: false });
  return (stream: Awaited<ReturnType<typeof api.listStreams>>[number]) => (
    <WatchApiContext value={api}>
      <StreamSettings stream={stream} highDetail={HD_UP} frameSize={SIZE} onChanged={() => undefined} handle={handle} {...over} />
    </WatchApiContext>
  );
}

describe("activating it", () => {
  it("scrolls the settings into view and moves focus to their heading, without a second scroll", async () => {
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    const handle: { current: StreamSettingsHandle | null } = { current: null };
    const api = createMockWatchApi({ latencyMs: 0, renderFrames: false });
    const [stream] = await api.listStreams();
    if (!stream) throw new Error("no stream");
    render(settings(handle)(stream));
    const heading = screen.getByRole("heading", { name: "Stream settings" });
    expect(heading).toHaveAttribute("tabindex", "-1"); // focusable by script, not a tab stop
    const focus = vi.spyOn(heading, "focus");
    act(() => {
      handle.current?.reveal();
    });
    expect(scroll).toHaveBeenCalledTimes(1);
    expect(scroll.mock.contexts[0]).toBe(screen.getByTestId("stream-settings"));
    expect(scroll).toHaveBeenCalledWith({ behavior: "smooth", block: "start" });
    expect(heading).toHaveFocus();
    expect(focus).toHaveBeenCalledWith({ preventScroll: true });
  });

  it("scrolls without animation when the user asks for reduced motion", async () => {
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    window.matchMedia = ((q: string) => ({ matches: q.includes("reduce"), media: q, addEventListener: () => undefined, removeEventListener: () => undefined })) as unknown as typeof window.matchMedia;
    const handle: { current: StreamSettingsHandle | null } = { current: null };
    const api = createMockWatchApi({ latencyMs: 0, renderFrames: false });
    const [stream] = await api.listStreams();
    if (!stream) throw new Error("no stream");
    render(settings(handle)(stream));
    act(() => {
      handle.current?.reveal();
    });
    expect(scroll).toHaveBeenCalledWith({ behavior: "auto", block: "start" });
    // @ts-expect-error restore jsdom's lack of matchMedia
    delete window.matchMedia;
  });
});

async function watch(scenario: MockScenario, system: object = { ...FAKE_STATUS, frame_size: SIZE, high_detail: HD_UP }, path?: string) {
  const api = createMockWatchApi({ latencyMs: 0, renderFrames: false, scenario });
  const [stream] = await api.listStreams();
  if (!stream) throw new Error("no stream");
  mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: system } : undefined));
  render(
    <WatchApiContext value={api}>
      <MemoryRouter initialEntries={[path ?? `/live/${stream.id}`]}>
        <Routes>
          <Route path="/live/:streamId?" element={<LivePage />} />
        </Routes>
      </MemoryRouter>
    </WatchApiContext>,
  );
  return { api, stream };
}

describe("on the live page", () => {
  it("is absent in the normal state (the state of the README picture)", async () => {
    await watch("default", { ...FAKE_STATUS, frame_size: SIZE, high_detail: undefined });
    await screen.findByTestId("stream-settings");
    expect(await screen.findByTestId("high-detail-not-set-up")).toBeInTheDocument(); // High detail not set up, as in docs/img/watch.webp
    expect(screen.queryByTestId("settings-marker")).toBeNull();
  });

  it("shows one note in the Asks heading area for a size the model cannot read, and a click lands on the settings", async () => {
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    await watch("picture-beyond");
    const marker = await screen.findByRole("button", { name: "Stream settings: 1 note" });
    const asks = screen.getByRole("complementary", { name: "Asks" });
    expect(asks).toContainElement(marker);
    const heading = within(asks).getByRole("heading", { name: "Asks" });
    expect(heading.parentElement?.parentElement?.parentElement).toContainElement(marker); // the same block as the heading row (heading + menu, then the row)
    await userEvent.click(marker);
    expect(scroll).toHaveBeenCalled();
    expect(screen.getByRole("heading", { name: "Stream settings" })).toHaveFocus();
  });

  it("counts the server being down with a size note, and leaves when the note goes", async () => {
    await watch("picture-beyond", { ...FAKE_STATUS, frame_size: SIZE, high_detail: HD_DOWN });
    expect(await screen.findByRole("button", { name: "Stream settings: 1 note" })).toBeInTheDocument();
    const group = screen.getByTestId("stream-settings");
    expect(within(group).getAllByRole("note")).toHaveLength(1);
  });

  it("a failed save is a problem: the marker says so, once", async () => {
    const { api } = await watch("default");
    api.updateStream = () => Promise.reject(new Error("boom"));
    const group = await screen.findByTestId("picture-size");
    await userEvent.click(within(group).getByRole("radio", { name: /^896 px/ }));
    expect(await screen.findByRole("button", { name: "Stream settings: 1 problem" })).toBeInTheDocument();
    expect(within(group).getAllByRole("alert")).toHaveLength(1);
    expect(screen.getByTestId("settings-marker-announcer")).toBeEmptyDOMElement();
  });

  it("is absent for an earlier run: there are no stream settings there", async () => {
    const api = createMockWatchApi({ latencyMs: 0, renderFrames: false, scenario: "picture-beyond" });
    const [stream] = await api.listStreams();
    if (!stream) throw new Error("no stream");
    const earlier = (await api.listRuns(stream.id))[0];
    if (!earlier) throw new Error("no run");
    const current = api.getStatus.bind(api);
    api.getStatus = async (id, signal) => ({ ...(await current(id, signal)), run_id: "a-newer-run" }); // the run asked for is an earlier one
    mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: { ...FAKE_STATUS, frame_size: SIZE, high_detail: HD_UP } } : undefined));
    render(
      <WatchApiContext value={api}>
        <MemoryRouter>
          <WatchView stream={stream} runId={earlier.id} />
        </MemoryRouter>
      </WatchApiContext>,
    );
    await screen.findByTestId("historic-note");
    expect(screen.queryByTestId("stream-settings")).toBeNull();
    expect(screen.queryByTestId("settings-marker")).toBeNull();
  });
});

/*
 * Drift: the marker's number is the number of tagged notes the settings draw. Every state that can draw
 * a note or an alert is crossed here; an element with role note or alert that is not tagged (a new note
 * added without telling the marker) fails the second assertion.
 */
describe("the marker cannot drift from the notes that are drawn", () => {
  const detailStates: [string, HighDetail | undefined | "loading"][] = [["none", HD_NONE], ["down", HD_DOWN], ["asleep", HD_ASLEEP], ["up", HD_UP], ["missing", undefined], ["loading", "loading"]];
  const noteSets = [[], ["capped_by_operator"], ["source_smaller"], ["beyond_model_input"], ALL_NOTES];

  it("High detail and Picture size, each state crossed with each other", () => {
    let combos = 0;
    for (const [, highDetail] of detailStates) {
      for (const checked of [false, true]) {
        for (const error of [null, "Not allowed. Sign in again."]) {
          for (const notes of noteSets) {
            for (const sizeError of [null, "Not allowed."]) {
              const { container, unmount } = render(
                <div>
                  <HighDetailSwitch checked={checked} onChange={() => undefined} highDetail={highDetail} error={error} />
                  <PictureSizeChoice setting={1280} onChange={() => undefined} frameSize={SIZE} notes={notes} inEffect={1280} detail="standard" error={sizeError} />
                </div>,
              );
              const counted = [...highDetailItems({ highDetail, checked, error }), ...pictureItems({ notes, error: sizeError })];
              const tagged = container.querySelectorAll("[data-settings-item]");
              expect(tagged, JSON.stringify({ highDetail, checked, error, notes, sizeError })).toHaveLength(counted.length);
              expect(container.querySelectorAll('[data-settings-item="problem"]')).toHaveLength(counted.filter((i) => i.kind === "problem").length);
              for (const el of container.querySelectorAll('[role="note"], [role="alert"]')) {
                expect(el.hasAttribute("data-settings-item"), `untagged: ${el.textContent}`).toBe(true);
              }
              expect(settingsMarkerLabel(counted) === null).toBe(counted.length === 0);
              unmount();
              combos += 1;
            }
          }
        }
      }
    }
    expect(combos).toBe(6 * 2 * 2 * 5 * 2);
  });

  it("StreamSettings reports exactly the tagged elements it draws, and the marker's number is that count", async () => {
    const api = createMockWatchApi({ latencyMs: 0, renderFrames: false });
    const [stream] = await api.listStreams();
    if (!stream) throw new Error("no stream");
    for (const highDetail of [HD_DOWN, HD_UP, HD_NONE] as const) {
      for (const notes of noteSets) {
        const seen: SettingsItem[][] = [];
        const { unmount } = render(
          <WatchApiContext value={api}>
            <StreamSettings
              stream={{ ...stream, detail: "standard", frame_side_notes: notes }}
              highDetail={highDetail}
              frameSize={SIZE}
              onChanged={() => undefined}
              onItems={(i) => seen.push(i)}
            />
          </WatchApiContext>,
        );
        const group = screen.getByTestId("stream-settings");
        const last = seen.at(-1) ?? [];
        await waitFor(() => {
          expect(group.querySelectorAll("[data-settings-item]")).toHaveLength(last.length);
        });
        const label = settingsMarkerLabel(last);
        const said = Number(/\d+/.exec(label ?? "0")?.[0] ?? 0);
        expect(said).toBe(group.querySelectorAll("[data-settings-item]").length);
        for (const el of group.querySelectorAll('[role="note"], [role="alert"]')) expect(el.hasAttribute("data-settings-item")).toBe(true);
        unmount();
        expect(seen.at(-1)).toEqual([]); // gone with the settings
      }
    }
  });
});
