import type { ReactNode } from "react";
import { Navigate, useLocation } from "react-router";

import { LogoMark } from "@/components/Logo";
import { ErrorState, LoadingState } from "@/components/states";
import { describeError } from "@/lib/api/messages";

import { useSession } from "./session-context";

/** Renders its children only with a session; otherwise sends the user to sign in. */
export function RequireSession({ children }: { children: ReactNode }) {
  const { session, refresh } = useSession();
  const location = useLocation();

  if (session.status === "checking") {
    return (
      <main className="flex min-h-dvh flex-col items-center justify-center gap-4">
        <LogoMark className="size-10" />
        <LoadingState label="Checking your session" className="py-0" />
      </main>
    );
  }
  if (session.status === "unreachable") {
    const message = describeError(session.error);
    return (
      <main className="mx-auto flex min-h-dvh max-w-lg items-center px-6">
        <ErrorState
          title={message.title}
          className="w-full"
          onRetry={() => {
            void refresh();
          }}
        >
          {message.detail}
        </ErrorState>
      </main>
    );
  }
  if (session.status === "signed-out") {
    return (
      <Navigate
        to="/login"
        replace
        state={{ from: location.pathname, expired: session.reason === "expired" }}
      />
    );
  }
  return children;
}
