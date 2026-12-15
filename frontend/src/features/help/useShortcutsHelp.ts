import { useEffect, useState } from "react";

import { matchShortcut, ownsKey } from "@/lib/shortcuts";

/** `?` opens the shortcut list from anywhere (not while typing); returns its state. */
export function useShortcutsHelp(): { open: boolean; setOpen: (open: boolean) => void } {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || ownsKey(e.target, e.key)) return;
      const hit = matchShortcut("global", { key: e.key, code: e.code, ctrl: e.ctrlKey, meta: e.metaKey, alt: e.altKey, shift: e.shiftKey });
      if (hit?.shortcut.id !== "help") return;
      e.preventDefault();
      setOpen(true);
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
    };
  }, []);
  return { open, setOpen };
}
