import { MapPinOff } from "lucide-react";
import { Link } from "react-router";

import { EmptyState } from "@/components/states";
import { Button } from "@/components/ui/button";

import { Page, PageHeader } from "./PageHeader";

export function NotFoundPage() {
  return (
    <Page>
      <PageHeader title="Page not found" summary="This address does not match any screen." />
      <EmptyState
        icon={MapPinOff}
        title="Nothing lives here"
        action={
          <Button asChild variant="secondary">
            <Link to="/live">Go to Live</Link>
          </Button>
        }
      >
        Check the address, or pick a screen from the navigation above.
      </EmptyState>
    </Page>
  );
}
