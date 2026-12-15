import { createContext, useContext } from "react";

import type { ApiError } from "@/lib/api/client";
import type { Me } from "@/lib/api/types";

export type Session =
  | { status: "checking" }
  | { status: "signed-out"; reason?: "expired" | "signed-out"; setupRequired?: boolean }
  | { status: "signed-in"; user: Me }
  | { status: "unreachable"; error: ApiError };

export type SessionContextValue = {
  session: Session;
  /** Ask the API who we are (GET /auth/me). */
  refresh: () => Promise<void>;
  /** After a successful login or setup. */
  signedIn: (user: Me) => void;
  signOut: () => Promise<void>;
};

export const SessionContext = createContext<SessionContextValue | null>(null);

export function useSession(): SessionContextValue {
  const value = useContext(SessionContext);
  if (!value) throw new Error("useSession needs a <SessionProvider>");
  return value;
}
