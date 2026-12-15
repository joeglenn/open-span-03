import { LayoutTemplate } from "lucide-react";
import { useCallback } from "react";

import { Page, PageHeader } from "@/app/PageHeader";
import { PageStatus } from "@/app/PageStatus";
import { sectionFor } from "@/app/sections";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { api } from "@/lib/api/client";
import { describeError } from "@/lib/api/messages";
import { useApi } from "@/lib/api/useApi";

import { PlacesTabs } from "@/features/webcams/PlacesTabs";
import { TemplateCard } from "./TemplateCard";

/**
 * The templates gallery: ready-made scenarios (questions plus a public demo clip). Get
 * the clip, pick batch or live, Run opens the Watch view on the new run.
 */
export function TemplatesPage() {
  const section = sectionFor("/templates");
  const load = useCallback((signal: AbortSignal) => api.get("/api/v1/templates", { signal }), []);
  const templates = useApi(load);
  const { reload } = templates;
  // A finished download changes `clip_available`: read the list again.
  const onChanged = useCallback(() => {
    reload();
  }, [reload]);

  return (
    <Page>
      <PageHeader title={section.label} summary={section.summary} />
      <PlacesTabs />
      <PageStatus pausedText="You can still get the clips; running a template needs inference to answer." />
      {templates.state === "loading" ? <LoadingState label="Loading the templates" /> : null}
      {templates.state === "error" ? (
        <ErrorState title={describeError(templates.error).title} onRetry={templates.reload}>
          {describeError(templates.error).detail}
        </ErrorState>
      ) : null}
      {templates.state === "ready" && templates.data.length === 0 ? (
        <EmptyState icon={LayoutTemplate} title={section.empty.title}>
          {section.empty.body}
        </EmptyState>
      ) : null}
      {templates.state === "ready" && templates.data.length > 0 ? (
        <ul className="grid grid-cols-1 gap-6 min-[1100px]:grid-cols-2" aria-label="Templates">
          {templates.data.map((template) => (
            <li key={template.id} className="flex min-w-0 flex-col [&>*]:flex-1">
              <TemplateCard template={template} onChanged={onChanged} />
            </li>
          ))}
        </ul>
      ) : null}
    </Page>
  );
}
