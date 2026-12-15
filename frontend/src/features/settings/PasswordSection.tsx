import { CircleCheck } from "lucide-react";
import { useRefocusAfterBusy } from "@/components/useRefocusAfterBusy";
import { useId, useRef, useState, type SubmitEvent } from "react";

import { ProblemAlert } from "@/components/ProblemAlert";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { useCountdown } from "@/features/auth/useCountdown";
import { useSession } from "@/features/auth/session-context";
import { api, ApiError } from "@/lib/api/client";
import { describeError, fieldErrors, formatWait } from "@/lib/api/messages";

type Errors = { current?: string; next?: string; confirm?: string };

function sentence(text: string): string {
  const t = text.trim();
  return `${t.charAt(0).toUpperCase()}${t.slice(1)}${/[.!?]$/.test(t) ? "" : "."}`;
}

/**
 * Change the admin password. The server decides what a valid password is: its words
 * (problem detail of a 422) are shown at the new-password field. A wrong current
 * password (401 `auth.invalid_credentials`) is shown at its own field and does not sign
 * the user out. Success ends the admin's other sessions; API tokens stay valid.
 */
export function PasswordSection() {
  const id = useId();
  const { session } = useSession();
  const username = session.status === "signed-in" ? session.user.username : "admin";
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [errors, setErrors] = useState<Errors>({});
  const [problem, setProblem] = useState<unknown>(null);
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);
  const formRef = useRef<HTMLFormElement>(null);
  useRefocusAfterBusy(formRef, busy);
  const [secondsLeft, startCountdown] = useCountdown();

  async function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const local: Errors = {};
    if (!current) local.current = "Enter your current password.";
    if (!next) local.next = "Enter a new password.";
    if (confirm !== next) local.confirm = "The two passwords do not match.";
    setErrors(local);
    setProblem(null);
    setDone(false);
    if (Object.keys(local).length > 0) return;
    setBusy(true);
    try {
      await api.post("/api/v1/auth/password", { body: { current_password: current, new_password: next } });
      setCurrent("");
      setNext("");
      setConfirm("");
      setDone(true);
    } catch (caught) {
      if (caught instanceof ApiError && caught.code === "auth.invalid_credentials") {
        setErrors({ current: "That is not your current password." });
      } else if (caught instanceof ApiError && caught.code === "request.invalid") {
        const fields = fieldErrors(caught, ["new_password", "current_password"]);
        const text = fields.new_password ?? fields[""] ?? fields.current_password ?? caught.detail ?? "The password is not valid.";
        setErrors(fields.current_password && !fields.new_password ? { current: sentence(fields.current_password) } : { next: sentence(text) });
      } else {
        setProblem(caught);
        if (caught instanceof ApiError && caught.retryAfterS !== undefined) startCountdown(caught.retryAfterS);
      }
    } finally {
      setBusy(false);
    }
  }

  const rateLimited = problem instanceof ApiError && problem.code === "auth.rate_limited";
  const message = problem && !rateLimited ? describeError(problem) : null;
  return (
    <section aria-labelledby={`${id}-title`} className="flex flex-col gap-3" data-testid="password-section">
      <h2 id={`${id}-title`} className="text-base font-semibold text-text">
        Password
      </h2>
      <p className="text-sm text-muted">
        Signed in as <span className="font-medium text-text">{username}</span>. Changing the password signs out every
        other browser session. API tokens keep working.
      </p>
      <form
        ref={formRef} className="flex max-w-md flex-col gap-4" onSubmit={(e) => void onSubmit(e)} noValidate aria-label="Change password">
        {/* Password managers want the account name next to a password field. */}
        <input type="text" name="username" value={username} autoComplete="username" readOnly hidden />
        {rateLimited ? (
          <ProblemAlert title="Too many attempts">
            {secondsLeft > 0 ? (
              <span>
                Try again in <span className="font-mono tabular-nums">{formatWait(secondsLeft)}</span>.
              </span>
            ) : (
              "You can try again now."
            )}
          </ProblemAlert>
        ) : null}
        {message ? <ProblemAlert title={message.title}>{message.detail}</ProblemAlert> : null}
        <Field label="Current password" error={errors.current}>
          {(control) => (
            <Input
              {...control}
              name="current-password"
              type="password"
              autoComplete="current-password"
              value={current}
              onChange={(e) => {
                setCurrent(e.target.value);
              }}
            />
          )}
        </Field>
        <Field label="New password" error={errors.next} hint="The server checks the length when you save.">
          {(control) => (
            <Input
              {...control}
              name="new-password"
              type="password"
              autoComplete="new-password"
              value={next}
              onChange={(e) => {
                setNext(e.target.value);
              }}
            />
          )}
        </Field>
        <Field label="Repeat the new password" error={errors.confirm}>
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
        <div className="flex items-center gap-4">
          <Button writes type="submit" disabled={busy || secondsLeft > 0}>
            {busy ? "Saving…" : "Change password"}
          </Button>
          {done ? (
            <p role="status" className="flex items-start gap-2 text-sm text-text" data-testid="password-changed">
              <CircleCheck aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-yes-fg" />
              <span>Password changed. Other sessions were signed out; API tokens stay valid.</span>
            </p>
          ) : null}
        </div>
      </form>
    </section>
  );
}
