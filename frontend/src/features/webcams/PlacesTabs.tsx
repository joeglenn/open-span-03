import { NavLink } from "react-router";

import { cn } from "@/lib/utils";

/**
 * Two places to start from: camera templates (your own stream link, with the questions of a kind of
 * camera; the demo clips are a small section there) and the public webcams. A tab pair on both
 * pages instead of a tenth item in the nav, which has no room left at 1024 px.
 */
export function PlacesTabs() {
  const tab = ({ isActive }: { isActive: boolean }) =>
    cn(
      "inline-flex h-9 items-center rounded-md px-4 text-sm font-medium transition-colors",
      isActive ? "bg-surface-2 text-text" : "text-muted hover:bg-surface-2/60 hover:text-text",
    );
  return (
    <nav aria-label="Something to watch" className="flex w-fit gap-1 rounded-lg border border-border bg-surface-1 p-1" data-testid="places-tabs">
      <NavLink to="/templates" className={tab}>
        Templates
      </NavLink>
      <NavLink to="/webcams" className={tab}>
        Public cams
      </NavLink>
    </nav>
  );
}
