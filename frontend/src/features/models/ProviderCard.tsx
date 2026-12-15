import { useId, useRef, useState, type SyntheticEvent } from "react";

import { ProblemAlert } from "@/components/ProblemAlert";
import { StatusPill } from "@/components/StatusPill";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { useReadOnly } from "@/components/ui/read-only";
import { useRefocusAfterBusy } from "@/components/useRefocusAfterBusy";
import { api } from "@/lib/api/client";
import { describeError } from "@/lib/api/messages";

import { suggestionsFor } from "./catalog";
import type { RoleInfo } from "./roles";
import { SuggestionCard } from "./Suggestions";
import { TestResult } from "./TestResult";
import { SOURCE_WORDS, stateChip } from "./stateChip";
import type { Provider, ProviderTest } from "./types";

/** What changing the embedding model means for stored memory: said before saving, whatever the test says. */
function EmbedderNote() {
  return (
    <p className="text-xs text-muted" data-testid="embedder-warning">
      Changing the embedding model: vectors made by different models are never compared. Older notes keep their vectors
      but are found by word search only until they have been embedded again in the background; switching back finds the
      old vectors again. Nothing is deleted.
    </p>
  );
}

/** One role: what it does, its address, key and model name, the Test button, and suggested models beside it. */
export function ProviderCard({
  info,
  provider,
  onChanged,
}: {
  info: RoleInfo;
  provider: Provider;
  onChanged: () => void;
}) {
  const id = useId();
  const readOnly = useReadOnly();
  const form = useRef<HTMLFormElement>(null);
  const [url, setUrl] = useState(provider.url ?? "");
  const [model, setModel] = useState(provider.model ?? "");
  const [key, setKey] = useState("");
  const [clearKey, setClearKey] = useState(false);
  const [busy, setBusy] = useState<"test" | "save" | "reset" | null>(null);
  const [result, setResult] = useState<ProviderTest | null>(null);
  const [problem, setProblem] = useState<{ title: string; detail?: string | undefined } | null>(null);
  const [saved, setSaved] = useState(false);
  const [warning, setWarning] = useState<string | null>(null);
  useRefocusAfterBusy(form, busy !== null);
  const focusAddress = () => {
    form.current?.querySelector<HTMLElement>(`[name="${info.role}-url"]`)?.focus();
  };

  const chip = stateChip(provider);
  const suggestions = suggestionsFor(info.role);
  const dirty = url !== (provider.url ?? "") || model !== (provider.model ?? "") || key !== "" || clearKey;
  const keyBody = clearKey ? { key: "" } : key ? { key } : {};
  const modelBody = model.trim() ? model.trim() : null;

  const test = async () => {
    setBusy("test");
    setProblem(null);
    setSaved(false);
    try {
      const body: { url?: string; key?: string; model?: string | null } = { model: modelBody, ...keyBody };
      if (url.trim()) body.url = url.trim();
      setResult(await api.post("/api/v1/providers/{role}/test", { path: { role: info.role }, body }));
    } catch (err) {
      setResult(null);
      setProblem(describeError(err));
    } finally {
      setBusy(null);
    }
  };

  const save = async (e: SyntheticEvent) => {
    e.preventDefault();
    setBusy("save");
    setProblem(null);
    setSaved(false);
    setWarning(null);
    try {
      const updated = await api.put("/api/v1/providers/{role}", {
        path: { role: info.role },
        body: { url: url.trim() || null, model: modelBody, ...keyBody },
      });
      setKey("");
      setClearKey(false);
      setUrl(updated.url ?? "");
      setModel(updated.model ?? "");
      setSaved(true);
      setWarning(updated.address_warning ?? null);
      onChanged();
    } catch (err) {
      setProblem(describeError(err));
      focusAddress();
    } finally {
      setBusy(null);
    }
  };

  const reset = async () => {
    setBusy("reset");
    setProblem(null);
    setSaved(false);
    try {
      const updated = await api.delete("/api/v1/providers/{role}", { path: { role: info.role } });
      setKey("");
      setClearKey(false);
      setUrl(updated.url ?? "");
      setModel(updated.model ?? "");
      setResult(null);
      onChanged();
    } catch (err) {
      setProblem(describeError(err));
    } finally {
      setBusy(null);
    }
  };

  const switchOff = async () => {
    setBusy("save");
    setProblem(null);
    try {
      await api.put("/api/v1/providers/{role}", { path: { role: info.role }, body: { url: null } });
      setUrl("");
      setModel("");
      setKey("");
      setResult(null);
      onChanged();
    } catch (err) {
      setProblem(describeError(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <section
      aria-labelledby={`${id}-title`}
      className="grid grid-cols-1 gap-6 rounded-lg border border-border bg-surface-1 p-4 sm:p-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]"
      data-testid="provider-card"
      data-role={info.role}
    >
      <div className="flex min-w-0 flex-col gap-4">
        <div className="flex flex-col gap-2">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <h2 id={`${id}-title`} className="text-base font-semibold text-text">
              {info.title}
            </h2>
            <StatusPill tone={chip.tone} className="h-7">
              <span data-testid="state-chip">{chip.label}</span>
            </StatusPill>
            <span className="text-xs text-muted" data-testid="source">
              {SOURCE_WORDS[provider.source]}
              {info.role === "fast" ? " · required" : " · optional"}
            </span>
          </div>
          <p className="text-sm text-text">{info.does}</p>
          <p className="text-xs text-muted">
            <span className="font-medium">Without it:</span> {info.without}
          </p>
          {provider.state === "down" && provider.detail ? (
            <p className="break-words text-xs text-alert-fg" data-testid="down-detail">
              {provider.detail}
            </p>
          ) : null}
        </div>

        <form
          ref={form}
          className="flex flex-col gap-4"
          noValidate
          onSubmit={(e) => {
            void save(e);
          }}
        >
          <Field label="Address" hint="Where the server listens, for example the machine's address and port.">
            {(control) => (
              <Input
                {...control}
                name={`${info.role}-url`}
                inputMode="url"
                autoComplete="off"
                spellCheck={false}
                placeholder={info.placeholder}
                value={url}
                disabled={readOnly}
                onChange={(e) => {
                  setUrl(e.target.value);
                  setSaved(false);
                }}
              />
            )}
          </Field>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <Field
              label="Key (optional)"
              hint={
                readOnly
                  ? "Keys are never shown."
                  : provider.has_key && !clearKey
                    ? "A key is saved. Type to replace it."
                    : "Sent as a bearer key with every request."
              }
            >
              {(control) => (
                <Input
                  {...control}
                  name={`${info.role}-key`}
                  type="password"
                  autoComplete="off"
                  placeholder={provider.has_key && !clearKey ? "•••••••• (saved)" : ""}
                  value={key}
                  disabled={readOnly || clearKey}
                  onChange={(e) => {
                    setKey(e.target.value);
                    setSaved(false);
                  }}
                />
              )}
            </Field>
            {info.role !== "perception" ? (
              <Field label="Model name (optional)" hint="Only for hosted or multi-model servers that need `model`.">
                {(control) => (
                  <Input
                    {...control}
                    name={`${info.role}-model`}
                    autoComplete="off"
                    spellCheck={false}
                    value={model}
                    disabled={readOnly}
                    onChange={(e) => {
                      setModel(e.target.value);
                      setSaved(false);
                    }}
                  />
                )}
              </Field>
            ) : null}
          </div>
          {provider.has_key && !readOnly ? (
            <label className="flex items-center gap-2 text-xs text-muted">
              <input
                type="checkbox"
                checked={clearKey}
                onChange={(e) => {
                  setClearKey(e.target.checked);
                  if (e.target.checked) setKey("");
                }}
              />
              Remove the saved key
            </label>
          ) : null}
          {info.role === "embed" ? <EmbedderNote /> : null}
          {problem ? (
            <ProblemAlert title={problem.title}>{problem.detail}</ProblemAlert>
          ) : null}
          <div className="flex flex-wrap items-center gap-3">
            <Button
              writes
              variant="secondary"
              disabled={busy !== null || (!url.trim() && !provider.configured)}
              onClick={() => {
                void test();
              }}
            >
              {busy === "test" ? "Testing…" : "Test"}
            </Button>
            <Button writes type="submit" disabled={busy !== null || !dirty || (info.role === "fast" && !url.trim())}>
              {busy === "save" ? "Saving…" : "Save"}
            </Button>
            {provider.source === "saved" && provider.environment_url ? (
              <Button
                writes
                variant="ghost"
                disabled={busy !== null}
                onClick={() => {
                  void reset();
                }}
              >
                Reset to environment
              </Button>
            ) : null}
            {provider.source === "saved" && !provider.environment_url ? (
              <Button
                writes
                variant="ghost"
                disabled={busy !== null}
                onClick={() => {
                  void reset();
                }}
              >
                Remove
              </Button>
            ) : null}
            {provider.source === "environment" && info.role !== "fast" ? (
              <Button
                writes
                variant="ghost"
                disabled={busy !== null}
                onClick={() => {
                  void switchOff();
                }}
              >
                Switch off
              </Button>
            ) : null}
            {saved ? (
              <span role="status" className="text-sm text-text" data-testid="saved-note">
                Saved. It is in use now.
              </span>
            ) : null}
            {saved && warning ? (
              <span role="status" className="text-sm text-text" data-testid="address-warning">
                {warning}
              </span>
            ) : null}
          </div>
        </form>

        {result ? (
          <TestResult
            result={result}
            onUseModel={
              readOnly
                ? undefined
                : (name) => {
                    setModel(name);
                  }
            }
          />
        ) : null}
      </div>

      <div className="flex min-w-0 flex-col gap-3" data-testid="suggestions">
        <h3 className="text-sm font-semibold text-text">Suggested models</h3>
        {suggestions.length ? (
          <ul className="flex flex-col gap-3">
            {suggestions.map((s) => (
              <SuggestionCard key={s.id} s={s} />
            ))}
          </ul>
        ) : (
          <p className="text-sm text-muted">
            The perception service is not a model server you point at: it is a small service of its own, with its own
            guide (docs/perception.md) that says what it needs and how to start it. Once it runs, put its address here.
          </p>
        )}
      </div>
    </section>
  );
}
