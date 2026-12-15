import { ExternalLink } from "lucide-react";

import type { TemplateClip } from "@/lib/api/types";

/**
 * Where a clip comes from and under which licence, from `clip.sources`: the licences ask
 * for attribution (CC BY) or notice (CDLA). Everything is shown as the API gives it.
 */
export function ClipSources({ clip, templateName }: { clip: TemplateClip | null; templateName: string }) {
  if (!clip) {
    return <p className="text-xs text-muted">This template ships without a clip.</p>;
  }
  return (
    <details className="group text-xs" data-testid="clip-sources">
      <summary className="cursor-pointer text-muted select-none hover:text-text">
        Clip source and licence<span className="sr-only"> of {templateName}</span>
      </summary>
      <ul className="mt-3 flex flex-col gap-4">
        {clip.sources.map((source) => (
          <li key={source.page_url + source.title} className="flex flex-col gap-1.5 border-l-2 border-border pl-3">
            <p className="text-sm font-medium text-text">{source.title}</p>
            <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-muted">
              <dt>Author</dt>
              <dd className="text-text">{source.author}</dd>
              <dt>Licence</dt>
              <dd className="text-text">
                <a
                  href={source.license_url}
                  target="_blank"
                  rel="noreferrer noopener"
                  className="inline-flex items-center gap-1 underline underline-offset-2"
                >
                  {source.license}
                  <ExternalLink aria-hidden="true" className="size-3" />
                  <span className="sr-only"> (opens in a new tab)</span>
                </a>
                <span className="mt-0.5 block text-muted">“{source.license_quote}”</span>
              </dd>
              <dt>Changes</dt>
              <dd className="text-text">{source.changes}</dd>
              <dt>Source</dt>
              <dd className="min-w-0 text-text">
                <a
                  href={source.page_url}
                  target="_blank"
                  rel="noreferrer noopener"
                  className="inline-flex max-w-full items-center gap-1 underline underline-offset-2"
                >
                  <span className="truncate">{source.page_url}</span>
                  <ExternalLink aria-hidden="true" className="size-3 shrink-0" />
                  <span className="sr-only"> (opens in a new tab)</span>
                </a>
              </dd>
              <dt>Checked</dt>
              <dd className="font-mono text-text tabular-nums">{source.checked}</dd>
            </dl>
          </li>
        ))}
      </ul>
    </details>
  );
}
