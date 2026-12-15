/* The public cams gallery, Watch this, the monitor form's link check, and the High detail pieces. */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { fakeProblem, FAKE_STATUS } from "@/stories/fixtures/fakeApi";
import { SAMPLE_CAMS, CHECK_ENDED, webcamRoutes } from "@/stories/fixtures/webcam-data";

import { categoryLabel } from "@/features/webcams/webcams";

import { mockApi, renderApp } from "../helpers";

const cam = (id: string) => screen.getByRole("article", { name: SAMPLE_CAMS.find((c) => c.id === id)?.title ?? id });

describe("Public cams gallery", () => {
  it("lists every cam grouped by kind, with place, local time there, day or night, questions and terms", async () => {
    mockApi(webcamRoutes());
    renderApp("/webcams");
    expect(await screen.findByRole("heading", { level: 1, name: "Public cams" })).toBeInTheDocument();
    const cards = await screen.findAllByTestId("webcam");
    expect(cards).toHaveLength(SAMPLE_CAMS.length);
    const c = cam("caltrans-us101-moorpark");
    expect(c).toHaveTextContent("North Hollywood, Los Angeles");
    expect(within(c).getByTestId("cam-time")).toHaveTextContent(/\d\d:\d\d there now, probably (daytime|night)/);
    expect(within(c).getByText("How many cars are in view?")).toBeInTheDocument();
    expect(within(c).getByTestId("cam-terms")).toHaveTextContent("Owner permits this use");
    expect(within(c).getByRole("link", { name: /Read their terms/ })).toHaveAttribute("href", "https://dot.ca.gov/conditions-of-use");
    expect(screen.getAllByTestId("cam-group").length).toBeGreaterThan(2);
  });

  it("has no picture area: no placeholder, no image, and the kind is written out", async () => {
    mockApi(webcamRoutes());
    renderApp("/webcams");
    await screen.findAllByTestId("webcam");
    expect(screen.queryByTestId("cam-placeholder")).toBeNull();
    expect(screen.queryByText(/No preview/)).toBeNull();
    expect(document.querySelectorAll("img")).toHaveLength(0);
    const c = cam("caltrans-us101-moorpark");
    expect(within(c).getByRole("heading", { level: 3, name: /US-101 at Moorpark/ })).toBeInTheDocument();
    expect(within(c).getByText(categoryLabel("street"))).toBeInTheDocument(); // the kind, as text
    expect(within(c).getByRole("button", { name: /Watch this/ })).toBeEnabled();
  });

  it("shows each cam's owner, status in words, quoted statement, note and terms link, and one standing disclaimer", async () => {
    mockApi(webcamRoutes());
    renderApp("/webcams");
    await screen.findAllByTestId("webcam");
    const terms = (id: string) => within(cam(id)).getByTestId("cam-terms");
    expect(within(terms("caltrans-us101-moorpark")).getByTestId("cam-terms-status")).toHaveTextContent("Owner permits this use");
    expect(terms("caltrans-us101-moorpark")).toHaveTextContent("Owner: California Department of Transportation");
    expect(within(terms("caltrans-us101-moorpark")).getByTestId("cam-terms-quote")).toHaveTextContent("is considered in the public domain");
    expect(within(terms("cornell-feederwatch-sapsucker")).getByTestId("cam-terms-status")).toHaveTextContent("Terms unclear");
    const restricts = terms("earthcam-times-square-north");
    expect(within(restricts).getByTestId("cam-terms-status")).toHaveTextContent("Owner's terms restrict this use");
    expect(within(restricts).getByTestId("cam-terms-quote")).toHaveTextContent("no copying, redistribution");
    expect(within(restricts).getByTestId("cam-terms-note")).toBeInTheDocument();
    expect(within(restricts).getByRole("link", { name: /Read their terms/ })).toHaveAttribute("href", "https://www.earthcam.com/myearthcam/tos.php");
    // A restricting cam is marked, not blocked or hidden.
    expect(within(cam("earthcam-times-square-north")).getByRole("button", { name: /Watch this/ })).toBeEnabled();
    expect(screen.getByText(/These are other people's cameras\. Each owner's terms apply; check them before you use a feed\./)).toBeInTheDocument();
  });

  it("labels an entry of this install's own list 'Added on this install'", async () => {
    mockApi(webcamRoutes());
    renderApp("/webcams");
    await screen.findAllByTestId("webcam");
    expect(within(cam("my-feeder")).getByTestId("cam-local")).toHaveTextContent("Added on this install");
    expect(within(cam("caltrans-us101-moorpark")).queryByTestId("cam-local")).toBeNull();
  });

  it("filters by kind, by terms and by search, counts them, and clears", async () => {
    mockApi(webcamRoutes());
    renderApp("/webcams");
    await screen.findAllByTestId("webcam");
    const kinds = screen.getByRole("group", { name: "Kind of cam" });
    await userEvent.click(within(kinds).getByRole("button", { name: /^Birds/ }));
    const birds = SAMPLE_CAMS.filter((c) => c.category === "bird").length;
    expect(screen.getAllByTestId("webcam")).toHaveLength(birds);
    expect(screen.getByTestId("cam-count")).toHaveTextContent(`${String(birds)} of ${String(SAMPLE_CAMS.length)} cams match`);
    await userEvent.click(within(kinds).getByRole("button", { name: /^All kinds/ }));
    await userEvent.click(within(screen.getByRole("group", { name: /terms/ })).getByRole("button", { name: "Owner's terms restrict this use" }));
    expect(screen.getAllByTestId("webcam").every((c) => c.getAttribute("data-terms") === "restricts")).toBe(true);
    await userEvent.type(screen.getByRole("searchbox", { name: "Search the cams" }), "nothing like this");
    expect(await screen.findByText("No cam matches")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Clear the filters" }));
    expect(screen.getAllByTestId("webcam")).toHaveLength(SAMPLE_CAMS.length);
  });

  it("has designed empty and error states", async () => {
    mockApi(webcamRoutes({ scenario: "empty" }));
    const first = renderApp("/webcams");
    expect(await screen.findByText("No public cams on this server")).toBeInTheDocument();
    first.unmount();
    mockApi(webcamRoutes({ scenario: "error" }));
    renderApp("/webcams");
    expect(await screen.findByRole("button", { name: "Try again" })).toBeInTheDocument();
  });

  it("shows the problems of the install's own lists in a closed, collapsible notice", async () => {
    mockApi(webcamRoutes({ problems: true }));
    renderApp("/webcams");
    const notice = await screen.findByTestId("webcam-problems");
    expect(notice).not.toHaveAttribute("open");
    expect(notice).toHaveTextContent("2 problems");
    expect(notice).toHaveTextContent("my-cams.json (entry 3, broken-cam)");
    expect(notice).toHaveTextContent("old-list.json (the whole file)");
    // No problems: no notice.
  });

  it("is reached from a tab beside Templates, not another nav item", async () => {
    mockApi(webcamRoutes());
    renderApp("/templates");
    const tabs = await screen.findByTestId("places-tabs");
    expect(within(tabs).getByRole("link", { name: "Public cams" })).toHaveAttribute("href", "/webcams");
    expect(within(screen.getByRole("navigation", { name: "Main" })).queryByRole("link", { name: "Public cams" })).toBeNull();
  });
});

describe("Watch this", () => {
  async function open(id: string, options: Parameters<typeof webcamRoutes>[0] = {}) {
    const fake = webcamRoutes(options);
    mockApi(fake);
    renderApp("/webcams");
    await screen.findAllByTestId("webcam");
    await userEvent.click(within(cam(id)).getByRole("button", { name: /^Watch/ }));
    return { fake, dialog: await screen.findByTestId("watch-cam") };
  }

  it("shows the owner's terms in the dialog for a cam whose terms restrict this use, and still lets it be added", async () => {
    const { dialog } = await open("earthcam-times-square-north");
    const terms = within(dialog).getByTestId("cam-terms");
    expect(terms).toHaveTextContent("Owner's terms restrict this use");
    expect(terms).toHaveTextContent("no copying, redistribution");
    expect(within(terms).getByRole("link", { name: /Read their terms/ })).toHaveAttribute("href", "https://www.earthcam.com/myearthcam/tos.php");
    expect(dialog).toHaveTextContent("its owner's terms apply and following them is your responsibility");
    expect(within(dialog).getByRole("button", { name: "Watch this" })).toBeEnabled();
  });

  it("asks before adding more than one question, checks the link, then creates the stream, the questions and starts it", async () => {
    const { fake, dialog } = await open("caltrans-us101-moorpark");
    const questions = within(dialog).getByTestId("watch-cam-questions");
    expect(questions).toHaveTextContent("Questions to add (4 of 4)");
    await userEvent.click(within(questions).getByLabelText("Is it raining?"));
    expect(questions).toHaveTextContent("3 of 4");
    expect(await within(dialog).findByTestId("link-preview")).toHaveAttribute("data-state", "ok");
    await userEvent.click(within(dialog).getByRole("button", { name: "Watch this" }));
    await waitFor(() => { expect(fake.calls.filter((c) => c.url.endsWith("/start"))).toHaveLength(1); });
    const created = fake.calls.find((c) => c.method === "POST" && c.url.endsWith("/api/v1/streams"));
    expect(created?.body).toMatchObject({ name: "US-101 at Moorpark Street, North Hollywood", kind: "http", uri: "https://wzmedia.dot.ca.gov/D7/CCTV-618.stream/playlist.m3u8" });
    const asked = fake.calls.filter((c) => c.url.endsWith("/asks")).map((c) => (c.body as { question: string }).question);
    expect(asked).toEqual(["How many cars are in view?", "Is the traffic stopped?", "Is there a truck in view?"]);
  });

  it("a feed that has ended is stopped at the preview with its sentence, unless added anyway", async () => {
    const { dialog } = await open("nasa-iss-live", { check: () => ({ status: 200, body: CHECK_ENDED }) });
    expect(await within(dialog).findByTestId("link-problem")).toHaveTextContent("The live broadcast has ended.");
    const go = within(dialog).getByRole("button", { name: "Watch this" });
    expect(go).toBeDisabled();
    await userEvent.click(within(dialog).getByLabelText(/Add it anyway/));
    expect(go).toBeEnabled();
  });

  it("shows partial failure honestly: what was added stays, the failed question can be tried again", async () => {
    const { fake, dialog } = await open("caltrans-us101-moorpark", { failAsk: 2 });
    await within(dialog).findByTestId("link-preview");
    await userEvent.click(within(dialog).getByRole("button", { name: "Watch this" }));
    const partial = await within(dialog).findByTestId("watch-cam-partial");
    expect(partial).toHaveTextContent("The camera was added, but 1 question could not be added");
    const steps = within(dialog).getByTestId("watch-cam-progress");
    const states = within(steps).getAllByRole("listitem").map((li) => li.getAttribute("data-state"));
    expect(states).toEqual(["done", "done", "failed", "done", "done", "done"]);
    expect(steps).toHaveTextContent("the question could not be compiled");
    expect(within(dialog).getByRole("button", { name: "Open the stream" })).toBeInTheDocument();
    // Try again: only the failed question is sent, the stream is not created twice.
    await userEvent.click(within(dialog).getByRole("button", { name: "Try again" }));
    await waitFor(() => { expect(fake.calls.filter((c) => c.url.endsWith("/asks"))).toHaveLength(5); });
    expect(fake.calls.filter((c) => c.method === "POST" && c.url.endsWith("/api/v1/streams"))).toHaveLength(1);
  });

  it("says when the camera was added but watching did not start", async () => {
    const { dialog } = await open("my-feeder", { failStart: true });
    await within(dialog).findByTestId("link-preview");
    await userEvent.click(within(dialog).getByRole("button", { name: "Watch this" }));
    expect(await within(dialog).findByTestId("watch-cam-partial")).toHaveTextContent("watching did not start");
    expect(within(dialog).getByTestId("watch-cam-progress")).toHaveTextContent("the fast endpoint is down");
  });

  it("names the stream with a number when that name is taken", async () => {
    const { fake, dialog } = await open("my-feeder", { takenNames: ["My bird feeder"] });
    await within(dialog).findByTestId("link-preview");
    await userEvent.click(within(dialog).getByRole("button", { name: "Watch this" }));
    await waitFor(() => { expect(fake.calls.some((c) => c.url.endsWith("/asks"))).toBe(true); });
    expect(fake.calls.find((c) => c.url.endsWith("/api/v1/streams") && c.method === "POST")?.body).toMatchObject({ name: "My bird feeder (2)" });
  });

  it("stops at a failed stream with its reason and adds nothing else", async () => {
    const fake = webcamRoutes();
    mockApi((m, url, body) => (m === "POST" && url.endsWith("/api/v1/streams") ? { status: 422, body: fakeProblem(422, "request.invalid", "Invalid request", "that address is not allowed") } : fake(m, url, body)));
    renderApp("/webcams");
    await screen.findAllByTestId("webcam");
    await userEvent.click(within(cam("my-feeder")).getByRole("button", { name: /^Watch/ }));
    const dialog = await screen.findByTestId("watch-cam");
    await within(dialog).findByTestId("link-preview");
    await userEvent.click(within(dialog).getByRole("button", { name: "Watch this" }));
    expect(await within(dialog).findByTestId("watch-cam-partial")).toHaveTextContent("Nothing was added");
    expect(fake.calls.filter((c) => c.url.endsWith("/asks"))).toHaveLength(0);
  });
});

describe("Add a camera", () => {
  async function form() {
    renderApp("/monitors");
    await userEvent.click(await screen.findByRole("button", { name: /Add a camera/ }));
    return await screen.findByTestId("monitor-form");
  }

  it("one box takes a page link, shows the preview, and adds when it passes", async () => {
    const fake = webcamRoutes();
    mockApi(fake);
    const dialog = await form();
    await userEvent.type(within(dialog).getByLabelText("Name"), "ISS");
    await userEvent.click(within(dialog).getByLabelText("Camera address or link"));
    await userEvent.paste("https://www.youtube.com/watch?v=abc");
    expect(await within(dialog).findByTestId("link-preview")).toHaveAttribute("data-state", "ok");
    await userEvent.click(within(dialog).getByRole("button", { name: "Add camera" }));
    await waitFor(() => { expect(fake.calls.some((c) => c.method === "POST" && c.url.endsWith("/api/v1/streams"))).toBe(true); });
    expect(fake.calls.find((c) => c.method === "POST" && c.url.endsWith("/api/v1/streams"))?.body).toMatchObject({ kind: "http", uri: "https://www.youtube.com/watch?v=abc" });
  });

  it("does not add a link with a problem unless 'Add it anyway' is ticked, and says why at the box", async () => {
    const fake = webcamRoutes({ check: () => ({ status: 200, body: CHECK_ENDED }) });
    mockApi(fake);
    const dialog = await form();
    await userEvent.type(within(dialog).getByLabelText("Name"), "Harbour");
    await userEvent.click(within(dialog).getByLabelText("Camera address or link"));
    await userEvent.paste("https://www.youtube.com/watch?v=ended");
    await within(dialog).findByTestId("link-problem");
    await userEvent.click(within(dialog).getByRole("button", { name: "Add camera" }));
    expect(await within(dialog).findByText(/The live broadcast has ended\. Fix the link, or tick/)).toBeInTheDocument();
    expect(fake.calls.some((c) => c.method === "POST" && c.url.endsWith("/api/v1/streams"))).toBe(false);
    await userEvent.click(within(dialog).getByLabelText(/Add it anyway/));
    await userEvent.click(within(dialog).getByRole("button", { name: "Add camera" }));
    await waitFor(() => { expect(fake.calls.some((c) => c.method === "POST" && c.url.endsWith("/api/v1/streams"))).toBe(true); });
  });

  it("adds when the check could not run, after saying so", async () => {
    const fake = webcamRoutes({ check: () => ({ status: 503, body: fakeProblem(503, "service.unavailable", "The server is not ready") }) });
    mockApi(fake);
    const dialog = await form();
    await userEvent.type(within(dialog).getByLabelText("Name"), "Cam");
    await userEvent.click(within(dialog).getByLabelText("Camera address or link"));
    await userEvent.paste("rtsp://cam.example/1");
    expect(await within(dialog).findByText(/could not be checked/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Add camera" }));
    await waitFor(() => { expect(fake.calls.some((c) => c.method === "POST" && c.url.endsWith("/api/v1/streams"))).toBe(true); });
  });

  it("adds when the check was refused for too many checks (429): the limit never blocks adding", async () => {
    const fake = webcamRoutes({ check: () => ({ status: 429, body: fakeProblem(429, "link.rate_limited", "Too many checks"), headers: { "Retry-After": "17" } }) });
    mockApi(fake);
    const dialog = await form();
    await userEvent.type(within(dialog).getByLabelText("Name"), "Cam");
    await userEvent.click(within(dialog).getByLabelText("Camera address or link"));
    await userEvent.paste("rtsp://cam.example/1");
    expect(await within(dialog).findByTestId("link-limited")).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Add camera" }));
    await waitFor(() => { expect(fake.calls.some((c) => c.method === "POST" && c.url.endsWith("/api/v1/streams"))).toBe(true); });
  });

  it("offers High detail disabled, with 'Not set up on this install', when no server is configured", async () => {
    mockApi(webcamRoutes());
    const dialog = await form();
    const hd = within(dialog).getByTestId("high-detail");
    expect(within(hd).getByRole("switch", { name: /High detail/ })).toBeDisabled();
    await waitFor(() => { expect(hd).toHaveTextContent("Not set up on this install"); });
    expect(hd).toHaveTextContent("40 % fewer readings");
    expect(hd).toHaveTextContent("41 % with one ask, 36 % with two");
    expect(hd).toHaveTextContent("2026-12-10");
    expect(hd).toHaveTextContent("1.7 standard ones");
    expect(hd).toHaveTextContent("9.85 GB");
    expect(within(hd).getByTestId("high-detail-not-set-up")).toHaveTextContent("docs/models.md");
  });

  it("sends detail: high when the switch is on and a server is set up", async () => {
    const fake = webcamRoutes();
    mockApi((m, url, body) =>
      url.endsWith("/system/status")
        ? { status: 200, body: { ...FAKE_STATUS, high_detail: { configured: true, sleeping: false, reachable: true, model: "decision-4b-hd" } } }
        : fake(m, url, body),
    );
    const dialog = await form();
    await userEvent.type(within(dialog).getByLabelText("Name"), "Dock east");
    await userEvent.click(within(dialog).getByLabelText("Camera address or link"));
    await userEvent.paste("rtsp://cam.example/gate");
    await within(dialog).findByTestId("link-preview");
    const sw = within(dialog).getByRole("switch", { name: /High detail/ });
    await waitFor(() => { expect(sw).toBeEnabled(); });
    await userEvent.click(sw);
    await userEvent.click(within(dialog).getByRole("button", { name: "Add camera" }));
    await waitFor(() => { expect(fake.calls.some((c) => c.method === "POST" && c.url.endsWith("/api/v1/streams")), dialog.textContent).toBe(true); });
    expect(fake.calls.find((c) => c.method === "POST" && c.url.endsWith("/api/v1/streams"))?.body).toMatchObject({ detail: "high" });
  });
});
