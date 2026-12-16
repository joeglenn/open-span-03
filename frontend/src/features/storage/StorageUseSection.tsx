import { Database } from "lucide-react";

import type { SystemStatus } from "@/lib/api/types";
import { formatDateTime } from "@/lib/format";

import { formatBytes } from "@/features/system/storage";

import { growthText, oldestText, retentionCell, retentionPassLine } from "./retention";

/**
 * Disk use per stream, largest first, with each stream's retention, growth a day and oldest kept data,
 * and the totals beside the free space. The figures come from a background refresh (`as_of`); nothing
 * here deletes anything.
 */
export function StorageUseSection({ status }: { status: SystemStatus }) {
  const s = status.storage;
  if (!s) return null;
  const usage = s.usage ?? null;
  const pass = retentionPassLine(s.retention, s.age);
  return (
    <section aria-labelledby="storage-use-heading" className="flex flex-col gap-3" data-testid="storage-use">
      <h2 id="storage-use-heading" className="text-base font-semibold text-text">
        Disk use per stream
      </h2>
      <div className="flex flex-col gap-4 rounded-lg border border-border bg-surface-1 p-4">
        {usage === null ? (
          <p className="text-sm text-muted" data-testid="storage-use-pending">
            The figures are worked out in the background, the first time about a minute after the app starts. They show here then.
          </p>
        ) : (
          <>
            <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-3" data-testid="storage-use-totals">
              <div className="flex flex-col">
                <dt className="text-xs text-muted">Pictures on disk</dt>
                <dd className="font-mono tabular-nums text-text">{formatBytes(usage.frames_bytes)}</dd>
              </div>
              <div className="flex flex-col">
                <dt className="text-xs text-muted">Database</dt>
                <dd className="font-mono tabular-nums text-text">{formatBytes(usage.database_bytes)}</dd>
              </div>
              <div className="flex flex-col">
                <dt className="text-xs text-muted">Free on the data disk</dt>
                <dd className="font-mono tabular-nums text-text">
                  {formatBytes(s.free_bytes)} <span className="font-sans text-xs text-muted">of {formatBytes(s.total_bytes)}</span>
                </dd>
              </div>
            </dl>
            {usage.streams.length === 0 ? (
              <p className="text-sm text-muted">No streams yet.</p>
            ) : (
              <ul className="flex flex-col divide-y divide-border" aria-label="Streams by disk use" data-testid="storage-use-streams">
                {usage.streams.map((u) => (
                  <li key={u.stream_id} className="flex flex-col gap-2 py-3 first:pt-0 last:pb-0" data-testid="storage-use-row" data-stream-id={u.stream_id}>
                    <p className="flex flex-wrap items-baseline gap-x-2 text-sm">
                      <Database aria-hidden="true" className="size-3.5 shrink-0 self-center text-muted" />
                      <span className="font-medium break-all text-text">{u.name}</span>
                      <span className="font-mono text-xs tabular-nums text-muted">{formatBytes(u.total_bytes)}</span>
                    </p>
                    <dl className="grid grid-cols-2 gap-x-6 gap-y-1 text-xs md:grid-cols-4">
                      <div className="flex flex-col">
                        <dt className="text-muted">Keeps</dt>
                        <dd className="text-text" data-testid="storage-use-keeps">
                          {retentionCell(u.retention_days, u.retention_hold_until)}
                        </dd>
                      </div>
                      <div className="flex flex-col">
                        <dt className="text-muted">Grows</dt>
                        <dd className="text-text" data-testid="storage-use-growth">
                          {growthText(u)}
                        </dd>
                      </div>
                      <div className="flex flex-col">
                        <dt className="text-muted">Pictures, database</dt>
                        <dd className="font-mono tabular-nums text-text">
                          {formatBytes(u.frames_bytes)}, about {formatBytes(u.database_bytes)}
                        </dd>
                      </div>
                      <div className="flex flex-col">
                        <dt className="text-muted">Oldest kept</dt>
                        <dd className="text-text">{oldestText(u)}</dd>
                      </div>
                    </dl>
                  </li>
                ))}
              </ul>
            )}
            <p className="text-xs text-muted" data-testid="storage-use-asof">
              As of {formatDateTime(usage.as_of)}; worked out again every 30 minutes. The database share of each stream is an estimate from its rows. Set how long a stream keeps its history in its settings on the Watch page or on Monitors.
            </p>
          </>
        )}
        {pass ? (
          <p className="text-xs text-muted" data-testid="storage-use-retention">
            {pass}
          </p>
        ) : null}
      </div>
    </section>
  );
}
