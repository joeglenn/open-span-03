/*
 * Library form: when creating the stream fails after the file went up, the next try reuses
 * the upload (a 2 GiB file is not sent twice) and the form offers to discard it
 * (finding 6 of the second review).
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { LibraryPage } from "@/features/library/LibraryPage";
import { WatchApiContext } from "@/features/watch/api-context";
import { createMockWatchApi } from "@/features/watch/api/mock/mockWatchApi";
import type { WatchApi } from "@/features/watch/api/WatchApi";
import { ApiError } from "@/lib/api/client";

function setup(createStream: WatchApi["createStream"]) {
  const mock = createMockWatchApi({ latencyMs: 0, renderFrames: false, scenario: "empty" });
  const upload = vi.fn(mock.upload);
  const discardUpload = vi.fn<WatchApi["discardUpload"]>(() => Promise.resolve());
  const api: WatchApi = { ...mock, upload, createStream: vi.fn(createStream), discardUpload };
  render(
    <WatchApiContext value={api}>
      <MemoryRouter initialEntries={["/library"]}>
        <LibraryPage />
      </MemoryRouter>
    </WatchApiContext>,
  );
  return { api, upload, discardUpload };
}

const unavailable = () =>
  new ApiError({ status: 503, code: "service.unavailable", title: "The database is busy", detail: "Try again in a moment." });

const stream = (name: string) => ({ id: "s9", name, kind: "file" as const, cadence_preset: "balanced" as const, retention_days: null, schedule: null, created_at: "" });

function choose(name: string) {
  fireEvent.change(screen.getByLabelText("Video file"), { target: { files: [new File(["x"], name, { type: "video/mp4" })] } });
}

describe("Library: a failed create after the upload", () => {
  it("tries again with the same upload instead of sending the file again", async () => {
    let calls = 0;
    const { api, upload } = setup((body) => {
      calls += 1;
      if (calls === 1) return Promise.reject(unavailable());
      return Promise.resolve(stream(body.name));
    });
    choose("dock camera.mp4");
    fireEvent.click(screen.getByRole("button", { name: "Upload and watch" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The database is busy");
    expect(screen.getByText(/dock camera\.mp4 is uploaded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Upload and watch" })).toBeEnabled();

    fireEvent.click(screen.getByRole("button", { name: "Upload and watch" }));
    await waitFor(() => {
      expect(api.createStream).toHaveBeenCalledTimes(2);
    });
    expect(upload).toHaveBeenCalledTimes(1);
    const bodies = vi.mocked(api.createStream).mock.calls.map((c) => c[0].upload_id);
    expect(bodies[0]).toBeTruthy();
    expect(bodies[1]).toBe(bodies[0]);
  });

  it("offers to discard the upload and sends the file again afterwards", async () => {
    const { api, upload, discardUpload } = setup(() => Promise.reject(unavailable()));
    choose("dock camera.mp4");
    fireEvent.click(screen.getByRole("button", { name: "Upload and watch" }));
    await screen.findByRole("alert");
    const id = vi.mocked(api.createStream).mock.calls[0]?.[0].upload_id;

    fireEvent.click(screen.getByRole("button", { name: "Discard the upload" }));
    await waitFor(() => {
      expect(discardUpload).toHaveBeenCalledWith(id);
    });
    await waitFor(() => {
      expect(screen.queryByText(/is uploaded/)).toBeNull();
    });

    fireEvent.click(screen.getByRole("button", { name: "Upload and watch" }));
    await waitFor(() => {
      expect(upload).toHaveBeenCalledTimes(2);
    });
  });

  it("discards the old upload when another file is chosen", async () => {
    const { upload, discardUpload } = setup(() => Promise.reject(unavailable()));
    choose("dock camera.mp4");
    fireEvent.click(screen.getByRole("button", { name: "Upload and watch" }));
    await screen.findByRole("alert");
    choose("lobby.mp4");
    await waitFor(() => {
      expect(discardUpload).toHaveBeenCalledTimes(1);
    });
    expect(screen.queryByText(/is uploaded/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Upload and watch" }));
    await waitFor(() => {
      expect(upload).toHaveBeenCalledTimes(2);
    });
  });

  it("sends the file again when the server no longer has the upload", async () => {
    let calls = 0;
    const { api, upload } = setup((body) => {
      calls += 1;
      if (calls === 1) return Promise.reject(unavailable());
      if (calls === 2) return Promise.reject(new ApiError({ status: 404, code: "resource.not_found", title: "Not found" }));
      return Promise.resolve(stream(body.name));
    });
    choose("dock camera.mp4");
    fireEvent.click(screen.getByRole("button", { name: "Upload and watch" }));
    await screen.findByRole("alert");
    fireEvent.click(screen.getByRole("button", { name: "Upload and watch" }));
    await waitFor(() => {
      expect(api.createStream).toHaveBeenCalledTimes(3);
    });
    expect(upload).toHaveBeenCalledTimes(2);
  });
});
