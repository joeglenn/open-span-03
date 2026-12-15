import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { AskCard } from "@/components/ask-card/AskCard";
import { READ_ONLY_REASON } from "@/components/ui/read-only";
import { CATALOG, serveCommand, suggestionsFor, type Role } from "@/features/models/catalog";
import type { ProviderTest } from "@/features/models/types";
import { FAKE_STATUS, p5Routes } from "@/stories/fixtures/fakeApi";
import { GOOD_TEST, initialProviders, providersFake } from "@/stories/fixtures/providerData";

import { mockApi, renderApp, renderAt } from "../helpers";

const ENV_FAST = { source: "environment", configured: true, url: "http://192.0.2.5:8101", state: "ready", environment_url: "http://192.0.2.5:8101" } as const;
const ENV_DEEP = { source: "environment", configured: true, url: "http://192.0.2.5:8102", state: "down", detail: "cannot reach the endpoint", environment_url: "http://192.0.2.5:8102" } as const;

function setup(opts: { providers?: ReturnType<typeof initialProviders>; scope?: "read" | "write"; tester?: (role: string) => ProviderTest } = {}) {
  const fake = providersFake(opts.providers ?? initialProviders({ fast: ENV_FAST, deep: ENV_DEEP }), opts.tester);
  const base = p5Routes("data");
  mockApi((m, url, b) => {
    if (url.endsWith("/auth/me")) return { status: 200, body: { id: "u1", username: "admin", via: "session", ...(opts.scope ? { scope: opts.scope } : {}) } };
    return fake.route(m, url, b) ?? base(m, url, b);
  });
  return fake;
}

async function card(role: string) {
  const cards = await screen.findAllByTestId("provider-card");
  const found = cards.find((c) => c.getAttribute("data-role") === role);
  if (!found) throw new Error(`no card for ${role}`);
  return within(found);
}

describe("Settings > Models", () => {
  it("shows one card per role with what it does, its state and where the value comes from", async () => {
    setup();
    renderApp("/settings/models");
    const cards = await screen.findAllByTestId("provider-card");
    expect(cards.map((c) => c.getAttribute("data-role"))).toEqual(["fast", "deep", "embed", "fast_hd", "perception"]);
    const fast = await card("fast");
    expect(fast.getByRole("heading", { name: "Fast model" })).toBeVisible();
    expect(fast.getByTestId("state-chip")).toHaveTextContent("Ready");
    expect(fast.getByTestId("source")).toHaveTextContent("From the install's settings (environment)");
    expect(fast.getByTestId("source")).toHaveTextContent("required");
    expect(fast.getByLabelText("Address")).toHaveValue("http://192.0.2.5:8101");
    const deep = await card("deep");
    expect(deep.getByTestId("state-chip")).toHaveTextContent("Not answering");
    expect(deep.getByTestId("down-detail")).toHaveTextContent("cannot reach the endpoint");
    const embed = await card("embed");
    expect(embed.getByTestId("state-chip")).toHaveTextContent("Not set up");
    expect(embed.getByTestId("embedder-warning")).toHaveTextContent("Nothing is deleted");
  });

  it("says in one place that llama.cpp is the supported provider and the others are not", async () => {
    setup();
    renderApp("/settings/models");
    const note = await screen.findByTestId("support-note");
    expect(note).toHaveTextContent("llama-server");
    expect(note).toHaveTextContent("untested and unsupported");
    expect(note).toHaveTextContent("does not download or start models");
  });

  it("Settings has the two pages as tabs", async () => {
    setup();
    renderApp("/settings");
    const tabs = await screen.findByRole("navigation", { name: "Settings sections" });
    expect(within(tabs).getByRole("link", { name: "Models" })).toHaveAttribute("href", "/settings/models");
    expect(within(tabs).getByRole("link", { name: "General" })).toHaveAttribute("aria-current", "page");
  });

  it("Test shows each check, the failure code with its one sentence, and listed models fill the model name", async () => {
    const failing: ProviderTest = {
      ...GOOD_TEST,
      role: "deep",
      ok: false,
      code: "key_needed",
      advice: "The server asks for a key: paste the key (API key) it was started with.",
      models: ["gpt-x", "other"],
      checks: [{ id: "reach", status: "fail", text: "The server answered HTTP 401." }],
    };
    setup({ tester: (role) => (role === "deep" ? failing : GOOD_TEST) });
    renderApp("/settings/models");
    const deep = await card("deep");
    await userEvent.click(deep.getByRole("button", { name: "Test" }));
    const result = await deep.findByTestId("test-result");
    expect(result).toHaveAttribute("data-ok", "false");
    expect(within(result).getByTestId("test-failure")).toHaveTextContent("key_needed");
    expect(within(result).getByTestId("test-failure")).toHaveTextContent("paste the key");
    expect(within(result).getAllByTestId("check-row")).toHaveLength(1);
    await userEvent.click(within(result).getByRole("button", { name: "gpt-x" }));
    expect(deep.getByLabelText("Model name (optional)")).toHaveValue("gpt-x");
  });

  it("a good test says so, names the kind of server and the readout route", async () => {
    setup();
    renderApp("/settings/models");
    const fast = await card("fast");
    await userEvent.click(fast.getByRole("button", { name: "Test" }));
    const result = await fast.findByTestId("test-result");
    expect(result).toHaveAttribute("data-ok", "true");
    expect(within(result).getByTestId("test-kind")).toHaveTextContent("llama.cpp");
    expect(within(result).getByTestId("test-kind")).toHaveTextContent("logit-bias");
    expect(within(result).getAllByTestId("check-row").length).toBeGreaterThan(3);
  });

  it("the embedding test says what changing the model means for memory", async () => {
    setup({
      tester: (role) =>
        role === "embed"
          ? { ...GOOD_TEST, role: "embed", embed_dim: 1024, checks: [{ id: "embedding", status: "pass", text: "It returns vectors of 1024 numbers." }], embedder_change: { changes: true, current_model: null, current_dim: null, note: "No embedding model is in use now, so memory is searched by text only." } }
          : GOOD_TEST,
    });
    renderApp("/settings/models");
    const embed = await card("embed");
    await userEvent.type(embed.getByLabelText("Address"), "http://192.0.2.5:8104");
    await userEvent.click(embed.getByRole("button", { name: "Test" }));
    expect(await embed.findByTestId("embedder-change")).toHaveTextContent("searched by text only");
  });

  it("shows the server's warning when a host name could not be looked up (it is saved anyway)", async () => {
    setup();
    renderApp("/settings/models");
    const embed = await card("embed");
    await userEvent.type(embed.getByLabelText("Address"), "http://not-yet.home.test:8104");
    await userEvent.click(embed.getByRole("button", { name: "Save" }));
    expect(await embed.findByTestId("saved-note")).toHaveTextContent("in use now");
    expect(embed.getByTestId("address-warning")).toHaveTextContent("saved anyway");
  });

  it("saves an address, applies it, clears the key box and never shows the key", async () => {
    const fake = setup();
    renderApp("/settings/models");
    const embed = await card("embed");
    await userEvent.type(embed.getByLabelText("Address"), "http://192.0.2.5:8104");
    await userEvent.type(embed.getByLabelText("Key (optional)"), "sk-secret-value");
    await userEvent.click(embed.getByRole("button", { name: "Save" }));
    expect(await embed.findByTestId("saved-note")).toHaveTextContent("in use now");
    const put = fake.calls.find((c) => c.method === "PUT");
    expect(put?.body).toMatchObject({ url: "http://192.0.2.5:8104", key: "sk-secret-value" });
    await waitFor(() => {
      expect(embed.getByTestId("source")).toHaveTextContent("Saved here");
    });
    expect(embed.getByLabelText("Key (optional)")).toHaveValue("");
    expect(embed.getByLabelText("Key (optional)")).toHaveAttribute("placeholder", expect.stringContaining("saved"));
    expect(document.body.textContent).not.toContain("sk-secret-value");
  });

  it("a second save without touching the key does not send one", async () => {
    const fake = setup({ providers: initialProviders({ fast: ENV_FAST, deep: { source: "saved", configured: true, url: "http://192.0.2.6:1", has_key: true, state: "ready" } }) });
    renderApp("/settings/models");
    const deep = await card("deep");
    await userEvent.type(deep.getByLabelText("Model name (optional)"), "m2");
    await userEvent.click(deep.getByRole("button", { name: "Save" }));
    await deep.findByTestId("saved-note");
    const put = fake.calls.filter((c) => c.method === "PUT").at(-1);
    expect(put?.body).not.toHaveProperty("key");
    expect(put?.body).toMatchObject({ url: "http://192.0.2.6:1", model: "m2" });
  });

  it("removing the saved key sends an empty key", async () => {
    const fake = setup({ providers: initialProviders({ fast: ENV_FAST, deep: { source: "saved", configured: true, url: "http://192.0.2.6:1", has_key: true, state: "ready" } }) });
    renderApp("/settings/models");
    const deep = await card("deep");
    await userEvent.click(deep.getByRole("checkbox", { name: "Remove the saved key" }));
    await userEvent.click(deep.getByRole("button", { name: "Save" }));
    await deep.findByTestId("saved-note");
    expect(fake.calls.filter((c) => c.method === "PUT").at(-1)?.body).toMatchObject({ key: "" });
  });

  it("an address the server refuses is shown with its reason and focus comes back to the form", async () => {
    setup();
    renderApp("/settings/models");
    const embed = await card("embed");
    const address = embed.getByLabelText("Address");
    await userEvent.type(address, "http://169.254.169.254/latest");
    await userEvent.click(embed.getByRole("button", { name: "Save" }));
    const alert = await embed.findByRole("alert");
    expect(alert).toHaveTextContent("link-local");
    await waitFor(() => {
      expect(address).toHaveFocus();
    });
    expect(embed.getByTestId("state-chip")).toHaveTextContent("Not set up");
  });

  it("reset to environment, remove and switch off appear only where they mean something", async () => {
    const fake = setup({
      providers: initialProviders({
        fast: { ...ENV_FAST, source: "saved", url: "http://192.0.2.9:9" },
        deep: ENV_DEEP,
        embed: { source: "saved", configured: true, url: "http://192.0.2.7:7", state: "ready" },
      }),
    });
    renderApp("/settings/models");
    const fast = await card("fast");
    expect(fast.getByRole("button", { name: "Reset to environment" })).toBeVisible();
    expect(fast.queryByRole("button", { name: "Switch off" })).toBeNull(); // the fast model is required
    const deep = await card("deep");
    expect(deep.getByRole("button", { name: "Switch off" })).toBeVisible();
    expect(deep.queryByRole("button", { name: "Reset to environment" })).toBeNull();
    const embed = await card("embed");
    expect(embed.getByRole("button", { name: "Remove" })).toBeVisible();
    await userEvent.click(fast.getByRole("button", { name: "Reset to environment" }));
    await waitFor(() => {
      expect(fast.getByLabelText("Address")).toHaveValue("http://192.0.2.5:8101");
    });
    expect(fake.calls.some((c) => c.method === "DELETE" && c.path.endsWith("/fast"))).toBe(true);
    await userEvent.click(deep.getByRole("button", { name: "Switch off" }));
    await waitFor(() => {
      expect(deep.getByTestId("state-chip")).toHaveTextContent("Switched off");
    });
  });

  it("a read-only sign-in sees the page without keys and cannot change anything", async () => {
    setup({ scope: "read", providers: initialProviders({ fast: { ...ENV_FAST, has_key: true }, deep: ENV_DEEP }) });
    renderApp("/settings/models");
    const fast = await card("fast");
    expect(fast.getByLabelText("Address")).toBeDisabled();
    expect(fast.getByLabelText("Key (optional)")).toBeDisabled();
    expect(fast.getByText("Keys are never shown.")).toBeVisible();
    for (const name of ["Test", "Save"]) {
      const b = fast.getByRole("button", { name });
      expect(b).toBeDisabled();
      expect(b).toHaveAttribute("title", READ_ONLY_REASON);
    }
    expect(fast.queryByRole("checkbox", { name: "Remove the saved key" })).toBeNull();
    expect(document.body.textContent).not.toContain("sk-");
  });

  it("each suggestion shows its facts, where it was measured, and the command as text to copy", async () => {
    setup();
    renderApp("/settings/models");
    const fast = await card("fast");
    const items = fast.getAllByTestId("suggestion");
    expect(items.length).toBe(suggestionsFor("fast").length);
    const firstItem = items[0];
    if (!firstItem) throw new Error("no suggestion");
    const first = within(firstItem);
    expect(first.getByRole("heading", { name: "Decision-4B" })).toBeVisible();
    expect(first.getByText("Q4_K_M")).toBeVisible();
    expect(first.getByRole("link", { name: /Model page/ })).toHaveAttribute("href", "https://huggingface.co/evalengine/decision-4b-gguf");
    expect(first.getByTestId("measured")).toHaveTextContent("2.63/s with 1 ask");
    expect(first.getByTestId("measured")).toHaveTextContent("Measured on: AMD Strix Halo");
    const command = first.getByTestId("serve-command");
    expect(command).toHaveTextContent("llama-server");
    expect(command).toHaveTextContent("--alias decision-4b");
    expect(command).toHaveTextContent("--image-min-tokens 256");
    const perception = await card("perception");
    expect(perception.queryAllByTestId("suggestion")).toHaveLength(0);
    expect(within(perception.getByTestId("suggestions")).getByText(/docs\/perception\.md/)).toBeVisible();
  });
});

describe("the catalog", () => {
  it("has data for every role; a figure always names the hardware it was measured on", () => {
    const roles: Role[] = ["fast", "deep", "embed", "fast_hd", "perception"];
    for (const r of roles) expect(CATALOG.suggestions[r]).toBeDefined();
    for (const s of roles.flatMap((r) => suggestionsFor(r))) {
      expect(s.pageUrl).toMatch(/^https:\/\/huggingface\.co\//);
      expect(s.licence).not.toBe("");
      expect(s.serve.args).toContain("--alias");
      if (s.measured.speed?.readings) expect(s.measured.speed.hardware.length).toBeGreaterThan(20);
      if (s.measured.accuracy) expect(s.measured.accuracy.hardware.length).toBeGreaterThan(20);
    }
  });

  it("the fast models carry the image-token flags the figures were measured with", () => {
    for (const s of suggestionsFor("fast")) {
      expect(s.serve.args).toContain("--image-min-tokens");
      expect(s.serve.args[s.serve.args.indexOf("--image-min-tokens") + 1]).toBe(String(s.imageTokens));
    }
  });

  it("serveCommand puts each flag with its value on one line", () => {
    expect(serveCommand(["-m", "a.gguf", "--jinja", "--port", "8101"])).toBe("llama-server \\\n  -m a.gguf \\\n  --jinja \\\n  --port 8101");
  });
});

describe("no model yet", () => {
  function noFast() {
    const base = p5Routes("empty");
    const fake = providersFake(initialProviders());
    mockApi((m, url, b) => {
      if (url.endsWith("/system/status")) {
        return { status: 200, body: { ...FAKE_STATUS, endpoints: FAKE_STATUS.endpoints.map((e) => (e.name === "fast" ? { ...e, configured: false, state: "unknown" } : e)) } };
      }
      return fake.route(m, url, b) ?? base(m, url, b);
    });
  }

  it("a calm banner leads to Settings > Models, and the Monitors empty state does too", async () => {
    noFast();
    renderApp("/monitors");
    const banner = await screen.findByTestId("no-model");
    expect(banner).toHaveTextContent("No model is connected yet");
    expect(within(banner).getByRole("link", { name: "Set up a model" })).toHaveAttribute("href", "/settings/models");
    const empty = await screen.findByTestId("onboarding-empty");
    expect(within(empty).getByRole("link", { name: /Set up a model first/ })).toHaveAttribute("href", "/settings/models");
    expect(screen.queryByText("Inference is unavailable")).toBeNull();
  });

  it("the banner is not on the Models page itself and not when a fast model is set", async () => {
    noFast();
    renderApp("/settings/models");
    await screen.findAllByTestId("provider-card");
    expect(screen.queryByTestId("no-model")).toBeNull();
  });

  it("with a fast model there is no banner", async () => {
    mockApi(p5Routes("data"));
    renderApp("/monitors");
    await screen.findAllByTestId("monitor-row");
    expect(screen.queryByTestId("no-model")).toBeNull();
  });
});

describe("asks without a perception service", () => {
  const props = {
    question: "Where is the dog?",
    index: 1,
    answer: null,
    sparkline: [],
    rate: 0,
    target: "dog",
    enabled: true,
    onToggle: () => undefined,
    onEdit: () => undefined,
    onDelete: () => undefined,
  };
  it("say 'locates' only when there is one", () => {
    const { unmount } = renderAt(<AskCard {...props} />, "/");
    expect(screen.getByTestId("ask-locates")).toHaveTextContent("dog");
    expect(screen.queryByTestId("ask-cannot-locate")).toBeNull();
    unmount();
    renderAt(<AskCard {...props} canLocate={false} />, "/");
    expect(screen.getByTestId("ask-cannot-locate")).toHaveTextContent("No boxes for “dog”: no perception service is set up");
    expect(screen.queryByText("locates")).toBeNull();
  });
});
