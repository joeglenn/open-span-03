import { useCallback } from "react";

import { Page, PageHeader } from "@/app/PageHeader";
import { RefreshNotice } from "@/app/PageStatus";
import { ErrorState, LoadingState } from "@/components/states";
import { api } from "@/lib/api/client";
import { describeError } from "@/lib/api/messages";
import { useApi } from "@/lib/api/useApi";

import { SettingsTabs } from "../settings/SettingsTabs";
import { ProviderCard } from "./ProviderCard";
import { ROLES } from "./roles";

const POLL_MS = 10_000;

/** Settings > Models: where each model lives. The app downloads and starts no models itself. */
export function ModelsPage() {
  const load = useCallback((signal: AbortSignal) => api.get("/api/v1/providers", { signal }), []);
  const providers = useApi(load, { pollMs: POLL_MS });

  return (
    <Page>
      <PageHeader title="Settings" summary="Models: where Open-Span-03 finds the model servers it asks." />
      <div className="flex max-w-6xl flex-col gap-6">
        <SettingsTabs />
        <p className="text-sm text-text" data-testid="support-note">
          Open-Span-03 does not download or start models. Point it at a model server you run, on this machine or another.
          llama.cpp&apos;s <span className="font-mono text-xs">llama-server</span> is what it is built and tested
          against; other OpenAI-style servers may work through the generic route but are untested and unsupported.
        </p>
        <RefreshNotice of={providers} />
        {providers.state === "loading" ? <LoadingState label="Loading models" /> : null}
        {providers.state === "error" ? (
          <ErrorState title={describeError(providers.error).title} onRetry={providers.reload}>
            {describeError(providers.error).detail}
          </ErrorState>
        ) : null}
        {providers.state === "ready"
          ? ROLES.map((info) => {
              const provider = providers.data.providers.find((p) => p.role === info.role);
              if (!provider) return null;
              return (
                <ProviderCard
                  key={info.role}
                  info={info}
                  provider={provider}
                  onChanged={providers.reload}
                />
              );
            })
          : null}
      </div>
    </Page>
  );
}
