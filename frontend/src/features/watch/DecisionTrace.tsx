import { useCallback, useState } from "react";

import { api } from "@/lib/api/client";
import { describeError } from "@/lib/api/messages";
import { useApi } from "@/lib/api/useApi";
import { formatTimecode } from "@/lib/time";

/** How far back the trace looks from the run's newest beat at the moment it is opened. */
export const TRACE_WINDOW_MS = 10_000;
const SHOWN = 12;

/**
 * The newest exact decision rows of one ask (`GET /runs/{run}/decisions/rows`): the
 * answer, its confidence, the probability mass on the ask's options and the readout
 * route, for checking how the model is read. Only in the Advanced view.
 */
export function DecisionTrace({ runId, askId, headMs }: { runId: string; askId: string; headMs: number }) {
  // The head of a live run moves several times a second; each move would start the load again.
  const [openedAt] = useState(headMs);
  const load = useCallback(
    (signal: AbortSignal) =>
      api.get("/api/v1/runs/{run_id}/decisions/rows", {
        path: { run_id: runId },
        query: { ask_id: askId, from_ms: Math.max(0, Math.round(openedAt - TRACE_WINDOW_MS)), limit: 200 },
        signal,
      }),
    [runId, askId, openedAt],
  );
  const rows = useApi(load);
  const items = rows.state === "ready" ? rows.data.items.slice(-SHOWN).reverse() : [];
  return (
    <section aria-label="Decision trace" className="flex flex-col gap-2" data-testid="decision-trace">
      <h3 className="text-sm font-semibold text-text">Decision trace</h3>
      <p className="text-xs text-muted">
        The newest readings of this ask. Covered mass is the probability the model put on the ask&apos;s own options; a
        low value means the answer is a weak reading.
      </p>
      {rows.state === "loading" ? <p className="text-xs text-muted">Loading…</p> : null}
      {rows.state === "error" ? <p className="text-xs text-alert-fg">{describeError(rows.error).title}</p> : null}
      {rows.state === "ready" && !items.length ? <p className="text-xs text-muted">No readings in the last 10 s of the run.</p> : null}
      {items.length ? (
        <div className="overflow-x-auto rounded-md border border-border">
          <table className="w-full text-left font-mono text-xs tabular-nums">
            <thead className="border-b border-border font-sans text-muted">
              <tr>
                <th scope="col" className="px-2 py-1.5 font-medium">Time</th>
                <th scope="col" className="px-2 py-1.5 font-medium">Answer</th>
                <th scope="col" className="px-2 py-1.5 text-right font-medium">Conf.</th>
                <th scope="col" className="px-2 py-1.5 text-right font-medium">Covered</th>
                <th scope="col" className="px-2 py-1.5 font-medium">Route</th>
                <th scope="col" className="px-2 py-1.5 text-right font-medium">ms</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border text-text">
              {items.map((d) => (
                <tr key={`${String(d.t_ms)}-${d.ask_id}`} className={d.carried ? "text-muted" : undefined}>
                  <td className="px-2 py-1">{formatTimecode(d.t_ms)}</td>
                  <td className="px-2 py-1">{d.carried ? "carried" : (d.answer ?? "cannot tell")}</td>
                  <td className="px-2 py-1 text-right">{Math.round(d.confidence * 100)}%</td>
                  <td className="px-2 py-1 text-right">{d.covered_mass == null ? "–" : d.covered_mass.toFixed(2)}</td>
                  <td className="px-2 py-1">{d.readout_route ?? "–"}</td>
                  <td className="px-2 py-1 text-right">{Math.round(d.latency_ms)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </section>
  );
}
