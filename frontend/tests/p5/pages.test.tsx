/* Component tests for the Monitors, Events, Memory and Settings pages (canned API). */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { fakeProblem, p5Routes, type FakeRoute } from "@/stories/fixtures/fakeApi";
import { MIXED_REASON_MONITOR, SAMPLE_MONITORS, sampleEvent, sampleHit } from "@/stories/fixtures/p5-data";

import { mockApi, renderApp } from "../helpers";

function nth(list: HTMLElement[], i: number): HTMLElement {
  const el = list[i];
  if (!el) throw new Error(`no element ${String(i)}`);
  return el;
}

type Call = { method: string; url: string; body: unknown };

/** The canned API with `override` first; records every call. */
function serve(override: FakeRoute = () => undefined, scenario: Parameters<typeof p5Routes>[0] = "data") {
  const calls: Call[] = [];
  const base = p5Routes(scenario);
  mockApi((method, url, body) => {
    calls.push({ method, url, body });
    return override(method, url, body) ?? base(method, url, body);
  });
  return calls;
}

describe("Monitors page", () => {
  it("lists cameras with their health: state, reason, frame age, outages, retry", async () => {
    serve();
    renderApp("/monitors");
    const rows = await screen.findAllByTestId("monitor-row");
    expect(rows).toHaveLength(4);
    const gate = rows[1];
    if (!gate) throw new Error("row");
    expect(within(gate).getByTestId("monitor-health")).toHaveTextContent("Degraded");
    expect(within(gate).getByTestId("monitor-detail")).toHaveTextContent("The camera cannot be reached.");
    expect(gate).toHaveAttribute("data-reason", "unreachable");
    expect(within(gate).getByTestId("monitor-raw")).toHaveTextContent("Connection refused");
    expect(within(gate).getByText("Details").closest("details")).not.toHaveAttribute("open");
    expect(within(gate).getByTestId("monitor-facts")).toHaveTextContent("last frame 42 s ago · 2 outages this run");
    expect(within(gate).getByText(/Mon–Fri 07:00–19:00 \(Europe\/Berlin\)/)).toBeInTheDocument();
    expect(within(nth(rows, 2)).getByTestId("monitor-facts")).toHaveTextContent("retry in 40 s");
    expect(within(gate).getByRole("link", { name: "Open Gate in Watch" })).toHaveAttribute("href", "/live/s-gate");
  });

  it("shows the camera's own cause on the health badge and the model-endpoint notes apart, quieter", async () => {
    serve((method, url) => (method === "GET" && url.endsWith("/api/v1/monitors") ? { status: 200, body: [MIXED_REASON_MONITOR] } : undefined));
    renderApp("/monitors");
    const row = await screen.findByTestId("monitor-row");
    const badge = within(row).getByTestId("monitor-health").closest("[data-tone]");
    expect(badge).toHaveAttribute("title", "The camera cannot be reached.");
    expect(within(row).getByTestId("monitor-detail")).toHaveTextContent("The camera cannot be reached.");
    const notes = within(row).getByTestId("monitor-notes");
    expect(notes).toHaveTextContent("The deep endpoint is not configured: state changes are not confirmed.");
    expect(notes).toHaveTextContent("The perception service is not configured: no heatmaps or boxes.");
    expect(notes).toHaveClass("text-muted");
    // The cause never mentions the endpoints, and the notes never repeat the cause.
    expect(within(row).getByTestId("monitor-detail")).not.toHaveTextContent(/endpoint|perception/i);
    expect(notes).not.toHaveTextContent(/cannot be reached/);
  });

  it("a camera that only lacks model endpoints runs 'with less': no cause, only the notes", async () => {
    const only = { ...MIXED_REASON_MONITOR, health: { ...MIXED_REASON_MONITOR.health, reason: "reduced", detail: null, raw: null } };
    serve((method, url) => (method === "GET" && url.endsWith("/api/v1/monitors") ? { status: 200, body: [only] } : undefined));
    renderApp("/monitors");
    const row = await screen.findByTestId("monitor-row");
    expect(within(row).getByTestId("monitor-health")).toHaveTextContent("Running with less");
    expect(within(row).getByTestId("monitor-health").closest("[data-tone]")).not.toHaveAttribute("title");
    expect(within(row).getByTestId("monitor-notes")).toHaveTextContent("deep endpoint is not configured");
    expect(within(row).queryByTestId("monitor-raw")).toBeNull();
    expect(within(row).queryByTestId("monitor-detail")).toBeNull();
  });

  it("switches a monitor off", async () => {
    const calls = serve((method, url) => (method === "PATCH" && url.endsWith("/monitor") ? { status: 200, body: {} } : undefined));
    renderApp("/monitors");
    await userEvent.click(await screen.findByRole("switch", { name: /monitor Yard camera/ }));
    await waitFor(() => {
      expect(calls.find((c) => c.method === "PATCH")).toMatchObject({ url: "/api/v1/streams/s-yard/monitor", body: { enabled: false } });
    });
  });

  it("shows the server's URL refusal at the address field, and the URL is never shown back", async () => {
    serve((method, url) =>
      method === "POST" && url.endsWith("/api/v1/streams")
        ? { status: 422, body: fakeProblem(422, "request.invalid", "Invalid request", "the uri is not allowed: link-local address") }
        : undefined,
    );
    renderApp("/monitors");
    await userEvent.click(nth(await screen.findAllByRole("button", { name: "Add a camera" }), 0));
    const dialog = await screen.findByTestId("monitor-form");
    await userEvent.type(within(dialog).getByRole("textbox", { name: "Name" }), "Barn");
    await userEvent.type(within(dialog).getByRole("textbox", { name: /Camera address/ }), "rtsp://169.254.1.1/x");
    await userEvent.click(within(dialog).getByRole("button", { name: "Add camera" }));
    const field = await within(dialog).findByText("The address is not allowed: link-local address.");
    const input = within(dialog).getByRole("textbox", { name: /Camera address/ });
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(input.getAttribute("aria-describedby")).toContain(field.id);
  });

  it("checks the form before sending: address scheme and schedule windows", async () => {
    const calls = serve();
    renderApp("/monitors");
    await userEvent.click(nth(await screen.findAllByRole("button", { name: "Add a camera" }), 0));
    const dialog = await screen.findByTestId("monitor-form");
    await userEvent.type(within(dialog).getByRole("textbox", { name: "Name" }), "Barn");
    await userEvent.type(within(dialog).getByRole("textbox", { name: /Camera address/ }), "ftp://cam");
    await userEvent.click(within(dialog).getByRole("radio", { name: "On days and times" }));
    for (const day of ["Mon", "Tue", "Wed", "Thu", "Fri"]) {
      await userEvent.click(within(dialog).getByRole("button", { name: day }));
    }
    await userEvent.click(within(dialog).getByRole("button", { name: "Add camera" }));
    expect(await within(dialog).findByText(/starts with rtsp:\/\//)).toBeInTheDocument();
    expect(within(dialog).getByText("Pick at least one day.")).toBeInTheDocument();
    expect(calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("edits a monitor without reading its URL: an empty address keeps it", async () => {
    const calls = serve((method) => (method === "PATCH" ? { status: 200, body: {} } : undefined));
    renderApp("/monitors");
    await userEvent.click(await screen.findByRole("button", { name: "Edit Yard camera" }));
    const dialog = await screen.findByTestId("monitor-form");
    expect(within(dialog).getByRole("textbox", { name: /Replace the camera address/ })).toHaveValue("");
    // The server's own statement about the preset, not a hard-coded one.
    expect(within(dialog).getByText(/stored but the engine does not apply it/)).toBeInTheDocument();
    await userEvent.clear(within(dialog).getByRole("textbox", { name: /Keep history for/ }));
    await userEvent.type(within(dialog).getByRole("textbox", { name: /Keep history for/ }), "14");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    // 30 days to 14 removes history: the second step first
    await userEvent.click(await within(dialog).findByRole("button", { name: "Remove older history" }));
    await waitFor(() => {
      expect(calls.filter((c) => c.method === "PATCH")).toHaveLength(1);
    });
    expect(calls.find((c) => c.method === "PATCH")?.body).toMatchObject({ retention_days: 14, schedule: { mode: "always" } });
    expect(calls.find((c) => c.method === "PATCH")?.body).not.toHaveProperty("enabled"); // the switch was not touched
  });

  it("says what the server says about the cadence preset: applied or not, per monitor", async () => {
    const applied = { ...MIXED_REASON_MONITOR, cadence_preset_applied: true, cadence_preset_note: "The preset sets every ask's rate." };
    serve((method, url) => (method === "GET" && url.endsWith("/api/v1/monitors") ? { status: 200, body: [applied, ...SAMPLE_MONITORS] } : undefined));
    renderApp("/monitors");
    const rows = await screen.findAllByTestId("monitor-row");
    expect(within(nth(rows, 0)).queryByTestId("monitor-cadence-note")).toBeNull();
    expect(within(nth(rows, 1)).getByTestId("monitor-cadence-note")).toHaveAttribute("title", expect.stringContaining("does not apply it"));
    await userEvent.click(await screen.findByRole("button", { name: "Edit Parking lot" }));
    expect(within(await screen.findByTestId("monitor-form")).getByText("The preset sets every ask's rate.")).toBeInTheDocument();
  });

  it("has designed empty, error and paused states", async () => {
    serve(undefined, "empty");
    const { unmount } = renderApp("/monitors");
    expect(await screen.findByText("No monitors yet")).toBeInTheDocument();
    unmount();
    serve(undefined, "error");
    const second = renderApp("/monitors");
    expect(await screen.findByRole("button", { name: "Try again" })).toBeInTheDocument();
    second.unmount();
    serve(undefined, "paused");
    renderApp("/monitors");
    expect(await screen.findByTestId("notice-paused")).toHaveTextContent("Monitors keep their schedule");
  });
});

describe("Events page", () => {
  it("lists events with the trace link to the moment and acknowledges one", async () => {
    const calls = serve((method, url) =>
      method === "POST" && url.endsWith("/ack") ? { status: 200, body: { ...sampleEvent(0), acknowledged: true } } : undefined,
    );
    renderApp("/events");
    const rows = await screen.findAllByTestId("event-row");
    expect(rows.length).toBeGreaterThan(5);
    const first = nth(rows, 0);
    expect(within(first).getByRole("link", { name: /Decision trace/ })).toHaveAttribute("href", "/live/s-yard?run=r-1&t=60000");
    await userEvent.click(within(first).getByRole("button", { name: /Acknowledge/ }));
    expect(await within(first).findByText("Acknowledged")).toBeInTheDocument();
    expect(calls.some((c) => c.url === "/api/v1/events/e-0/ack")).toBe(true);
  });

  it("filters by stream, kind and acknowledged (in the query and the address)", async () => {
    const calls = serve();
    renderApp("/events");
    await screen.findAllByTestId("event-row");
    fireEvent.change(screen.getByRole("combobox", { name: "Stream" }), { target: { value: "s-gate" } });
    fireEvent.change(screen.getByRole("combobox", { name: "Kind" }), { target: { value: "alert" } });
    fireEvent.change(screen.getByRole("combobox", { name: "Acknowledged" }), { target: { value: "false" } });
    await waitFor(() => {
      expect(calls.some((c) => c.url.includes("stream_id=s-gate") && c.url.includes("kind=alert") && c.url.includes("acknowledged=false"))).toBe(true);
    });
  });

  it("renders only the rows in view (virtualised) and pages on with the cursor", async () => {
    const many = Array.from({ length: 50 }, (_, i) => sampleEvent(i));
    const calls = serve((_m, url) => {
      if (!url.startsWith("/api/v1/events")) return undefined;
      return url.includes("cursor=")
        ? { status: 200, body: { items: [sampleEvent(99)], next_cursor: null } }
        : { status: 200, body: { items: many, next_cursor: "c1" } };
    });
    renderApp("/events");
    const rows = await screen.findAllByTestId("event-row");
    expect(rows.length).toBeLessThan(25);
    const scroller = screen.getByTestId("feed-scroller");
    scroller.scrollTop = 50 * 88;
    fireEvent.scroll(scroller);
    await waitFor(() => {
      expect(calls.some((c) => c.url.includes("cursor=c1"))).toBe(true);
    });
  });

  it("announces new events politely", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let items = [sampleEvent(1)];
      serve((_m, url) => (url.startsWith("/api/v1/events") ? { status: 200, body: { items, next_cursor: null } } : undefined));
      renderApp("/events");
      await screen.findAllByTestId("event-row");
      const announcer = screen.getByTestId("feed-announcer");
      expect(announcer).toHaveAttribute("aria-live", "polite");
      items = [sampleEvent(0), sampleEvent(1)];
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_500);
      });
      await waitFor(() => {
        expect(announcer).toHaveTextContent("1 new event");
      });
    } finally {
      vi.useRealTimers();
    }
  });

  it("has a designed empty state, and one for filters with no match", async () => {
    serve(undefined, "empty");
    renderApp("/events?kind=alert");
    expect(await screen.findByText("No events match these filters")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Clear the filters" })).toBeInTheDocument();
  });
});

const SSE = [
  "event: citations",
  `data: ${JSON.stringify({ mode: "model", citations: [{ n: 1, note_id: "n-0", stream_id: "s-yard", run_id: "r-1", level: 0, wall_start: "2026-12-09T13:00:00Z", wall_end: "2026-12-09T13:00:00Z", start_ms: 30000, end_ms: 30000, keyframe_url: null, text: "A red van backs up to the dock.", keyframe_sent: false }] })}`,
  "",
  "event: chunk",
  `data: ${JSON.stringify({ text: "The red van arrived at 13:00 [1]." })}`,
  "",
  "event: done",
  "data: {}",
  "",
  "",
].join("\n");

describe("Memory page", () => {
  it("searches notes and keyframes; results open the player at the moment", async () => {
    const calls = serve((_m, url) =>
      url.startsWith("/api/v1/memory/search")
        ? { status: 200, body: { query: "van", items: [sampleHit(0, "A red van at the dock.", { keyframe_url: "/api/v1/frames/f1" }), sampleHit(1, "The van leaves.")] } }
        : undefined,
    );
    renderApp("/memory");
    await userEvent.type(await screen.findByRole("textbox", { name: "Look for" }), "red van");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findAllByTestId("memory-hit")).toHaveLength(2);
    expect(within(screen.getByTestId("keyframe-grid")).getAllByRole("link")).toHaveLength(1);
    expect(calls.some((c) => c.url.startsWith("/api/v1/memory/search?q=red+van"))).toBe(true);
    expect(screen.getAllByRole("link", { name: /Open at 00:30/ })[0]).toHaveAttribute("href", "/live/s-yard?run=r-1&t=30000");
  });

  it("asks the past over SSE: streamed answer with citations that jump to the moment", async () => {
    const calls = serve((method, url) =>
      method === "POST" && url.endsWith("/memory/ask") ? { status: 200, text: SSE, headers: { "Content-Type": "text/event-stream" } } : undefined,
    );
    renderApp("/memory");
    const panel = await screen.findByTestId("ask-panel");
    await userEvent.type(within(panel).getByRole("textbox", { name: "Question about the past" }), "When did the van come?");
    await userEvent.click(within(panel).getByRole("button", { name: "Ask" }));
    expect(await within(panel).findByTestId("memory-answer")).toHaveTextContent("The red van arrived at 13:00 1.");
    await waitFor(() => {
      expect(within(panel).getByTestId("ask-result")).toHaveAttribute("data-phase", "done");
    });
    expect(within(panel).getByRole("link", { name: "citation 1" })).toHaveAttribute("href", "#cite-1");
    expect(within(panel).getByTestId("citation")).toHaveAttribute("href", "/live/s-yard?run=r-1&t=30000");
    expect(calls.find((c) => c.url.endsWith("/memory/ask"))?.body).toEqual({ question: "When did the van come?", stream_ids: [], levels: [] });
  });

  it("shows 404 memory.no_evidence as a designed 'no evidence' state", async () => {
    serve((method, url) =>
      method === "POST" && url.endsWith("/memory/ask")
        ? { status: 404, body: fakeProblem(404, "memory.no_evidence", "No evidence") }
        : undefined,
    );
    renderApp("/memory");
    const panel = await screen.findByTestId("ask-panel");
    await userEvent.type(within(panel).getByRole("textbox", { name: "Question about the past" }), "Was there a giraffe?");
    await userEvent.click(within(panel).getByRole("button", { name: "Ask" }));
    expect(await within(panel).findByTestId("no-evidence")).toHaveTextContent("so it does not guess");
  });

  it("shows 429 memory.busy as a designed 'busy, try again' state", async () => {
    let calls = 0;
    serve((method, url) => {
      if (method === "POST" && url.endsWith("/memory/ask")) {
        calls++;
        return { status: 429, body: fakeProblem(429, "memory.busy", "Busy") };
      }
      return undefined;
    });
    renderApp("/memory");
    const panel = await screen.findByTestId("ask-panel");
    await userEvent.type(within(panel).getByRole("textbox", { name: "Question about the past" }), "Who came?");
    await userEvent.click(within(panel).getByRole("button", { name: "Ask" }));
    const busy = await within(panel).findByTestId("ask-busy");
    expect(busy).toHaveTextContent("Busy answering other questions");
    await userEvent.click(within(busy).getByRole("button", { name: "Try again" }));
    await waitFor(() => {
      expect(calls).toBe(2);
    });
  });

  it("says when nothing matches a search", async () => {
    serve(undefined, "empty");
    renderApp("/memory");
    await userEvent.type(await screen.findByRole("textbox", { name: "Look for" }), "giraffe");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByText("Nothing remembered matches")).toBeInTheDocument();
  });
});

describe("Settings page", () => {
  it("creates a token and shows it exactly once", async () => {
    serve((method, url) =>
      method === "POST" && url.endsWith("/api/v1/tokens")
        ? { status: 201, body: { id: "t-9", name: "ha", prefix: "osp_abcd", created_at: "2026-12-09T14:00:00Z", expires_at: null, last_used_at: null, token: "osp_abcd_SECRET" } }
        : undefined,
    );
    renderApp("/settings");
    const section = await screen.findByTestId("tokens-section");
    expect(await within(section).findByText("home automation")).toBeInTheDocument();
    await userEvent.type(within(section).getByRole("textbox", { name: "Token name" }), "ha");
    await userEvent.click(within(section).getByRole("button", { name: /Create token/ }));
    const reveal = await screen.findByTestId("secret-reveal");
    expect(within(reveal).getByTestId("secret-value")).toHaveTextContent("osp_abcd_SECRET");
    await userEvent.click(within(reveal).getByRole("button", { name: "I have copied it" }));
    await waitFor(() => {
      expect(screen.queryByText("osp_abcd_SECRET")).toBeNull();
    });
  });

  it("explains the 403 when tokens are managed with an API token", async () => {
    serve((_m, url) => (url.endsWith("/api/v1/tokens") ? { status: 403, body: fakeProblem(403, "auth.forbidden", "Forbidden") } : undefined));
    renderApp("/settings");
    expect(await screen.findByText("Sign in with the password to manage tokens")).toBeInTheDocument();
  });

  it("tests a webhook, rotates its secret and requeues a dead letter", async () => {
    const calls = serve((method, url) => {
      if (method === "POST" && url.endsWith("/test")) return { status: 200, body: { ok: false, status: 502, error: "bad gateway", latency_ms: 84.2, permanent: false } };
      if (method === "PATCH") return { status: 200, body: { id: "w-1", name: "Phone notifier", url: "https://ntfy.example.org/yard", events: ["alert"], enabled: true, breaker: "closed", created_at: "", secret: "whsec_NEW" } };
      if (method === "POST" && url.endsWith("/requeue")) return { status: 200, body: { requeued: 1 } };
      return undefined;
    });
    renderApp("/settings");
    const rows = await screen.findAllByTestId("webhook-row");
    const phone = nth(rows, 0);
    expect(within(nth(rows, 1)).getByText("Paused after failures")).toBeInTheDocument();
    await userEvent.click(within(phone).getByRole("button", { name: /Send test/ }));
    expect(await within(phone).findByTestId("webhook-test-result")).toHaveTextContent("Failed: HTTP 502 (bad gateway) in 84 ms.");
    await userEvent.click(within(phone).getByRole("button", { name: /Rotate secret/ }));
    expect(within(await screen.findByTestId("secret-reveal")).getByTestId("secret-value")).toHaveTextContent("whsec_NEW");
    expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ rotate_secret: true });
    await userEvent.click(screen.getByRole("button", { name: "I have copied it" }));
    const dead = screen.getByTestId("dead-letters");
    await userEvent.click(await within(dead).findByRole("button", { name: "Requeue" }));
    expect(await within(dead).findByText(/Put back in the queue/)).toBeInTheDocument();
    expect(calls.some((c) => c.url === "/api/v1/dead-letters/d-2/requeue")).toBe(true);
  });

  it("shows the delivery log of a webhook", async () => {
    serve();
    renderApp("/settings");
    const phone = nth(await screen.findAllByTestId("webhook-row"), 0);
    await userEvent.click(within(phone).getByRole("button", { name: /Delivery log/ }));
    const log = await within(phone).findByTestId("deliveries");
    expect(await within(log).findByText("HTTP 502 from the receiver")).toBeInTheDocument();
  });

  describe("password change", () => {
    const PW = "/api/v1/auth/password";
    const fill = async (current: string, next: string, again: string) => {
      const form = await screen.findByRole("form", { name: "Change password" });
      await userEvent.type(within(form).getByLabelText("Current password"), current);
      await userEvent.type(within(form).getByLabelText("New password"), next);
      await userEvent.type(within(form).getByLabelText("Repeat the new password"), again);
      await userEvent.click(within(form).getByRole("button", { name: "Change password" }));
      return form;
    };

    it("sends both passwords, clears the form and says what happened to other sessions and tokens", async () => {
      const calls = serve((method, url) => (method === "POST" && url.endsWith(PW) ? { status: 204 } : undefined));
      renderApp("/settings");
      const form = await fill("old password 123", "a better password 456", "a better password 456");
      expect(await screen.findByTestId("password-changed")).toHaveTextContent("Other sessions were signed out; API tokens stay valid");
      expect(calls.find((c) => c.url.endsWith(PW))?.body).toEqual({ current_password: "old password 123", new_password: "a better password 456" });
      expect(within(form).getByLabelText("Current password")).toHaveValue("");
    });

    it("checks the repeat before sending", async () => {
      const calls = serve();
      renderApp("/settings");
      const form = await fill("old password 123", "a better password 456", "typo");
      expect(await within(form).findByText("The two passwords do not match.")).toBeInTheDocument();
      expect(calls.some((c) => c.url.endsWith(PW))).toBe(false);
    });

    it("shows the server's password rule at the new-password field", async () => {
      serve((method, url) =>
        method === "POST" && url.endsWith(PW)
          ? { status: 422, body: fakeProblem(422, "request.invalid", "Invalid request", "the password must have 12 to 1024 characters") }
          : undefined,
      );
      renderApp("/settings");
      const form = await fill("old password 123", "short", "short");
      const field = await within(form).findByText("The password must have 12 to 1024 characters.");
      const input = within(form).getByLabelText("New password");
      expect(input).toHaveAttribute("aria-invalid", "true");
      expect(input.getAttribute("aria-describedby")).toContain(field.id);
    });

    it("a wrong current password is shown at its field and does not sign the user out", async () => {
      serve((method, url) =>
        method === "POST" && url.endsWith(PW)
          ? { status: 401, body: fakeProblem(401, "auth.invalid_credentials", "Invalid credentials", "the current password is wrong") }
          : undefined,
      );
      renderApp("/settings");
      const form = await fill("wrong", "a better password 456", "a better password 456");
      expect(await within(form).findByText("That is not your current password.")).toBeInTheDocument();
      expect(within(form).getByLabelText("Current password")).toHaveAttribute("aria-invalid", "true");
      expect(screen.queryByText("Your session ended")).toBeNull();
      expect(screen.getByRole("heading", { name: "Settings" })).toBeInTheDocument();
    });

    it("says an API token cannot change the password (403) and counts down a lock-out (429)", async () => {
      let reply: ReturnType<typeof fakeProblem> = fakeProblem(403, "auth.forbidden", "Forbidden", "sign in with the admin password");
      let status = 403;
      serve((method, url) => (method === "POST" && url.endsWith(PW) ? { status, body: reply } : undefined));
      renderApp("/settings");
      const form = await fill("old password 123", "a better password 456", "a better password 456");
      expect(await screen.findByText("Not allowed")).toBeInTheDocument();
      reply = fakeProblem(429, "auth.rate_limited", "Too many attempts");
      status = 429;
      await userEvent.click(within(form).getByRole("button", { name: "Change password" }));
      expect(await screen.findByText("Too many attempts")).toBeInTheDocument();
    });

    it("gives focus back to the form after a refused change (the disabled button had it)", async () => {
      serve((method, url) => {
        if (method !== "POST" || !url.endsWith(PW)) return undefined;
        (document.activeElement as HTMLElement | null)?.blur();
        return { status: 401, body: fakeProblem(401, "auth.invalid_credentials", "Wrong password") };
      });
      renderApp("/settings");
      const form = await fill("wrong password 123", "a better password 456", "a better password 456");
      await within(form).findByText(/not your current password/);
      await waitFor(() => {
        expect(form.contains(document.activeElement)).toBe(true);
      });
      expect(document.activeElement).not.toBe(document.body);
    });
  });
});
