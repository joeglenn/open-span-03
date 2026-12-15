import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";

import { api, ApiError, currentSessionEpoch, sessionDecided, setUnauthorizedHandler } from "@/lib/api/client";
import type { Me } from "@/lib/api/types";

import { SessionContext, type Session, type SessionContextValue } from "./session-context";

/** True on first run (no admin yet). Any failure counts as "no": the login page is the safe default. */
async function fetchSetupRequired(): Promise<boolean> {
  try {
    return (await api.get("/api/v1/auth/status")).setup_required;
  } catch (error) {
    if (error instanceof ApiError) return false;
    throw error;
  }
}

/** Ask the API who we are (GET /auth/me), and when signed out whether setup is still needed. */
async function fetchSession(): Promise<Session> {
  try {
    const user = await api.get("/api/v1/auth/me");
    return { status: "signed-in", user };
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      return { status: "signed-out", setupRequired: await fetchSetupRequired() };
    }
    if (error instanceof ApiError) return { status: "unreachable", error };
    throw error;
  }
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<Session>({ status: "checking" });

  // A check that was sent before this page signed in or out and answers after it is stale: dropped.
  const refresh = useCallback(async () => {
    const asked = currentSessionEpoch();
    const next = await fetchSession();
    if (currentSessionEpoch() === asked) setSession(next);
  }, []);

  useEffect(() => {
    let live = true;
    const asked = currentSessionEpoch();
    void fetchSession().then((next) => {
      if (live && currentSessionEpoch() === asked) setSession(next);
    });
    return () => {
      live = false;
    };
  }, []);

  // Any request that finds the session gone sends us back to the login page.
  useEffect(() => {
    setUnauthorizedHandler(() => {
      setSession((current) => {
        if (current.status !== "signed-in") return current;
        sessionDecided(); // the session ended: what is still on its way describes the old one
        return { status: "signed-out", reason: "expired" };
      });
    });
    return () => {
      setUnauthorizedHandler(undefined);
    };
  }, []);

  const signedIn = useCallback((user: Me) => {
    sessionDecided();
    setSession({ status: "signed-in", user });
  }, []);

  const signOut = useCallback(async () => {
    try {
      await api.post("/api/v1/auth/logout");
    } catch (error) {
      // Already signed out on the server is fine; anything else is still a local sign-out.
      if (!(error instanceof ApiError)) throw error;
    }
    sessionDecided();
    setSession({ status: "signed-out", reason: "signed-out" });
  }, []);

  const value = useMemo<SessionContextValue>(
    () => ({ session, refresh, signedIn, signOut }),
    [session, refresh, signedIn, signOut],
  );
  return <SessionContext value={value}>{children}</SessionContext>;
}
