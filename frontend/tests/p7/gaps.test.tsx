/*
 * Test gaps of the previous frontend batch, as component tests where the e2e stack cannot
 * produce the state: its fast endpoint is a truth server, there is no deep model, so no
 * event is ever `pending` and no answer is ever taken back. The WebSocket is the test
 * double (`connectRun`) already used by the store tests; everything else is the real
 * Watch view. (The e2e part, on the real backend, is e2e/p7.spec.ts.)
 */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { DecisionRibbon } from "@/components/decision-ribbon/DecisionRibbon";
import { WatchApiContext } from "@/features/watch/api-context";
import { createMockWatchApi } from "@/features/watch/api/mock/mockWatchApi";
import type { BeatEvent, BeatMessage } from "@/features/watch/api/types";
import type { RunSocketHandlers, WatchApi } from "@/features/watch/api/WatchApi";
import { LivePage } from "@/features/watch/LivePage";
import { Track } from "@/features/watch/store/track";

import { mockApi, STATUS } from "../helpers";

/** The mock Watch API with an empty history and a socket the test drives by hand. */
function drivenApi() {
  const base = createMockWatchApi({ latencyMs: 0, renderFrames: false });
  const sockets: RunSocketHandlers[] = [];
  const api: WatchApi = {
    ...base,
    getEvents: () => Promise.resolve([]),
    connectRun: (_run, _since, handlers) => {
      sockets.push(handlers);
      return {
        close: () => {
          const i = sockets.indexOf(handlers);
          if (i >= 0) sockets.splice(i, 1);
        },
      };
    },
  };
  return { api, sockets };
}

function mount(api: WatchApi) {
  mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: STATUS } : undefined));
  return render(
    <WatchApiContext value={api}>
      <MemoryRouter initialEntries={["/live"]}>
        <LivePage />
      </MemoryRouter>
    </WatchApiContext>,
  );
}

function beat(t: number, askId: string, events: BeatEvent[]): BeatMessage {
  return {
    type: "beat",
    t_ms: t,
    effective_hz: 5,
    asks: [{ ask_id: askId, answer: "yes", confidence: 0.9, state: "on", carried: false, probs: {} }],
    loc: [],
    events,
  };
}

const markers = () => Number(screen.getByTestId("ribbon-canvas").getAttribute("data-markers"));

describe("an event that arrives pending, then confirmed, and one that is taken back", () => {
  it("shows checking, then a normal row; a taken-back row is struck through and its ribbon marker is dropped", async () => {
    const { api, sockets } = drivenApi();
    const streams = await api.listStreams();
    const asks = await api.listAsks(streams[0]?.id ?? "");
    const ask = asks[0];
    if (!ask) throw new Error("the mock stream has no asks");
    mount(api);
    await screen.findByRole("article", { name: ask.question });
    await waitFor(() => {
      expect(sockets).toHaveLength(1);
    });
    const socket = sockets[0];
    if (!socket) throw new Error("no socket");
    const send = (message: BeatMessage) => {
      act(() => {
        socket.onMessage(message);
      });
    };
    act(() => {
      socket.onOpen();
    });
    const t0 = 600_000;
    const base = markers();
    const events = () => screen.getByRole("list", { name: "Events, newest first" });

    // 1. A state change the deep model is still checking: "checking", and a marker.
    send(beat(t0, ask.id, [{ id: "ev-a", ask_id: ask.id, kind: "state_change", to: "on", t_ms: t0, pending: true, confirmed: null }]));
    const pending = await within(events()).findByText("checking");
    expect(pending.closest("button")).toHaveAttribute("data-pending", "true");
    expect(screen.getByTestId("event-announcer")).toHaveTextContent("(being checked)");
    expect(markers()).toBe(base + 1);

    // 2. The verdict arrives with the same id: confirmed. The row is a normal row now.
    send(beat(t0 + 200, ask.id, [{ id: "ev-a", ask_id: ask.id, kind: "state_change", to: "on", t_ms: t0, pending: false, confirmed: true }]));
    await waitFor(() => {
      expect(within(events()).queryByText("checking")).toBeNull();
    });
    const confirmedRow = within(events()).getAllByRole("button").find((b) => b.getAttribute("title")?.includes("changed"));
    expect(confirmedRow).not.toHaveAttribute("data-rejected");
    expect(confirmedRow).not.toHaveAttribute("data-pending");
    expect(within(events()).queryByText("taken back")).toBeNull();
    expect(markers()).toBe(base + 1);

    // 3. Another change is checked, then taken back: struck through, no marker on the ribbon.
    send(beat(t0 + 400, ask.id, [{ id: "ev-b", ask_id: ask.id, kind: "state_change", to: "off", t_ms: t0 + 400, pending: true, confirmed: null }]));
    await within(events()).findByText("checking");
    expect(markers()).toBe(base + 2);
    send(beat(t0 + 600, ask.id, [{ id: "ev-b", ask_id: ask.id, kind: "state_change", to: "off", t_ms: t0 + 400, pending: false, confirmed: false }]));
    const taken = await within(events()).findByText("taken back");
    const row = taken.closest("button");
    expect(row).toHaveAttribute("data-rejected", "true");
    expect(within(row as HTMLElement).getByText(ask.question)).toHaveClass("line-through");
    expect(screen.getByTestId("event-announcer")).toHaveTextContent("(taken back)");
    expect(within(events()).queryByText("checking")).toBeNull();
    expect(markers()).toBe(base + 1);

    // A replay of the old pending copy (a reconnect) never undoes the verdict.
    send(beat(t0 + 400, ask.id, [{ id: "ev-b", ask_id: ask.id, kind: "state_change", to: "off", t_ms: t0 + 400, pending: true, confirmed: null }]));
    expect(within(events()).queryByText("checking")).toBeNull();
    expect(markers()).toBe(base + 1);
  });
});

describe("the ribbon's 'cannot tell'", () => {
  function ribbon() {
    const track = new Track(1_000);
    // 0-9 s: yes. 10-19 s: abstained (cannot tell, hollow). 20-29 s: no.
    for (let t = 0; t < 30_000; t += 200) track.insert(t, t < 10_000 ? "yes" : t < 20_000 ? null : "no", t >= 10_000 && t < 20_000 ? 0.4 : 0.9, false);
    const spec = {
      kind: "bool" as const,
      probe: "Is there a person?",
      options: [
        { label: "A", key: "yes", description: "Yes." },
        { label: "B", key: "no", description: "No." },
        { label: "C", key: "abstain", description: "Cannot tell." },
      ],
    };
    return render(
      <DecisionRibbon
        tracks={[{ id: "a1", label: "Is there a person?", spec: spec as never, track, history: undefined, enabled: true }]}
        events={[]}
        version={0}
        view={{ start: 0, end: 30_000 }}
        onViewChange={() => undefined}
        playhead={0}
        onScrub={() => undefined}
        head={30_000}
        live={false}
        onLive={() => undefined}
      />,
    );
  }

  it("says 'Cannot tell' (with the confidence) for an abstained beat, and the answer elsewhere", () => {
    ribbon();
    const canvas = screen.getByTestId("ribbon-canvas");
    // jsdom has no layout: give the canvas a 600 px width so 20 ms of media is a pixel.
    canvas.getBoundingClientRect = () => ({ left: 0, top: 0, right: 600, bottom: 80, width: 600, height: 80, x: 0, y: 0, toJSON: () => ({}) });
    fireEvent.pointerMove(canvas, { clientX: 300, clientY: 20 }); // 15 s
    const tip = screen.getByRole("tooltip");
    expect(tip).toHaveTextContent("Cannot tell");
    expect(tip).toHaveTextContent("40%");
    fireEvent.pointerMove(canvas, { clientX: 100, clientY: 20 }); // 5 s
    expect(screen.getByRole("tooltip")).not.toHaveTextContent("Cannot tell");
    expect(screen.getByRole("tooltip")).toHaveTextContent(/yes/i);
  });
});
