import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { validateSetup } from "@/features/auth/setup-validation";

import { ME, mockApi, problem, renderApp, STATUS } from "./helpers";

const SIGNED_OUT = { status: 401, body: problem(401, "auth.required", "Sign in") };
// Signed in, every other GET gets the system status; Live lists the streams (none here).
const SIGNED_IN_REST = (url: string) =>
  url.endsWith("/api/v1/streams") || url.endsWith("/api/v1/monitors")
    ? { status: 200, body: [] }
    : url.includes("/api/v1/events")
      ? { status: 200, body: { items: [], next_cursor: null } }
      : { status: 200, body: STATUS };

describe("session guard", () => {
  it("sends a visitor without a session to the login page", async () => {
    mockApi(() => SIGNED_OUT);
    renderApp("/live");
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
  });

  it("shows the shell with a session", async () => {
    mockApi((_m, url) => (url.endsWith("/auth/me") ? { status: 200, body: ME } : SIGNED_IN_REST(url)));
    renderApp("/live");
    expect(await screen.findByRole("heading", { name: "Live", level: 1 })).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: "Main" });
    for (const label of ["Overview", "Live", "Monitors", "Library", "Templates", "Memory", "Events", "System"]) {
      expect(within(nav).getByRole("link", { name: label })).toBeInTheDocument();
    }
    expect(within(nav).getByRole("link", { name: "Live" })).toHaveAttribute("aria-current", "page");
    expect(await screen.findByText("Inference ready")).toBeInTheDocument();
  });

  it("opens the setup page by itself on first run", async () => {
    mockApi((_m, url) =>
      url.endsWith("/auth/status") ? { status: 200, body: { setup_required: true } } : SIGNED_OUT,
    );
    renderApp("/live");
    expect(await screen.findByRole("heading", { name: "Set up Open-Span-03" })).toBeInTheDocument();
  });

  it("stays on the login page once setup is done", async () => {
    mockApi((_m, url) =>
      url.endsWith("/auth/status") ? { status: 200, body: { setup_required: false } } : SIGNED_OUT,
    );
    renderApp("/live");
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Set up Open-Span-03" })).not.toBeInTheDocument();
  });

  it("offers a retry when the server cannot be reached", async () => {
    mockApi(() => ({ status: 503, body: problem(503, "inference.unavailable", "Unavailable") }));
    renderApp("/live");
    expect(await screen.findByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});

describe("login", () => {
  it("signs in and lands on the Overview", async () => {
    let signedIn = false;
    mockApi((method, url) => {
      if (url.endsWith("/auth/login") && method === "POST") {
        signedIn = true;
        return { status: 200, body: ME };
      }
      if (url.endsWith("/auth/me")) return signedIn ? { status: 200, body: ME } : SIGNED_OUT;
      return SIGNED_IN_REST(url);
    });
    renderApp("/login");
    await userEvent.type(await screen.findByLabelText("Password"), "a long enough password");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("heading", { name: "Overview", level: 1 })).toBeInTheDocument();
  });

  it("keeps a quick sign-in when the first session check answers 401 after it", async () => {
    // Seen as a flaky e2e (Firefox, 320 px): the form is usable while the page's first GET /auth/me
    // is still on its way (a slow link, a busy server, a password manager that fills at once). That
    // check answers "signed out" after the sign-in has finished and must not undo it.
    let releaseMe: () => void = () => undefined;
    const held = new Promise<void>((resolve) => {
      releaseMe = resolve;
    });
    let signedIn = false;
    const reply = (status: number, body: unknown) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": status >= 400 ? "application/problem+json" : "application/json" },
      });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
        if (url.endsWith("/auth/login") && init?.method === "POST") {
          signedIn = true;
          return reply(200, ME);
        }
        if (url.endsWith("/auth/me")) {
          const was = signedIn; // what the server knew when the check arrived
          await held;
          return was ? reply(200, ME) : reply(401, problem(401, "auth.required", "Sign in"));
        }
        if (url.endsWith("/auth/status")) return reply(200, { setup_required: false });
        return reply(200, SIGNED_IN_REST(url).body);
      }),
    );
    renderApp("/login");
    await userEvent.type(await screen.findByLabelText("Password"), "a long enough password");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("heading", { name: "Overview", level: 1 })).toBeInTheDocument();
    releaseMe(); // the first check now answers 401
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(screen.getByRole("heading", { name: "Overview", level: 1 })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Sign in" })).not.toBeInTheDocument();
  });

  it("asks for the password instead of sending an empty form", async () => {
    const fetchMock = mockApi(() => SIGNED_OUT);
    renderApp("/login");
    await userEvent.click(await screen.findByRole("button", { name: "Sign in" }));
    expect(screen.getByLabelText("Password")).toHaveAccessibleDescription("Enter your password.");
    expect(fetchMock.mock.calls.filter(([u]) => (u as string).endsWith("/auth/login"))).toHaveLength(0);
  });

  it("explains wrong credentials", async () => {
    mockApi((_m, url) =>
      url.endsWith("/auth/login")
        ? { status: 401, body: problem(401, "auth.invalid_credentials", "Wrong credentials") }
        : SIGNED_OUT,
    );
    renderApp("/login");
    await userEvent.type(await screen.findByLabelText("Password"), "nope");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong username or password");
  });

  it("counts down a rate limit and blocks the button", async () => {
    mockApi((_m, url) =>
      url.endsWith("/auth/login")
        ? {
            status: 429,
            body: problem(429, "auth.rate_limited", "Too many attempts"),
            headers: { "Retry-After": "42" },
          }
        : SIGNED_OUT,
    );
    renderApp("/login");
    await userEvent.type(await screen.findByLabelText("Password"), "nope");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Too many attempts");
    expect(alert).toHaveTextContent("Try again in 42 s.");
    expect(screen.getByRole("button", { name: "Sign in" })).toBeDisabled();
  });
});

describe("first-run setup", () => {
  it("validates the form before sending", () => {
    expect(validateSetup("", "short", "other")).toEqual({
      code: "Enter the setup code.",
      password: "Use at least 12 characters.",
      confirm: "The two passwords do not match.",
    });
    expect(validateSetup("c0de", "twelve chars!", "twelve chars!")).toEqual({});
  });

  it("shows field errors on the inputs", async () => {
    const fetchMock = mockApi(() => SIGNED_OUT);
    renderApp("/setup");
    await userEvent.click(await screen.findByRole("button", { name: "Set password and sign in" }));
    expect(screen.getByLabelText("Setup code")).toHaveAccessibleDescription("Enter the setup code.");
    expect(screen.getByLabelText("New password")).toHaveAttribute("aria-invalid", "true");
    expect(fetchMock.mock.calls.filter(([u]) => (u as string).endsWith("/auth/setup"))).toHaveLength(0);
  });

  it("sets the password with the code and signs in", async () => {
    let sent: unknown;
    mockApi((method, url, body) => {
      if (url.endsWith("/auth/setup") && method === "POST") {
        sent = body;
        return { status: 201, body: ME };
      }
      if (url.endsWith("/auth/me")) return SIGNED_OUT;
      return SIGNED_IN_REST(url);
    });
    renderApp("/setup");
    await userEvent.type(await screen.findByLabelText("Setup code"), " abc-123 ");
    await userEvent.type(screen.getByLabelText("New password"), "correct horse battery");
    await userEvent.type(screen.getByLabelText("Repeat the password"), "correct horse battery");
    await userEvent.click(screen.getByRole("button", { name: "Set password and sign in" }));
    expect(await screen.findByRole("heading", { name: "Overview", level: 1 })).toBeInTheDocument();
    expect(sent).toEqual({ code: "abc-123", username: "admin", password: "correct horse battery" });
  });

  it("says when setup is already done", async () => {
    mockApi((_m, url) =>
      url.endsWith("/auth/setup")
        ? { status: 409, body: problem(409, "resource.conflict", "Conflict", "setup is already done") }
        : SIGNED_OUT,
    );
    renderApp("/setup");
    await userEvent.type(await screen.findByLabelText("Setup code"), "abc");
    await userEvent.type(screen.getByLabelText("New password"), "correct horse battery");
    await userEvent.type(screen.getByLabelText("Repeat the password"), "correct horse battery");
    await userEvent.click(screen.getByRole("button", { name: "Set password and sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Setup is already done");
    expect(screen.getByRole("link", { name: "Go to sign in" })).toBeInTheDocument();
  });
});

describe("sign out", () => {
  it("ends the session and returns to the login page", async () => {
    let signedIn = true;
    mockApi((method, url) => {
      if (url.endsWith("/auth/logout") && method === "POST") {
        signedIn = false;
        return { status: 204 };
      }
      if (url.endsWith("/auth/me")) return signedIn ? { status: 200, body: ME } : SIGNED_OUT;
      return SIGNED_IN_REST(url);
    });
    renderApp("/events");
    await userEvent.click(await screen.findByRole("button", { name: "Sign out" }));
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    });
    expect(signedIn).toBe(false);
  });
});
