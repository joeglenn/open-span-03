import { Link, useLocation } from "react-router";

import { Button } from "@/components/ui/button";

import { PageNotice } from "./PageStatus";
import { useNoFastModel } from "./useNoFastModel";

/**
 * The first-run banner: Open-Span-03 is installed and signed in, but no model server is set up.
 * Calm, not an error: it says what is missing and leads to Settings > Models.
 */
export function NoModelNotice() {
  const missing = useNoFastModel();
  const { pathname } = useLocation();
  if (!missing || pathname.startsWith("/settings")) return null;
  return (
    <div className="mx-auto w-full max-w-[1440px] px-4 pt-4 sm:px-8">
      <PageNotice
        tone="paused"
        title="No model is connected yet"
        testId="no-model"
        action={
          <Button asChild size="sm">
            <Link to="/settings/models">Set up a model</Link>
          </Button>
        }
      >
        Open-Span-03 needs a fast model to read pictures. Point it at a model server you run; the page also suggests models.
      </PageNotice>
    </div>
  );
}
