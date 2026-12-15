import { Archive, ArchiveRestore } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";

import { useWatchApi } from "./api-context";
import type { Ask } from "./api/types";

/**
 * The archived asks of a stream (`GET /asks?include_archived=true`, `archived: true`): retired,
 * switched off, hidden from the list, with everything they read kept. Restoring brings one back
 * (still off until it is switched on). Not shown when there are none.
 */
export function ArchivedAsks({ streamId, refreshKey, onRestore }: { streamId: string; refreshKey: number; onRestore: (ask: Ask) => void }) {
  const api = useWatchApi();
  const [archived, setArchived] = useState<Ask[]>([]);
  useEffect(() => {
    const controller = new AbortController();
    api.listAsks(streamId, controller.signal, true).then(
      (list) => {
        setArchived(list.filter((a) => a.archived === true));
      },
      () => undefined,
    );
    return () => {
      controller.abort();
    };
  }, [api, streamId, refreshKey]);
  if (!archived.length) return null;
  return (
    <details className="rounded-lg border border-border bg-surface-1 px-4 py-3 text-sm" data-testid="archived-asks">
      <summary className="flex cursor-pointer items-center gap-2 font-medium text-text select-none">
        <Archive aria-hidden="true" className="size-4 text-muted" />
        Archived ({archived.length})
      </summary>
      <p className="mt-2 text-xs text-muted">Stopped and hidden. What they read stays in the runs and events. Restoring one brings it back switched off.</p>
      <ul className="mt-2 flex flex-col divide-y divide-border">
        {archived.map((a) => (
          <li key={a.id} className="flex items-center justify-between gap-3 py-2">
            <span className="min-w-0 text-text">{a.question}</span>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => {
                onRestore(a);
              }}
            >
              <ArchiveRestore aria-hidden="true" /> Restore
            </Button>
          </li>
        ))}
      </ul>
    </details>
  );
}
