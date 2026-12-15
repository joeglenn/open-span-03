import { LayoutTemplate, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router";

import { EmptyState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { useReadOnly } from "@/components/ui/read-only";

/**
 * The way into a template, the quickest route to data on every empty page. A template creates a
 * stream, so a read-only sign-in gets a switched-off button with the reason, like the other
 * buttons that change something (a link cannot be switched off).
 */
export function TemplatesLink({ variant = "primary" }: { variant?: "primary" | "secondary" }) {
  const readOnly = useReadOnly();
  if (readOnly) {
    return (
      <Button writes variant={variant}>
        <LayoutTemplate aria-hidden="true" />
        Try a template
      </Button>
    );
  }
  return (
    <Button asChild variant={variant}>
      <Link to="/templates">
        <LayoutTemplate aria-hidden="true" />
        Try a template
      </Link>
    </Button>
  );
}

/**
 * The empty state of a page that fills up once something is watched: what will appear
 * here, then the same two ways to get going (a template, or the page's own first step).
 */
export function OnboardingEmpty({
  icon,
  title,
  children,
  first,
}: {
  icon: LucideIcon;
  title: string;
  children: ReactNode;
  /** The page's own first step (a camera, an upload): the primary action when given. */
  first?: ReactNode;
}) {
  return (
    <div data-testid="onboarding-empty">
      <EmptyState
        icon={icon}
        title={title}
        action={
          <>
            {first}
            <TemplatesLink variant={first ? "secondary" : "primary"} />
          </>
        }
      >
        {children}
      </EmptyState>
    </div>
  );
}
