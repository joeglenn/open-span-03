/*
 * A failed save shows the server's reason (finding 12 of the second review): the ask drawer
 * said "The ask was not saved. Try again." for a 422 or 409, and the ask toggles, the Library
 * delete and the token form showed only the problem's title.
 */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { AdvancedDrawer } from "@/features/watch/AdvancedDrawer";
import { LibraryPage } from "@/features/library/LibraryPage";
import { WatchApiContext } from "@/features/watch/api-context";
import { heuristicCompile } from "@/features/watch/api/mock/compile";
import { createMockWatchApi } from "@/features/watch/api/mock/mockWatchApi";
import type { WatchApi } from "@/features/watch/api/WatchApi";
import { LivePage } from "@/features/watch/LivePage";
import { ApiError } from "@/lib/api/client";

import { FAKE_STATUS, p5Routes } from "@/stories/fixtures/fakeApi";
import { webcamRoutes } from "@/stories/fixtures/webcam-data";

import { mockApi, problem, renderApp, STATUS } from "../helpers";

const invalid = (msg: string) =>
  new ApiError({
    status: 422,
    code: "request.invalid",
    title: "Request validation failed",
    problem: { type: "x", title: "x", status: 422, code: "request.invalid", errors: [{ loc: ["body", "spec", "probe"], msg }] },
  });
const conflict = (detail: string) => new ApiError({ status: 409, code: "resource.conflict", title: "Conflict", detail });

function withApi(api: WatchApi, ui: ReactNode, at = "/live") {
  return render(
    <WatchApiContext value={api}>
      <MemoryRouter initialEntries={[at]}>{ui}</MemoryRouter>
    </WatchApiContext>,
  );
}

describe("the ask drawer", () => {
  const open = (onSave: () => Promise<void>) =>
    render(<AdvancedDrawer open onOpenChange={vi.fn()} title="Edit ask" question="Is there a person?" spec={heuristicCompile("Is there a person?")} onSave={onSave} />);

  it("shows the reason of a 422", async () => {
    open(() => Promise.reject(invalid("the probe must name one thing")));
    await userEvent.click(screen.getByRole("button", { name: "Save ask" }));
    const alert = await screen.findByText(/The ask was not saved/);
    expect(alert).toHaveTextContent("the probe must name one thing");
  });

  it("shows the reason of a 409", async () => {
    open(() => Promise.reject(conflict("another ask has this question already")));
    await userEvent.click(screen.getByRole("button", { name: "Save ask" }));
    expect(await screen.findByText(/The ask was not saved/)).toHaveTextContent("another ask has this question already");
  });

  it("still says it plainly when the error is not the server's", async () => {
    open(() => Promise.reject(new Error("boom")));
    await userEvent.click(screen.getByRole("button", { name: "Save ask" }));
    expect(await screen.findByText(/The ask was not saved/)).toBeInTheDocument();
  });
});

describe("the Library delete", () => {
  it("shows why a stream cannot be deleted", async () => {
    const mock = createMockWatchApi({ latencyMs: 0, renderFrames: false, scenario: "empty" });
    const api: WatchApi = {
      ...mock,
      listStreams: () => Promise.resolve([{ id: "s1", name: "dock camera", kind: "file", cadence_preset: "balanced", retention_days: null, schedule: null, created_at: "" }]),
      deleteStream: () => Promise.reject(new ApiError({ status: 409, code: "stream.running", title: "The stream is running", detail: "stop the stream before deleting it" })),
    };
    withApi(api, <LibraryPage />, "/library");
    fireEvent.click(await screen.findByRole("button", { name: "Delete dock camera" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete stream" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("stop the stream before deleting it");
  });
});

describe("an ask switched off from the keyboard", () => {
  it("shows why the change was refused", async () => {
    mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: STATUS } : undefined));
    const mock = createMockWatchApi({ latencyMs: 0, renderFrames: false });
    const api: WatchApi = { ...mock, updateAsk: () => Promise.reject(conflict("the stream is being deleted")) };
    withApi(api, <LivePage />);
    await screen.findByRole("article", { name: "Is there a person?" });
    fireEvent.keyDown(window, { key: "!", code: "Digit1", shiftKey: true });
    await waitFor(() => {
      expect(screen.getByText(/the stream is being deleted/)).toBeInTheDocument();
    });
  });
});

describe("the token form", () => {
  it("shows the reason a token was refused", async () => {
    const base = p5Routes("data");
    mockApi((method, url, body) =>
      method === "POST" && url.endsWith("/api/v1/tokens")
        ? { status: 409, body: problem(409, "resource.conflict", "Conflict", "20 tokens exist already; delete one first") }
        : base(method, url, body),
    );
    renderApp("/settings");
    const section = await screen.findByTestId("tokens-section");
    await userEvent.type(within(section).getByRole("textbox", { name: "Token name" }), "ci");
    await userEvent.click(within(section).getByRole("button", { name: "Create token" }));
    expect(await screen.findByText(/20 tokens exist already/)).toBeInTheDocument();
  });
});

describe("the camera form", () => {
  it("shows why a name is refused, at the Name field", async () => {
    const fake = webcamRoutes();
    mockApi((m, url, body) => {
      if (url.endsWith("/system/status")) return { status: 200, body: FAKE_STATUS };
      if (m === "POST" && url.endsWith("/api/v1/streams")) return { status: 409, body: problem(409, "resource.conflict", "Conflict", "a stream named 'Dock east' exists already") };
      return fake(m, url, body);
    });
    renderApp("/monitors");
    await userEvent.click(await screen.findByRole("button", { name: /Add a camera/ }));
    const dialog = await screen.findByTestId("monitor-form");
    await userEvent.type(within(dialog).getByLabelText("Name"), "Dock east");
    await userEvent.click(within(dialog).getByLabelText("Camera address or link"));
    await userEvent.paste("rtsp://cam.example/gate");
    await within(dialog).findByTestId("link-preview");
    await userEvent.click(within(dialog).getByRole("button", { name: "Add camera" }));
    expect(await within(dialog).findByText(/a stream named 'Dock east' exists already/)).toBeInTheDocument();
  });
});
