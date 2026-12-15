import type { Provider, ProviderTest } from "@/features/models/types";

/**
 * A stateful stand-in for /api/v1/providers that refuses what the real server refuses (a
 * non-http address, a link-local address, a user name in the address, a bad model name, no
 * address for the fast model) and never returns a key. Tests, stories and the mock e2e use it.
 */
export type FakeReply = { status: number; body?: unknown };

const PROBLEM = (status: number, code: string, title: string, detail?: string): FakeReply => ({
  status,
  body: { type: `urn:openspan03:problem:${code}`, title, status, code, ...(detail ? { detail } : {}) },
});

export const ROLE_ORDER = ["fast", "deep", "embed", "fast_hd", "perception"] as const;

export function initialProviders(over: Partial<Record<(typeof ROLE_ORDER)[number], Partial<Provider>>> = {}): Provider[] {
  return ROLE_ORDER.map((role) => ({
    role,
    required: role === "fast",
    source: "none",
    configured: false,
    url: null,
    has_key: false,
    model: null,
    reported_model: null,
    state: "unknown",
    detail: null,
    environment_url: null,
    ...over[role],
  }));
}

export function checkUrl(raw: string): FakeReply | null {
  let u: URL;
  try {
    u = new URL(raw);
  } catch {
    return PROBLEM(422, "url.rejected", "URL not allowed", "the URL must look like scheme://host/...");
  }
  if (u.protocol !== "http:" && u.protocol !== "https:") return PROBLEM(422, "url.rejected", "URL not allowed", "only http, https URLs are allowed");
  if (u.username || u.password) return PROBLEM(422, "request.invalid", "Invalid request", "the address must not contain a user name or password: use the key field");
  if (u.hostname.startsWith("169.254.")) return PROBLEM(422, "url.rejected", "URL not allowed", `${u.hostname} is a link-local address (where cloud metadata services live)`);
  return null;
}

export const GOOD_TEST: ProviderTest = {
  role: "fast",
  ok: true,
  code: null,
  advice: null,
  server_kind: "llama_cpp",
  models: ["decision-4b"],
  model_used: "decision-4b",
  readout_route: "logit-bias",
  embed_dim: null,
  detectors: [],
  heatmaps: null,
  checks: [
    { id: "reach", status: "pass", text: "The server answers." },
    { id: "kind", status: "pass", text: "This is llama.cpp's llama-server (the supported provider)." },
    { id: "picture", status: "pass", text: "The server accepted a picture." },
    { id: "probabilities", status: "pass", text: "It returns first-token probabilities; decisions will read them with the llama.cpp route (logit bias)." },
    { id: "thinking", status: "pass", text: "Thinking is off." },
  ],
};

export function providersFake(
  start: Provider[] = initialProviders(),
  tester: (role: string, body: { url?: string; key?: string; model?: string | null }) => ProviderTest = (role) => ({ ...GOOD_TEST, role: role as ProviderTest["role"] }),
) {
  const rows = new Map(start.map((p) => [p.role, p]));
  const calls: { method: string; path: string; body: unknown }[] = [];
  const route = (method: string, url: string, body: unknown): FakeReply | undefined => {
    const path = url.replace(/^https?:\/\/[^/]+/, "").split("?")[0] ?? "";
    const m = /^\/api\/v1\/providers(?:\/([a-z_]+)(\/test)?)?$/.exec(path);
    if (!m) return undefined;
    calls.push({ method, path, body });
    const role = m[1];
    if (!role) return method === "GET" ? { status: 200, body: { providers: [...rows.values()] } } : undefined;
    const row = rows.get(role as Provider["role"]);
    if (!row) return PROBLEM(404, "resource.not_found", "Not found");
    const b = (body ?? {}) as { url?: string | null; key?: string | null; model?: string | null };
    if (m[2]) {
      if (b.url) {
        const bad = checkUrl(b.url);
        if (bad) return bad;
      }
      return { status: 200, body: tester(role, { ...(b.url ? { url: b.url } : {}), ...(b.key ? { key: b.key } : {}), model: b.model ?? null }) };
    }
    if (method === "PUT") {
      if (b.url === null && role === "fast") return PROBLEM(422, "request.invalid", "Invalid request", "the fast model is required: give an address, or reset to the environment");
      if (b.url) {
        const bad = checkUrl(b.url);
        if (bad) return bad;
      }
      if (b.model && !/^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$/.test(b.model)) return PROBLEM(422, "request.invalid", "Invalid request", "the model name may use letters, digits and . _ : / @ + -");
      const same = row.url === b.url?.replace(/\/+$/, "");
      const key = "key" in b ? (b.key ? true : false) : same && row.has_key;
      const next: Provider = {
        ...row,
        source: "saved",
        configured: b.url !== null && b.url !== undefined,
        url: b.url ? b.url.replace(/\/+$/, "") : null,
        has_key: b.url ? key : false,
        model: b.url ? (b.model ?? null) : null,
        state: b.url ? "ready" : "unknown",
      };
      rows.set(row.role, next);
      // the server resolves a host name when it saves; a name it cannot look up is saved with a warning
      const unresolved = b.url && /^https?:\/\/not-yet\./.test(b.url);
      const warning = unresolved ? { address_warning: "The name could not be looked up just now, so the address could not be checked. It is saved anyway (the server may be down); the test call looks the name up again." } : {};
      return { status: 200, body: { ...next, ...warning } };
    }
    if (method === "DELETE") {
      const env = row.environment_url;
      const next: Provider = { ...row, source: env ? "environment" : "none", configured: Boolean(env), url: env, has_key: false, model: null, state: env ? "ready" : "unknown" };
      rows.set(row.role, next);
      return { status: 200, body: next };
    }
    return undefined;
  };
  return { route, calls, rows };
}
