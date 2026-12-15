import { useState, type SubmitEvent } from "react";
import { Link, Navigate, useNavigate } from "react-router";

import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { api, ApiError } from "@/lib/api/client";

import { AuthLayout } from "./AuthLayout";
import { FormError } from "./FormError";
import { useSession } from "./session-context";
import { MIN_PASSWORD_LENGTH, validateSetup, type SetupFieldErrors as FieldErrors } from "./setup-validation";
import { useCountdown } from "./useCountdown";

export function SetupPage() {
  const { session, signedIn, refresh } = useSession();
  const navigate = useNavigate();
  const [code, setCode] = useState("");
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const [secondsLeft, startCountdown] = useCountdown();

  if (session.status === "signed-in") return <Navigate to="/" replace />;

  async function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const errors = validateSetup(code, password, confirm);
    setFieldErrors(errors);
    if (Object.keys(errors).length > 0) return;
    setBusy(true);
    setError(null);
    try {
      const user = await api.post("/api/v1/auth/setup", {
        body: { code: code.trim(), username, password },
      });
      signedIn(user);
      void navigate("/", { replace: true });
    } catch (caught) {
      setError(caught);
      if (caught instanceof ApiError && caught.retryAfterS !== undefined) {
        startCountdown(caught.retryAfterS);
      }
      // Someone finished setup meanwhile: forget "setup required" so sign in stays reachable.
      if (caught instanceof ApiError && caught.code === "resource.conflict") void refresh();
    } finally {
      setBusy(false);
    }
  }

  const alreadyDone = error instanceof ApiError && error.code === "resource.conflict";
  return (
    <AuthLayout
      title="Set up Open-Span-03"
      description={
        <>
          Enter the one-time setup code and choose the admin password. The code is in the{" "}
          <code className="font-mono text-xs text-text">setup-code</code> file in the data directory and in
          the server log.
        </>
      }
      footer={
        <>
          Already set up?{" "}
          <Link to="/login" className="font-medium text-accent underline-offset-4 hover:underline">
            Sign in
          </Link>
        </>
      }
    >
      <form className="flex flex-col gap-6" onSubmit={(e) => void onSubmit(e)} noValidate>
        {error ? <FormError error={error} context="setup" secondsLeft={secondsLeft} /> : null}
        {alreadyDone ? (
          <Button asChild variant="secondary">
            <Link to="/login">Go to sign in</Link>
          </Button>
        ) : null}
        <Field label="Setup code" error={fieldErrors.code}>
          {(control) => (
            <Input
              {...control}
              name="code"
              autoComplete="one-time-code"
              autoCapitalize="none"
              spellCheck={false}
              autoFocus
              className="font-mono"
              value={code}
              onChange={(e) => {
                setCode(e.target.value);
              }}
            />
          )}
        </Field>
        <Field label="Username">
          {(control) => (
            <Input
              {...control}
              name="username"
              autoComplete="username"
              autoCapitalize="none"
              spellCheck={false}
              value={username}
              onChange={(e) => {
                setUsername(e.target.value);
              }}
            />
          )}
        </Field>
        <Field
          label="New password"
          error={fieldErrors.password}
          hint={`At least ${MIN_PASSWORD_LENGTH} characters. A few unrelated words work well.`}
        >
          {(control) => (
            <Input
              {...control}
              name="new-password"
              type="password"
              autoComplete="new-password"
              value={password}
              onChange={(e) => {
                setPassword(e.target.value);
              }}
            />
          )}
        </Field>
        <Field label="Repeat the password" error={fieldErrors.confirm}>
          {(control) => (
            <Input
              {...control}
              name="confirm-password"
              type="password"
              autoComplete="new-password"
              value={confirm}
              onChange={(e) => {
                setConfirm(e.target.value);
              }}
            />
          )}
        </Field>
        <Button type="submit" size="lg" disabled={busy || secondsLeft > 0}>
          {busy ? "Setting up…" : "Set password and sign in"}
        </Button>
      </form>
    </AuthLayout>
  );
}
