import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { SCOPES, scopeLabel } from "@/features/settings/scopes";
import { p5Routes } from "@/stories/fixtures/fakeApi";

import { mockApi, renderApp } from "../helpers";

describe("API token scope", () => {
  it("says what each scope can do, one sentence each; an old token without a scope is read-and-change", () => {
    expect(SCOPES.map((s) => s.value)).toEqual(["write", "read"]);
    expect(SCOPES.find((s) => s.value === "read")?.sentence).toContain("changes nothing");
    expect(scopeLabel("read")).toBe("Read only");
    expect(scopeLabel(undefined)).toBe("Read and change");
  });

  it("the create form offers both, defaults to read and change, and sends the choice", async () => {
    const base = p5Routes("data");
    const calls: unknown[] = [];
    mockApi((m, url, b) => {
      if (m === "POST" && url.endsWith("/api/v1/tokens")) {
        calls.push(b);
        return { status: 201, body: { id: "t9", name: "dash", prefix: "osp_ab", scope: "read", created_at: new Date().toISOString(), expires_at: null, last_used_at: null, token: "osp_secret" } };
      }
      return base(m, url, b);
    });
    renderApp("/settings");
    const section = await screen.findByTestId("tokens-section");
    const group = within(section).getByTestId("token-scope");
    expect(within(group).getByRole("radio", { name: /Read and change/ })).toBeChecked();
    await userEvent.type(within(section).getByRole("textbox", { name: "Token name" }), "dash");
    await userEvent.click(within(group).getByRole("radio", { name: /Read only/ }));
    await userEvent.click(within(section).getByRole("button", { name: "Create token" }));
    await screen.findByTestId("secret-reveal");
    expect(calls[0]).toMatchObject({ name: "dash", scope: "read" });
  });

  it("the list shows each token's scope", async () => {
    const base = p5Routes("data");
    mockApi((m, url, b) =>
      m === "GET" && url.endsWith("/api/v1/tokens")
        ? { status: 200, body: [{ id: "t1", name: "script", prefix: "osp_a", scope: "read", created_at: new Date().toISOString(), expires_at: null, last_used_at: null }, { id: "t2", name: "old", prefix: "osp_b", created_at: new Date().toISOString(), expires_at: null, last_used_at: null }] }
        : base(m, url, b),
    );
    renderApp("/settings");
    const cells = await screen.findAllByTestId("token-scope-cell");
    expect(cells.map((c) => c.textContent)).toEqual(["Read only", "Read and change"]);
  });
});
