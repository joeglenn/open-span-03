import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { AskCard } from "@/components/ask-card/AskCard";
import { Sparkline } from "@/components/ask-card/Sparkline";
import { containRect } from "@/components/video-stage/geometry";
import { OverlayControls } from "@/components/video-stage/OverlayControls";
import { VideoStage } from "@/components/video-stage/VideoStage";
import { LibraryPage } from "@/features/library/LibraryPage";
import { AddAsk } from "@/features/watch/AddAsk";
import { AdvancedDrawer } from "@/features/watch/AdvancedDrawer";
import { WatchApiContext } from "@/features/watch/api-context";
import { heuristicCompile } from "@/features/watch/api/mock/compile";
import { createMockWatchApi } from "@/features/watch/api/mock/mockWatchApi";
import type { WatchApi } from "@/features/watch/api/WatchApi";
import { EventList } from "@/features/watch/EventList";
import { commandFor, ownsKey } from "@/features/watch/keyboard";
import { LivePage } from "@/features/watch/LivePage";
import { formatTimecode } from "@/lib/time";

function withApi(api: WatchApi, ui: ReactNode, at = "/") {
  return render(
    <WatchApiContext value={api}>
      <MemoryRouter initialEntries={[at]}>{ui}</MemoryRouter>
    </WatchApiContext>,
  );
}

const quietApi = (scenario: Parameters<typeof createMockWatchApi>[0] = {}) =>
  createMockWatchApi({ latencyMs: 0, renderFrames: false, ...scenario });

describe("AskCard", () => {
  const base = {
    question: "Is there a person?",
    index: 1,
    sparkline: [0.2, 0.8, 0.9],
    rate: 2.1,
    target: "person",
    enabled: true,
    onToggle: vi.fn(),
    onEdit: vi.fn(),
    onDelete: vi.fn(),
  };

  it("shows the answer as words with its confidence, the rate and what it locates", () => {
    render(<AskCard {...base} answer={{ tone: "yes", text: "Yes", confidence: 0.91 }} />);
    const card = screen.getByRole("article", { name: "Is there a person?" });
    expect(within(card).getByText("Yes")).toBeInTheDocument();
    expect(within(card).getByText("91%")).toBeInTheDocument();
    expect(within(card).getByText("2.1/s")).toBeInTheDocument();
    expect(within(card).getByTitle("Locates “person”")).toHaveTextContent("locates person");
  });

  it("says Off when disabled and Waiting before the first answer", () => {
    const { rerender } = render(<AskCard {...base} enabled={false} answer={null} />);
    expect(screen.getByText("Off")).toBeInTheDocument();
    rerender(<AskCard {...base} answer={null} />);
    expect(screen.getByText("Waiting…")).toBeInTheDocument();
  });

  it("turns on and off with its switch and offers edit, move and delete", async () => {
    const onToggle = vi.fn();
    const onDelete = vi.fn();
    render(<AskCard {...base} onToggle={onToggle} onDelete={onDelete} answer={null} onMoveDown={vi.fn()} />);
    await userEvent.click(screen.getByRole("switch", { name: "Ask on" }));
    expect(onToggle).toHaveBeenCalledWith(false);
    await userEvent.click(screen.getByRole("button", { name: "More for “Is there a person?”" }));
    expect(screen.getByRole("menuitem", { name: "Move up" })).toHaveAttribute("data-disabled");
    await userEvent.click(screen.getByRole("menuitem", { name: "Delete" }));
    expect(onDelete).toHaveBeenCalled();
  });

  it("draws a sparkline of the values it gets", () => {
    const { container } = render(<Sparkline values={[0, 0.5, 1]} />);
    expect(container.querySelector("svg")).toHaveAttribute("data-points", "3");
  });
});

describe("VideoStage", () => {
  it("shows the timecode in tabular figures with fps and answers/s", () => {
    render(
      <VideoStage
        source={{ kind: "none" }}
        timeMs={22_400}
        playing={false}
        answersPerSecond={2.14}
        layers={[]}
        opacity={0.6}
      />,
    );
    expect(screen.getByTestId("timecode")).toHaveTextContent("00:22.4");
    expect(screen.getByTestId("stage-rates")).toHaveTextContent("5 fps analysis · 2.1 answers/s");
    expect(screen.getByText("No picture for this stream.")).toBeInTheDocument();
  });

  it("fits overlays to the letterboxed picture", () => {
    expect(containRect(1600, 900, 16 / 9)).toEqual({ x: 0, y: 0, w: 1600, h: 900 });
    expect(containRect(1000, 900, 16 / 9)).toEqual({ x: 0, y: 168.75, w: 1000, h: 562.5 });
    expect(containRect(1600, 900, 4 / 3)).toEqual({ x: 200, y: 0, w: 1200, h: 900 });
  });

  it("formats long timecodes", () => {
    expect(formatTimecode(7_265_300)).toBe("2:01:05.3");
    expect(formatTimecode(65_000, false)).toBe("01:05");
  });
});

describe("OverlayControls", () => {
  it("has a legend, an opacity slider and one toggle per ask", async () => {
    const onToggle = vi.fn();
    const onOpacity = vi.fn();
    render(
      <OverlayControls
        toggles={[{ id: "a1", label: "person", on: true }]}
        onToggle={onToggle}
        opacity={0.6}
        onOpacity={onOpacity}
      />,
    );
    expect(screen.getByText("Located box")).toBeInTheDocument();
    expect(screen.getByTestId("overlay-legend")).not.toHaveTextContent("Detector");
    expect(screen.getByRole("slider", { name: "Opacity" })).toHaveValue("60");
    await userEvent.click(screen.getByRole("checkbox", { name: /person/ }));
    expect(onToggle).toHaveBeenCalledWith("a1", false);
  });
});

describe("AddAsk", () => {
  it("compiles, previews in one line, then saves", async () => {
    const onSave = vi.fn(() => Promise.resolve());
    withApi(quietApi(), <AddAsk streamId="s1" onSave={onSave} onAdvanced={vi.fn()} />);
    await userEvent.type(screen.getByRole("textbox", { name: "Ask anything about this stream" }), "Is there a person?");
    await userEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(await screen.findByTestId("ask-preview-line")).toHaveTextContent("Yes/No · checks 2x/s · locates 'person'");
    await userEvent.click(screen.getByRole("button", { name: "Save ask" }));
    await waitFor(() => {
      expect(onSave).toHaveBeenCalledWith("Is there a person?", expect.objectContaining({ kind: "bool", target: "person" }));
    });
    expect(screen.queryByTestId("ask-preview")).not.toBeInTheDocument();
  });

  it("asks for a question instead of sending an empty one", async () => {
    withApi(quietApi(), <AddAsk streamId="s1" onSave={vi.fn()} onAdvanced={vi.fn()} />);
    await userEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Type a question first");
  });

  it("hands the compiled spec to the Advanced drawer", async () => {
    const onAdvanced = vi.fn();
    withApi(quietApi(), <AddAsk streamId="s1" onSave={vi.fn()} onAdvanced={onAdvanced} />);
    await userEvent.type(screen.getByRole("textbox", { name: "Ask anything about this stream" }), "How many animals?{Enter}");
    await userEvent.click(await screen.findByRole("button", { name: "Advanced…" }));
    expect(onAdvanced).toHaveBeenCalledWith("How many animals?", expect.objectContaining({ kind: "count", target: "animal" }));
  });
});

describe("AdvancedDrawer", () => {
  it("edits every field and blocks saving until the backend rules pass", async () => {
    const onSave = vi.fn(() => Promise.resolve());
    const onOpenChange = vi.fn();
    render(
      <AdvancedDrawer
        open
        onOpenChange={onOpenChange}
        title="Edit ask"
        question="Is there a person?"
        spec={heuristicCompile("Is there a person?")}
        onSave={onSave}
      />,
    );
    const drawer = screen.getByRole("dialog", { name: "Edit ask" });
    const cadence = within(drawer).getByLabelText("Checks per second");
    await userEvent.clear(cadence);
    await userEvent.type(cadence, "9");
    await userEvent.click(within(drawer).getByRole("button", { name: "Save ask" }));
    expect(onSave).not.toHaveBeenCalled();
    expect(cadence).toHaveAccessibleDescription("Use 0.2 to 5 checks per second.");
    await userEvent.clear(cadence);
    await userEvent.type(cadence, "0.5");
    await userEvent.click(within(drawer).getByLabelText("Raise an alert"));
    await userEvent.click(within(drawer).getByRole("button", { name: "Save ask" }));
    await waitFor(() => {
      expect(onSave).toHaveBeenCalledWith(
        "Is there a person?",
        expect.objectContaining({ cadence_hz: 0.5, alert: { on: "yes", min_duration_s: 2, cooldown_s: 60 } }),
      );
    });
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("keeps options between 2 and 24 and the aggregate fitting the kind", async () => {
    render(
      <AdvancedDrawer
        open
        onOpenChange={vi.fn()}
        title="New ask: Advanced"
        question="Is there a person?"
        spec={heuristicCompile("Is there a person?")}
        onSave={vi.fn(() => Promise.resolve())}
      />,
    );
    await userEvent.selectOptions(screen.getByLabelText("Kind"), "count");
    expect(screen.getByLabelText("Aggregate")).toHaveValue("median");
    await userEvent.click(screen.getByRole("button", { name: "Remove option C" }));
    expect(screen.getByRole("button", { name: "Remove option B" })).toBeDisabled();
  });
});

describe("EventList", () => {
  const asks = [
    { id: "a1", stream_id: "s", question: "Is there a person?", spec: heuristicCompile("Is there a person?"), enabled: true, position: 0, created_at: "" },
  ];
  const events = [
    { id: "e1", ask_id: "a1", kind: "state_change" as const, to: "on", t_ms: 13_000 },
    { id: "e2", ask_id: "a1", kind: "state_change" as const, to: "off", t_ms: 22_000 },
  ];

  it("shows a pending event as 'checking' and a taken-back one struck through", () => {
    render(
      <EventList
        events={[
          { id: "e1", ask_id: "a1", kind: "state_change", to: "on", t_ms: 13_000, pending: true, confirmed: null },
          { id: "e2", ask_id: "a1", kind: "state_change", to: "off", t_ms: 22_000, pending: false, confirmed: false },
        ]}
        asks={asks}
        onSeek={vi.fn()}
      />,
    );
    expect(screen.getByText("checking").closest("button")).toHaveAttribute("data-pending", "true");
    expect(screen.getByText("taken back").closest("button")).toHaveAttribute("data-rejected", "true");
    expect(screen.getByTestId("event-announcer")).toHaveTextContent("(taken back)");
  });

  it("lists events newest first, announces the newest, and seeks on click", async () => {
    const onSeek = vi.fn();
    render(<EventList events={events} asks={asks} onSeek={onSeek} />);
    const items = screen.getAllByRole("button");
    // jsdom joins inline text without the spaces a browser keeps.
    expect(items[0]).toHaveAccessibleName(/00:22\.0\s*Is there a person\?\s*changed, now\s*No/);
    expect(screen.getByTestId("event-announcer")).toHaveTextContent("22 seconds: Is there a person? changed, now no.");
    await userEvent.click(items[1] ?? items[0] ?? document.body);
    expect(onSeek).toHaveBeenCalledWith(13_000);
  });
});

describe("keyboard", () => {
  const none = { ctrl: false, meta: false, alt: false };

  it("maps space, J/K/L, brackets and Shift+digits", () => {
    expect(commandFor(" ", none)).toEqual({ type: "toggle-play" });
    expect(commandFor("k", none)).toEqual({ type: "toggle-play" });
    expect(commandFor("j", none)).toEqual({ type: "seek", deltaMs: -5000 });
    expect(commandFor("L", none)).toEqual({ type: "seek", deltaMs: 5000 });
    expect(commandFor("[", none)).toEqual({ type: "zoom", factor: 2 });
    expect(commandFor("]", none)).toEqual({ type: "zoom", factor: 0.5 });
    // Review L9: a bare digit must not restart the pipeline; Shift+digit (by key code) does.
    expect(commandFor("3", none, "Digit3")).toBeNull();
    expect(commandFor("#", { ...none, shift: true }, "Digit3")).toEqual({ type: "toggle-ask", index: 2 });
    expect(commandFor(")", { ...none, shift: true }, "Digit0")).toBeNull();
    expect(commandFor("j", { ...none, ctrl: true })).toBeNull();
  });

  it("leaves keys to fields, menus, dialogs, and space to buttons", () => {
    document.body.innerHTML = `<input id="t"/><input id="c" type="checkbox"/><button id="b">x</button><div role="dialog"><span id="d"></span></div><span id="s"></span>`;
    const el = (id: string) => document.getElementById(id);
    expect(ownsKey(el("t"), "j")).toBe(true);
    expect(ownsKey(el("c"), "j")).toBe(false);
    expect(ownsKey(el("c"), " ")).toBe(true);
    expect(ownsKey(el("b"), " ")).toBe(true);
    expect(ownsKey(el("b"), "j")).toBe(false);
    expect(ownsKey(el("d"), "1")).toBe(true);
    expect(ownsKey(el("s"), " ")).toBe(false);
    document.body.innerHTML = "";
  });
});

describe("Live page", () => {
  it("shows the designed empty state without streams", async () => {
    withApi(quietApi({ scenario: "empty" }), <LivePage />, "/live");
    expect(await screen.findByText("Nothing is being watched yet")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Upload a video" })).toHaveAttribute("href", "/library");
  });

  it("shows an error with a retry when the API cannot be reached", async () => {
    withApi(quietApi({ scenario: "error" }), <LivePage />, "/live");
    expect(await screen.findByText("Cannot reach Open-Span-03")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });

  it("loads the demo stream with its asks, ribbon tracks and overlay", async () => {
    withApi(quietApi(), <LivePage />, "/live");
    expect(await screen.findByRole("article", { name: "Is there a person?" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Live" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Decision ribbon" })).toBeInTheDocument();
    await waitFor(() => {
      const row = screen.getAllByTestId(/^ribbon-track-/)[0];
      expect(Number(row?.dataset.decisions)).toBeGreaterThan(100);
    });
    expect(screen.getByRole("group", { name: "Overlay" })).toBeInTheDocument();
  });

  it("says when inference is unavailable", async () => {
    withApi(quietApi({ scenario: "paused" }), <LivePage />, "/live");
    expect(await screen.findByText("Inference is unavailable")).toBeInTheDocument();
  });

  it("says when it is offline and offers a retry", async () => {
    withApi(quietApi({ scenario: "offline" }), <LivePage />, "/live");
    expect(await screen.findByTestId("banner-offline", undefined, { timeout: 3000 })).toHaveTextContent("Offline");
    expect(screen.getByRole("button", { name: "Retry now" })).toBeInTheDocument();
  });
});

describe("Library", () => {
  it("uploads a file and opens it on the Live page", async () => {
    const api = quietApi({ scenario: "empty" });
    withApi(
      api,
      <Routes>
        <Route path="/library" element={<LibraryPage />} />
        <Route path="/live/:streamId" element={<LivePage />} />
      </Routes>,
      "/library",
    );
    expect(await screen.findByText("The library is empty")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Upload and watch" }));
    expect(screen.getByLabelText("Video file")).toHaveAccessibleDescription("Choose a video file.");
    await userEvent.upload(screen.getByLabelText("Video file"), new File(["x"], "dock camera.mp4", { type: "video/mp4" }));
    await userEvent.click(screen.getByRole("button", { name: "Upload and watch" }));
    expect(await screen.findByText("dock camera")).toBeInTheDocument();
    expect(await screen.findByText("No asks yet")).toBeInTheDocument();
  });
});
