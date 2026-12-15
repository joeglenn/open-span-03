import { Switch } from "@/components/ui/switch";
import { StatusPill } from "@/components/StatusPill";

import { highDetailItems, highDetailView, HIGH_DETAIL_DOCS, HIGH_DETAIL_SENTENCE, type HighDetail } from "./highDetail";

/**
 * The High detail switch of a stream, with one plain sentence. Not set up on this install: it is
 * shown, disabled, and says where the setup is described (never hidden). It shows the setting
 * only: that a stream set to high runs on standard is said once, by the chip in the Watch header
 * and the one quiet note under the picture, not here.
 */
export function HighDetailSwitch({
  checked,
  onChange,
  highDetail,
  busy = false,
  error,
}: {
  checked: boolean;
  onChange: (on: boolean) => void;
  /** `high_detail` of the system status; undefined while it loads. */
  highDetail: HighDetail | undefined | "loading";
  busy?: boolean;
  error?: string | null;
}) {
  const loading = highDetail === "loading";
  const configured = !loading && highDetail?.configured === true;
  const items = highDetailItems({ highDetail, checked, error });
  const view = highDetailView(loading ? undefined : highDetail);
  return (
    <div className="flex flex-col gap-2" data-testid="high-detail">
      <label className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm font-medium text-text">
        <Switch
          checked={checked}
          disabled={(!configured && !checked) || busy}
          onChange={(e) => {
            onChange(e.target.checked);
          }}
          aria-describedby="high-detail-sentence"
        />
        <span className="whitespace-nowrap">High detail</span>
        {!loading && !configured ? <StatusPill tone="idle">Not set up on this install</StatusPill> : null}
      </label>
      <p id="high-detail-sentence" className="text-xs text-muted">
        {HIGH_DETAIL_SENTENCE}
      </p>
      {!loading && !configured ? (
        <p className="text-xs text-muted" data-testid="high-detail-not-set-up">
          Setting up a second fast server for it is described in {HIGH_DETAIL_DOCS}.
        </p>
      ) : null}
      {items.some((i) => i.id === "high-detail-down") ? (
        <p role="note" className="text-xs text-unsure-fg" data-settings-item="note">
          {view.label}: {view.note}
        </p>
      ) : null}
      {items.some((i) => i.id === "high-detail-error") ? (
        <p role="alert" className="text-xs text-alert-fg" data-settings-item="problem">
          {error}
        </p>
      ) : null}
    </div>
  );
}
