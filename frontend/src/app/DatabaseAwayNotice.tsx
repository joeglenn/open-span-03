import { useDatabaseAway } from "@/lib/api/databaseAway";

import { PageNotice } from "./PageStatus";

/**
 * One calm notice for the whole app while the API's database is not answering (503
 * `database.unavailable`). Pages keep what they show and ask again by themselves; this goes
 * as soon as any request works again.
 */
export function DatabaseAwayNotice() {
  const away = useDatabaseAway();
  if (!away) return null;
  return (
    <div className="mx-auto w-full max-w-[1440px] px-4 pt-4 sm:px-8">
      <PageNotice tone="database" title="The database is not answering" testId="database-away">
        Open-Span-03 is trying again by itself. Cameras keep being watched and alerts are held until it is back; what is on screen may be out of date.
      </PageNotice>
    </div>
  );
}
