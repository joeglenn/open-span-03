import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import {
  ageText,
  capabilityText,
  NOT_LOADED,
  perceptionPanel,
  roleText,
  shortRevision,
  stateText,
  unloadText,
} from "@/features/system/perception";
import type { SystemStatus } from "@/lib/api/types";
import { p5Routes } from "@/stories/fixtures/fakeApi";
import {
  PERCEPTION_DOWN_EARLIER,
  PERCEPTION_DOWN_NEVER,
  PERCEPTION_IDLE,
  PERCEPTION_LOADED,
  PERCEPTION_NOT_SET_UP,
  PERCEPTION_PROBLEM,
  PERCEPTION_SPARSE,
  PERCEPTION_STATUS_ONLY,
  statusWith,
} from "@/stories/fixtures/perception-data";

import { mockApi, renderApp } from "../helpers";

function system(body: object) {
  const base = p5Routes("data");
  mockApi((m, url, b) => (url.endsWith("/system/status") ? { status: 200, body } : base(m, url, b)));
}

async function panel() {
  renderApp("/system");
  return screen.findByTestId("perception-panel");
}

describe("perception words", () => {
  it("says each role in plain words", () => {
    const m = (role: "heatmaps" | "boxes" | "masks", d: boolean) => ({ id: "x", role, state: "loaded" as const, default: d });
    expect(roleText(m("heatmaps", false))).toBe("Heatmaps and where-answers");
    expect(roleText(m("boxes", true))).toBe("Boxes and counts");
    expect(roleText(m("boxes", false))).toBe("Boxes and counts (optional)");
    expect(roleText(m("masks", false))).toBe("Boxes, counts and masks (optional)");
  });
  it("loaded or not, in words", () => {
    expect(stateText({ id: "x", role: "boxes", state: "loaded", default: false }).label).toBe("Loaded");
    const idle = stateText({ id: "x", role: "boxes", state: "not_loaded", default: false });
    expect(`${idle.label} ${idle.note ?? ""}`).toBe(NOT_LOADED);
    expect(stateText({ id: "x", role: "boxes", state: "unknown", default: false }).label).toBe("Not reported");
  });
  it("shortens revisions, ages and unload times", () => {
    expect(shortRevision("ed1e4dc6b74bf3935ae099e9d5eb30fa96528454")).toBe("ed1e4dc6b74b");
    expect(shortRevision("v2")).toBe("v2");
    expect([0.4, 3.2, 125, 7200].map(ageText)).toEqual(["just now", "3 s ago", "2 min ago", "2 h ago"]);
    expect(unloadText(300)).toBe("Models unload after 5 min without a request");
    expect(unloadText(0)).toBe("Models stay loaded");
    expect(capabilityText("detector:sam3")).toBe("Detector SAM 3");
    expect(capabilityText("zoom")).toBe("Zoom on small targets");
    expect(capabilityText("something_new")).toBe("something_new");
  });
  it("works out the state of the panel, also for a server that sends no perception object", () => {
    expect(perceptionPanel(statusWith(PERCEPTION_LOADED)).kind).toBe("details");
    expect(perceptionPanel(statusWith(PERCEPTION_NOT_SET_UP)).kind).toBe("not-set-up");
    const old: SystemStatus = { ...statusWith(PERCEPTION_LOADED), perception: undefined };
    expect(perceptionPanel(old).kind).toBe("waiting");
    const none = { ...old, endpoints: old.endpoints.map((e) => (e.name === "perception" ? { ...e, configured: false } : e)) };
    expect(perceptionPanel(none).kind).toBe("not-set-up");
  });
});

describe("System page: Perception panel", () => {
  it("loaded: a row per model, the default detector marked, revisions short with the full one reachable", async () => {
    system(statusWith(PERCEPTION_LOADED));
    const section = await panel();
    expect(section).toHaveAttribute("data-kind", "details");
    expect(within(section).getByRole("heading", { name: "Perception" })).toBeInTheDocument();
    expect(within(section).getByTestId("perception-state")).toHaveTextContent("Ready");
    const table = within(section).getByRole("table");
    expect(within(table).getAllByRole("columnheader").map((c) => c.textContent)).toEqual(["Model", "Revision", "State"]);
    const tips = within(section).getByTestId("perception-model-tips");
    expect(tips).toHaveTextContent("Heatmaps and where-answers");
    expect(tips).toHaveTextContent("google/tipsv2-b14");
    expect(tips).toHaveTextContent("ed1e4dc6b74b");
    expect(tips.querySelector("code")).toHaveAttribute("title", "ed1e4dc6b74bf3935ae099e9d5eb30fa96528454");
    expect(tips).toHaveTextContent("Revision ed1e4dc6b74bf3935ae099e9d5eb30fa96528454"); // for a screen reader
    expect(tips).toHaveTextContent("Loaded");
    const owl = within(section).getByTestId("perception-model-owlv2");
    expect(owl).toHaveTextContent("Default detector");
    expect(owl).toHaveTextContent("Boxes and counts");
    const sam = within(section).getByTestId("perception-model-sam3");
    expect(sam).toHaveTextContent("Boxes, counts and masks (optional)");
    expect(sam).not.toHaveTextContent("Default detector");
    expect(within(section).getByTestId("perception-age")).toHaveTextContent("Last read 3 s ago, as of the page's last refresh");
    expect(within(section).getByTestId("perception-offers")).toHaveTextContent("Heatmaps, Zoom on small targets, Boxes and counts, Detector OWLv2, Detector SAM 3");
    expect(within(section).getByTestId("perception-offers")).toHaveTextContent("Not installed: YOLOE");
    expect(within(section).getByTestId("perception-problems")).toHaveTextContent("None reported");
    expect(section).toHaveTextContent("Without it the app still watches and answers");
    expect(within(section).queryByRole("button")).toBeNull(); // no actions
  });

  it("idle: 'Not loaded' with the same words as the endpoint row", async () => {
    system(statusWith(PERCEPTION_IDLE, { state: "ready", detail: NOT_LOADED }));
    const section = await panel();
    for (const id of ["tips", "owlv2", "sam3"]) {
      expect(within(section).getByTestId(`perception-model-${id}`)).toHaveTextContent(NOT_LOADED);
    }
    const row = screen.getByRole("row", { name: /^perception/ });
    expect(row).toHaveTextContent(NOT_LOADED);
    expect(row).not.toHaveTextContent("idle-unloaded");
  });

  it("problems are listed in the service's own words", async () => {
    system(statusWith(PERCEPTION_PROBLEM));
    const section = await panel();
    const problems = within(section).getByTestId("perception-problems");
    expect(within(problems).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "Problem: sam3: no --sam3-dir given",
      "Problem: yoloe: weights not found",
    ]);
    expect(within(section).queryByTestId("perception-model-sam3")).toBeNull();
    expect(within(section).getByTestId("perception-model-tips")).toHaveTextContent("Loaded");
    expect(within(section).getByTestId("perception-model-owlv2")).toHaveTextContent("Not loaded");
  });

  it("partial: what is known is shown and the rest says it is not reported", async () => {
    system(statusWith(PERCEPTION_SPARSE));
    const section = await panel();
    expect(section).toHaveAttribute("data-kind", "details");
    expect(within(section).getByTestId("perception-model-tips")).toHaveTextContent("Not reported");
    expect(within(section).getByTestId("perception-model-tips")).toHaveTextContent("Not reported"); // revision and state
    expect(within(section).getByTestId("perception-facts")).toHaveTextContent("Service versionNot reported by the service");
    expect(within(section).getByTestId("perception-offers")).toHaveTextContent("Not reported by the service");
  });

  it("a service that answers with its status word only: says so, no table", async () => {
    system(statusWith(PERCEPTION_STATUS_ONLY));
    const section = await panel();
    expect(section).toHaveAttribute("data-kind", "partial");
    expect(section).toHaveTextContent("sent no details about its models");
    expect(within(section).queryByRole("table")).toBeNull();
  });

  it("down, with an earlier reading: the details stay, greyed, with their age", async () => {
    system(statusWith(PERCEPTION_DOWN_EARLIER, { state: "down", detail: "perception: cannot reach the endpoint" }));
    const section = await panel();
    expect(within(section).getByTestId("perception-state")).toHaveTextContent("Unavailable");
    expect(within(section).getByTestId("perception-earlier")).toHaveTextContent("not answering");
    expect(within(section).getByTestId("perception-age")).toHaveTextContent("Last read 2 min ago, as of the page's last refresh");
    expect(within(section).getByTestId("perception-models").closest("[role=region]")).toHaveClass("opacity-70");
    expect(within(section).getByTestId("perception-model-owlv2")).toBeInTheDocument();
  });

  it("down, never read: a plain message", async () => {
    system(statusWith(PERCEPTION_DOWN_NEVER, { state: "down" }));
    const section = await panel();
    expect(section).toHaveAttribute("data-kind", "no-details");
    expect(section).toHaveTextContent("not answering, and nothing has been read from it yet");
    expect(within(section).queryByRole("table")).toBeNull();
  });

  it("warming, before the first reading", async () => {
    system(statusWith({ ...PERCEPTION_DOWN_NEVER, state: "warming" }, { state: "warming" }));
    const section = await panel();
    expect(section).toHaveAttribute("data-kind", "waiting");
    expect(within(section).getByTestId("perception-state")).toHaveTextContent("Warming up");
  });

  it("not set up: calm, with a link to the guide and no error styling", async () => {
    system(statusWith(PERCEPTION_NOT_SET_UP));
    const section = await panel();
    expect(section).toHaveAttribute("data-kind", "not-set-up");
    const box = within(section).getByTestId("perception-not-set-up");
    expect(box).toHaveTextContent("Not set up");
    expect(box).toHaveTextContent("Perception is optional");
    expect(within(box).getByRole("link", { name: "How to set it up" })).toHaveAttribute("href", expect.stringContaining("docs/perception.md"));
    expect(section.querySelector("[role=alert]")).toBeNull();
    expect(section.innerHTML).not.toMatch(/alert-fg|bg-alert/);
  });
});
