/* The shortcut table is the single source: handlers and the help dialog both read it. */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { App } from "@/app/App";
import { DecisionRibbon } from "@/components/decision-ribbon/DecisionRibbon";
import { ShortcutsDialog } from "@/features/help/ShortcutsDialog";
import { commandFor } from "@/features/watch/keyboard";
import { matchShortcut, SHORTCUTS, type Binding, type Scope, type Shortcut } from "@/lib/shortcuts";
import { p5Routes } from "@/stories/fixtures/fakeApi";

import { mockApi, renderAt } from "../helpers";

const none = { ctrl: false, meta: false, alt: false };

function firstBinding(shortcut: Shortcut): Binding {
  const binding = shortcut.bindings[0];
  if (!binding) throw new Error(`${shortcut.id} has no binding`);
  return binding;
}

/** A key event that triggers `binding`. */
function eventFor(binding: Binding) {
  const shift = binding.shift ?? false;
  if (binding.code) return { key: "#", code: "Digit3", shift, ...none };
  return { key: binding.key?.[0] ?? "", code: "", shift, ...none };
}

describe("shortcut table", () => {
  it("every binding triggers its own shortcut in its own scope, and no other", () => {
    for (const shortcut of SHORTCUTS) {
      for (const binding of shortcut.bindings) {
        const hit = matchShortcut(shortcut.scope, eventFor(binding));
        expect(hit?.shortcut.id, `${shortcut.id} / ${binding.label}`).toBe(shortcut.id);
        for (const scope of ["global", "watch", "ribbon"] as Scope[]) {
          if (scope === shortcut.scope) continue;
          expect(matchShortcut(scope, eventFor(binding))?.shortcut.id ?? null, `${binding.label} in ${scope}`).not.toBe(shortcut.id);
        }
      }
    }
  });

  it("no two shortcuts of a scope share a key", () => {
    for (const scope of ["global", "watch", "ribbon"] as Scope[]) {
      const seen = new Set<string>();
      for (const shortcut of SHORTCUTS.filter((s) => s.scope === scope)) {
        for (const binding of shortcut.bindings) {
          const id = `${binding.key?.join("|") ?? binding.code?.source ?? ""}/${String(binding.shift)}`;
          expect(seen.has(id), `${scope}: ${binding.label}`).toBe(false);
          seen.add(id);
        }
      }
    }
  });

  it("the Watch view's commands cover every watch shortcut", () => {
    for (const shortcut of SHORTCUTS.filter((s) => s.scope === "watch")) {
      for (const binding of shortcut.bindings) {
        const e = eventFor(binding);
        expect(commandFor(e.key, { ...none, shift: e.shift }, e.code), shortcut.id).not.toBeNull();
      }
    }
  });

  it("leaves Ctrl, Meta and Alt combinations to the browser", () => {
    for (const shortcut of SHORTCUTS) {
      const e = eventFor(firstBinding(shortcut));
      for (const mod of ["ctrl", "meta", "alt"] as const) {
        expect(matchShortcut(shortcut.scope, { ...e, ...none, [mod]: true })).toBeNull();
      }
    }
  });
});

describe("the decision ribbon's keys come from the table", () => {
  it("moves the playhead as the table says", () => {
    const onScrub = vi.fn();
    const onLive = vi.fn();
    render(
      <DecisionRibbon
        tracks={[]}
        events={[]}
        version={0}
        view={{ start: 20_000, end: 80_000 }}
        onViewChange={vi.fn()}
        playhead={40_000}
        onScrub={onScrub}
        head={90_000}
        live={false}
        onLive={onLive}
      />,
    );
    const canvas = screen.getByTestId("ribbon-canvas");
    const press = (init: KeyboardEventInit) => fireEvent.keyDown(canvas, init);
    for (const shortcut of SHORTCUTS.filter((s) => s.scope === "ribbon")) {
      const binding = firstBinding(shortcut);
      press({ key: binding.key?.[0] ?? "", shiftKey: binding.shift ?? false });
    }
    expect(onScrub.mock.calls.map((c) => c[0] as number)).toEqual([39_000, 41_000, 30_000, 50_000, 20_000]);
    expect(onLive).toHaveBeenCalledTimes(1);
  });
});

describe("shortcuts dialog", () => {
  it("lists every shortcut of the table, with its keys", () => {
    render(<ShortcutsDialog open onClose={vi.fn()} />);
    const dialog = screen.getByTestId("shortcuts-dialog");
    const rows = dialog.querySelectorAll("[data-shortcut]");
    expect([...rows].map((r) => r.getAttribute("data-shortcut"))).toEqual(SHORTCUTS.map((s) => s.id));
    for (const shortcut of SHORTCUTS) {
      const row = dialog.querySelector<HTMLElement>(`[data-shortcut="${shortcut.id}"]`);
      if (!row) throw new Error(`no row for ${shortcut.id}`);
      expect(row).toHaveTextContent(shortcut.description);
      for (const binding of shortcut.bindings) expect(within(row).getByText(binding.label)).toBeInTheDocument();
    }
  });

  it("opens with ? from the page, not while typing, and Escape closes it", async () => {
    mockApi(p5Routes("data"));
    renderAt(<App />, "/memory");
    const search = await screen.findByRole("textbox", { name: "Look for" });
    await userEvent.type(search, "what?");
    expect(screen.getByTestId("shortcuts-dialog")).not.toHaveAttribute("open");
    expect(search).toHaveValue("what?");
    await userEvent.click(document.body);
    await userEvent.keyboard("?");
    await waitFor(() => {
      expect(screen.getByTestId("shortcuts-dialog")).toHaveAttribute("open");
    });
    expect(screen.getByRole("dialog", { name: "Keyboard shortcuts" })).toBeInTheDocument();
    // The browser sends `cancel` for Escape (jsdom does not).
    fireEvent(screen.getByTestId("shortcuts-dialog"), new Event("cancel", { cancelable: true }));
    await waitFor(() => {
      expect(screen.getByTestId("shortcuts-dialog")).not.toHaveAttribute("open");
    });
  });

  it("opens from the header button too", async () => {
    mockApi(p5Routes("data"));
    renderAt(<App />, "/events");
    await userEvent.click(await screen.findByRole("button", { name: "Keyboard shortcuts" }));
    await waitFor(() => {
      expect(screen.getByTestId("shortcuts-dialog")).toHaveAttribute("open");
    });
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => {
      expect(screen.getByTestId("shortcuts-dialog")).not.toHaveAttribute("open");
    });
  });
});

describe("onboarding empty states", () => {
  const PAGES: [string, string][] = [
    ["/library", "The library is empty"],
    ["/monitors", "No monitors yet"],
    ["/events", "No events"],
    ["/memory", "Search what was seen"],
  ];
  for (const [path, title] of PAGES) {
    it(`${path} says what will appear and offers a demo clip`, async () => {
      mockApi(p5Routes(path === "/memory" ? "data" : "empty"));
      renderAt(<App />, path);
      const empty = await screen.findByTestId("onboarding-empty");
      expect(within(empty).getByText(title)).toBeInTheDocument();
      expect(within(empty).getByRole("link", { name: "Try a demo clip" })).toHaveAttribute("href", "/templates#demo-clips");
    });
  }

  it("the Monitors one leads with adding a camera", async () => {
    mockApi(p5Routes("empty"));
    renderAt(<App />, "/monitors");
    const empty = await screen.findByTestId("onboarding-empty");
    expect(within(empty).getByRole("button", { name: /Add a camera/ })).toBeInTheDocument();
  });
});
