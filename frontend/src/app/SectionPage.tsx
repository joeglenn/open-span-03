import { EmptyState } from "@/components/states";

import { Page, PageHeader } from "./PageHeader";
import { sectionFor } from "./sections";

/** A top-level screen that has nothing to show yet: its designed empty state. */
export function SectionPage({ path }: { path: string }) {
  const section = sectionFor(path);
  return (
    <Page>
      <PageHeader title={section.label} summary={section.summary} />
      <EmptyState icon={section.icon} title={section.empty.title}>
        {section.empty.body}
      </EmptyState>
    </Page>
  );
}
