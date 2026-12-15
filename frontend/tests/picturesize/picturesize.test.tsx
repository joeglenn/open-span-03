/* Picture size: the choice beside High detail (stream settings, the camera form), its sentences, the notes,
 * the chip on the Watch header (only when not standard), and the read-only state. */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { ReadOnlyContext, READ_ONLY_REASON } from "@/components/ui/read-only";
import { PictureSizeChoice } from "@/features/picturesize/PictureSizeChoice";
import {
  DEFAULT_FRAME_SIZE,
  noteSentence,
  pictureLabel,
  pictureNotes,
  pictureOptions,
  pictureValue,
} from "@/features/picturesize/pictureSize";
import { WatchApiContext } from "@/features/watch/api-context";
import { createMockWatchApi, type MockScenario } from "@/features/watch/api/mock/mockWatchApi";
import type { WatchApi } from "@/features/watch/api/WatchApi";
import { LivePage } from "@/features/watch/LivePage";
import { StreamSettings } from "@/features/watch/StreamSettings";
import { FAKE_STATUS } from "@/stories/fixtures/fakeApi";
import { webcamRoutes } from "@/stories/fixtures/webcam-data";

import { mockApi, renderApp } from "../helpers";

const SIZE = { default: 448, limit: 1920, steps: [448, 672, 896, 1280, 1920] };
const HD = { configured: true, sleeping: false, reachable: true, model: "decision-4b-hd" };
const status = (extra: object = {}) => ({ ...FAKE_STATUS, frame_size: SIZE, ...extra });

describe("picture size: the choices", () => {
  it("offers the install default first, then each step, one plain sentence each", () => {
    const options = pictureOptions(SIZE, null);
    expect(options.map((o) => o.label)).toEqual(["Standard (448)", "672 px", "896 px", "1280 px", "1920 px"]);
    expect(options.map((o) => o.value)).toEqual([null, 672, 896, 1280, 1920]);
    for (const o of options) expect(o.sentence).toMatch(/\.$/);
    expect(options[2]?.sentence).toContain("54 % exact at 448, about 70 % at 896");
    // the model is not slower at a larger picture (idle GPU, 2026-12-11): the sentences say what is true
    for (const o of options.slice(1)) {
      expect(o.sentence).toContain("The model is not slower");
      expect(o.sentence).toContain("not measured");
      expect(o.sentence).not.toMatch(/\bSlower\b/);
    }
    expect(options[1]?.sentence).toContain("about twice the disk");
    expect(options[2]?.sentence).toContain("about three times the disk");
    expect(options[3]?.sentence).toContain("about five times the disk");
    expect(options[4]?.sentence).toContain("about eight and a half times the disk");
  });

  it("leaves out steps above the install's cap, unless the stream already has one", () => {
    const capped = { ...SIZE, limit: 896 };
    expect(pictureOptions(capped, null).map((o) => o.value)).toEqual([null, 672, 896]);
    expect(pictureOptions(capped, 1920).map((o) => o.value)).toEqual([null, 672, 896, 1920]);
  });

  it("an install whose default is 896 shows it as the standard one", () => {
    const options = pictureOptions({ default: 896, limit: 1920, steps: SIZE.steps }, null);
    expect(options.map((o) => o.label)).toEqual(["Standard (896)", "448 px", "672 px", "1280 px", "1920 px"]);
    expect(pictureValue(896, { default: 896, limit: 1920, steps: SIZE.steps })).toBeNull();
  });

  it("works before the system status has arrived", () => {
    expect(pictureOptions(undefined, null)).toHaveLength(DEFAULT_FRAME_SIZE.steps.length);
    expect(pictureValue(undefined, undefined)).toBeNull();
  });

  it("labels the Watch header only when the size is not the standard one", () => {
    expect(pictureLabel(448, 448, [])).toBeNull();
    expect(pictureLabel(undefined, 448, [])).toBeNull();
    expect(pictureLabel(896, 448, [])).toBe("Picture 896 px");
    expect(pictureLabel(896, 448, ["capped_by_operator"])).toBe("Picture 896 px (capped)");
  });

  it("says in one sentence each why a size is not what was asked, and steers to High detail", () => {
    const p = { inEffect: 1280, limit: 1920, detail: "standard" as const };
    expect(noteSentence("beyond_model_input", p)).toContain("Turn on High detail");
    expect(noteSentence("beyond_model_input", { ...p, detail: "high" })).not.toContain("Turn on High detail");
    expect(noteSentence("capped_by_operator", { inEffect: 896, limit: 896, detail: "standard" })).toContain("caps the picture size at 896 px");
    expect(noteSentence("source_smaller", { inEffect: 640, limit: 1920, detail: "standard" })).toContain("only 640 px");
    expect(pictureNotes(["other", "source_smaller"])).toEqual(["source_smaller"]);
  });
});

type ChoiceProps = Partial<Parameters<typeof PictureSizeChoice>[0]> & { wrap?: (n: ReactNode) => ReactNode };
function Choice({ wrap, ...rest }: ChoiceProps): ReactNode {
  const choice: ReactNode = <PictureSizeChoice setting={null} onChange={() => undefined} frameSize={SIZE} {...rest} />;
  return wrap ? wrap(choice) : choice;
}

describe("PictureSizeChoice", () => {
  it("shows the radios with their sentences and the one-sentence difference from High detail", () => {
    render(<Choice />);
    const group = screen.getByTestId("picture-size");
    expect(within(group).getAllByRole("radio")).toHaveLength(5);
    expect(within(group).getByRole("radio", { name: /Standard \(448\)/ })).toBeChecked();
    expect(group).toHaveTextContent("How many pixels the model is handed. High detail is separate: it sets how much of them the model can read.");
    expect(screen.getByTestId("picture-applies")).toHaveTextContent("A change applies from the next start of this stream.");
  });

  it("reports the picked step, and null for the standard one", async () => {
    const onChange = vi.fn();
    render(<Choice setting={896} onChange={onChange} />);
    expect(screen.getByRole("radio", { name: /^896 px/ })).toBeChecked();
    await userEvent.click(screen.getByRole("radio", { name: /^1280 px/ }));
    await userEvent.click(screen.getByRole("radio", { name: /Standard/ }));
    expect(onChange.mock.calls).toEqual([[1280], [null]]);
  });

  it("shows what is in effect when it is capped, when the camera is smaller, and when the model cannot use it", () => {
    render(<Choice setting={1920} inEffect={896} notes={["capped_by_operator", "beyond_model_input"]} detail="standard" frameSize={{ ...SIZE, limit: 896 }} />);
    expect(screen.getByTestId("picture-note-capped_by_operator")).toHaveTextContent("caps the picture size at 896 px, so this stream runs at 896 px");
    expect(screen.getByTestId("picture-note-beyond_model_input")).toHaveTextContent("Turn on High detail");
  });

  it("says when a change waits for the next start of a running stream", () => {
    render(<Choice setting={896} inEffect={896} runningAt={448} />);
    expect(screen.getByTestId("picture-applies")).toHaveTextContent("Running at 448 px now; 896 px starts with the next start of this stream.");
  });

  it("is turned off, with the reason, for a read-only sign-in", () => {
    render(<Choice wrap={(n) => <ReadOnlyContext value>{n}</ReadOnlyContext>} />);
    for (const r of screen.getAllByRole("radio")) expect(r).toBeDisabled();
    expect(screen.getAllByTitle(READ_ONLY_REASON).length).toBeGreaterThan(0);
  });

  it("does not disable the radios while saving (a disabled control drops focus), but ignores a second pick", async () => {
    const onChange = vi.fn();
    render(<Choice busy onChange={onChange} />);
    const radio = screen.getByRole("radio", { name: /^896 px/ });
    expect(radio).toBeEnabled();
    await userEvent.click(radio);
    expect(onChange).not.toHaveBeenCalled();
  });
});

function at(api: WatchApi, path: string, system: object = status()) {
  mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: system } : undefined));
  return render(
    <WatchApiContext value={api}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/live/:streamId?" element={<LivePage />} />
        </Routes>
      </MemoryRouter>
    </WatchApiContext>,
  );
}

async function demo(scenario: MockScenario) {
  const api = createMockWatchApi({ latencyMs: 0, renderFrames: false, scenario });
  const [stream] = await api.listStreams();
  if (!stream) throw new Error("no demo stream");
  return { api, stream };
}

describe("Watch: picture size", () => {
  it("a stream at the standard size has no chip", async () => {
    const { api, stream } = await demo("default");
    at(api, `/live/${stream.id}`);
    await screen.findByTestId("stream-settings");
    expect(screen.queryByTestId("picture-label")).toBeNull();
    expect(within(screen.getByTestId("picture-size")).getByRole("radio", { name: /Standard/ })).toBeChecked();
  });

  it("a stream at 896 shows a chip and the radio on", async () => {
    const { api, stream } = await demo("picture");
    at(api, `/live/${stream.id}`);
    expect(await screen.findByTestId("picture-label")).toHaveTextContent("Picture 896 px");
    expect(within(await screen.findByTestId("picture-size")).getByRole("radio", { name: /^896 px/ })).toBeChecked();
  });

  it("a size the model cannot use at standard detail steers to High detail", async () => {
    const { api, stream } = await demo("picture-beyond");
    at(api, `/live/${stream.id}`, status({ high_detail: HD }));
    expect(await screen.findByTestId("picture-note-beyond_model_input")).toHaveTextContent("Turn on High detail with it");
  });

  it("a size above the install's cap says it runs at the cap", async () => {
    const { api, stream } = await demo("picture-capped");
    at(api, `/live/${stream.id}`, status({ frame_size: { ...SIZE, limit: 896 } }));
    expect(await screen.findByTestId("picture-label")).toHaveTextContent("Picture 896 px (capped)");
    expect(await screen.findByTestId("picture-note-capped_by_operator")).toHaveTextContent("runs at 896 px");
  });

  it("the camera's own smaller picture is said in the settings of the run", async () => {
    const { api, stream } = await demo("picture-camera");
    at(api, `/live/${stream.id}`);
    expect(await screen.findByTestId("picture-note-source_smaller")).toHaveTextContent("only 640 px");
  });

  it("a run that has ended still says the camera's own picture was smaller", async () => {
    const { api, stream } = await demo("default");
    render(
      <WatchApiContext value={api}>
        <StreamSettings
          stream={{ ...stream, frame_max_side: 1280, frame_side_in_effect: 1280, frame_side_notes: ["beyond_model_input"] }}
          highDetail={undefined}
          frameSize={SIZE}
          status={{ state: "stopped", frame_side_in_effect: 640, frame_side_notes: ["source_smaller"] }}
          onChanged={() => undefined}
        />
      </WatchApiContext>,
    );
    expect(screen.getByTestId("picture-note-source_smaller")).toHaveTextContent("only 640 px");
    expect(screen.queryByTestId("picture-note-beyond_model_input")).toBeNull(); // 640 px is nothing to throw away
    expect(screen.getByTestId("picture-applies")).toHaveTextContent("A change applies from the next start");
  });

  it("choosing a size patches the stream, without touching High detail, and says it starts next time", async () => {
    const { api, stream } = await demo("default");
    const patches: object[] = [];
    const real = api.updateStream.bind(api);
    api.updateStream = async (id, patch) => {
      patches.push(patch);
      return real(id, patch);
    };
    at(api, `/live/${stream.id}`);
    const group = await screen.findByTestId("picture-size");
    await userEvent.click(within(group).getByRole("radio", { name: /^896 px/ }));
    await waitFor(() => {
      expect(patches).toEqual([{ frame_max_side: 896 }]);
    });
    expect(within(group).getByRole("radio", { name: /^896 px/ })).toBeChecked();
    expect(within(group).getByTestId("picture-applies")).toHaveTextContent(/next start/);
    await userEvent.click(within(group).getByRole("radio", { name: /Standard/ }));
    await waitFor(() => {
      expect(patches).toEqual([{ frame_max_side: 896 }, { frame_max_side: null }]);
    });
  });

  it("a refused change puts the choice back and says why at the choice", async () => {
    const { api, stream } = await demo("picture");
    api.updateStream = () => Promise.reject(new Error("boom"));
    at(api, `/live/${stream.id}`);
    const group = await screen.findByTestId("picture-size");
    await userEvent.click(within(group).getByRole("radio", { name: /Standard/ }));
    expect(await within(group).findByRole("alert")).toBeInTheDocument();
    expect(within(group).getByRole("radio", { name: /^896 px/ })).toBeChecked();
  });
});

describe("the camera form: picture size", () => {
  async function form() {
    renderApp("/monitors");
    await userEvent.click(await screen.findByRole("button", { name: /Add a camera/ }));
    return await screen.findByTestId("monitor-form");
  }

  it("sends frame_max_side when a size is chosen, and leaves it out for the standard one", async () => {
    const fake = webcamRoutes();
    const seen: { method: string; url: string; body: unknown }[] = [];
    mockApi((m, url, body) => {
      seen.push({ method: m, url, body });
      return url.endsWith("/system/status") ? { status: 200, body: status() } : fake(m, url, body);
    });
    const dialog = await form();
    await userEvent.type(within(dialog).getByLabelText("Name"), "Dock east");
    await userEvent.click(within(dialog).getByLabelText("Camera address or link"));
    await userEvent.paste("rtsp://cam.example/gate");
    await within(dialog).findByTestId("link-preview");
    await userEvent.click(within(dialog).getByRole("radio", { name: /^896 px/ }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Add camera" }));
    await waitFor(() => {
      expect(fake.calls.some((c) => c.method === "POST" && c.url.endsWith("/api/v1/streams"))).toBe(true);
    });
    const post = fake.calls.find((c) => c.method === "POST" && c.url.endsWith("/api/v1/streams"));
    expect(post?.body).toMatchObject({ frame_max_side: 896 });
    const patch = seen.find((c) => c.method === "PATCH" && c.url.endsWith("/monitor"));
    expect(patch?.body).toMatchObject({ frame_max_side: 896 });
  });

  it("a camera at the standard size sends no size in the create request", async () => {
    const fake = webcamRoutes();
    mockApi((m, url, body) => (url.endsWith("/system/status") ? { status: 200, body: status() } : fake(m, url, body)));
    const dialog = await form();
    await userEvent.type(within(dialog).getByLabelText("Name"), "Dock west");
    await userEvent.click(within(dialog).getByLabelText("Camera address or link"));
    await userEvent.paste("rtsp://cam.example/gate2");
    await within(dialog).findByTestId("link-preview");
    await userEvent.click(within(dialog).getByRole("button", { name: "Add camera" }));
    await waitFor(() => {
      expect(fake.calls.some((c) => c.method === "POST" && c.url.endsWith("/api/v1/streams"))).toBe(true);
    });
    expect(fake.calls.find((c) => c.method === "POST" && c.url.endsWith("/api/v1/streams"))?.body).not.toHaveProperty("frame_max_side");
  });
});
