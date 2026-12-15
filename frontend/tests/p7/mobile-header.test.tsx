/* The small-screen header: a menu button and a sheet instead of the one-row nav. */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { p5Routes } from "@/stories/fixtures/fakeApi";

import { mockApi, renderApp } from "../helpers";

function setViewport(desktop: boolean) {
  vi.stubGlobal(
    "matchMedia",
    (query: string) => ({
      matches: query.includes("min-width") ? desktop : false,
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }),
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("header below 1024 px", () => {
  it("renders no nav row: only the mark, the inference pill and a menu button", async () => {
    setViewport(false);
    mockApi(p5Routes("data"));
    renderApp("/events");
    const header = await screen.findByTestId("mobile-header");
    expect(within(header).getByRole("link", { name: "Open-Span-03 home" })).toBeInTheDocument();
    expect(within(header).getByRole("link", { name: /Open System/ })).toBeInTheDocument();
    expect(within(header).queryByRole("navigation")).toBeNull();
    // The nav exists once, inside the closed sheet, not as a row.
    expect(screen.queryAllByRole("navigation", { name: "Main" })).toHaveLength(0);
    expect(screen.queryByRole("link", { name: "Library" })).toBeNull();
  });

  it("the menu button opens the sheet with the nav, theme, shortcuts, settings, user and sign out", async () => {
    setViewport(false);
    mockApi(p5Routes("data"));
    renderApp("/events");
    const button = await screen.findByRole("button", { name: "Menu" });
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(button).toHaveAttribute("aria-controls", screen.getByTestId("mobile-menu").id);
    await userEvent.click(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    const sheet = screen.getByTestId("mobile-menu");
    expect(sheet).toHaveAttribute("open");
    const nav = within(sheet).getByRole("navigation", { name: "Main" });
    expect(within(nav).getAllByRole("link")).toHaveLength(8);
    expect(within(nav).getByRole("link", { name: "Events" })).toHaveAttribute("aria-current", "page");
    expect(within(nav).getByRole("link", { name: "Library" })).not.toHaveAttribute("aria-current");
    expect(within(sheet).getByRole("button", { name: /Switch to light theme/ })).toBeInTheDocument();
    expect(within(sheet).getByRole("button", { name: "Keyboard shortcuts" })).toBeInTheDocument();
    expect(within(sheet).getByRole("link", { name: "Settings" })).toHaveAttribute("href", "/settings");
    expect(within(sheet).getByText("Signed in as admin")).toBeInTheDocument();
    expect(within(sheet).getByRole("button", { name: "Sign out" })).toBeInTheDocument();
    // Touch targets: every row is 44 px high (h-11).
    for (const row of [...within(nav).getAllByRole("link"), within(sheet).getByRole("button", { name: "Sign out" })]) {
      expect(row.className).toContain("h-11");
    }
  });

  it("closes with the Close button, with Escape and with the backdrop", async () => {
    setViewport(false);
    mockApi(p5Routes("data"));
    renderApp("/events");
    const open = async () => {
      await userEvent.click(await screen.findByRole("button", { name: "Menu" }));
      expect(screen.getByTestId("mobile-menu")).toHaveAttribute("open");
    };
    const closed = () => {
      expect(screen.getByTestId("mobile-menu")).not.toHaveAttribute("open");
    };
    await open();
    await userEvent.click(screen.getByRole("button", { name: "Close the menu" }));
    await waitFor(closed);
    await open();
    // The browser sends `cancel` for Escape (jsdom does not).
    fireEvent(screen.getByTestId("mobile-menu"), new Event("cancel", { cancelable: true }));
    await waitFor(closed);
    await open();
    await userEvent.click(screen.getByTestId("mobile-menu"));
    await waitFor(closed);
    expect(screen.getByRole("button", { name: "Menu" })).toHaveAttribute("aria-expanded", "false");
  });

  it("closes when a link is followed and shows the new page", async () => {
    setViewport(false);
    mockApi(p5Routes("data"));
    renderApp("/events");
    await userEvent.click(await screen.findByRole("button", { name: "Menu" }));
    await userEvent.click(within(screen.getByRole("navigation", { name: "Main" })).getByRole("link", { name: "Monitors" }));
    expect(await screen.findByRole("heading", { level: 1, name: "Monitors" })).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByTestId("mobile-menu")).not.toHaveAttribute("open");
    });
    expect(screen.getByRole("button", { name: "Menu" })).toHaveAttribute("aria-expanded", "false");
  });

  it("the theme switch and the shortcuts list work from the sheet", async () => {
    setViewport(false);
    mockApi(p5Routes("data"));
    renderApp("/events");
    await userEvent.click(await screen.findByRole("button", { name: "Menu" }));
    await userEvent.click(screen.getByRole("button", { name: /Switch to light theme/ }));
    expect(document.documentElement.dataset.theme).toBe("light");
    await userEvent.click(screen.getByRole("button", { name: "Keyboard shortcuts" }));
    await waitFor(() => {
      expect(screen.getByTestId("shortcuts-dialog")).toHaveAttribute("open");
    });
    expect(screen.getByTestId("mobile-menu")).not.toHaveAttribute("open");
  });
});

describe("header at 1024 px and wider", () => {
  it("keeps the one-row nav and no menu button", async () => {
    setViewport(true);
    mockApi(p5Routes("data"));
    renderApp("/events");
    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(within(nav).getAllByRole("link")).toHaveLength(8);
    expect(screen.queryByTestId("mobile-header")).toBeNull();
    expect(screen.queryByRole("button", { name: "Menu" })).toBeNull();
  });
});

describe("capture on a phone", () => {
  it("shows the capture in the bar while it runs, with 44 px links and a Stop, not only inside the menu", async () => {
    setViewport(false);
    mockApi(p5Routes("data"));
    const state = { connection: "open", watching: true };
    const session = { kind: "webcam", streamId: "s-cam", streamName: "Phone", media: { getTracks: () => [], getVideoTracks: () => [] }, video: document.createElement("video"), client: { subscribe: () => () => undefined, getSnapshot: () => state, stop: vi.fn(), start: vi.fn(), retryNow: vi.fn() } };
    const capture = await import("@/features/live/captureSession");
    vi.spyOn(capture, "useCapture").mockReturnValue(session as never);
    vi.spyOn(capture, "stopCapture").mockImplementation(() => undefined);
    renderApp("/events");
    const header = await screen.findByTestId("mobile-header");
    const indicator = within(header).getByTestId("capture-indicator");
    expect(within(indicator).getByRole("link")).toHaveAttribute("href", "/live/s-cam");
    expect(within(indicator).getByRole("link").className).toContain("min-h-11");
    expect(within(indicator).getByRole("button", { name: "Stop capture" }).className).toContain("size-11");
    // Closed menu: the indicator is in the bar. Open: the menu has its own copy with Stop.
    await userEvent.click(within(header).getByRole("button", { name: /^Menu$/ }));
    const menu = await screen.findByTestId("mobile-menu");
    expect(within(menu).getByRole("button", { name: "Stop capture" })).toBeInTheDocument();
    vi.restoreAllMocks();
  });
});
