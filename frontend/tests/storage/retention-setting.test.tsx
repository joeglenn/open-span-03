/* The retention setting on the Watch view's stream settings: the honest label, the calm note when it is
 * empty (with the measured growth, or without a number before there is one), saving, a refusal that
 * puts focus back on the field, and that keeping everything never raises the settings marker. */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { HighDetail } from "@/features/detail/highDetail";
import type { StreamStorage } from "@/features/storage/retention";
import { RetentionSetting } from "@/features/storage/RetentionSetting";
import { WatchApiContext } from "@/features/watch/api-context";
import { createMockWatchApi } from "@/features/watch/api/mock/mockWatchApi";
import { StreamSettings } from "@/features/watch/StreamSettings";
import { USAGE } from "@/stories/fixtures/storage-data";

const SIZE = { default: 448, limit: 1920, steps: [448, 672, 896, 1280, 1920] };
const HD_UP = { configured: true, sleeping: false, reachable: true, model: "decision-4b-hd" } as HighDetail;
const [GATE, , , PORCH] = USAGE.streams as [StreamStorage, StreamStorage, StreamStorage, StreamStorage];

describe("the retention setting on the Watch view", () => {
  it("empty: keeping everything, with the measured growth, and no settings marker", async () => {
    const api = createMockWatchApi({ latencyMs: 0, renderFrames: false });
    const [stream] = await api.listStreams();
    if (!stream) throw new Error("no stream");
    const seen: unknown[][] = [];
    render(
      <WatchApiContext value={api}>
        <StreamSettings stream={{ ...stream, retention_days: null }} highDetail={HD_UP} frameSize={SIZE} onChanged={() => undefined} onItems={(i) => seen.push(i)} usage={GATE} />
      </WatchApiContext>,
    );
    const group = screen.getByTestId("stream-settings");
    const setting = within(group).getByTestId("retention-setting");
    expect(within(setting).getByLabelText("Keep history for (days)")).toHaveValue("");
    expect(within(setting).getByTestId("retention-note")).toHaveTextContent("Keeping everything: about 410 MB a day at the current rate.");
    // a choice, not a problem: nothing in the settings counts for the marker
    expect(group.querySelectorAll("[data-settings-item]")).toHaveLength(0);
    expect(seen.at(-1) ?? []).toEqual([]);
  });

  it("saves a number on the stream, then says what it removes", async () => {
    const user = userEvent.setup();
    const api = createMockWatchApi({ latencyMs: 0, renderFrames: false });
    const [stream] = await api.listStreams();
    if (!stream) throw new Error("no stream");
    const update = vi.spyOn(api, "updateStream");
    const changed = vi.fn();
    render(
      <WatchApiContext value={api}>
        <StreamSettings stream={{ ...stream, retention_days: null }} highDetail={HD_UP} frameSize={SIZE} onChanged={changed} usage={PORCH} />
      </WatchApiContext>,
    );
    const setting = screen.getByTestId("retention-setting");
    expect(within(setting).getByTestId("retention-note")).toHaveTextContent("grows for as long as the stream runs");
    const save = within(setting).getByRole("button", { name: "Save" });
    expect(save).toBeDisabled(); // nothing changed yet
    await user.type(within(setting).getByLabelText("Keep history for (days)"), "7");
    await user.click(save);
    await waitFor(() => {
      expect(update).toHaveBeenCalledWith(stream.id, { retention_days: 7 });
    });
    expect(changed).toHaveBeenCalled();
    expect(await within(setting).findByRole("status")).toHaveTextContent("Saved.");
    expect(within(setting).getByTestId("retention-note")).toHaveTextContent("History older than 7 days is removed");
  });

  it("a refusal shows the reason and puts focus back on the field", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn(() => Promise.reject(new Error("Invalid request. retention_days must be from 1 to 36500")));
    render(<RetentionSetting value={3} onSave={onSave} />);
    const field = screen.getByLabelText("Keep history for (days)");
    expect(field).toHaveValue("3");
    await user.clear(field);
    await user.type(field, "9");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/retention_days must be from 1 to 36500/)).toBeInTheDocument();
    await waitFor(() => {
      expect(field).toHaveFocus();
    });
    expect(field).toHaveAttribute("aria-invalid", "true");
  });

  it("a value out of range is refused before it is sent", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn(() => Promise.resolve());
    render(<RetentionSetting value={null} onSave={onSave} />);
    const field = screen.getByLabelText("Keep history for (days)");
    await user.type(field, "0{Enter}");
    expect(onSave).not.toHaveBeenCalled();
    expect(screen.getByText(/Whole days from 1 to 36500/)).toBeInTheDocument();
    expect(field).toHaveFocus();
  });
});
