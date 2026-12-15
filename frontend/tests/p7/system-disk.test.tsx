import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { diskView, earlierPassLine, emergencyLine, formatBytes, vectorsView } from "@/features/system/storage";
import { FAKE_STATUS, p5Routes } from "@/stories/fixtures/fakeApi";
import {
  STORAGE_FULL,
  STORAGE_LOW,
  STORAGE_OK,
  STORAGE_OTHER_DATA,
  STORAGE_RECENT_FLOOR,
  VECTORS_IDLE,
  VECTORS_OFF,
  VECTORS_WAITING,
  VECTORS_WORKING,
} from "@/stories/fixtures/storage-data";

import { mockApi, renderApp } from "../helpers";

function system(extra: object) {
  const base = p5Routes("data");
  mockApi((m, url, b) => (url.endsWith("/system/status") ? { status: 200, body: { ...FAKE_STATUS, ...extra } } : base(m, url, b)));
}

describe("storage units", () => {
  it("formats bytes", () => {
    expect(formatBytes(null)).toBe("unknown");
    expect(formatBytes(1500)).toBe("1.5 KB");
    expect(formatBytes(180e9)).toBe("180 GB");
    expect(formatBytes(0)).toBe("0 B");
  });
  it("only a full disk is red; low is a warning; ok is calm", () => {
    expect(diskView(STORAGE_OK).tone).toBe("ok");
    expect(diskView(STORAGE_LOW).tone).toBe("warn");
    expect(diskView(STORAGE_FULL).tone).toBe("down");
    expect(diskView({ ...STORAGE_OK, level: "unknown" }).tone).toBe("idle");
  });
  it("says the emergency cleanup in words", () => {
    expect(emergencyLine(STORAGE_OK)).toBe("The emergency cleanup has not had to run.");
    expect(emergencyLine({ ...STORAGE_OK, emergency: { ...STORAGE_OK.emergency, enabled: false } })).toContain("switched off");
    expect(emergencyLine(STORAGE_RECENT_FLOOR)).toContain("ran 2 times");
  });
  it("names the last pass as history with its time, never 'Last time'", () => {
    const line = earlierPassLine(STORAGE_RECENT_FLOOR);
    expect(line).toMatch(/^Earlier pass \(.*2026.*\): deleted 20000 frames/);
    expect(line).not.toMatch(/last time/i);
    expect(earlierPassLine(STORAGE_OK)).toBeNull();
  });
  it("explains the vectors states, including notes waiting after a model change", () => {
    expect(vectorsView(VECTORS_IDLE).line).toBeNull();
    expect(vectorsView(VECTORS_WORKING).line).toContain("300 of them since the embedding model changed");
    expect(vectorsView(VECTORS_WAITING).tone).toBe("warn");
    expect(vectorsView(VECTORS_OFF).label).toBe("Off");
  });
});

describe("System page: Disk and Memory", () => {
  it("ok: calm, with the free space and no note", async () => {
    system({ storage: STORAGE_OK, memory_vectors: VECTORS_IDLE });
    renderApp("/system");
    const disk = await screen.findByTestId("disk-section");
    expect(disk).toHaveAttribute("data-level", "ok");
    expect(within(disk).getByTestId("disk-state")).toHaveTextContent("Enough space");
    expect(within(disk).getByTestId("disk-sentence")).toHaveTextContent("180 GB free (36 %)");
    expect(within(disk).queryByTestId("disk-note")).toBeNull();
    expect(screen.getByTestId("vectors-line")).toHaveTextContent("Every note has a vector.");
  });

  it("low: a warning with what to do, before it is full", async () => {
    system({ storage: STORAGE_LOW });
    renderApp("/system");
    const disk = await screen.findByTestId("disk-section");
    expect(within(disk).getByTestId("disk-state")).toHaveTextContent("Getting low");
    expect(within(disk).getByTestId("disk-sentence")).toHaveTextContent("Free some space now");
  });

  it("full: says frames are not kept", async () => {
    system({ storage: STORAGE_FULL });
    renderApp("/system");
    const disk = await screen.findByTestId("disk-section");
    expect(within(disk).getByTestId("disk-state")).toHaveTextContent("Full");
    expect(disk).toHaveTextContent("412 frames were not kept");
  });

  it.each([
    [STORAGE_OTHER_DATA, "disk_full_other_data", "Something else fills this disk", "freeing them would not help"],
    [STORAGE_RECENT_FLOOR, "disk_recent_floor", "The newest frames are being kept", "lower the floor"],
  ])("the note's own sentence is shown (%#)", async (storage, code, title, text) => {
    system({ storage });
    renderApp("/system");
    const note = await screen.findByTestId("disk-note");
    expect(note).toHaveAttribute("data-code", code);
    expect(note).toHaveTextContent(title);
    expect(note).toHaveTextContent(text);
  });

  it("a note that says nothing was deleted does not sit beside a 'Last time: deleted' line", async () => {
    system({ storage: STORAGE_RECENT_FLOOR });
    renderApp("/system");
    const disk = await screen.findByTestId("disk-section");
    expect(within(disk).getByTestId("disk-note")).toHaveTextContent("nothing was deleted");
    const earlier = within(disk).getByTestId("disk-earlier-pass");
    expect(earlier).toHaveTextContent(/^Earlier pass \(/);
    expect(earlier).toHaveTextContent("deleted 20000 frames");
    expect(disk).not.toHaveTextContent(/last time/i);
  });

  it("a disk that needs attention comes first on the page; an ok disk comes after the endpoints", async () => {
    system({ storage: STORAGE_LOW });
    const { unmount } = renderApp("/system");
    const low = await screen.findByTestId("disk-section");
    const endpoints = screen.getByRole("heading", { name: "Inference endpoints" });
    expect(low.compareDocumentPosition(endpoints) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    unmount();
    system({ storage: STORAGE_OK });
    renderApp("/system");
    const ok = await screen.findByTestId("disk-section");
    expect(screen.getByRole("heading", { name: "Inference endpoints" }).compareDocumentPosition(ok) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("the endpoint table scrolls sideways on a phone and can be reached by keyboard", async () => {
    system({ storage: STORAGE_OK });
    renderApp("/system");
    const region = await screen.findByRole("region", { name: "Inference endpoints table" });
    expect(region).toHaveAttribute("tabindex", "0");
    expect(region.className).toContain("overflow-x-auto");
  });

  it("no storage block (no disk frame store): no Disk section", async () => {
    system({ memory_vectors: VECTORS_WAITING });
    renderApp("/system");
    expect(await screen.findByTestId("memory-vectors")).toHaveTextContent("Waiting for the embedding model");
    expect(screen.queryByTestId("disk-section")).toBeNull();
  });
});
