/* The paste-a-link box: check on paste or on the button, the preview card, every problem, the 429. */
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { LinkField } from "@/features/webcams/LinkField";
import { useLinkCheck } from "@/features/webcams/useLinkCheck";
import { fakeProblem } from "@/stories/fixtures/fakeApi";
import { CHECK_ENDED, CHECK_NO_RESOLVER, CHECK_OK_DIRECT, CHECK_OK_PAGE, CHECK_UNSUPPORTED, webcamRoutes } from "@/stories/fixtures/webcam-data";

import { mockApi } from "../helpers";

function Box({ debounceMs = 60 }: { debounceMs?: number }) {
  const [uri, setUri] = useState("");
  const link = useLinkCheck(uri, { debounceMs });
  return <LinkField label="Camera address" value={uri} onChange={setUri} state={link.state} onCheck={() => void link.checkNow()} />;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("paste a link", () => {
  it("checks a pasted link at once and shows what it is: direct stream, size, no live flag", async () => {
    const fake = webcamRoutes();
    mockApi(fake);
    render(<Box />);
    await userEvent.click(screen.getByLabelText("Camera address"));
    await userEvent.paste("https://cams.example/live/hd");
    const card = await screen.findByTestId("link-preview");
    expect(card).toHaveAttribute("data-state", "ok");
    expect(within(card).getByTestId("link-kind")).toHaveTextContent("Direct stream");
    expect(card).toHaveTextContent("1280 × 720");
    expect(within(card).getByTestId("link-live")).toHaveTextContent("cannot be told from a direct link");
    expect(fake.calls.filter((c) => c.url.endsWith("/resolve-check"))).toHaveLength(1);
    expect(fake.calls[0]?.body).toEqual({ uri: "https://cams.example/live/hd" });
  });

  it("shows a page link as looked up, with its title, live now, and says only the pasted link is stored", async () => {
    mockApi(webcamRoutes());
    render(<Box />);
    await userEvent.type(screen.getByLabelText("Camera address"), "https://www.youtube.com/watch?v=abc");
    const card = await screen.findByTestId("link-preview", undefined, { timeout: 3000 });
    await waitFor(() => { expect(card).toHaveAttribute("data-state", "ok"); });
    expect(within(card).getByTestId("link-title")).toHaveTextContent(CHECK_OK_PAGE.title ?? "");
    expect(within(card).getByTestId("link-kind")).toHaveTextContent("Page, looked up (Youtube)");
    expect(within(card).getByTestId("link-live")).toHaveTextContent("Live now");
    expect(card).toHaveTextContent("Only the link you pasted is stored");
    // The video address a page resolves to is never in the answer, so it is never shown.
    expect(document.body.textContent).not.toMatch(/googlevideo|manifest|\.m3u8/);
  });

  it("types without a request per key: one check, after the pause", async () => {
    const fake = webcamRoutes();
    mockApi(fake);
    render(<Box debounceMs={120} />);
    await userEvent.type(screen.getByLabelText("Camera address"), "https://cams.example/a/b/c");
    await screen.findByTestId("link-preview");
    await waitFor(() => { expect(screen.getByTestId("link-preview")).toHaveAttribute("data-state", "ok"); });
    expect(fake.calls.filter((c) => c.url.endsWith("/resolve-check"))).toHaveLength(1);
  });

  it("the Check button checks without adding anything, and is off until it looks like a link", async () => {
    const fake = webcamRoutes();
    mockApi(fake);
    render(<Box debounceMs={60_000} />);
    const check = screen.getByRole("button", { name: /Check/ });
    expect(check).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Camera address"), "rtsp://cam.example/1");
    expect(check).toBeEnabled();
    await userEvent.click(check);
    expect((await screen.findByTestId("link-preview")).getAttribute("data-state")).toBe("ok");
    expect(fake.calls.every((c) => c.url.endsWith("/resolve-check"))).toBe(true);
  });

  it.each([
    ["feed_ended", "ended", CHECK_ENDED, "The live broadcast has ended.", /live now/],
    ["resolver_missing", "nolookup", CHECK_NO_RESOLVER, "The link resolver is not installed on this server.", /openspan03\[webcams\]/],
    ["unsupported_link", "page.html", CHECK_UNSUPPORTED, "That page has no video stream Open-Span-03 can find.", /YouTube Live link/],
  ])("a problem (%s) is a plain sentence with what to do, and the scrubbed text is behind Details", async (code, marker, result, sentence, todo) => {
    mockApi(webcamRoutes({ check: () => ({ status: 200, body: result }) }));
    render(<Box />);
    await userEvent.click(screen.getByLabelText("Camera address"));
    await userEvent.paste(`https://example.org/${marker}`);
    const card = await screen.findByTestId("link-preview");
    expect(card).toHaveAttribute("data-state", "problem");
    expect(card).toHaveAttribute("data-code", code);
    expect(within(card).getByTestId("link-problem")).toHaveTextContent(sentence);
    expect(within(card).getByTestId("link-todo")).toHaveTextContent(todo);
    if (result.problem?.raw) {
      expect(within(card).getByText("Details").closest("details")).not.toHaveAttribute("open");
      expect(within(card).getByTestId("link-raw")).toHaveTextContent("not available");
    }
  });

  it("the 429 says how long to wait (Retry-After) and nothing is shown as checked", async () => {
    mockApi((m, url) =>
      m === "POST" && url.endsWith("/resolve-check")
        ? { status: 429, body: fakeProblem(429, "link.rate_limited", "Too many checks"), headers: { "Retry-After": "17" } }
        : undefined,
    );
    render(<Box />);
    await userEvent.click(screen.getByLabelText("Camera address"));
    await userEvent.paste("https://example.org/x");
    expect(await screen.findByTestId("link-limited")).toHaveTextContent("Check again in 17 s");
    expect(screen.getByTestId("link-preview")).toHaveAttribute("data-state", "limited");
  });

  it("a check that could not run (server down) says so and does not block adding", async () => {
    mockApi((m, url) => (m === "POST" && url.endsWith("/resolve-check") ? { status: 503, body: fakeProblem(503, "service.unavailable", "The server is not ready") } : undefined));
    render(<Box />);
    await userEvent.click(screen.getByLabelText("Camera address"));
    await userEvent.paste("https://example.org/x");
    const card = await screen.findByTestId("link-preview");
    expect(card).toHaveAttribute("data-state", "unavailable");
    expect(card).toHaveTextContent("could not be checked");
    expect(card).toHaveTextContent("You can still add it");
  });

  it("a newer link cancels the older request, and the older answer is never shown", async () => {
    const pending: { uri: string; resolve: (r: Response) => void; aborted: boolean }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((_url: string, init: RequestInit) => {
        const uri = (JSON.parse(init.body as string) as { uri: string }).uri;
        return new Promise<Response>((resolve, reject) => {
          const entry = { uri, resolve, aborted: false };
          pending.push(entry);
          init.signal?.addEventListener("abort", () => {
            entry.aborted = true;
            reject(new DOMException("Aborted", "AbortError"));
          });
        });
      }),
    );
    render(<Box debounceMs={20} />);
    const input = screen.getByLabelText("Camera address");
    await userEvent.click(input);
    await userEvent.paste("https://old.example/a");
    await waitFor(() => { expect(pending).toHaveLength(1); });
    await userEvent.clear(input);
    await userEvent.paste("https://new.example/b");
    await waitFor(() => { expect(pending).toHaveLength(2); });
    expect(pending[0]?.aborted).toBe(true);
    // The old answer arrives late (it cannot: it was aborted); the new one is what shows.
    await act(async () => {
      pending[1]?.resolve(new Response(JSON.stringify(CHECK_OK_DIRECT), { status: 200, headers: { "Content-Type": "application/json" } }));
      await Promise.resolve();
    });
    expect(await screen.findByTestId("link-preview")).toHaveAttribute("data-state", "ok");
  });
});
