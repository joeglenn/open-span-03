import { Keyboard, LogOut, Menu, Moon, Settings, Sun, X } from "lucide-react";
import { useId, useState } from "react";
import { Link, NavLink } from "react-router";

import { LogoMark } from "@/components/Logo";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { CaptureIndicator } from "@/features/live/CaptureControls";
import { useTheme } from "@/lib/theme";
import { cn } from "@/lib/utils";

import { InferencePill } from "./InferencePill";
import { SECTIONS } from "./sections";

const ROW = "flex h-11 w-full items-center gap-3 rounded-md px-3 text-sm font-medium transition-colors duration-fast ease-out";

/**
 * The header below 1024 px: the mark, the inference pill and a menu button. The menu is a
 * sheet on the shared modal (focus trap, Escape and the backdrop close it); it closes when
 * the page changes (the shell remounts the header per path). Touch targets are 44 px.
 */
export function MobileHeader({
  username,
  onSignOut,
  onHelp,
  defaultOpen = false,
}: {
  username: string;
  onSignOut: () => void;
  onHelp: () => void;
  /** For the story: start with the sheet open. */
  defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const [theme, setTheme] = useTheme();
  const menuId = useId();
  const titleId = `${menuId}-title`;
  const close = () => {
    setOpen(false);
  };

  const next = theme === "dark" ? "light" : "dark";
  return (
    <div className="flex h-14 items-center gap-2 px-3" data-testid="mobile-header">
      <Link to="/" className="-ml-1 flex size-11 shrink-0 items-center justify-center rounded-md" aria-label="Open-Span-03 home">
        <LogoMark />
      </Link>
      <div className="flex min-w-0 flex-1 justify-end">
        <InferencePill />
      </div>
      <CaptureIndicator variant="bar" />
      <Button
        variant="ghost"
        size="icon"
        className="size-11 shrink-0"
        aria-label="Menu"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={menuId}
        onClick={() => {
          setOpen(true);
        }}
      >
        <Menu aria-hidden="true" />
      </Button>
      <Modal
        id={menuId}
        open={open}
        onClose={close}
        labelledBy={titleId}
        testId="mobile-menu"
        className="m-0 ml-auto h-dvh max-h-dvh w-[min(20rem,100vw)] overflow-y-auto border-l border-border bg-surface-1"
      >
        <div className="flex min-h-full flex-col gap-4 p-3">
          <div className="flex items-center justify-between gap-2 pl-3">
            <h2 id={titleId} className="text-base font-semibold text-text">
              Menu
            </h2>
            <Button variant="ghost" size="icon" className="size-11" aria-label="Close the menu" onClick={close}>
              <X aria-hidden="true" />
            </Button>
          </div>
          <nav aria-label="Main">
            <ul className="flex flex-col gap-0.5">
              {SECTIONS.map(({ path, label, icon: Icon }) => (
                <li key={path}>
                  <NavLink
                    to={path}
                    end={path === "/"}
                    onClick={close}
                    className={({ isActive }) => cn(ROW, isActive ? "bg-surface-2 text-text" : "text-muted hover:bg-surface-2/60 hover:text-text")}
                  >
                    {({ isActive }) => (
                      <>
                        <Icon aria-hidden="true" className={cn("size-4", isActive ? "text-accent" : "text-muted")} />
                        {label}
                      </>
                    )}
                  </NavLink>
                </li>
              ))}
            </ul>
          </nav>
          <div className="mt-auto flex flex-col gap-0.5 border-t border-border pt-3">
            <CaptureIndicator variant="menu" />
            <button type="button" className={cn(ROW, "text-muted hover:bg-surface-2/60 hover:text-text")} onClick={() => { setTheme(next); }}>
              {theme === "dark" ? <Sun aria-hidden="true" className="size-4" /> : <Moon aria-hidden="true" className="size-4" />}
              Switch to {next} theme
            </button>
            <button
              type="button"
              className={cn(ROW, "text-muted hover:bg-surface-2/60 hover:text-text")}
              onClick={() => {
                close();
                onHelp();
              }}
            >
              <Keyboard aria-hidden="true" className="size-4" /> Keyboard shortcuts
            </button>
            <NavLink to="/settings" onClick={close} className={({ isActive }) => cn(ROW, isActive ? "bg-surface-2 text-text" : "text-muted hover:bg-surface-2/60 hover:text-text")}>
              <Settings aria-hidden="true" className="size-4" /> Settings
            </NavLink>
            <p className="truncate px-3 pt-2 text-xs text-muted" title={username}>
              Signed in as {username}
            </p>
            <button type="button" className={cn(ROW, "text-muted hover:bg-surface-2/60 hover:text-text")} onClick={onSignOut}>
              <LogOut aria-hidden="true" className="size-4" /> Sign out
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
