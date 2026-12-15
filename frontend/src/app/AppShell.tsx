import { Keyboard, LogOut, Settings } from "lucide-react";
import { useEffect, useRef } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router";

import { Logo } from "@/components/Logo";
import { ThemeToggle } from "@/components/ThemeToggle";
import { Button } from "@/components/ui/button";
import { useSession } from "@/features/auth/session-context";
import { ShortcutsDialog } from "@/features/help/ShortcutsDialog";
import { useShortcutsHelp } from "@/features/help/useShortcutsHelp";
import { CaptureIndicator } from "@/features/live/CaptureControls";

import { ReadOnlyContext } from "@/components/ui/read-only";
import { NoModelNotice } from "./NoModelNotice";
import { ReadOnlyNotice } from "./ReadOnlyNotice";
import { DatabaseAwayNotice } from "./DatabaseAwayNotice";
import { ErrorBoundary } from "./ErrorBoundary";
import { InferencePill } from "./InferencePill";
import { MainNav } from "./MainNav";
import { MobileHeader } from "./MobileHeader";
import { DESKTOP_QUERY, useMediaQuery } from "./useMediaQuery";

export function AppShell() {
  const { session, signOut } = useSession();
  const { pathname } = useLocation();
  const main = useRef<HTMLElement>(null);
  const firstRender = useRef(true);
  const help = useShortcutsHelp();
  const desktop = useMediaQuery(DESKTOP_QUERY, true);

  // After in-app navigation, move focus to the new page so keyboard and screen
  // reader users start at its heading, not at the old link.
  useEffect(() => {
    if (firstRender.current) {
      firstRender.current = false;
      return;
    }
    main.current?.focus();
  }, [pathname]);

  const username = session.status === "signed-in" ? session.user.username : "";
  const readOnly = session.status === "signed-in" && session.user.scope === "read";
  return (
    <ReadOnlyContext value={readOnly}>
    <div className="flex min-h-dvh flex-col">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-50 focus:rounded-md focus:bg-accent focus:px-3 focus:py-2 focus:text-sm focus:font-medium focus:text-accent-contrast"
      >
        Skip to content
      </a>
      <header className="sticky top-0 z-40 border-b border-border bg-surface-0/95 backdrop-blur-sm">
        {desktop ? (
        <div className="flex h-14 items-center gap-3 px-4 min-[1360px]:gap-6 min-[1360px]:px-6">
          <Link
            to="/"
            className="-mx-1.5 flex shrink-0 items-center rounded-md px-1.5 py-1"
            aria-label="Open-Span-03 home"
          >
            <Logo />
          </Link>
          <MainNav className="min-w-0 flex-1" />
          <div className="flex shrink-0 items-center gap-1 min-[1360px]:gap-2">
            <CaptureIndicator />
            <InferencePill />
            <ThemeToggle />
            <Button
              variant="ghost"
              size="icon"
              className="max-[1359px]:size-8"
              aria-label="Keyboard shortcuts"
              title="Keyboard shortcuts (?)"
              onClick={() => {
                help.setOpen(true);
              }}
            >
              <Keyboard aria-hidden="true" />
            </Button>
            <Button asChild variant="ghost" size="icon" className="max-[1359px]:size-8">
              <NavLink to="/settings" aria-label="Settings" title="Settings" className="aria-[current=page]:bg-surface-2 aria-[current=page]:text-text">
                <Settings aria-hidden="true" />
              </NavLink>
            </Button>
            <span className="mx-1 h-6 w-px bg-border max-[1359px]:hidden" aria-hidden="true" />
            <span className="hidden max-w-32 truncate text-sm text-muted min-[1600px]:inline" title={username}>
              {username}
            </span>
            <Button
              variant="ghost"
              size="sm"
              title="Sign out"
              className="max-[1599px]:w-8 max-[1599px]:px-0"
              onClick={() => {
                void signOut();
              }}
            >
              <LogOut aria-hidden="true" />
              <span className="sr-only min-[1600px]:not-sr-only">Sign out</span>
            </Button>
          </div>
        </div>
        ) : (
          <MobileHeader
            key={pathname}
            username={username}
            onSignOut={() => {
              void signOut();
            }}
            onHelp={() => {
              help.setOpen(true);
            }}
          />
        )}
      </header>
      <ShortcutsDialog
        open={help.open}
        onClose={() => {
          help.setOpen(false);
        }}
      />
      <main id="main" ref={main} tabIndex={-1} className="flex-1 outline-none">
        <ReadOnlyNotice />
        <NoModelNotice />
        <DatabaseAwayNotice />
        <ErrorBoundary resetKey={pathname}>
          <Outlet />
        </ErrorBoundary>
      </main>
    </div>
    </ReadOnlyContext>
  );
}
