import { NavLink } from "react-router";

import { cn } from "@/lib/utils";

import { SECTIONS } from "./sections";

export function MainNav({ className }: { className?: string }) {
  return (
    <nav aria-label="Main" className={className}>
      <ul className="flex items-center gap-0.5 min-[1360px]:gap-1">
        {SECTIONS.map(({ path, label, icon: Icon }) => (
          <li key={path}>
            <NavLink
              to={path}
              end={path === "/"}
              className={({ isActive }) =>
                cn(
                  "group inline-flex h-8 items-center gap-2 rounded-md px-2 text-sm font-medium min-[1360px]:px-3",
                  "transition-colors duration-fast ease-out",
                  isActive ? "bg-surface-2 text-text" : "text-muted hover:bg-surface-2/60 hover:text-text",
                )
              }
            >
              {({ isActive }) => (
                <>
                  <Icon
                    aria-hidden="true"
                    className={cn(
                      "hidden size-4 min-[1600px]:block",
                      isActive ? "text-accent" : "text-muted group-hover:text-text",
                    )}
                  />
                  {label}
                </>
              )}
            </NavLink>
          </li>
        ))}
      </ul>
    </nav>
  );
}
