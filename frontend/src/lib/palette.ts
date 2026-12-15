import { useMemo } from "react";

import { useTheme } from "./theme";

/** Token colours for canvas drawing (canvas cannot read CSS variables itself). */
export type Palette = {
  surface0: string;
  surface1: string;
  surface2: string;
  border: string;
  borderStrong: string;
  text: string;
  muted: string;
  accent: string;
  accentContrast: string;
  yes: string;
  no: string;
  unsure: string;
  alert: string;
  alertFg: string;
  stage: string;
  stageAccent: string;
};

const VARS: Record<keyof Palette, string> = {
  surface0: "--os-surface-0",
  surface1: "--os-surface-1",
  surface2: "--os-surface-2",
  border: "--os-border",
  borderStrong: "--os-border-strong",
  text: "--os-text",
  muted: "--os-text-muted",
  accent: "--os-accent",
  accentContrast: "--os-accent-contrast",
  yes: "--os-yes",
  no: "--os-no",
  unsure: "--os-unsure",
  alert: "--os-alert",
  alertFg: "--os-alert-fg",
  stage: "--os-stage",
  stageAccent: "--os-stage-accent",
};

/** Dark-theme values, used where styles cannot be read (tests). */
const FALLBACK: Palette = {
  surface0: "#0b0d10",
  surface1: "#12151a",
  surface2: "#171b21",
  border: "#232831",
  borderStrong: "#687282",
  text: "#e6e9ee",
  muted: "#9aa3af",
  accent: "#4fd1c5",
  accentContrast: "#0b0d10",
  yes: "#34d399",
  no: "#64748b",
  unsure: "#f59e0b",
  alert: "#f43f5e",
  alertFg: "#fb7185",
  stage: "#05070a",
  stageAccent: "#4fd1c5",
};

export function readPalette(): Palette {
  if (typeof document === "undefined") return FALLBACK;
  const style = getComputedStyle(document.documentElement);
  const out = { ...FALLBACK };
  for (const key of Object.keys(VARS) as (keyof Palette)[]) {
    const value = style.getPropertyValue(VARS[key]).trim();
    if (value) out[key] = value;
  }
  return out;
}

/** The palette of the current theme; changes when the theme does. */
export function usePalette(): Palette {
  const [theme] = useTheme();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  return useMemo(() => readPalette(), [theme]);
}
