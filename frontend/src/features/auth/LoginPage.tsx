import { useState, type SubmitEvent } from "react";
import { Link, Navigate, useLocation, useNavigate } from "react-router";

import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { api, ApiError } from "@/lib/api/client";

import { AuthLayout } from "./AuthLayout";
import { FormError } from "./FormError";
import { useSession } from "./session-context";
import { useCountdown } from "./useCountdown";

type LocationState = { from?: string; expired?: boolean } | null;

export function LoginPage() {
  const { session, signedIn } = useSession();
  const navigate = useNavigate();
  const location = useLocation();
  const state = location.state as LocationState;
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const [missing, setMissing] = useState<{ username?: string; password?: string }>({});
  const [secondsLeft, startCountdown] = useCountdown();

  if (session.status === "signed-in") return <Navigate to={state?.from ?? "/"} replace />;
  // First run: nobody can sign in before the admin password is set.
  if (session.status === "signed-out" && session.setupRequired) return <Navigate to="/setup" replace />;

  async function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const empty = {
      ...(username.trim() ? {} : { username: "Enter your username." }),
      ...(password ? {} : { password: "Enter your password." }),
    };
    setMissing(empty);
    if (empty.username ?? empty.password) return;
    setBusy(true);
    setError(null);
    try {
      const user = await api.post("/api/v1/auth/login", { body: { username, password } });
      signedIn(user);
      void navigate(state?.from ?? "/", { replace: true });
    } catch (caught) {
      setError(caught);
      if (caught instanceof ApiError && caught.retryAfterS !== undefined) {
        startCountdown(caught.retryAfterS);
      }
      setPassword("");
    } finally {
      setBusy(false);
    }
  }

  const locked = secondsLeft > 0;
  return (
    <AuthLayout
      title="Sign in"
      description="Open-Span-03 watches your streams and answers questions about them."
      footer={
        <>
          First time here?{" "}
          <Link to="/setup" className="font-medium text-accent underline-offset-4 hover:underline">
            Set up Open-Span-03
          </Link>
        </>
      }
    >
      <form className="flex flex-col gap-6" onSubmit={(e) => void onSubmit(e)} noValidate>
        {state?.expired && !error ? (
          <p role="status" className="rounded-md border border-border bg-surface-2 px-3 py-2 text-sm text-muted">
            Your session ended. Sign in again to continue.
          </p>
        ) : null}
        {error ? <FormError error={error} context="login" secondsLeft={secondsLeft} /> : null}
        <Field label="Username" error={missing.username}>
          {(control) => (
            <Input
              {...control}
              name="username"
              autoComplete="username"
              autoCapitalize="none"
              spellCheck={false}
              required
              value={username}
              onChange={(e) => {
                setUsername(e.target.value);
              }}
            />
          )}
        </Field>
        <Field label="Password" error={missing.password}>
          {(control) => (
            <Input
              {...control}
              name="password"
              type="password"
              autoComplete="current-password"
              required
              autoFocus
              value={password}
              onChange={(e) => {
                setPassword(e.target.value);
              }}
            />
          )}
        </Field>
        <Button type="submit" size="lg" disabled={busy || locked}>
          {busy ? "Signing in…" : "Sign in"}
        </Button>
      </form>
    </AuthLayout>
  );
}
