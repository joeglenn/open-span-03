/* The link check: an edit that is taken back must not leave it on "Checking" for good. */
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useLinkCheck } from "@/features/webcams/useLinkCheck";

const wait = (ms: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
const LINK = "https://cam.example.org/a";

let asked: string[] = [];
beforeEach(() => {
  vi.useFakeTimers();
  asked = [];
  // Answers after 2 s; an abort rejects like the browser's fetch.
  vi.stubGlobal(
    "fetch",
    (_url: string, init: RequestInit) =>
      new Promise((resolve, reject) => {
        asked.push((JSON.parse(init.body as string) as { uri: string }).uri);
        const timer = setTimeout(() => {
          resolve(new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "Content-Type": "application/json" } }));
        }, 2000);
        init.signal?.addEventListener("abort", () => {
          clearTimeout(timer);
          reject(new DOMException("aborted", "AbortError"));
        });
      }),
  );
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("an edit during a check", () => {
  const start = async () => {
    const hook = renderHook(({ uri }) => useLinkCheck(uri), { initialProps: { uri: LINK } });
    await wait(1000);
    expect(hook.result.current.state.kind).toBe("checking");
    return hook;
  };

  it("a character typed and removed while the answer arrives: the answer is shown", async () => {
    const { result, rerender } = await start();
    await wait(1500);
    rerender({ uri: `${LINK}b` });
    await wait(400);
    rerender({ uri: LINK });
    await wait(100);
    expect(result.current.state.kind).toBe("result");
    expect(asked).toEqual([LINK]);
  });

  it("the box cleared and the same link put back: it is checked again", async () => {
    const { result, rerender } = await start();
    rerender({ uri: "" });
    await wait(100);
    expect(result.current.state.kind).toBe("idle");
    rerender({ uri: LINK });
    await wait(4000);
    expect(result.current.state.kind).toBe("result");
    expect(asked).toEqual([LINK, LINK]);
  });

  it("an answer for a link that is no longer in the box is not shown", async () => {
    const { result, rerender } = await start();
    rerender({ uri: `${LINK}b` });
    await wait(700);
    expect(result.current.state.kind).toBe("idle");
    await wait(4000);
    expect(result.current.state.kind).toBe("result");
    expect(asked).toEqual([LINK, `${LINK}b`]);
  });
});
