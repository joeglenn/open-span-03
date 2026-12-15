import { ScanSearch } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";

import { LinkPreview } from "./LinkPreview";
import { looksLikeLink, type LinkCheckState } from "./useLinkCheck";

/**
 * One box for any link: an RTSP address, an HLS or MJPEG address, a YouTube Live link or a
 * webcam page. It is checked after a paste, after a pause in typing, or with the Check button,
 * and the answer is a preview card under the box.
 */
export function LinkField({
  label,
  name = "uri",
  value,
  onChange,
  state,
  onCheck,
  error,
  hint,
  placeholder,
}: {
  label: string;
  name?: string;
  value: string;
  onChange: (value: string) => void;
  state: LinkCheckState;
  onCheck: () => void;
  error?: string | undefined;
  hint?: ReactNode;
  placeholder?: string;
}) {
  const checking = state.kind === "checking";
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <Field label={label} error={error} hint={hint}>
        {(control) => (
          <div className="flex gap-2">
            <Input
              {...control}
              name={name}
              value={value}
              type="text"
              inputMode="url"
              spellCheck={false}
              autoComplete="off"
              placeholder={placeholder ?? "rtsp://, https://… or a YouTube Live link"}
              className="font-mono"
              onChange={(e) => {
                onChange(e.target.value);
              }}
              onPaste={() => {
                // The pasted text is in the box a moment later; the hook checks it at once.
                window.setTimeout(onCheck, 0);
              }}
            />
            <Button
              variant="secondary"
              className="shrink-0"
              disabled={checking || !looksLikeLink(value)}
              onClick={onCheck}
              title="Check what this link is, without adding it"
            >
              <ScanSearch aria-hidden="true" /> {checking ? "Checking…" : "Check"}
            </Button>
          </div>
        )}
      </Field>
      <LinkPreview state={state} />
    </div>
  );
}
