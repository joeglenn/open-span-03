import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { lateAlert } from "@/features/settings/delivery";
import { p5Routes } from "@/stories/fixtures/fakeApi";
import { SAMPLE_DELIVERIES } from "@/stories/fixtures/p5-data";

import { mockApi, renderApp } from "../helpers";

describe("alerts sent late", () => {
  it("only an alert with payload.delayed true is late", () => {
    expect(lateAlert({ event: "alert", payload: {} })).toBeNull();
    expect(lateAlert({ event: "alert", payload: { delayed: false } })).toBeNull();
    expect(lateAlert({ event: "test", payload: { delayed: true } })).toBeNull();
    const late = lateAlert({ event: "alert", payload: { delayed: true, t_media_ms: 81_200, at: "2026-12-08T21:04:05+00:00" } });
    expect(late?.sentence).toBe("Sent late: the database was away.");
    expect(late?.incident).toBe("01:21");
    expect(late?.decided).not.toBeNull();
  });

  it("the delivery log says 'sent late' with the incident's true start, and only on that row", async () => {
    const base = p5Routes("data");
    mockApi(base);
    renderApp("/settings");
    const phone = (await screen.findAllByTestId("webhook-row"))[0];
    if (!phone) throw new Error("no webhook row");
    await userEvent.click(within(phone).getByRole("button", { name: /Delivery log/ }));
    const log = await within(phone).findByTestId("deliveries");
    const notes = await within(log).findAllByTestId("alert-late");
    expect(notes).toHaveLength(SAMPLE_DELIVERIES.filter((d) => d.payload.delayed === true).length);
    expect(notes[0]).toHaveTextContent("Sent late: the database was away. The incident started at 01:21 in the recording");
  });
});
