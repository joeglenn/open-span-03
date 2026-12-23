import { KeyRound, LogIn, Plus, Trash2 } from "lucide-react";
import { useCallback, useId, useState, type SyntheticEvent } from "react";
import { Link } from "react-router";

import { RefreshNotice } from "@/app/PageStatus";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { api, ApiError } from "@/lib/api/client";
import { describeError, fieldErrors, problemLine } from "@/lib/api/messages";
import type { Token, TokenCreated } from "@/lib/api/types";
import { useApi } from "@/lib/api/useApi";
import { formatDateTime } from "@/lib/format";

import { SecretReveal } from "./SecretReveal";
import { SCOPES, scopeLabel, type Scope } from "./scopes";

const EXPIRY = [
  { value: "", label: "Never" },
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days" },
  { value: "365", label: "1 year" },
];

/** Token management needs a browser session: an API token gets 403 here. */
function isTokenSessionError(error: unknown): boolean {
  return error instanceof ApiError && error.status === 403;
}

function NeedsSession() {
  return (
    <EmptyState
      icon={LogIn}
      title="Sign in with the password to manage tokens"
      action={
        <Button asChild variant="secondary">
          <Link to="/login">Sign in</Link>
        </Button>
      }
    >
      This page was opened with an API token. Tokens can do everything except manage tokens, so a leaked token cannot
      make more of itself.
    </EmptyState>
  );
}

/** API tokens: create (shown once), list, revoke. */
export function TokensSection() {
  const id = useId();
  const load = useCallback((signal: AbortSignal) => api.get("/api/v1/tokens", { signal }), []);
  const tokens = useApi(load);
  const [name, setName] = useState("");
  const [expiry, setExpiry] = useState("");
  const [scope, setScope] = useState<Scope>("write");
  const [errors, setErrors] = useState<{ name?: string; form?: string }>({});
  const [busy, setBusy] = useState(false);
  const [created, setCreated] = useState<TokenCreated | null>(null);
  const [needsSession, setNeedsSession] = useState(false);

  const create = async (e: SyntheticEvent) => {
    e.preventDefault();
    if (!name.trim()) {
      setErrors({ name: "Name the token after what uses it, for example “home automation”." });
      return;
    }
    setBusy(true);
    setErrors({});
    try {
      const token = await api.post("/api/v1/tokens", {
        body: { name: name.trim(), expires_in_days: expiry ? Number(expiry) : null, scope },
      });
      setCreated(token);
      setName("");
      tokens.reload();
    } catch (err) {
      if (isTokenSessionError(err)) setNeedsSession(true);
      const f = fieldErrors(err, ["name"]);
      setErrors(f.name ? { name: f.name } : { form: problemLine(err) });
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (token: Token) => {
    try {
      await api.delete("/api/v1/tokens/{token_id}", { path: { token_id: token.id } });
      tokens.reload();
    } catch (err) {
      if (isTokenSessionError(err)) setNeedsSession(true);
      setErrors({ form: problemLine(err) });
    }
  };

  const forbidden = needsSession || (tokens.state === "error" && isTokenSessionError(tokens.error));

  return (
    <section aria-labelledby={`${id}-title`} className="flex flex-col gap-4" data-testid="tokens-section">
      <div className="flex flex-col gap-1">
        <h2 id={`${id}-title`} className="text-base font-semibold text-text">
          API tokens
        </h2>
        <p className="text-sm text-muted">
          For scripts and other programs: send <code className="font-mono text-xs">Authorization: Bearer &lt;token&gt;</code>.
          A token can read and change, or only read; either way it cannot manage tokens.
        </p>
      </div>
      {forbidden ? (
        <NeedsSession />
      ) : (
        <>
          <form
            className="grid grid-cols-1 items-start gap-4 sm:grid-cols-[minmax(0,1fr)_12rem_auto] rounded-lg border border-border bg-surface-1 p-4"
            onSubmit={(e) => {
              void create(e);
            }}
            noValidate
          >
            <Field label="Token name" error={errors.name}>
              {(control) => (
                <Input
                  {...control}
                  value={name}
                  maxLength={200}
                  onChange={(e) => {
                    setName(e.target.value);
                  }}
                />
              )}
            </Field>
            <Field label="Expires">
              {(control) => (
                <Select
                  {...control}
                  value={expiry}
                  onChange={(e) => {
                    setExpiry(e.target.value);
                  }}
                >
                  {EXPIRY.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Button type="submit" className="max-sm:order-last sm:mt-7" disabled={busy}>
              <Plus aria-hidden="true" /> {busy ? "Creating…" : "Create token"}
            </Button>
            <fieldset className="flex flex-col gap-2 sm:col-span-3" data-testid="token-scope">
              <legend className="mb-1 text-sm font-medium text-text">What it can do</legend>
              {SCOPES.map((s) => (
                <label key={s.value} className="flex items-start gap-2 text-sm text-text">
                  <input
                    type="radio"
                    name={`${id}-scope`}
                    value={s.value}
                    checked={scope === s.value}
                    className="mt-1 accent-[var(--color-accent)]"
                    onChange={() => {
                      setScope(s.value);
                    }}
                  />
                  <span>
                    <span className="font-medium">{s.label}.</span> <span className="text-muted">{s.sentence}</span>
                  </span>
                </label>
              ))}
            </fieldset>
          </form>
          {errors.form ? (
            <p role="alert" className="text-sm text-alert-fg">
              {errors.form}
            </p>
          ) : null}
          <RefreshNotice of={tokens} />
          {tokens.state === "loading" ? <LoadingState label="Loading tokens" /> : null}
          {tokens.state === "error" ? (
            <ErrorState title={describeError(tokens.error).title} onRetry={tokens.reload}>
              {describeError(tokens.error).detail}
            </ErrorState>
          ) : null}
          {tokens.state === "ready" && tokens.data.length === 0 ? (
            <EmptyState icon={KeyRound} title="No API tokens" className="py-10">
              Create one for each program that talks to Open-Span-03, so you can revoke one without the others.
            </EmptyState>
          ) : null}
          {tokens.state === "ready" && tokens.data.length ? (
            <div data-scroll-x className="[contain:paint] overflow-x-auto rounded-lg border border-border bg-surface-1">
              <table className="w-full text-left text-sm">
                <thead className="border-b border-border text-xs tracking-wide text-muted uppercase">
                  <tr>
                    <th scope="col" className="px-4 py-3 font-medium">Name</th>
                    <th scope="col" className="px-4 py-3 font-medium">Can</th>
                    <th scope="col" className="px-4 py-3 font-medium max-md:hidden">Starts with</th>
                    <th scope="col" className="px-4 py-3 font-medium max-md:hidden">Created</th>
                    <th scope="col" className="px-4 py-3 font-medium max-md:hidden">Expires</th>
                    <th scope="col" className="px-4 py-3 font-medium max-md:hidden">Last used</th>
                    <th scope="col" className="px-4 py-3"><span className="sr-only">Actions</span></th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {tokens.data.map((t) => (
                    <tr key={t.id}>
                      <th scope="row" className="max-w-56 truncate px-4 py-3 font-medium text-text max-md:max-w-28 max-md:px-3" title={t.name}>
                        {t.name}
                        {/* On a phone the columns that do not fit go; the start of the token stays, to tell tokens apart. */}
                        <span className="block truncate font-mono text-xs font-normal text-muted md:hidden">{t.prefix}…</span>
                      </th>
                      <td className="px-4 py-3 text-xs text-text max-md:px-2" data-testid="token-scope-cell">{scopeLabel(t.scope)}</td>
                      <td className="px-4 py-3 font-mono text-xs text-muted max-md:hidden">{t.prefix}…</td>
                      <td className="px-4 py-3 font-mono text-xs text-muted tabular-nums max-md:hidden">{formatDateTime(t.created_at)}</td>
                      <td className="px-4 py-3 font-mono text-xs text-muted tabular-nums max-md:hidden">{t.expires_at ? formatDateTime(t.expires_at) : "never"}</td>
                      <td className="px-4 py-3 font-mono text-xs text-muted tabular-nums max-md:hidden">{t.last_used_at ? formatDateTime(t.last_used_at) : "not yet"}</td>
                      <td className="px-4 py-3 text-right max-md:px-2">
                        <Button
                          size="sm"
                          variant="ghost"
                          aria-label={`Revoke ${t.name}`}
                          onClick={() => {
                            void revoke(t);
                          }}
                        >
                          <Trash2 aria-hidden="true" /> <span className="max-md:sr-only">Revoke</span>
                        </Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
        </>
      )}
      {created ? (
        <SecretReveal
          open
          title={`Token “${created.name}”`}
          secret={created.token}
          onClose={() => {
            setCreated(null);
          }}
        >
          {created.expires_at ? `It expires ${formatDateTime(created.expires_at)}.` : "It does not expire; revoke it here when it is no longer needed."}
        </SecretReveal>
      ) : null}
    </section>
  );
}
