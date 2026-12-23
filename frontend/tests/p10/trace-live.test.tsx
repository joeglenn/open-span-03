/* The decision trace of a live run: the head moves about 5 times a second, the trace must still load. */
import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { DecisionTrace } from "@/features/watch/DecisionTrace";

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("loads the readings up to the moment it was opened, once", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => {
    asked.push(url);
    await new Promise((r) => setTimeout(r, 300));
    return new Response(JSON.stringify({ items: [], next_cursor: null }), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  const view = render(<DecisionTrace runId="r" askId="a" headMs={20_000} />);
  for (let i = 1; i <= 10; i++) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(200);
    });
    view.rerender(<DecisionTrace runId="r" askId="a" headMs={20_000 + i * 200} />);
  }
  expect(screen.queryByText("Loading…")).toBeNull();
  expect(asked).toHaveLength(1);
  expect(asked[0]).toContain("from_ms=10000");
});
