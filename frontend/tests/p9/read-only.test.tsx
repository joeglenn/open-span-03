import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { READ_ONLY_REASON } from "@/components/ui/read-only";
import { p5Routes } from "@/stories/fixtures/fakeApi";

import { mockApi, renderApp } from "../helpers";

function as(scope: "read" | "write" | undefined, path: string) {
  const base = p5Routes("data");
  mockApi((m, url, b) => (url.endsWith("/auth/me") ? { status: 200, body: { id: "u1", username: "admin", via: "token", ...(scope ? { scope } : {}) } } : base(m, url, b)));
  return renderApp(path);
}

describe("a read-only sign-in", () => {
  it("says so once, and turns off the buttons that change something, with the reason", async () => {
    as("read", "/monitors");
    expect(await screen.findByTestId("read-only")).toHaveTextContent("Read-only sign-in");
    const adds = await screen.findAllByRole("button", { name: /Add a camera/ });
    for (const b of adds) {
      expect(b).toBeDisabled();
      expect(b).toHaveAttribute("title", READ_ONLY_REASON);
    }
    const row = (await screen.findAllByTestId("monitor-row"))[0];
    if (!row) throw new Error("no monitor row");
    expect(within(row).getByRole("switch")).toBeDisabled();
    expect(within(row).getByRole("button", { name: /^Edit / })).toBeDisabled();
  });

  it("Monitors with no camera: 'Try a demo clip' is turned off too, with the reason", async () => {
    const base = p5Routes("empty");
    mockApi((m, url, b) => (url.endsWith("/auth/me") ? { status: 200, body: { id: "u1", username: "admin", via: "token", scope: "read" } } : base(m, url, b)));
    renderApp("/monitors");
    const empty = await screen.findByTestId("onboarding-empty");
    const template = within(empty).getByRole("button", { name: /Try a demo clip/ });
    expect(template).toBeDisabled();
    expect(template).toHaveAttribute("title", READ_ONLY_REASON);
    expect(within(empty).queryByRole("link", { name: /Try a demo clip/ })).toBeNull();
  });

  it("with a write sign-in 'Try a demo clip' is a link to the demo clips", async () => {
    const base = p5Routes("empty");
    mockApi((m, url, b) => (url.endsWith("/auth/me") ? { status: 200, body: { id: "u1", username: "admin", via: "token", scope: "write" } } : base(m, url, b)));
    renderApp("/monitors");
    const empty = await screen.findByTestId("onboarding-empty");
    expect(within(empty).getByRole("link", { name: /Try a demo clip/ })).toHaveAttribute("href", "/templates#demo-clips");
  });

  it("leaves what only reads: navigation, search, links", async () => {
    as("read", "/memory");
    await screen.findByTestId("read-only");
    expect(await screen.findByRole("button", { name: "Search" })).toBeEnabled();
    expect(screen.getByRole("link", { name: "Monitors" })).toBeVisible();
  });

  it("settings: webhook controls are off", async () => {
    as("read", "/settings");
    const row = (await screen.findAllByTestId("webhook-row"))[0];
    if (!row) throw new Error("no webhook row");
    expect(within(row).getByRole("button", { name: /Send test/ })).toBeDisabled();
    expect(within(row).getByRole("button", { name: /Rotate secret/ })).toBeDisabled();
  });

  it.each([["write"], [undefined]] as const)("scope %s: nothing is turned off and no notice shows", async (scope) => {
    as(scope, "/monitors");
    const adds = await screen.findAllByRole("button", { name: /Add a camera/ });
    for (const b of adds) expect(b).toBeEnabled();
    expect(screen.queryByTestId("read-only")).toBeNull();
  });
});
