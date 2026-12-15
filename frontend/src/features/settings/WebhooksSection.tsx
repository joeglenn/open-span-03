import { ChevronDown, ChevronRight, Inbox, Pencil, Plus, RefreshCw, RotateCcw, Send, Trash2, Webhook as WebhookIcon } from "lucide-react";
import { useCallback, useEffect, useId, useState, type SyntheticEvent } from "react";

import { StatusPill, type StatusTone } from "@/components/StatusPill";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { Select } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { api, ApiError } from "@/lib/api/client";
import { describeError, fieldErrors } from "@/lib/api/messages";
import type { Delivery, DeliveryResult, Webhook, WebhookWithSecret } from "@/lib/api/types";
import { useApi } from "@/lib/api/useApi";
import { formatWhen } from "@/lib/format";
import { cn } from "@/lib/utils";

import { lateAlert } from "./delivery";
import { SecretReveal } from "./SecretReveal";

const BREAKER: Record<string, { tone: StatusTone; label: string }> = {
  closed: { tone: "ok", label: "Delivering" },
  half_open: { tone: "warn", label: "Trying again" },
  open: { tone: "down", label: "Paused after failures" },
};

const DELIVERY_TONE: Record<string, string> = { delivered: "text-yes-fg", pending: "text-unsure-fg", failed: "text-alert-fg" };

function errorText(err: unknown): string {
  const m = describeError(err);
  return m.detail ? `${m.title}. ${m.detail}` : m.title;
}

function WebhookForm({ hook, onClose, onSaved }: { hook: Webhook | null; onClose: () => void; onSaved: (saved: Webhook | WebhookWithSecret) => void }) {
  const id = useId();
  const [name, setName] = useState(hook?.name ?? "");
  const [url, setUrl] = useState(hook?.url ?? "");
  const [onlyAlerts, setOnlyAlerts] = useState(hook ? hook.events.includes("alert") : true);
  const [enabled, setEnabled] = useState(hook?.enabled ?? true);
  const [errors, setErrors] = useState<{ name?: string; url?: string; form?: string }>({});
  const [busy, setBusy] = useState(false);

  const submit = async (e: SyntheticEvent) => {
    e.preventDefault();
    const next: typeof errors = {};
    if (!name.trim()) next.name = "Give the webhook a name.";
    if (!/^https?:\/\//i.test(url.trim())) next.url = "The address starts with http:// or https://.";
    setErrors(next);
    if (Object.keys(next).length) return;
    setBusy(true);
    try {
      const events: "alert"[] = onlyAlerts ? ["alert"] : [];
      const saved = hook
        ? await api.patch("/api/v1/webhooks/{webhook_id}", {
            path: { webhook_id: hook.id },
            body: { name: name.trim(), url: url.trim(), events, enabled, rotate_secret: false },
          })
        : await api.post("/api/v1/webhooks", { body: { name: name.trim(), url: url.trim(), events, enabled } });
      onSaved(saved);
    } catch (err) {
      const f = fieldErrors(err, ["url", "name"]);
      setErrors(f.url || f.name ? { ...(f.url ? { url: f.url } : {}), ...(f.name ? { name: f.name } : {}) } : { form: errorText(err) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open
      onClose={onClose}
      labelledBy={`${id}-title`}
      className="m-auto w-[min(36rem,calc(100vw-2rem))] rounded-lg border border-border bg-surface-1"
      testId="webhook-form"
    >
      <form
        className="flex flex-col gap-5 p-6"
        noValidate
        onSubmit={(e) => {
          void submit(e);
        }}
      >
        <h2 id={`${id}-title`} className="text-base font-semibold text-text">
          {hook ? `Edit ${hook.name}` : "Add a webhook"}
        </h2>
        <Field label="Name" error={errors.name}>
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
        <Field
          label="Address"
          error={errors.url}
          hint="Each request is a signed JSON POST (X-OpenSpan03-Signature). Loopback, link-local and cloud metadata addresses are refused."
        >
          {(control) => (
            <Input
              {...control}
              value={url}
              inputMode="url"
              spellCheck={false}
              className="font-mono"
              placeholder="https://"
              onChange={(e) => {
                setUrl(e.target.value);
              }}
            />
          )}
        </Field>
        <label className="flex items-start gap-3 text-sm text-text">
          <input
            type="checkbox"
            className="mt-0.5 size-4 shrink-0 accent-accent"
            checked={onlyAlerts}
            onChange={(e) => {
              setOnlyAlerts(e.target.checked);
            }}
          />
          <span>
            Alerts only <span className="text-muted">(unticked: every event type, today the same)</span>
          </span>
        </label>
        <label className="flex items-center gap-3 text-sm text-text">
          <Switch writes
            checked={enabled}
            onChange={(e) => {
              setEnabled(e.target.checked);
            }}
          />
          Enabled
        </label>
        {errors.form ? (
          <p role="alert" className="text-sm text-alert-fg">
            {errors.form}
          </p>
        ) : null}
        <div className="flex justify-end gap-3">
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button writes type="submit" disabled={busy}>
            {busy ? "Saving…" : hook ? "Save" : "Add webhook"}
          </Button>
        </div>
      </form>
    </Modal>
  );
}

function TestResult({ result }: { result: DeliveryResult | { error: string } }) {
  if ("ok" in result) {
    return (
      <p role="status" className={cn("text-sm", result.ok ? "text-yes-fg" : "text-alert-fg")} data-testid="webhook-test-result">
        {result.ok ? "Delivered" : "Failed"}
        {result.status !== null ? `: HTTP ${String(result.status)}` : ""}
        {result.error ? ` (${result.error})` : ""} in {Math.round(result.latency_ms)} ms
        {!result.ok && result.permanent ? ". Retrying would not help: check the address." : "."}
      </p>
    );
  }
  return (
    <p role="alert" className="text-sm text-alert-fg" data-testid="webhook-test-result">
      {result.error}
    </p>
  );
}

function LateNote({ delivery }: { delivery: Delivery }) {
  const late = lateAlert(delivery);
  if (!late) return null;
  return (
    <span className="mt-0.5 block font-normal text-unsure-fg" data-testid="alert-late">
      {late.sentence}
      {late.incident ? ` The incident started at ${late.incident} in the recording` : ""}
      {late.decided ? `${late.incident ? "; it" : " It"} was decided ${late.decided}` : ""}
      {late.incident || late.decided ? "." : ""}
    </span>
  );
}

function DeliveryTable({ items, webhookNames }: { items: Delivery[]; webhookNames?: Map<string, string> }) {
  return (
    <div className="overflow-x-auto rounded-md border border-border" role="region" aria-label="Deliveries" tabIndex={0}>
      <table className="w-full text-left text-xs">
        <thead className="border-b border-border tracking-wide text-muted uppercase">
          <tr>
            <th scope="col" className="px-3 py-2 font-medium">When</th>
            {webhookNames ? <th scope="col" className="px-3 py-2 font-medium">Webhook</th> : null}
            <th scope="col" className="px-3 py-2 font-medium">Event</th>
            <th scope="col" className="px-3 py-2 font-medium">Status</th>
            <th scope="col" className="px-3 py-2 text-right font-medium">Attempts</th>
            <th scope="col" className="px-3 py-2 font-medium">Last error</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {items.map((d) => (
            <tr key={d.id}>
              <td className="px-3 py-2 font-mono text-muted tabular-nums">{formatWhen(d.created_at)}</td>
              {webhookNames ? <td className="max-w-40 truncate px-3 py-2 text-text">{webhookNames.get(d.webhook_id) ?? "deleted"}</td> : null}
              <td className="px-3 py-2 text-text">
                {d.event}
                <LateNote delivery={d} />
              </td>
              <td className={cn("px-3 py-2 font-medium", DELIVERY_TONE[d.status] ?? "text-text")}>{d.status}</td>
              <td className="px-3 py-2 text-right font-mono text-muted tabular-nums">{d.attempts}</td>
              <td className="max-w-72 px-3 py-2 break-words text-muted">{d.last_error ?? "–"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Deliveries({ hook }: { hook: Webhook }) {
  const [status, setStatus] = useState("");
  const [items, setItems] = useState<Delivery[] | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    api
      .get("/api/v1/webhooks/{webhook_id}/deliveries", {
        path: { webhook_id: hook.id },
        query: { limit: 20, ...(status ? { status: status as "pending" | "delivered" | "failed" } : {}) },
        signal: controller.signal,
      })
      .then(
        (page) => {
          setItems(page.items);
          setCursor(page.next_cursor);
          setError(null);
        },
        (err: unknown) => {
          if (!controller.signal.aborted) setError(errorText(err));
        },
      );
    return () => {
      controller.abort();
    };
  }, [hook.id, status, tick]);

  const more = async () => {
    if (!cursor) return;
    try {
      const page = await api.get("/api/v1/webhooks/{webhook_id}/deliveries", {
        path: { webhook_id: hook.id },
        query: { limit: 20, cursor, ...(status ? { status: status as "pending" | "delivered" | "failed" } : {}) },
      });
      setItems((list) => [...(list ?? []), ...page.items]);
      setCursor(page.next_cursor);
    } catch (err) {
      setError(errorText(err));
    }
  };

  return (
    <div className="flex flex-col gap-3 border-t border-border pt-3" data-testid="deliveries">
      <div className="flex items-center gap-3">
        <h4 className="sr-only">Delivery log</h4>
        <label className="ml-auto flex items-center gap-2 text-xs text-muted">
          Status
          <Select
            size="sm"
            className="w-36"
            value={status}
            onChange={(e) => {
              setStatus(e.target.value);
            }}
          >
            <option value="">All</option>
            <option value="pending">Pending</option>
            <option value="delivered">Delivered</option>
            <option value="failed">Failed</option>
          </Select>
        </label>
        <Button
          size="icon-sm"
          variant="ghost"
          aria-label="Refresh the delivery log"
          title="Refresh"
          onClick={() => {
            setTick((t) => t + 1);
          }}
        >
          <RefreshCw aria-hidden="true" />
        </Button>
      </div>
      {error ? (
        <p role="alert" className="text-sm text-alert-fg">
          {error}
        </p>
      ) : null}
      {items === null && !error ? <LoadingState label="Loading deliveries" className="py-4" /> : null}
      {items?.length === 0 ? <p className="text-sm text-muted">No deliveries yet{status ? ` with status ${status}` : ""}. Alerts sent to this webhook show here (Send test does not add to the log).</p> : null}
      {items?.length ? <DeliveryTable items={items} /> : null}
      {cursor ? (
        <div>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => {
              void more();
            }}
          >
            Load older
          </Button>
        </div>
      ) : null}
    </div>
  );
}

function WebhookRow({
  hook,
  onEdit,
  onChanged,
  onSecret,
}: {
  hook: Webhook;
  onEdit: () => void;
  onChanged: () => void;
  onSecret: (saved: WebhookWithSecret) => void;
}) {
  const [open, setOpen] = useState(false);
  const [test, setTest] = useState<DeliveryResult | { error: string } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const breaker = BREAKER[hook.breaker] ?? { tone: "idle" as const, label: hook.breaker };
  const switchId = `hook-on-${hook.id}`;
  const titleId = `hook-del-${hook.id}`;

  const act = async (what: string, fn: () => Promise<void>) => {
    setBusy(what);
    setError(null);
    try {
      await fn();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <li className="flex flex-col gap-3 rounded-lg border border-border bg-surface-1 p-4" data-testid="webhook-row">
      <div className="grid grid-cols-1 items-start gap-3 sm:grid-cols-[minmax(0,1fr)_auto] sm:gap-4">
        <div className="flex min-w-0 flex-col gap-1">
          <div className="flex items-center gap-3">
            <h3 className="truncate text-sm font-semibold text-text" title={hook.name}>
              {hook.name}
            </h3>
            <StatusPill tone={hook.enabled ? breaker.tone : "idle"}>{hook.enabled ? breaker.label : "Disabled"}</StatusPill>
          </div>
          <p className="font-mono text-xs break-all text-muted">{hook.url}</p>
          <p className="text-xs text-muted">{hook.events.length ? `Sends: ${hook.events.join(", ")}` : "Sends every event type"}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2 sm:justify-end">
          <label htmlFor={switchId} className="flex items-center gap-2 text-sm text-text">
            <Switch writes
              id={switchId}
              checked={hook.enabled}
              disabled={busy !== null}
              onChange={(e) => {
                const enabled = e.target.checked;
                void act("enable", async () => {
                  await api.patch("/api/v1/webhooks/{webhook_id}", { path: { webhook_id: hook.id }, body: { enabled, rotate_secret: false } });
                  onChanged();
                });
              }}
            />
            <span className="sr-only">Enabled: {hook.name}</span>
          </label>
          <Button writes
            size="sm"
            variant="secondary"
            disabled={busy !== null}
            onClick={() => {
              void act("test", async () => {
                try {
                  setTest(await api.post("/api/v1/webhooks/{webhook_id}/test", { path: { webhook_id: hook.id } }));
                } catch (err) {
                  setTest({ error: errorText(err) });
                }
              });
            }}
          >
            <Send aria-hidden="true" /> {busy === "test" ? "Sending…" : "Send test"}
          </Button>
          <Button writes
            size="sm"
            variant="ghost"
            disabled={busy !== null}
            onClick={() => {
              void act("rotate", async () => {
                const saved = await api.patch("/api/v1/webhooks/{webhook_id}", { path: { webhook_id: hook.id }, body: { rotate_secret: true } });
                if ("secret" in saved && typeof saved.secret === "string") onSecret(saved);
              });
            }}
          >
            <RotateCcw aria-hidden="true" /> Rotate secret
          </Button>
          <Button writes size="icon-sm" variant="ghost" aria-label={`Edit ${hook.name}`} title="Edit" onClick={onEdit}>
            <Pencil aria-hidden="true" />
          </Button>
          <Button writes
            size="icon-sm"
            variant="ghost"
            aria-label={`Delete ${hook.name}`}
            title="Delete"
            onClick={() => {
              setConfirmDelete(true);
            }}
          >
            <Trash2 aria-hidden="true" />
          </Button>
        </div>
      </div>
      {test ? <TestResult result={test} /> : null}
      {error ? (
        <p role="alert" className="text-sm text-alert-fg">
          {error}
        </p>
      ) : null}
      <div>
        <Button
          size="sm"
          variant="ghost"
          aria-expanded={open}
          onClick={() => {
            setOpen((o) => !o);
          }}
        >
          {open ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />} Delivery log
        </Button>
      </div>
      {open ? <Deliveries hook={hook} /> : null}
      <Modal
        open={confirmDelete}
        onClose={() => {
          setConfirmDelete(false);
        }}
        role="alertdialog"
        labelledBy={titleId}
        className="m-auto w-[min(28rem,calc(100vw-2rem))] rounded-lg border border-border bg-surface-1"
      >
        <div className="flex flex-col gap-4 p-6">
          <h2 id={titleId} className="text-base font-semibold">
            Delete {hook.name}?
          </h2>
          <p className="text-sm text-muted">Alerts stop going to {hook.url}. Its waiting deliveries fail.</p>
          <div className="flex justify-end gap-3">
            <Button
              variant="ghost"
              autoFocus
              onClick={() => {
                setConfirmDelete(false);
              }}
            >
              Keep it
            </Button>
            <Button writes
              variant="danger"
              onClick={() => {
                setConfirmDelete(false);
                void act("delete", async () => {
                  await api.delete("/api/v1/webhooks/{webhook_id}", { path: { webhook_id: hook.id } });
                  onChanged();
                });
              }}
            >
              Delete webhook
            </Button>
          </div>
        </div>
      </Modal>
    </li>
  );
}

function DeadLetters({ hooks, version, onRequeued }: { hooks: Webhook[]; version: number; onRequeued: () => void }) {
  const id = useId();
  const load = useCallback(
    (signal: AbortSignal) => api.get("/api/v1/dead-letters", { query: { limit: 50 }, signal }),
    // version: reload after a change elsewhere on the page.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [version],
  );
  const letters = useApi(load);
  const names = new Map(hooks.map((h) => [h.id, h.name]));
  const [message, setMessage] = useState<string | null>(null);

  const requeue = async (d: Delivery) => {
    try {
      await api.post("/api/v1/dead-letters/{delivery_id}/requeue", { path: { delivery_id: d.id } });
      setMessage("Put back in the queue; it is tried again within a few seconds.");
      letters.reload();
      onRequeued();
    } catch (err) {
      setMessage(errorText(err));
    }
  };
  const requeueAll = async (webhookId: string) => {
    try {
      const r = await api.post("/api/v1/webhooks/{webhook_id}/requeue-failed", { path: { webhook_id: webhookId } });
      setMessage(`${String(r.requeued)} put back in the queue.`);
      letters.reload();
      onRequeued();
    } catch (err) {
      setMessage(errorText(err));
    }
  };

  const items = letters.state === "ready" ? letters.data.items : [];
  const failedHooks = [...new Set(items.map((d) => d.webhook_id))];

  return (
    <section aria-labelledby={`${id}-title`} className="flex flex-col gap-3" data-testid="dead-letters">
      <div className="flex flex-wrap items-center gap-3">
        <h3 id={`${id}-title`} className="text-sm font-semibold text-text">
          Dead letters
        </h3>
        <p className="text-xs text-muted">Deliveries that failed for good (8 attempts, or an answer retrying cannot fix).</p>
        <span className="ml-auto flex gap-2">
          {failedHooks.map((w) => (
            <Button writes
              key={w}
              size="sm"
              variant="secondary"
              onClick={() => {
                void requeueAll(w);
              }}
            >
              <RotateCcw aria-hidden="true" /> Requeue all for {names.get(w) ?? "deleted webhook"}
            </Button>
          ))}
        </span>
      </div>
      <p role="status" className="text-sm text-muted">
        {message ?? ""}
      </p>
      {letters.state === "loading" ? <LoadingState label="Loading dead letters" className="py-6" /> : null}
      {letters.state === "error" ? (
        <ErrorState title={describeError(letters.error).title} onRetry={letters.reload} className="py-8">
          {describeError(letters.error).detail}
        </ErrorState>
      ) : null}
      {letters.state === "ready" && !items.length ? (
        <p className="rounded-lg border border-dashed border-border px-4 py-6 text-center text-sm text-muted">
          No dead letters: every alert was delivered or is still being retried.
        </p>
      ) : null}
      {items.length ? (
        <ul className="flex flex-col gap-2">
          {items.map((d) => (
            <li key={d.id} className="flex items-center gap-4 rounded-md border border-border bg-surface-1 px-3 py-2 text-xs">
              <span className="font-mono text-muted tabular-nums">{formatWhen(d.created_at)}</span>
              <span className="max-w-40 truncate text-text">{names.get(d.webhook_id) ?? "deleted webhook"}</span>
              <span className="text-text">{d.event}</span>
              <span className="font-mono text-muted tabular-nums">{d.attempts} attempts</span>
              <span className="min-w-0 flex-1 break-words text-alert-fg">{d.last_error ?? "failed"}</span>
              <Button writes
                size="sm"
                variant="ghost"
                onClick={() => {
                  void requeue(d);
                }}
              >
                <RotateCcw aria-hidden="true" /> Requeue
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}

/** Webhooks: CRUD, signing secret shown once, rotate, test, delivery log, dead letters. */
export function WebhooksSection() {
  const id = useId();
  const load = useCallback((signal: AbortSignal) => api.get("/api/v1/webhooks", { signal }), []);
  const hooks = useApi(load);
  const [form, setForm] = useState<{ key: number; hook: Webhook | null } | null>(null);
  const [secret, setSecret] = useState<WebhookWithSecret | null>(null);
  const [version, setVersion] = useState(0);
  const changed = () => {
    hooks.reload();
    setVersion((v) => v + 1);
  };
  const list = hooks.state === "ready" ? hooks.data : [];

  return (
    <section aria-labelledby={`${id}-title`} className="flex flex-col gap-4" data-testid="webhooks-section">
      <div className="flex items-end justify-between gap-4">
        <div className="flex flex-col gap-1">
          <h2 id={`${id}-title`} className="text-base font-semibold text-text">
            Webhooks
          </h2>
          <p className="text-sm text-muted">Alerts are sent to these addresses, signed, retried for about an hour, then kept as dead letters.</p>
        </div>
        <Button writes
          variant="secondary"
          onClick={() => {
            setForm({ key: Date.now(), hook: null });
          }}
        >
          <Plus aria-hidden="true" /> Add a webhook
        </Button>
      </div>
      {hooks.state === "loading" ? <LoadingState label="Loading webhooks" /> : null}
      {hooks.state === "error" ? (
        <ErrorState title={describeError(hooks.error).title} onRetry={hooks.reload}>
          {describeError(hooks.error).detail}
        </ErrorState>
      ) : null}
      {hooks.state === "ready" && !list.length ? (
        <EmptyState icon={WebhookIcon} title="No webhooks" className="py-10">
          Add one to send alerts to a chat, a phone notifier or your own service. Each request is signed with a secret you
          see once.
        </EmptyState>
      ) : null}
      {list.length ? (
        <ul className="flex flex-col gap-3">
          {list.map((h) => (
            <WebhookRow
              key={h.id}
              hook={h}
              onEdit={() => {
                setForm({ key: Date.now(), hook: h });
              }}
              onChanged={changed}
              onSecret={setSecret}
            />
          ))}
        </ul>
      ) : null}
      {hooks.state === "ready" ? <DeadLetters hooks={list} version={version} onRequeued={changed} /> : null}
      {form ? (
        <WebhookForm
          key={form.key}
          hook={form.hook}
          onClose={() => {
            setForm(null);
          }}
          onSaved={(saved) => {
            setForm(null);
            changed();
            if ("secret" in saved && typeof saved.secret === "string") setSecret(saved);
          }}
        />
      ) : null}
      {secret ? (
        <SecretReveal
          open
          title={`Signing secret for “${secret.name}”`}
          secret={secret.secret}
          onClose={() => {
            setSecret(null);
          }}
        >
          The receiver checks each request&apos;s X-OpenSpan03-Signature with it (docs/alerts.md).
        </SecretReveal>
      ) : null}
      {hooks.state === "error" && hooks.error instanceof ApiError && hooks.error.status === 403 ? (
        <p className="text-sm text-muted">
          <Inbox aria-hidden="true" className="mr-1 inline size-4" />
          Sign in with the password to manage webhooks.
        </p>
      ) : null}
    </section>
  );
}
