import { NavLink } from "react-router";

import { cn } from "@/lib/utils";

const TABS = [
  { to: "/settings", label: "General", end: true },
  { to: "/settings/models", label: "Models", end: false },
] as const;

/** Settings has two pages: sign-in, tokens and webhooks; and the models. */
export function SettingsTabs() {
  return (
    <nav aria-label="Settings sections" className="flex gap-2 border-b border-border">
      {TABS.map((t) => (
        <NavLink
          key={t.to}
          to={t.to}
          end={t.end}
          className={({ isActive }) =>
            cn(
              "-mb-px inline-flex h-10 items-center border-b-2 px-4 text-sm font-medium focus-visible:outline-2 focus-visible:outline-focus",
              isActive ? "border-accent text-text" : "border-transparent text-muted hover:text-text",
            )
          }
        >
          {t.label}
        </NavLink>
      ))}
    </nav>
  );
}
