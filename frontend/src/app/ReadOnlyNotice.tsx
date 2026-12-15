import { useReadOnly } from "@/components/ui/read-only";

import { PageNotice } from "./PageStatus";

/** One line while this sign-in is read-only: what works, and why the change buttons are off. */
export function ReadOnlyNotice() {
  if (!useReadOnly()) return null;
  return (
    <div className="mx-auto w-full max-w-[1440px] px-4 pt-4 sm:px-8">
      <PageNotice tone="paused" title="Read-only sign-in" testId="read-only">
        You can look at everything and search or ask about the past; the buttons that change something are turned off.
      </PageNotice>
    </div>
  );
}
