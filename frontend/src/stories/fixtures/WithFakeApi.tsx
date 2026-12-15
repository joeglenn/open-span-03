import { useEffect, useState, type ReactNode } from "react";

import { SessionProvider } from "@/features/auth/SessionProvider";

import { installFakeFetch, p5Routes, type FakeRoute, type FakeScenario } from "./fakeApi";

/**
 * Renders `children` against the canned API: fetch is swapped before the first render
 * (so the first request is served) and restored when the story unmounts.
 */
export function WithFakeApi({
  scenario = "data",
  route,
  children,
}: {
  scenario?: FakeScenario;
  route?: FakeRoute;
  children: ReactNode;
}) {
  const [restore] = useState(() => {
    const base = p5Routes(scenario);
    return installFakeFetch((m, u, b) => route?.(m, u, b) ?? base(m, u, b));
  });
  useEffect(() => restore, [restore]);
  return <SessionProvider>{children}</SessionProvider>;
}
