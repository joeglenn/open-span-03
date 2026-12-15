/* Component tests for the Demo clips section of the Templates page (canned API; the stack's own run is e2e/p7.spec.ts). */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "@/app/App";
import {
  describeFailedFetch,
  describeTemplateProblem,
  expectView,
  fetchFraction,
  formatBytes,
} from "@/features/templates/demoClips";
import { ApiError } from "@/lib/api/client";
import { fakeProblem, p5Routes, type FakeRoute } from "@/stories/fixtures/fakeApi";
import { SAMPLE_TEMPLATES } from "@/stories/fixtures/p7-data";

import { mockApi, renderAt } from "../helpers";

type Call = { method: string; url: string; body: unknown };

function serve(override: FakeRoute = () => undefined, scenario: Parameters<typeof p5Routes>[0] = "data") {
  const calls: Call[] = [];
  const base = p5Routes(scenario);
  mockApi((method, url, body) => {
    calls.push({ method, url, body });
    return override(method, url, body) ?? base(method, url, body);
  });
  return calls;
}

function Where() {
  const location = useLocation();
  return <output data-testid="where">{`${location.pathname}${location.search}`}</output>;
}

function open(path = "/templates#demo-clips") {
  return renderAt(
    <>
      <App />
      <Where />
    </>,
    path,
  );
}

async function card(id: string): Promise<HTMLElement> {
  const cards = await screen.findAllByTestId("demo-clip-card");
  const found = cards.find((c) => c.dataset.template === id);
  if (!found) throw new Error(`no card ${id}`);
  return found;
}

const RUN_OK = {
  template_id: "security",
  stream_id: "s-sec",
  run_id: "r-sec",
  mode: "batch",
  reused_stream: false,
  already_running: false,
  status: null,
};

// jsdom has no scrolling into view (the section scrolls itself into view for #demo-clips).
Element.prototype.scrollIntoView = () => undefined;

afterEach(() => {
  vi.useRealTimers();
});

describe("templates helpers", () => {
  it("shows accuracy exactly as the API gives it, and nothing for 'not measured'", () => {
    const wildlife = SAMPLE_TEMPLATES[0]?.asks[0];
    const view = expectView(wildlife?.expect ?? (undefined as never));
    expect(view.figures).toBe("wildlife choice: qwen3.5-2b 61 %, decision-4b@it512 68.6 % (105 labels)");
    expect(view.sentence).toBe(
      "Measured on 105 labelled examples (wildlife choice): qwen3.5-2b was right 61 % of the time; decision-4b at 512 image tokens 68.6 %.",
    );
    expect(view.note).toBe(wildlife?.expect.note);
    // An unknown shape (no label count, no cell) is shown as the API gives it, not as a sentence.
    const odd = expectView({ measured: true, cell: null, accuracy: { "run-a": 12 }, n: null, note: "n" });
    expect(odd).toMatchObject({ figures: "run-a 12 %", sentence: null });
    const none = expectView({ measured: false, cell: null, accuracy: {}, n: null, note: "Not measured." });
    expect(none).toEqual({ measured: false, figures: null, sentence: null, note: "Not measured." });
  });

  it("formats sizes and progress", () => {
    expect(formatBytes(37_289_529)).toBe("37.3 MB");
    expect(formatBytes(850_000)).toBe("850 kB");
    expect(formatBytes(0)).toBe("0 B");
    const base = { template_id: "t", state: "downloading" as const, error: null };
    expect(fetchFraction({ ...base, bytes_done: 5, bytes_total: 10 })).toBe(0.5);
    expect(fetchFraction({ ...base, bytes_done: 5, bytes_total: 0 })).toBeNull();
    expect(fetchFraction({ ...base, bytes_done: 50, bytes_total: 10 })).toBe(1);
  });

  it("has a message for every template problem code", () => {
    for (const code of ["template.clip_missing", "template.clip_not_downloadable", "template.fetch_failed", "template.checksum_mismatch", "template.download_too_large", "template.not_found"]) {
      const message = describeTemplateProblem(new ApiError({ status: 409, code, title: "raw" }));
      expect(message?.title, code).toBeTruthy();
      expect(message?.title, code).not.toBe("raw");
    }
    expect(describeTemplateProblem(new ApiError({ status: 500, code: "other", title: "x" }))).toBeNull();
  });

  it("recognises a checksum or size failure in a failed fetch's text", () => {
    const base = { template_id: "t", state: "failed" as const, bytes_done: 0, bytes_total: 0 };
    expect(describeFailedFetch({ ...base, error: "https://x/a.mp4: sha256 does not match the manifest; the file was removed" }).title).toMatch(/checksum/);
    expect(describeFailedFetch({ ...base, error: "https://x/a.mp4: more than the expected 5 bytes; removed" }).title).toMatch(/larger/);
    expect(describeFailedFetch({ ...base, error: "HTTP 500" }).title).toMatch(/could not be fetched/);
  });
});

describe("Demo clips", () => {
  it("shows a card per template with its asks and the accuracy note as given", async () => {
    serve();
    open();
    const cards = await screen.findAllByTestId("demo-clip-card");
    expect(cards).toHaveLength(SAMPLE_TEMPLATES.length);
    const wildlife = await card("wildlife");
    expect(within(wildlife).getByRole("heading", { name: "Wildlife camera trap" })).toBeInTheDocument();
    expect(within(wildlife).getByText(/Garden camera traps/)).toBeInTheDocument();
    expect(within(within(wildlife).getByRole("region", { name: "Questions of Wildlife camera trap" })).getAllByText("Which animal is in view?")[0]).toBeInTheDocument();
    const expectBox = within(wildlife).getByTestId("expect");
    expect(expectBox).toHaveTextContent("Measured on 105 labelled examples (wildlife choice): qwen3.5-2b was right 61 % of the time");
    expect(expectBox).not.toHaveTextContent("105 labels)");
    expect(expectBox).toHaveTextContent("Same photos as the eval set. Night (infrared) photos: 42.9 % / 53.1 % (n 49); small animals: 21.7 % (n 23) for both.");
    expect(expectBox).toHaveTextContent("Not measured as yes/no; the species cell is the closest.");
  });

  it("offers Get clip when the clip is missing and Run (batch or live) when it is here", async () => {
    serve();
    open();
    const wildlife = await card("wildlife");
    expect(wildlife).toHaveAttribute("data-clip", "missing");
    expect(within(wildlife).getByRole("button", { name: /Get clip/ })).toBeEnabled();
    expect(within(wildlife).getByText("62.7 MB download", { exact: false })).toBeInTheDocument();
    expect(within(wildlife).queryByRole("button", { name: /Run/ })).toBeNull();
    const security = await card("security");
    expect(security).toHaveAttribute("data-clip", "ready");
    expect(within(security).getByText("Clip on this server")).toBeInTheDocument();
    expect(within(security).getByRole("radio", { name: "Batch" })).toBeChecked();
    expect(within(security).getByRole("radio", { name: "Live" })).not.toBeChecked();
    expect(within(security).queryByRole("button", { name: /Get clip/ })).toBeNull();
  });

  it("fetches a clip: polls the bytes once a second, then offers Run, and stops polling", { timeout: 15_000 }, async () => {
    const readAt: number[] = [];
    let listed = false;
    const calls = serve((method, url) => {
      if (method === "POST" && url.endsWith("/templates/wildlife/fetch")) {
        return { status: 202, body: { template_id: "wildlife", state: "queued", bytes_done: 0, bytes_total: 62_700_000, error: null } };
      }
      if (method === "GET" && url.endsWith("/templates/wildlife/fetch")) {
        readAt.push(Date.now());
        const done = readAt.length >= 3;
        return { status: 200, body: { template_id: "wildlife", state: done ? "done" : "downloading", bytes_done: done ? 62_700_000 : readAt.length * 20_000_000, bytes_total: 62_700_000, error: null } };
      }
      if (method === "GET" && url.endsWith("/api/v1/templates") && readAt.length >= 3) {
        listed = true;
        return { status: 200, body: SAMPLE_TEMPLATES.map((t) => (t.id === "wildlife" ? { ...t, clip_available: true } : t)) };
      }
      return undefined;
    });
    open();
    const wildlife = await card("wildlife");
    await userEvent.click(within(wildlife).getByRole("button", { name: /Get clip/ }));
    expect(await within(wildlife).findByTestId("fetch-progress")).toHaveTextContent("Waiting for a download slot");
    const started = Date.now();
    await waitFor(() => { expect(readAt).toHaveLength(1); }, { timeout: 3_000 });
    expect((readAt[0] ?? 0) - started).toBeGreaterThanOrEqual(900);
    expect(within(wildlife).getByTestId("fetch-progress")).toHaveTextContent("20.0 MB of 62.7 MB");
    expect(within(wildlife).getByRole("progressbar", { name: "Download progress" })).toHaveAttribute("aria-valuenow", "32");
    await waitFor(() => { expect(within(wildlife).getByRole("button", { name: /Run/ })).toBeEnabled(); }, { timeout: 5_000 });
    // The list is read again after the last poll: the Run button may enable a moment before it.
    await waitFor(() => { expect(listed).toBe(true); });
    expect(readAt).toHaveLength(3);
    for (const [i, t] of readAt.entries()) if (i > 0) expect(t - (readAt[i - 1] ?? 0)).toBeGreaterThanOrEqual(900);
    // Done: no further reads.
    await new Promise((r) => setTimeout(r, 1_300));
    expect(calls.filter((c) => c.method === "GET" && c.url.endsWith("/fetch"))).toHaveLength(3);
  });

  it("stops polling when the page is left", { timeout: 15_000 }, async () => {
    let reads = 0;
    serve((method, url) => {
      if (method === "GET" && url.endsWith("/api/v1/templates")) {
        return { status: 200, body: SAMPLE_TEMPLATES.map((t) => (t.id === "wildlife" ? { ...t, fetch: { ...t.fetch, state: "downloading", bytes_done: 1_000_000 } } : t)) };
      }
      if (method === "GET" && url.endsWith("/templates/wildlife/fetch")) {
        reads++;
        return { status: 200, body: { template_id: "wildlife", state: "downloading", bytes_done: reads * 1_000_000, bytes_total: 62_700_000, error: null } };
      }
      return undefined;
    });
    const view = open();
    await card("wildlife");
    await waitFor(() => { expect(reads).toBe(1); }, { timeout: 3_000 });
    view.unmount();
    await new Promise((r) => setTimeout(r, 2_300));
    expect(reads).toBe(1);
  });

  it("runs with the chosen mode and opens the Watch view on the returned stream and run", async () => {
    const calls = serve((method, url) => (method === "POST" && url.endsWith("/templates/security/run") ? { status: 200, body: { ...RUN_OK, mode: "live" } } : undefined));
    open();
    const security = await card("security");
    await userEvent.click(within(security).getByRole("radio", { name: "Live" }));
    await userEvent.click(within(security).getByRole("button", { name: /Run/ }));
    await waitFor(() => {
      expect(screen.getByTestId("where")).toHaveTextContent("/live/s-sec?run=r-sec");
    });
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ mode: "live", new_stream: false });
  });

  it("'run as a new copy' sends new_stream", async () => {
    const calls = serve((method, url) => (method === "POST" && url.endsWith("/run") ? { status: 200, body: RUN_OK } : undefined));
    open();
    const security = await card("security");
    await userEvent.click(within(security).getByRole("checkbox", { name: /new copy/ }));
    await userEvent.click(within(security).getByRole("button", { name: /Run/ }));
    await waitFor(() => {
      expect(calls.find((c) => c.method === "POST")?.body).toEqual({ mode: "batch", new_stream: true });
    });
  });

  it("opens the running one when the template is already running", async () => {
    serve((method, url) =>
      method === "POST" && url.endsWith("/run")
        ? { status: 200, body: { ...RUN_OK, stream_id: "s-old", run_id: "r-old", reused_stream: true, already_running: true } }
        : undefined,
    );
    open();
    await userEvent.click(within(await card("security")).getByRole("button", { name: /Run/ }));
    await waitFor(() => {
      expect(screen.getByTestId("where")).toHaveTextContent("/live/s-old?run=r-old");
    });
  });

  const CASES: [string, number, string, RegExp][] = [
    ["template.clip_missing", 409, "The demo clip is not on this server yet", /clip is not on this server yet/],
    ["template.fetch_failed", 502, "The demo clip could not be fetched", /could not be fetched/],
    ["template.checksum_mismatch", 502, "A downloaded part does not match its checksum", /did not match its checksum/],
    ["template.download_too_large", 502, "A download is larger than the manifest says", /larger than expected/],
    ["template.not_found", 404, "No such template", /not on the server any more/],
  ];
  for (const [code, status, title, words] of CASES) {
    it(`shows ${code} as a designed message when Run fails`, async () => {
      serve((method, url) =>
        method === "POST" && url.endsWith("/run") ? { status, body: fakeProblem(status, code, title, "detail from the server") } : undefined,
      );
      open();
      const security = await card("security");
      await userEvent.click(within(security).getByRole("button", { name: /Run/ }));
      const alert = await within(security).findByRole("alert");
      expect(alert).toHaveTextContent(words);
      expect(screen.getByTestId("where")).toHaveTextContent("/templates");
      // The Run button is usable again.
      expect(within(security).getByRole("button", { name: /Run/ })).toBeEnabled();
    });
  }

  it("shows the record command of the screen template, from the problem detail", async () => {
    serve((method, url) =>
      method === "POST" && url.endsWith("/templates/screen/fetch")
        ? { status: 409, body: fakeProblem(409, "template.clip_not_downloadable", "This demo clip is recorded locally, not downloaded", "record it with: demos/record-screen /data/demos") }
        : undefined,
    );
    open();
    const screenCard = await card("screen");
    expect(screenCard).toHaveAttribute("data-clip", "recorded");
    // Known before any click: the command the list carries.
    expect(within(screenCard).getByTestId("generate-command")).toHaveTextContent("demos/record-screen <clips dir>");
    await userEvent.click(within(screenCard).getByRole("button", { name: /Get clip/ }));
    expect(await within(screenCard).findByTestId("record-command")).toHaveTextContent("demos/record-screen /data/demos");
    expect(within(screenCard).getByRole("alert")).toHaveTextContent("recorded on your machine");
  });

  it("shows a failed download with its reason and a way to try again", async () => {
    const failing = SAMPLE_TEMPLATES.map((t) =>
      t.id === "wildlife" ? { ...t, fetch: { ...t.fetch, state: "failed" as const, error: "https://x/a.jpg: sha256 does not match the manifest; the file was removed" } } : t,
    );
    const calls = serve((method, url) => {
      if (method === "GET" && url.endsWith("/api/v1/templates")) return { status: 200, body: failing };
      if (method === "POST" && url.endsWith("/templates/wildlife/fetch")) return { status: 202, body: { template_id: "wildlife", state: "queued", bytes_done: 0, bytes_total: 1, error: null } };
      return undefined;
    });
    open();
    const wildlife = await card("wildlife");
    expect(wildlife).toHaveAttribute("data-clip", "failed");
    const alert = within(wildlife).getByRole("alert");
    expect(alert).toHaveTextContent("did not match its checksum");
    expect(alert).toHaveTextContent("sha256 does not match the manifest");
    await userEvent.click(within(wildlife).getByRole("button", { name: /Try the download again/ }));
    await waitFor(() => {
      expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/templates/wildlife/fetch"))).toBe(true);
    });
  });

  it("lists the source of every clip with licence, author, changes and links", async () => {
    serve();
    open();
    const security = await card("security");
    const panel = within(security).getByTestId("clip-sources");
    await userEvent.click(within(panel).getByText(/Clip source and licence/));
    expect(panel).toHaveTextContent("Kitware Inc. and IARPA (MEVA data set)");
    expect(panel).toHaveTextContent("All MEVA data is available for use under a CC BY-4.0 license");
    expect(panel).toHaveTextContent("stream-copied into MP4 (no re-encode)");
    expect(within(panel).getByRole("link", { name: /CC-BY-4.0/ })).toHaveAttribute("href", "https://creativecommons.org/licenses/by/4.0/");
    expect(within(panel).getByRole("link", { name: /mevadata\.org/ })).toHaveAttribute("rel", "noreferrer noopener");
  });

  it("says so when a demo has no clip", async () => {
    serve((method, url) =>
      method === "GET" && url.endsWith("/api/v1/templates") ? { status: 200, body: SAMPLE_TEMPLATES.map((t) => ({ ...t, clip: null, clip_available: false })) } : undefined,
    );
    open();
    const wildlife = await card("wildlife");
    expect(within(wildlife).getByTestId("no-clip")).toBeInTheDocument();
    expect(within(wildlife).queryByRole("button", { name: /Run|Get clip/ })).toBeNull();
  });

  it("has designed empty, error, loading and paused states", async () => {
    serve(undefined, "empty");
    const first = open();
    expect(await screen.findByText("No demo clips on this server")).toBeInTheDocument();
    expect(await screen.findByText("No templates on this server")).toBeInTheDocument();
    first.unmount();
    serve(undefined, "error");
    const second = open();
    expect(await screen.findAllByRole("button", { name: "Try again" })).toHaveLength(2); // the templates and the demo clips
    second.unmount();
    serve();
    const loading = vi.mocked(fetch);
    const impl = loading.getMockImplementation();
    loading.mockImplementation((input, init) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      return url.endsWith("/api/v1/templates") ? new Promise<Response>(() => undefined) : (impl?.(input, init) ?? Promise.reject(new Error("no mock")));
    });
    const third = open();
    expect(await screen.findByText(/Loading the demo clips/)).toBeInTheDocument();
    third.unmount();
    serve(undefined, "paused");
    open();
    expect(await screen.findByTestId("notice-paused")).toHaveTextContent("questions are answered once a model is back");
    expect(await screen.findAllByTestId("demo-clip-card")).toHaveLength(SAMPLE_TEMPLATES.length);
  });

  it("is in the navigation", async () => {
    serve();
    open("/library");
    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(within(nav).getByRole("link", { name: "Templates" })).toHaveAttribute("href", "/templates");
    expect(within(nav).getByRole("link", { name: "Overview" })).toHaveAttribute("href", "/");
  });
});
