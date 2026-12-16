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
    // from keeping everything to a number removes history: a second, explicit step first
    const confirm = await within(setting).findByRole("alertdialog", { name: "Remove older history?" });
    expect(update).not.toHaveBeenCalled();
    await user.click(within(confirm).getByRole("button", { name: "Remove older history" }));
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

  it("a shorter value waits for the second step; the words name the date, what goes and when", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn(() => Promise.resolve());
    const now = () => new Date("2026-12-10T12:00:00Z");
    render(<RetentionSetting value={30} onSave={onSave} now={now} coolingOffHours={24} unackedExtraDays={30} />);
    const field = screen.getByLabelText("Keep history for (days)");
    await user.clear(field);
    await user.type(field, "2{Enter}");
    const confirm = await screen.findByRole("alertdialog", { name: "Remove older history?" });
    expect(confirm).toHaveFocus(); // a screen reader reads it at once
    expect(onSave).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull(); // its own button, not Save
    const text = confirm.textContent;
    expect(text).toMatch(/This stream's history from before .*8.* will be removed: readings, events with their pictures, boxes and heatmaps, frames and scene notes\. Each question's latest change is kept; unacknowledged alerts are kept 30 more days, then removed too\./);
    expect(text).toMatch(/This cannot be undone\. Removal starts .*11.*; change the setting back before then to keep it\./);
    // Escape goes back to the field, nothing saved
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(field).toHaveFocus();
    expect(onSave).not.toHaveBeenCalled();
    // again, and this time confirmed by keyboard
    await user.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByRole("alertdialog");
    await user.tab();
    expect(screen.getByRole("button", { name: "Remove older history" })).toHaveFocus();
    await user.keyboard("{Enter}");
    await waitFor(() => {
      expect(onSave).toHaveBeenCalledWith(2);
    });
  });

  it("raising or clearing the value saves directly", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn(() => Promise.resolve());
    render(<RetentionSetting value={7} onSave={onSave} />);
    const field = screen.getByLabelText("Keep history for (days)");
    await user.clear(field);
    await user.type(field, "30{Enter}");
    await waitFor(() => {
      expect(onSave).toHaveBeenCalledWith(30);
    });
    expect(screen.queryByRole("alertdialog")).toBeNull();
    await user.clear(field);
    await user.keyboard("{Enter}");
    await waitFor(() => {
      expect(onSave).toHaveBeenLastCalledWith(null);
    });
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("during the server's cooling-off it says when removal starts", () => {
    const now = () => new Date("2026-12-10T12:00:00Z");
    const { rerender } = render(<RetentionSetting value={2} holdUntil="2026-12-11T12:00:00Z" onSave={() => Promise.resolve()} now={now} />);
    expect(screen.getByTestId("retention-hold")).toHaveTextContent(/^Removal starts .*; change the setting back before then to keep it\.$/);
    rerender(<RetentionSetting value={2} holdUntil="2026-12-09T12:00:00Z" onSave={() => Promise.resolve()} now={now} />);
    expect(screen.queryByTestId("retention-hold")).toBeNull(); // over
  });

  it("under the removal question the line describes the typed value, never 'keeping everything'", async () => {
    const user = userEvent.setup();
    render(<RetentionSetting value={null} coolingOffHours={24} onSave={() => Promise.resolve()} />);
    const setting = screen.getByTestId("retention-setting");
    await user.type(within(setting).getByLabelText("Keep history for (days)"), "7");
    await user.click(within(setting).getByRole("button", { name: "Save" }));
    await within(setting).findByRole("alertdialog", { name: "Remove older history?" });
    expect(setting).not.toHaveTextContent("Keeping everything");
    expect(within(setting).getByTestId("retention-note")).toHaveTextContent("History older than 7 days is removed");
  });

  it("promises no undo window when the install's wait is unknown or off", async () => {
    const user = userEvent.setup();
    for (const hours of [undefined, 0]) {
      const { unmount } = render(<RetentionSetting value={30} coolingOffHours={hours} onSave={() => Promise.resolve()} />);
      const setting = screen.getByTestId("retention-setting");
      await user.clear(within(setting).getByLabelText("Keep history for (days)"));
      await user.type(within(setting).getByLabelText("Keep history for (days)"), "7");
      await user.click(within(setting).getByRole("button", { name: "Save" }));
      const confirm = await within(setting).findByRole("alertdialog");
      expect(confirm).toHaveTextContent("Removal starts within minutes.");
      expect(confirm).not.toHaveTextContent("change the setting back");
      unmount();
    }
  });

  it("the hint says what is always kept, and what a shorter value does on this install", () => {
    const { rerender } = render(<RetentionSetting value={null} coolingOffHours={24} unackedExtraDays={30} onSave={() => Promise.resolve()} />);
    const setting = screen.getByTestId("retention-setting");
    expect(setting).toHaveTextContent("Each question's latest change is always kept; unacknowledged alerts are kept 30 more days, then removed too.");
    // the extra days come from the install's setting, not from the page
    rerender(<RetentionSetting value={null} coolingOffHours={24} unackedExtraDays={1} onSave={() => Promise.resolve()} />);
    expect(setting).toHaveTextContent("unacknowledged alerts are kept 1 more day, then removed too.");
    rerender(<RetentionSetting value={null} coolingOffHours={24} unackedExtraDays={0} onSave={() => Promise.resolve()} />);
    expect(setting).toHaveTextContent("Each question's latest change is always kept; unacknowledged alerts go with the rest.");
    rerender(<RetentionSetting value={null} coolingOffHours={24} onSave={() => Promise.resolve()} />);
    expect(setting).toHaveTextContent("unacknowledged alerts are kept longer, then removed too.");
    expect(setting).not.toHaveTextContent("30 more days");
    expect(setting).toHaveTextContent("After a shorter value is saved, removal at the new value waits a day; meanwhile it goes on at the previous value.");
    rerender(<RetentionSetting value={null} coolingOffHours={6} onSave={() => Promise.resolve()} />);
    expect(setting).toHaveTextContent("removal at the new value waits 6 hours;");
    rerender(<RetentionSetting value={null} coolingOffHours={0} onSave={() => Promise.resolve()} />);
    expect(setting).toHaveTextContent("A shorter value asks you to confirm first; removal then starts within minutes.");
    expect(setting).not.toHaveTextContent("a day");
    rerender(<RetentionSetting value={null} onSave={() => Promise.resolve()} />); // status not loaded
    expect(setting).toHaveTextContent("A shorter value asks you to confirm first. Empty: keep everything.");
    expect(setting).not.toHaveTextContent("waits");
  });

  it("follows the stream when its value changes elsewhere, and keeps showing the wait after a raise", () => {
    const until = new Date(Date.now() + 12 * 3_600_000).toISOString();
    const { rerender } = render(<RetentionSetting value={7} holdUntil={until} onSave={() => Promise.resolve()} />);
    const setting = screen.getByTestId("retention-setting");
    expect(within(setting).getByLabelText("Keep history for (days)")).toHaveValue("7");
    expect(within(setting).getByTestId("retention-hold")).toHaveTextContent("Removal starts");
    // raised to 14 elsewhere while 30 is held: the server keeps the wait's end, the field follows
    rerender(<RetentionSetting value={14} holdUntil={until} onSave={() => Promise.resolve()} />);
    expect(within(setting).getByLabelText("Keep history for (days)")).toHaveValue("14");
    expect(within(setting).getByTestId("retention-hold")).toHaveTextContent("Removal starts");
    expect(within(setting).getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("its own save coming back as the stream's new value keeps 'Saved.'", async () => {
    const user = userEvent.setup();
    const { rerender } = render(<RetentionSetting value={30} onSave={() => Promise.resolve()} />);
    const setting = screen.getByTestId("retention-setting");
    await user.clear(within(setting).getByLabelText("Keep history for (days)"));
    await user.type(within(setting).getByLabelText("Keep history for (days)"), "60");
    await user.click(within(setting).getByRole("button", { name: "Save" })); // raising: no second step
    expect(await within(setting).findByText("Saved.")).toBeInTheDocument();
    rerender(<RetentionSetting value={60} onSave={() => Promise.resolve()} />);
    expect(within(setting).getByText("Saved.")).toBeInTheDocument();
    expect(within(setting).getByLabelText("Keep history for (days)")).toHaveValue("60");
  });
});
