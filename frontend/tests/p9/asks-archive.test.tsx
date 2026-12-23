import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { describe, expect, it } from "vitest";

import { WatchApiContext } from "@/features/watch/api-context";
import { createMockWatchApi } from "@/features/watch/api/mock/mockWatchApi";
import { LivePage } from "@/features/watch/LivePage";
import { FAKE_STATUS } from "@/stories/fixtures/fakeApi";

import { mockApi } from "../helpers";

function firstMenu(list: HTMLElement): HTMLElement {
  const [first] = within(list).getAllByRole("button", { name: /^More for/ });
  if (!first) throw new Error("no ask menu");
  return first;
}

async function open() {
  const api = createMockWatchApi({ latencyMs: 0, renderFrames: false, scenario: "default" });
  const [stream] = await api.listStreams();
  if (!stream) throw new Error("no stream");
  mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: FAKE_STATUS } : undefined));
  render(
    <WatchApiContext value={api}>
      <MemoryRouter initialEntries={[`/live/${stream.id}`]}>
        <Routes>
          <Route path="/live/:streamId?" element={<LivePage />} />
        </Routes>
      </MemoryRouter>
    </WatchApiContext>,
  );
  const list = await screen.findByRole("list", { name: "Asks" });
  return { api, stream, list };
}

describe("asks: archive keeps history, delete erases it", () => {
  it("Archive removes the ask from the list, keeps it under Archived, and Restore brings it back switched off", async () => {
    const { api, stream, list } = await open();
    const question = within(list).getAllByRole("listitem")[0]?.querySelector("p, h3, span")?.textContent ?? "";
    const before = (await api.listAsks(stream.id)).length;
    await userEvent.click(firstMenu(list));
    await userEvent.click(screen.getByRole("menuitem", { name: "Archive" }));
    await waitFor(() => {
      expect(within(screen.getByRole("list", { name: "Asks" })).getAllByRole("listitem")).toHaveLength(before - 1);
    });
    const archived = await screen.findByTestId("archived-asks");
    expect(archived).toHaveTextContent("Archived (1)");
    expect((await api.listAsks(stream.id)).length).toBe(before - 1);
    expect((await api.listAsks(stream.id, undefined, true)).length).toBe(before);
    await userEvent.click(within(archived).getByText(/Archived \(1\)/));
    expect(question).not.toBe("");
    await userEvent.click(within(archived).getByRole("button", { name: /Restore/ }));
    await waitFor(() => {
      expect(within(screen.getByRole("list", { name: "Asks" })).getAllByRole("listitem")).toHaveLength(before);
    });
    const restored = (await api.listAsks(stream.id)).find((a) => a.archived_at === null && !a.enabled);
    expect(restored, "restored, still switched off").toBeDefined();
    await waitFor(() => {
      expect(screen.queryByTestId("archived-asks")).toBeNull();
    });
  });

  it("Delete's confirmation says plainly that readings and events are erased, and offers Archive instead", async () => {
    const { api, stream, list } = await open();
    const before = (await api.listAsks(stream.id)).length;
    await userEvent.click(firstMenu(list));
    await userEvent.click(screen.getByRole("menuitem", { name: "Delete" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("its readings and events are erased for good");
    expect(dialog).toHaveTextContent("Nothing brings them back");
    expect(dialog).not.toHaveTextContent("past answers stay");
    await userEvent.click(within(dialog).getByRole("button", { name: "Archive instead" }));
    await waitFor(() => {
      expect(screen.getByTestId("archived-asks")).toBeInTheDocument();
    });
    expect((await api.listAsks(stream.id, undefined, true)).length).toBe(before);
  });

  it("a failed archive brings back only its own ask, not one archived meanwhile", async () => {
    const { api, list } = await open();
    const items = () => within(screen.getByRole("list", { name: "Asks" })).getAllByRole("listitem");
    const before = items().length;
    const update = api.updateAsk.bind(api);
    let failFirst: (e: Error) => void = () => undefined;
    let calls = 0;
    api.updateAsk = (streamId, askId, patch) =>
      ++calls === 1
        ? new Promise((_r, reject) => {
            failFirst = reject;
          })
        : update(streamId, askId, patch);
    await userEvent.click(firstMenu(list)); // the first archive hangs, then fails
    await userEvent.click(screen.getByRole("menuitem", { name: "Archive" }));
    await userEvent.click(firstMenu(screen.getByRole("list", { name: "Asks" }))); // the second goes through
    await userEvent.click(screen.getByRole("menuitem", { name: "Archive" }));
    await waitFor(() => {
      expect(screen.getByTestId("archived-asks")).toHaveTextContent("Archived (1)");
    });
    failFirst(new Error("boom"));
    await waitFor(() => {
      expect(items()).toHaveLength(before - 1);
    });
  });
});
