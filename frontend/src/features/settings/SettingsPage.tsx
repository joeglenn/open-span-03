import { Moon, Sun } from "lucide-react";
import { useId } from "react";

import { Page, PageHeader } from "@/app/PageHeader";
import { useTheme, type Theme } from "@/lib/theme";
import { cn } from "@/lib/utils";

import { PasswordSection } from "./PasswordSection";
import { SettingsTabs } from "./SettingsTabs";
import { TokensSection } from "./TokensSection";
import { WebhooksSection } from "./WebhooksSection";

function ThemeSection() {
  const id = useId();
  const [theme, setTheme] = useTheme();
  const options: { value: Theme; label: string; icon: typeof Sun }[] = [
    { value: "dark", label: "Dark", icon: Moon },
    { value: "light", label: "Light", icon: Sun },
  ];
  return (
    <section aria-labelledby={`${id}-title`} className="flex flex-col gap-3">
      <h2 id={`${id}-title`} className="text-base font-semibold text-text">
        Appearance
      </h2>
      <div role="radiogroup" aria-labelledby={`${id}-title`} className="flex gap-3">
        {options.map(({ value, label, icon: Icon }) => (
          <label
            key={value}
            className={cn(
              "flex h-10 cursor-pointer items-center gap-2 rounded-md border px-4 text-sm font-medium transition-colors duration-fast ease-out has-focus-visible:outline-2 has-focus-visible:outline-focus",
              theme === value ? "border-accent/60 bg-accent-soft text-text" : "border-border text-muted hover:text-text",
            )}
          >
            <input
              type="radio"
              name={`${id}-theme`}
              value={value}
              checked={theme === value}
              className="sr-only"
              onChange={() => {
                setTheme(value);
              }}
            />
            <Icon aria-hidden="true" className="size-4" /> {label}
          </label>
        ))}
      </div>
      <p className="text-xs text-muted">Stored in this browser. The video stage stays dark in both.</p>
    </section>
  );
}

/** Settings: appearance, password, API tokens, webhooks. */
export function SettingsPage() {
  return (
    <Page>
      <PageHeader title="Settings" summary="Appearance, sign-in, API tokens and webhooks." />
      <div className="flex max-w-5xl flex-col gap-10">
        <SettingsTabs />
        <ThemeSection />
        <PasswordSection />
        <TokensSection />
        <WebhooksSection />
      </div>
    </Page>
  );
}
