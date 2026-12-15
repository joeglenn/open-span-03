import { fileURLToPath, URL } from "node:url";

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The API runs elsewhere; the dev server and `vite preview` proxy to it so the app and
// the API share one origin (the session cookie is SameSite=Strict).
const apiTarget = process.env.OPENSPAN03_API_PROXY ?? "http://localhost:8000";
const proxy = Object.fromEntries(
  ["/api", "/ws", "/healthz", "/readyz"].map((path) => [path, { target: apiTarget, ws: true }]),
);
// Hosts other than localhost must be listed (Vite rejects unknown Host headers).
const allowedHosts = (process.env.OPENSPAN03_WEB_ALLOWED_HOSTS ?? "")
  .split(",")
  .map((host) => host.trim())
  .filter(Boolean);

// Modes whose build may contain the mock Watch API (`?mock=`): the dev server, unit
// tests and the e2e build (`vite build --mode mock`). `vite build` (production) and any
// other mode leave it out.
const MOCK_MODES = new Set(["development", "test", "mock"]);

export default defineConfig(({ mode }) => ({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  define: { __OPENSPAN03_MOCK__: JSON.stringify(MOCK_MODES.has(mode)) },
  server: { host: "0.0.0.0", port: 5173, strictPort: true, proxy, allowedHosts },
  preview: { host: "0.0.0.0", port: 4173, strictPort: true, proxy, allowedHosts },
  build: { sourcemap: true },
  test: {
    environment: "jsdom",
    setupFiles: ["./tests/setup.ts"],
    include: ["tests/**/*.test.{ts,tsx}"],
    css: false,
    restoreMocks: true,
    unstubGlobals: true,
  },
}));
