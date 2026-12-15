/* Component tests for the camera templates (canned API; the stack's own run is e2e/camera-templates.spec.ts). */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "react-router";
import { describe, expect, it } from "vitest";

// jsdom has no scrolling into view (the Demo clips section scrolls itself into view for #demo-clips).
Element.prototype.scrollIntoView = () => undefined;

import { App } from "@/app/App";
import {
  copyName,
  draftFromAsks,
  describeTemplateProblem,
  draftAsks,
  withAlert,
  withHeatmap,
} from "@/features/templates/cameraTemplates";
import { picksBody } from "@/features/templates/askPicks";
import { AsksMenu } from "@/features/templates/AsksMenu";
import { alertCondition, alertLine, applyInvalidField, draftFromAsks as draftFromStreamAsks, toggleAlert } from "@/features/templates/cameraTemplates";
import { ApiError } from "@/lib/api/client";
import { SAMPLE_CAMERA_TEMPLATES } from "@/stories/fixtures/camera-templates-data";
import { FAKE_STATUS, fakeProblem, p5Routes, type FakeRoute } from "@/stories/fixtures/fakeApi";
import { defaultCheck } from "@/stories/fixtures/webcam-data";

import { mockApi, renderAt } from "../helpers";

type Call = { method: string; url: string; body: unknown };

const NEW_ASK = {
  spec: {
    kind: "bool",
    probe: "Is a bin out?",
    options: [
      { label: "A", key: "yes", description: "Yes." },
      { label: "B", key: "no", description: "No." },
    ],
    target: "bin",
    cadence_hz: 1,
    context: "frame",
    aggregate: { type: "hysteresis", enter_p: 0.5, exit_p: 0.1, exit_s: 4.5, stale_s: 10, sensitivity: "responsive", latch: false },
    abstain_below: 0.55,
    escalate: { on_transition: true, low_confidence_streak: 5 },
    alert: null,
  },
  preview: "Yes/No · checks 1x/s · locates 'bin'",
  source: "heuristic",
  warnings: [],
};

function serve(override: FakeRoute = () => undefined) {
  const calls: Call[] = [];
  const base = p5Routes("data");
  mockApi((method, url, body) => {
    calls.push({ method, url, body });
    const path = url.replace(/^https?:\/\/[^/]+/, "").split("?")[0] ?? "";
    if (method === "POST" && path === "/api/v1/streams/resolve-check") return defaultCheck((body as { uri: string }).uri);
    if (method === "POST" && path === "/api/v1/asks/compile") return { status: 200, body: NEW_ASK };
    return override(method, url, body) ?? base(method, url, body);
  });
  return calls;
}

function Where() {
  const location = useLocation();
  return <output data-testid="where">{`${location.pathname}${location.hash}`}</output>;
}

function open(path = "/templates") {
  return renderAt(
    <>
      <App />
      <Where />
    </>,
    path,
  );
}

async function card(name: string): Promise<HTMLElement> {
  const cards = await screen.findAllByTestId("camera-template");
  const found = cards.find((c) => within(c).queryByRole("heading", { name }));
  if (!found) throw new Error(`no template ${name}`);
  return found;
}

const applied = (stream = "s-new") => ({
  status: 201,
  body: {
    stream: { id: stream, name: "Front", kind: "rtsp" },
    created_stream: true,
    added: [],
    skipped: [],
  },
});

describe("camera template helpers", () => {
  it("names a copy, and a copy of a copy", () => {
    expect(copyName("Front door / entrance", [])).toBe("Front door / entrance (copy)");
    expect(copyName("Front door", ["front door (copy)"])).toBe("Front door (copy 2)");
    expect(copyName("x".repeat(80), []).length).toBeLessThanOrEqual(80);
  });

  it("has a plain message for each refusal and none for what it does not know", () => {
    for (const [status, code] of [
      [409, "limit.asks"],
      [409, "limit.streams"],
      [409, "limit.camera_templates"],
      [403, "camera_template.builtin"],
      [404, "resource.not_found"],
    ] as const) {
      const m = describeTemplateProblem(new ApiError({ status, code, title: "raw" }));
      expect(m?.title, code).toBeTruthy();
      expect(m?.title, code).not.toBe("raw");
    }
    expect(describeTemplateProblem(new ApiError({ status: 409, code: "limit.asks", title: "t", detail: "a stream holds 50 asks" }))?.detail).toContain("Nothing was added");
    expect(describeTemplateProblem(new ApiError({ status: 500, code: "other", title: "x" }))).toBeNull();
  });

  it("sets and clears an alert and a heatmap on a spec without touching the rest", () => {
    const driveway = SAMPLE_CAMERA_TEMPLATES[1];
    const spec = driveway ? draftAsks(driveway)[0]?.spec : undefined;
    if (!spec) throw new Error("no spec");
    expect(withAlert(spec, true).alert).toEqual({ on: "yes", min_duration_s: 2, cooldown_s: 120 });
    expect(withAlert(withAlert(spec, true), false).alert).toBeNull();
    expect(withHeatmap(spec, false).localize).toEqual({ heatmap: false });
    expect(withHeatmap(spec, false).probe).toBe(spec.probe);
  });

  it("sends only the ticked asks, with the alerts that were kept", () => {
    expect(picksBody([{ use: true, alert: true }, { use: false, alert: false }, { use: true, alert: false }])).toEqual([
      { index: 0, alert: true },
      { index: 2, alert: false },
    ]);
  });

  it("makes a template draft from a stream's asks: compiled, not archived, at most twelve", () => {
    const ask = (n: number, extra = {}) => ({ id: `a${String(n)}`, stream_id: "s", question: `Q${String(n)}?`, spec: NEW_ASK.spec, enabled: true, position: n, created_at: "2026-12-01T00:00:00Z", ...extra });
    const asks = [...Array.from({ length: 14 }, (_, n) => ask(n)), ask(20, { archived: true }), ask(21, { spec: null })] as never[];
    const { draft, cut } = draftFromAsks("Front door", asks);
    expect(draft.name).toBe("Asks of Front door");
    expect(draft.asks).toHaveLength(12);
    expect(cut).toBe(2);
  });
});

describe("Templates page", () => {
  it("lists the built-in templates and your own, built-in ones read-only", async () => {
    serve();
    open();
    expect(await screen.findByRole("heading", { level: 1, name: "Templates" })).toBeInTheDocument();
    const cards = await screen.findAllByTestId("camera-template");
    expect(cards.map((c) => c.dataset.builtin)).toEqual(["true", "true", "true", "true", "false"]);
    const door = await card("Front door / entrance");
    expect(within(door).getByText("Built in")).toBeInTheDocument();
    expect(within(door).getByText("Is a person at the door?")).toBeInTheDocument();
    expect(within(door).getByText(/suggests an alert when the answer is yes/)).toBeInTheDocument();
    expect(within(door).getByRole("button", { name: /Use this template/ })).toBeEnabled();
    expect(within(door).getByRole("button", { name: /Add to a stream/ })).toBeEnabled();
    expect(within(door).getByRole("button", { name: /Duplicate to edit/ })).toBeEnabled();
    expect(within(door).queryByRole("button", { name: /^Edit/ })).toBeNull();
    expect(within(door).queryByRole("button", { name: /^Delete/ })).toBeNull();
    const own = await card("Back garden");
    expect(within(own).getByText("Yours")).toBeInTheDocument();
    expect(within(own).getByRole("button", { name: /^Edit/ })).toBeEnabled();
    expect(within(own).getByRole("button", { name: /^Delete/ })).toBeEnabled();
  });

  it("claims no accuracy for the built-in questions and says they are suggestions", async () => {
    serve();
    open();
    const section = await screen.findByTestId("camera-templates");
    expect(section).toHaveTextContent("suggestions");
    expect(section).toHaveTextContent("have not been measured");
    expect(section.textContent).not.toMatch(/\d+(\.\d+)? ?%/);
  });

  describe("without the optional perception service", () => {
    const withoutPerception = (method: string, url: string) =>
      method === "GET" && url.endsWith("/api/v1/system/status")
        ? {
            status: 200,
            body: {
              ...FAKE_STATUS,
              endpoints: FAKE_STATUS.endpoints.map((e) => (e.name === "perception" ? { ...e, configured: false, state: "unknown" } : e)),
            },
          }
        : undefined;

    it("says so once at the top of the list, and no line repeats it", async () => {
      serve(withoutPerception);
      open();
      const note = await screen.findByTestId("perception-note");
      expect(note).toHaveTextContent("Boxes and heatmaps need the optional perception service");
      expect(note).toHaveTextContent("docs/perception.md");
      expect(screen.getAllByTestId("perception-note")).toHaveLength(1);
      const section = screen.getByTestId("camera-templates");
      expect(section.textContent).not.toMatch(/cannot locate|no perception service/);
      expect(section.textContent).not.toContain("locates '");
      // the rest of each line is still there
      const door = await card("Front door / entrance");
      expect(door).toHaveTextContent("Yes/No · checks 2x/s");
    });

    it("leaves the per-ask lines of the dialog calm too", async () => {
      serve(withoutPerception);
      open();
      await userEvent.click(within(await card("Front door / entrance")).getByRole("button", { name: /Use this template/ }));
      const dialog = await screen.findByTestId("use-template");
      expect(within(dialog).getByTestId("ask-choice").textContent).not.toMatch(/cannot locate|no perception service|locates '/);
      expect(within(dialog).getByTestId("ask-choice")).toHaveTextContent("Yes/No · checks 2x/s");
    });
  });

  describe("with the perception service", () => {
    it("has no note, and each line says what it locates", async () => {
      serve();
      open();
      await screen.findAllByTestId("camera-template");
      expect(screen.queryByTestId("perception-note")).toBeNull();
      const door = await card("Front door / entrance");
      expect(door.textContent).toContain("locates 'person'");
      expect(door.textContent).not.toMatch(/cannot locate|no perception service/);
    });

    it("shows no note while the status is not known (it did not answer)", async () => {
      serve((method, url) => (method === "GET" && url.endsWith("/api/v1/system/status") ? { status: 503, body: fakeProblem(503, "service.unavailable", "Not ready") } : undefined));
      open();
      await screen.findAllByTestId("camera-template");
      expect(screen.queryByTestId("perception-note")).toBeNull();
    });
  });

  it("keeps the demo clips in their own closed section and loads them only when opened", async () => {
    const calls = serve();
    open();
    await screen.findAllByTestId("camera-template");
    const clips = screen.getByTestId("demo-clips");
    const toggle = within(clips).getByRole("button", { name: "Show the demo clips" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(calls.some((c) => c.url.endsWith("/api/v1/templates"))).toBe(false);
    await userEvent.click(toggle);
    expect(within(clips).getByRole("button", { name: "Hide the demo clips" })).toHaveAttribute("aria-expanded", "true");
    expect(await within(clips).findAllByTestId("demo-clip-card")).toHaveLength(3);
    await userEvent.click(within(clips).getByRole("button", { name: "Hide the demo clips" }));
    expect(within(clips).getByRole("button", { name: "Show the demo clips" })).toHaveAttribute("aria-expanded", "false");
  });

  it("opens the demo clips when reached with #demo-clips", async () => {
    serve();
    open("/templates#demo-clips");
    const clips = await screen.findByTestId("demo-clips");
    expect(await within(clips).findAllByTestId("demo-clip-card")).toHaveLength(3);
    expect(within(clips).getByRole("button", { name: "Hide the demo clips" })).toBeInTheDocument();
  });

  it("has designed loading, error and empty states", async () => {
    serve((method, url) => (method === "GET" && url.endsWith("/api/v1/camera-templates") ? { status: 200, body: [] } : undefined));
    const first = open();
    expect(await screen.findByText("No templates on this server")).toBeInTheDocument();
    first.unmount();
    serve((method, url) => (method === "GET" && url.endsWith("/api/v1/camera-templates") ? { status: 503, body: fakeProblem(503, "service.unavailable", "The server is not ready") } : undefined));
    open();
    expect(await screen.findByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});

describe("Use this template", () => {
  it("makes the stream and its asks with one request, then opens the live page, without starting it", async () => {
    const calls = serve((method, url) => (method === "POST" && url.endsWith("/camera-templates/front-door/apply") ? applied("s-new") : undefined));
    open();
    await userEvent.click(within(await card("Front door / entrance")).getByRole("button", { name: /Use this template/ }));
    const dialog = await screen.findByTestId("use-template");
    expect(within(dialog).getByText("Questions to add (4 of 4)")).toBeInTheDocument();
    const boxes = within(dialog).getAllByRole("checkbox");
    expect(boxes.filter((b) => (b as HTMLInputElement).checked)).toHaveLength(4); // the four asks, the alert is off
    expect(within(dialog).getByRole("checkbox", { name: /Raise an alert/ })).not.toBeChecked();
    await userEvent.type(within(dialog).getByLabelText("Camera address or link"), "rtsp://cam.example/front");
    await userEvent.type(within(dialog).getByLabelText("Name of the stream"), "Front");
    await userEvent.click(within(dialog).getByRole("checkbox", { name: /How many people are in view/ })); // leave one out
    await userEvent.click(within(dialog).getByRole("checkbox", { name: /Raise an alert/ }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Create the stream" }));
    await waitFor(() => {
      expect(screen.getByTestId("where")).toHaveTextContent("/live/s-new");
    });
    const apply = calls.filter((c) => c.method === "POST" && c.url.endsWith("/camera-templates/front-door/apply"));
    expect(apply).toHaveLength(1);
    expect(apply[0]?.body).toEqual({
      uri: "rtsp://cam.example/front",
      name: "Front",
      asks: [
        { index: 0, alert: true },
        { index: 2, alert: false },
        { index: 3, alert: false },
      ],
    });
    expect(calls.some((c) => c.url.endsWith("/start"))).toBe(false);
    expect(calls.filter((c) => c.method === "POST" && c.url.endsWith("/api/v1/streams"))).toHaveLength(0); // no client-side steps
  });

  it("checks the link like everywhere else, and a link with a problem needs 'Add it anyway'", async () => {
    const calls = serve((method, url) => (method === "POST" && url.endsWith("/apply") ? applied() : undefined));
    open();
    await userEvent.click(within(await card("Driveway / parking")).getByRole("button", { name: /Use this template/ }));
    const dialog = await screen.findByTestId("use-template");
    await userEvent.type(within(dialog).getByLabelText("Camera address or link"), "https://www.youtube.com/watch?v=ended");
    await userEvent.type(within(dialog).getByLabelText("Name of the stream"), "Drive");
    expect((await within(dialog).findAllByText(/has ended/i)).length).toBeGreaterThan(0);
    await userEvent.click(within(dialog).getByRole("button", { name: "Create the stream" }));
    expect(await within(dialog).findByText(/Fix the link, or tick “Add it anyway”/)).toBeInTheDocument();
    expect(calls.some((c) => c.url.endsWith("/apply"))).toBe(false);
    await userEvent.click(within(dialog).getByRole("checkbox", { name: /Add it anyway/ }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Create the stream" }));
    await waitFor(() => {
      expect(calls.some((c) => c.url.endsWith("/driveway/apply"))).toBe(true);
    });
  });

  it("asks for a link and a name, and for at least one question, before sending anything", async () => {
    const calls = serve();
    open();
    await userEvent.click(within(await card("Yard / wildlife feeder")).getByRole("button", { name: /Use this template/ }));
    const dialog = await screen.findByTestId("use-template");
    await userEvent.click(within(dialog).getByRole("button", { name: "Create the stream" }));
    expect(await within(dialog).findByText("Paste the link of your camera.")).toBeInTheDocument();
    expect(within(dialog).getByText("Give the stream a name.")).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Camera address or link")).toHaveFocus();
    await userEvent.type(within(dialog).getByLabelText("Camera address or link"), "ftp://cam.example/x");
    await userEvent.click(within(dialog).getByRole("button", { name: "Create the stream" }));
    expect(await within(dialog).findByText(/starts with rtsp:\/\/, rtsps:\/\/, http:\/\/ or https:\/\//)).toBeInTheDocument();
    for (const box of within(dialog).getAllByRole("checkbox")) await userEvent.click(box);
    expect(within(dialog).getByText("Tick at least one question.")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Create the stream" })).toBeDisabled();
    expect(calls.some((c) => c.url.endsWith("/apply"))).toBe(false);
  });

  it("says nothing was created when the server refuses, and puts a taken name on the name field", async () => {
    let n = 0;
    serve((method, url) => {
      if (method !== "POST" || !url.endsWith("/apply")) return undefined;
      n += 1;
      return n === 1
        ? { status: 409, body: fakeProblem(409, "resource.conflict", "Conflict", "a stream named 'Front' exists") }
        : { status: 409, body: fakeProblem(409, "limit.streams", "Too many streams", "this install holds 200 streams (OPENSPAN03_MAX_STREAMS)") };
    });
    open();
    await userEvent.click(within(await card("Front door / entrance")).getByRole("button", { name: /Use this template/ }));
    const dialog = await screen.findByTestId("use-template");
    await userEvent.type(within(dialog).getByLabelText("Camera address or link"), "rtsp://cam.example/front");
    await userEvent.type(within(dialog).getByLabelText("Name of the stream"), "Front");
    await userEvent.click(within(dialog).getByRole("button", { name: "Create the stream" }));
    expect(await within(dialog).findByText(/A stream with this name exists already/)).toBeInTheDocument();
    await waitFor(() => {
      expect(within(dialog).getByLabelText("Name of the stream")).toHaveFocus();
    });
    await userEvent.click(within(dialog).getByRole("button", { name: "Create the stream" }));
    const alert = await within(dialog).findByRole("alert");
    expect(alert).toHaveTextContent("Nothing was created");
    expect(alert).toHaveTextContent("as many streams as it allows");
    expect(screen.getByTestId("where")).toHaveTextContent("/templates");
  });

  it("closes with Escape and gives focus back to the button that opened it", async () => {
    serve();
    open();
    const button = within(await card("Front door / entrance")).getByRole("button", { name: /Use this template/ });
    button.focus();
    await userEvent.click(button);
    await screen.findByTestId("use-template");
    fireEvent(screen.getByTestId("use-template"), new Event("cancel", { cancelable: true })); // what Escape does to a <dialog>
    await waitFor(() => {
      expect(screen.queryByTestId("use-template")).toBeNull();
    });
    expect(button).toHaveFocus();
  });
});

describe("Add to a stream", () => {
  it("adds the ticked asks to the stream picked and reports what was skipped", async () => {
    const calls = serve((method, url) =>
      method === "POST" && url.endsWith("/camera-templates/driveway/apply")
        ? { status: 201, body: { stream: { id: "s-door", name: "Door" }, created_stream: false, added: [{ id: "a1" }, { id: "a2" }], skipped: ["Is a car in the driveway?"] } }
        : undefined,
    );
    open();
    await userEvent.click(within(await card("Driveway / parking")).getByRole("button", { name: /Add to a stream/ }));
    const dialog = await screen.findByTestId("add-to-stream");
    const select = await within(dialog).findByRole("combobox", { name: "Stream" });
    expect(select).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Add the questions" }));
    const result = await within(dialog).findByTestId("add-to-stream-result");
    expect(result).toHaveTextContent("Added 2 questions.");
    expect(result).toHaveTextContent("1 question left out because the stream already asks it: Is a car in the driveway?");
    const post = calls.find((c) => c.method === "POST" && c.url.endsWith("/driveway/apply"));
    expect((post?.body as { stream_id: string }).stream_id).toBeTruthy();
    await userEvent.click(within(dialog).getByRole("button", { name: "Open the stream" }));
    await waitFor(() => {
      expect(screen.getByTestId("where")).toHaveTextContent("/live/s-door");
    });
  });

  it("says nothing was added when the stream cannot hold them", async () => {
    serve((method, url) =>
      method === "POST" && url.endsWith("/apply")
        ? { status: 409, body: fakeProblem(409, "limit.asks", "Too many asks on this stream", "a stream holds 50 asks; this one has 49 and the template adds 3") }
        : undefined,
    );
    open();
    await userEvent.click(within(await card("Driveway / parking")).getByRole("button", { name: /Add to a stream/ }));
    const dialog = await screen.findByTestId("add-to-stream");
    await within(dialog).findByRole("combobox", { name: "Stream" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Add the questions" }));
    const alert = await within(dialog).findByRole("alert");
    expect(alert).toHaveTextContent("Nothing was added");
    expect(alert).toHaveTextContent("more questions than the stream can hold");
  });
});

describe("Your own templates", () => {
  it("makes one: name, a question compiled from plain words, options, then saves it", async () => {
    const calls = serve((method, url) =>
      method === "POST" && url.endsWith("/api/v1/camera-templates") ? { status: 201, body: { ...SAMPLE_CAMERA_TEMPLATES[4], id: "u2", name: "Bins" } } : undefined,
    );
    open();
    await screen.findAllByTestId("camera-template");
    await userEvent.click(screen.getByRole("button", { name: "New template" }));
    const dialog = await screen.findByTestId("template-editor");
    await userEvent.click(within(dialog).getByRole("button", { name: /^Save the template/ }));
    expect(await within(dialog).findByText("Give the template a name.")).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Name")).toHaveFocus();
    await userEvent.type(within(dialog).getByLabelText("Name"), "Bins");
    await userEvent.click(within(dialog).getByRole("button", { name: /^Save the template/ }));
    expect(await within(dialog).findByText("Add at least one question.")).toBeInTheDocument();
    await userEvent.type(within(dialog).getByRole("textbox", { name: "Add a question" }), "Is a bin out?{Enter}");
    await userEvent.click(await within(dialog).findByRole("button", { name: "Add to the template" }));
    const row = within(dialog).getByTestId("editor-ask");
    expect(row).toHaveTextContent("Is a bin out?");
    await userEvent.click(within(row).getByRole("checkbox", { name: /Draw a heatmap for “bin”/ })); // boxes only
    await userEvent.click(within(row).getByRole("checkbox", { name: /Suggest an alert/ }));
    await userEvent.click(within(dialog).getByRole("button", { name: /^Save the template/ }));
    await waitFor(() => {
      expect(screen.queryByTestId("template-editor")).toBeNull();
    });
    const post = calls.find((c) => c.method === "POST" && c.url.endsWith("/api/v1/camera-templates"));
    const body = post?.body as { name: string; asks: { question: string; spec: { localize: unknown; alert: unknown } }[] };
    expect(body.name).toBe("Bins");
    expect(body.asks).toHaveLength(1);
    expect(body.asks[0]?.spec.localize).toEqual({ heatmap: false });
    expect(body.asks[0]?.spec.alert).toEqual({ on: "yes", min_duration_s: 2, cooldown_s: 120 });
    expect(await screen.findByTestId("template-notice")).toHaveTextContent("Saved “Bins”.");
  });

  it("duplicates a built-in one into the editor under a new name, with its questions", async () => {
    serve();
    open();
    await userEvent.click(within(await card("Front door / entrance")).getByRole("button", { name: /Duplicate to edit/ }));
    const dialog = await screen.findByTestId("template-editor");
    expect(within(dialog).getByLabelText("Name")).toHaveValue("Front door / entrance (copy)");
    expect(within(dialog).getAllByTestId("editor-ask")).toHaveLength(4);
    expect(within(dialog).getByText("Questions (4 of 12)")).toBeInTheDocument();
  });

  it("edits one: changes the name, removes and moves questions, and sends the patch", async () => {
    const calls = serve((method, url) => (method === "PATCH" && url.endsWith("/camera-templates/u1") ? { status: 200, body: SAMPLE_CAMERA_TEMPLATES[4] } : undefined));
    open();
    await userEvent.click(within(await card("Back garden")).getByRole("button", { name: /^Edit/ }));
    const dialog = await screen.findByTestId("template-editor");
    expect(within(dialog).getByLabelText("Name")).toHaveValue("Back garden");
    await userEvent.click(within(dialog).getByRole("button", { name: /Move “Is a cat on the lawn\?” up/ }));
    expect(within(dialog).getAllByTestId("editor-ask")[0]).toHaveTextContent("Is a cat on the lawn?");
    await userEvent.click(within(dialog).getByRole("button", { name: /Remove “Is the shed door open\?”/ }));
    await userEvent.clear(within(dialog).getByLabelText("Name"));
    await userEvent.type(within(dialog).getByLabelText("Name"), "Garden");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save changes" }));
    await waitFor(() => {
      expect(screen.queryByTestId("template-editor")).toBeNull();
    });
    const patch = calls.find((c) => c.method === "PATCH");
    expect((patch?.body as { name: string; asks: unknown[] }).name).toBe("Garden");
    expect((patch?.body as { asks: unknown[] }).asks).toHaveLength(1);
  });

  it("puts a taken template name on the name field and keeps the dialog open with focus there", async () => {
    serve((method, url) =>
      method === "POST" && url.endsWith("/api/v1/camera-templates") ? { status: 409, body: fakeProblem(409, "resource.conflict", "Conflict", "a template named 'Front' exists") } : undefined,
    );
    open();
    await userEvent.click(within(await card("Front door / entrance")).getByRole("button", { name: /Duplicate to edit/ }));
    const dialog = await screen.findByTestId("template-editor");
    await userEvent.click(within(dialog).getByRole("button", { name: /^Save the template/ }));
    expect(await within(dialog).findByText(/A template with this name exists already/)).toBeInTheDocument();
    await waitFor(() => {
      expect(within(dialog).getByLabelText("Name")).toHaveFocus();
    });
    fireEvent(screen.getByTestId("template-editor"), new Event("cancel", { cancelable: true }));
    await waitFor(() => {
      expect(screen.queryByTestId("template-editor")).toBeNull();
    });
  });

  it("asks before deleting, and deletes only on confirmation", async () => {
    const calls = serve((method, url) => (method === "DELETE" && url.endsWith("/camera-templates/u1") ? { status: 204 } : undefined));
    open();
    await userEvent.click(within(await card("Back garden")).getByRole("button", { name: /^Delete/ }));
    const dialog = await screen.findByTestId("delete-template");
    expect(dialog).toHaveTextContent("“Back garden” is deleted for good. Streams you made from it keep their questions.");
    await userEvent.click(within(dialog).getByRole("button", { name: "Keep it" }));
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);
    await userEvent.click(within(await card("Back garden")).getByRole("button", { name: /^Delete/ }));
    await userEvent.click(within(await screen.findByTestId("delete-template")).getByRole("button", { name: "Delete template" }));
    await waitFor(() => {
      expect(calls.some((c) => c.method === "DELETE" && c.url.endsWith("/camera-templates/u1"))).toBe(true);
    });
    expect(await screen.findByTestId("template-notice")).toHaveTextContent("Deleted “Back garden”.");
  });

  it("shows why a delete failed and keeps the dialog open", async () => {
    serve((method) => (method === "DELETE" ? { status: 404, body: fakeProblem(404, "resource.not_found", "Not found") } : undefined));
    open();
    await userEvent.click(within(await card("Back garden")).getByRole("button", { name: /^Delete/ }));
    const dialog = await screen.findByTestId("delete-template");
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete template" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("That template is gone");
  });

  it("turns every button that changes something off for a read-only sign-in", async () => {
    const base = p5Routes("data");
    mockApi((m, url, b) => (url.endsWith("/auth/me") ? { status: 200, body: { id: "u1", username: "admin", via: "token", scope: "read" } } : base(m, url, b)));
    open();
    const door = await card("Front door / entrance");
    for (const name of [/Use this template/, /Add to a stream/, /Duplicate to edit/]) {
      await waitFor(() => {
        expect(within(door).getByRole("button", { name })).toBeDisabled();
      });
    }
    expect(screen.getByRole("button", { name: "New template" })).toBeDisabled();
  });
});


/* --- the review's fixes: alert wording and fidelity, where an error goes, the stale template ------------- */

function at(list: readonly HTMLElement[], i: number): HTMLElement {
  const found = list[i];
  if (!found) throw new Error(`no element ${String(i)}`);
  return found;
}

const ONLY_ON_NO = { on: "no", min_duration_s: 5, cooldown_s: 30 } as const;
const ON_DEER = { on: "deer", min_duration_s: 0, cooldown_s: 600 } as const;
const HEATMAP_OFF = { heatmap: false };

function withAlerts() {
  const base = SAMPLE_CAMERA_TEMPLATES[4];
  const yesNo = base?.asks[0];
  if (!base || !yesNo) throw new Error("no sample");
  const choice = {
    question: "Which animal is it?",
    preview: "One of 3 · checks 1x/s",
    suggests_alert: true,
    spec: {
      ...(yesNo.spec as object),
      kind: "choice",
      probe: "Which animal is it?",
      options: [
        { label: "A", key: "deer", description: "A deer." },
        { label: "B", key: "cat", description: "A cat." },
        { label: "C", key: "abstain", description: "The frame does not show enough to tell." },
      ],
      target: null,
      alert: ON_DEER,
    },
  };
  const odd = {
    ...base,
    id: "u9",
    name: "Odd alerts",
    updated_at: "2026-12-11T10:00:00Z",
    asks: [{ ...yesNo, question: "Is the shed door shut?", suggests_alert: true, spec: { ...(yesNo.spec as object), localize: HEATMAP_OFF, alert: ONLY_ON_NO } }, choice],
  };
  return [...SAMPLE_CAMERA_TEMPLATES, odd] as unknown as typeof SAMPLE_CAMERA_TEMPLATES;
}

const serveOdd = (override: FakeRoute = () => undefined) =>
  serve((method, url, body) => (method === "GET" && url.endsWith("/api/v1/camera-templates") ? { status: 200, body: withAlerts() } : override(method, url, body)));

describe("alerts say their real condition and survive editing", () => {
  it("words the condition from the rule: the answer, the delay, the pause", () => {
    expect(alertCondition({ on: "yes", min_duration_s: 2, cooldown_s: 120 })).toBe("when the answer is yes, after it has held for 2 s, at most once every 2 min");
    expect(alertCondition(ONLY_ON_NO)).toBe("when the answer is no, after it has held for 5 s, at most once every 30 s");
    expect(alertCondition(ON_DEER)).toBe("when the answer is deer, at most once every 10 min");
    expect(alertCondition({ on: "11_plus", min_duration_s: 0, cooldown_s: 0 })).toBe("when the answer is 11 plus");
    const spec = withAlerts()[5]?.asks[0]?.spec;
    expect(alertLine(spec as never)).toBe("Suggests an alert when the answer is no, after it has held for 5 s, at most once every 30 s");
  });

  it("puts back the rule that was taken away, not the default", () => {
    const ask = { question: "Q?", spec: { ...(withAlerts()[5]?.asks[0]?.spec as never as object), alert: ONLY_ON_NO } as never };
    const off = toggleAlert(ask, false);
    expect(off.spec.alert).toBeNull();
    expect(toggleAlert(off, true).spec.alert).toEqual(ONLY_ON_NO);
    expect(toggleAlert(toggleAlert(off, true), true).spec.alert).toEqual(ONLY_ON_NO);
  });

  it("the use dialog names the answer that raises an alert, the delay and the pause, for yes/no and choice asks", async () => {
    const calls = serveOdd((method, url) => (method === "POST" && url.endsWith("/camera-templates/u9/apply") ? applied("s-odd") : undefined));
    open();
    await userEvent.click(within(await card("Odd alerts")).getByRole("button", { name: /Use this template/ }));
    const dialog = await screen.findByTestId("use-template");
    const boxes = within(dialog).getAllByRole("checkbox", { name: /Raise an alert/ });
    expect(boxes).toHaveLength(2);
    expect(boxes[0]).toHaveAccessibleName(/when the answer is no, after it has held for 5 s, at most once every 30 s/);
    expect(boxes[1]).toHaveAccessibleName(/when the answer is deer, at most once every 10 min/);
    expect(dialog.textContent).not.toMatch(/when the answer is yes/);
    await userEvent.click(at(boxes, 1));
    await userEvent.type(within(dialog).getByLabelText("Camera address or link"), "rtsp://cam.example/odd");
    await userEvent.type(within(dialog).getByLabelText("Name of the stream"), "Odd");
    await userEvent.click(within(dialog).getByRole("button", { name: "Create the stream" }));
    await waitFor(() => {
      expect(screen.getByTestId("where")).toHaveTextContent("/live/s-odd");
    });
    const body = calls.find((c) => c.url.endsWith("/camera-templates/u9/apply"))?.body;
    expect(body).toEqual({
      uri: "rtsp://cam.example/odd",
      name: "Odd",
      asks: [
        { index: 0, alert: false },
        { index: 1, alert: true },
      ],
      if_updated_at: "2026-12-11T10:00:00Z", // so a template changed meanwhile is not applied
    });
  });

  it("the editor shows the real alert of each ask, also a choice ask's, and keeps a custom rule through off and on", async () => {
    const calls = serveOdd((method, url) => (method === "PATCH" && url.endsWith("/camera-templates/u9") ? { status: 200, body: withAlerts()[5] } : undefined));
    open();
    await userEvent.click(within(await card("Odd alerts")).getByRole("button", { name: /^Edit/ }));
    const dialog = await screen.findByTestId("template-editor");
    const alerts = within(dialog).getAllByRole("checkbox", { name: /Suggest an alert/ });
    expect(alerts).toHaveLength(2); // the choice ask has its control too
    expect(alerts[0]).toBeChecked();
    expect(alerts[0]).toHaveAccessibleName(/when the answer is no, after it has held for 5 s, at most once every 30 s/);
    expect(alerts[1]).toHaveAccessibleName(/when the answer is deer, at most once every 10 min/);
    await userEvent.click(at(alerts, 0)); // off
    expect(alerts[0]).not.toBeChecked();
    expect(alerts[0]).toHaveAccessibleName(/when the answer is no, after it has held for 5 s/); // still says what it would be
    await userEvent.click(at(alerts, 0)); // on again
    await userEvent.click(within(dialog).getByRole("button", { name: "Save changes" }));
    await waitFor(() => {
      expect(calls.some((c) => c.method === "PATCH")).toBe(true);
    });
    const sent = (calls.find((c) => c.method === "PATCH")?.body as { asks: { spec: { alert: unknown; localize: unknown } }[] }).asks;
    expect(sent[0]?.spec.alert).toEqual(ONLY_ON_NO); // not reset to the default (yes, 2 s, 2 min)
    expect(sent[0]?.spec.localize).toEqual(HEATMAP_OFF);
    expect(sent[1]?.spec.alert).toEqual(ON_DEER);
  });
});

describe("Save these asks as a template", () => {
  const stream = (alert: unknown) => ({
    id: "a1",
    stream_id: "s1",
    question: "Is the shed door shut?",
    spec: { ...(withAlerts()[5]?.asks[0]?.spec as object), alert, localize: HEATMAP_OFF },
    enabled: true,
    position: 0,
    created_at: "2026-12-01T00:00:00Z",
  });

  it("copies the alert and the per-ask options as they are", () => {
    const { draft } = draftFromStreamAsks("Shed", [stream(ONLY_ON_NO)] as never[]);
    expect(draft.asks[0]?.spec.alert).toEqual(ONLY_ON_NO);
    expect(draft.asks[0]?.spec.localize).toEqual(HEATMAP_OFF);
    expect(draft.asks[0]?.spec).toEqual(stream(ONLY_ON_NO).spec);
  });

  it("opens the editor from the menu with those asks, and saves them unchanged", async () => {
    const calls = serve((method, url) => (method === "POST" && url.endsWith("/api/v1/camera-templates") ? { status: 201, body: SAMPLE_CAMERA_TEMPLATES[4] } : undefined));
    let saved = "";
    renderAt(<AsksMenu streamName="Shed" asks={[stream(ONLY_ON_NO)] as never[]} onSaved={(t) => { saved = t.name; }} />, "/");
    await userEvent.click(screen.getByRole("button", { name: "More about the asks" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: /Save these asks as a template/ }));
    const dialog = await screen.findByTestId("template-editor");
    expect(within(dialog).getByLabelText("Name")).toHaveValue("Asks of Shed");
    expect(within(dialog).getByRole("checkbox", { name: /when the answer is no, after it has held for 5 s/ })).toBeChecked();
    await userEvent.click(within(dialog).getByRole("button", { name: /^Save the template/ }));
    await waitFor(() => {
      expect(saved).not.toBe("");
    });
    const post = calls.find((c) => c.method === "POST" && c.url.endsWith("/api/v1/camera-templates"))?.body as { asks: { question: string; spec: unknown }[] };
    expect(post.asks[0]?.question).toBe("Is the shed door shut?");
    expect(post.asks[0]?.spec).toEqual(stream(ONLY_ON_NO).spec);
  });
});

describe("errors go where they belong", () => {
  it("a deleted stream is said to be a deleted stream, not a deleted template", async () => {
    serve((method, url) => (method === "POST" && url.endsWith("/apply") ? { status: 404, body: fakeProblem(404, "resource.not_found", "Not found", "stream s-gone") } : undefined));
    open();
    await userEvent.click(within(await card("Driveway / parking")).getByRole("button", { name: /Add to a stream/ }));
    const dialog = await screen.findByTestId("add-to-stream");
    await within(dialog).findByRole("combobox", { name: "Stream" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Add the questions" }));
    const alert = await within(dialog).findByRole("alert");
    expect(alert).toHaveTextContent("That stream is gone");
    expect(alert).not.toHaveTextContent("template is gone");
  });

  it("a template changed since the dialog opened says so on the form, not under the link", async () => {
    serve((method, url) =>
      method === "POST" && url.endsWith("/apply") ? { status: 409, body: fakeProblem(409, "resource.conflict", "Conflict", "the template was changed after you opened it; open it again") } : undefined,
    );
    open();
    await userEvent.click(within(await card("Back garden")).getByRole("button", { name: /Use this template/ }));
    const dialog = await screen.findByTestId("use-template");
    await userEvent.type(within(dialog).getByLabelText("Camera address or link"), "rtsp://cam.example/x");
    await userEvent.type(within(dialog).getByLabelText("Name of the stream"), "Back");
    await userEvent.click(within(dialog).getByRole("button", { name: "Create the stream" }));
    const alert = await within(dialog).findByRole("alert");
    expect(alert).toHaveTextContent("changed after you opened it");
    expect(alert).toHaveTextContent("Nothing was made");
    expect(dialog.querySelector("#" + CSS.escape(within(dialog).getByLabelText("Name of the stream").id))).not.toHaveAttribute("aria-invalid", "true");
  });

  it("a 422 about the template's own questions goes to the form line, one about the name to the name", () => {
    const e = (detail: string, errors?: Record<string, unknown>[]) => new ApiError({ status: 422, code: "request.invalid", title: "Invalid", detail, ...(errors ? { problem: { type: "t", title: "Invalid", status: 422, code: "request.invalid", errors } } : {}) });
    expect(applyInvalidField(e("the template has 4 asks"))).toBe("form");
    expect(applyInvalidField(e("request validation failed", [{ loc: ["body", "name"], msg: "too long", type: "string_too_long" }]))).toBe("name");
    expect(applyInvalidField(e("the uri has an invalid port"))).toBe("uri");
    expect(applyInvalidField(e("host 169.254.169.254 is refused"))).toBe("uri");
  });

  it("allows a stream name as long as the server does (200), and a template name only 80", async () => {
    serve();
    open();
    await userEvent.click(within(await card("Front door / entrance")).getByRole("button", { name: /Use this template/ }));
    const dialog = await screen.findByTestId("use-template");
    expect(within(dialog).getByLabelText("Name of the stream")).toHaveAttribute("maxlength", "200");
    fireEvent(dialog, new Event("cancel", { cancelable: true }));
    await userEvent.click(screen.getByRole("button", { name: "New template" }));
    expect(within(await screen.findByTestId("template-editor")).getByLabelText("Name")).toHaveAttribute("maxlength", "80");
  });

  it("a delete in progress cannot be dismissed with Escape", async () => {
    serve();
    const answer = window.fetch.bind(window);
    window.fetch = (input, init) => (init?.method === "DELETE" ? new Promise<Response>(() => undefined) : answer(input, init)); // never answers
    open();
    await userEvent.click(within(await card("Back garden")).getByRole("button", { name: /^Delete/ }));
    const dialog = await screen.findByTestId("delete-template");
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete template" }));
    expect(within(dialog).getByRole("button", { name: "Deleting…" })).toBeDisabled();
    fireEvent(dialog, new Event("cancel", { cancelable: true }));
    expect(screen.getByTestId("delete-template")).toBeInTheDocument();
  });

  it("the Templates page summary does not say the stream is started", async () => {
    serve();
    open();
    await screen.findAllByTestId("camera-template");
    expect(document.body.textContent).not.toMatch(/start watching/i);
    expect(document.body.textContent).toMatch(/the stream is made with those questions/);
  });
});
