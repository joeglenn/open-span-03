import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { searchNote, skippedLine } from "@/features/memory/searchNote";

import { mockApi, renderApp, ME, STATUS, type Route } from "../helpers";

const hit = { note: { id: "n1", stream_id: "s1", run_id: "r1", level: 0, text: "A red van at the dock.", wall_start: "2026-12-10T10:00:00Z", wall_end: "2026-12-10T10:01:00Z", t_start_ms: 0, t_end_ms: 1, keyframe_url: null, ask_ids: [] }, score: 0.5, matched: "text" };

function serve(search: unknown): void {
  const route: Route = (_m, url) => {
    if (url.endsWith("/auth/me") || url.includes("/auth/me")) return { status: 200, body: ME };
    if (url.includes("/system/status")) return { status: 200, body: STATUS };
    if (url.startsWith("/api/v1/memory/search")) return { status: 200, body: search };
    if (url.startsWith("/api/v1/streams")) return { status: 200, body: [] };
    return undefined;
  };
  mockApi(route);
}

async function run() {
  renderApp("/memory");
  await userEvent.type(await screen.findByRole("textbox", { name: "Look for" }), "red van");
  await userEvent.click(screen.getByRole("button", { name: "Search" }));
}

describe("search note", () => {
  it("says nothing when the meaning search answered, or when an old answer has no method", () => {
    expect(searchNote({ method: "semantic", note: null, skipped: [] })).toBeNull();
    expect(searchNote({})).toBeNull();
  });

  it("names every skipped source and code in plain words", () => {
    expect(skippedLine({ source: "vector", code: "not_configured", detail: null })).toBe("The meaning search over note text is not set up on this install.");
    expect(skippedLine({ source: "image", code: "timeout", detail: "5 s" })).toBe("The picture search over keyframes took too long (5 s).");
    expect(skippedLine({ source: "vector", code: "unavailable", detail: null })).toContain("not answering");
    expect(skippedLine({ source: "vector", code: "failed", detail: null })).toBe("The meaning search over note text failed.");
  });

  it("shows the note with the server's sentence and the reasons when the text fallback answered", async () => {
    serve({ query: "red van", items: [hit], method: "text", note: "Only the word index answered: the embedding service is not set up.", skipped: [{ source: "vector", code: "not_configured", detail: null }] });
    await run();
    const note = await screen.findByTestId("search-method-note");
    expect(note).not.toHaveTextContent("Matched by words");
    expect(note).toHaveTextContent("Only the word index answered");
    expect(screen.getByTestId("search-skipped")).toHaveTextContent("not set up on this install");
    expect(await screen.findAllByTestId("memory-hit")).toHaveLength(1);
  });

  it("shows no note after a meaning search, and keeps the note over an empty result", async () => {
    serve({ query: "red van", items: [hit], method: "semantic", note: null, skipped: [] });
    await run();
    await screen.findAllByTestId("memory-hit");
    expect(screen.queryByTestId("search-method-note")).toBeNull();
  });

  it("keeps the note when nothing matched", async () => {
    serve({ query: "red van", items: [], method: "text", note: null, skipped: [] });
    await run();
    expect(await screen.findByText("Nothing remembered matches")).toBeVisible();
    expect(screen.getByTestId("search-method-note")).toHaveTextContent("finds the words you typed");
  });
});
