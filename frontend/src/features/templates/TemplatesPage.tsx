import { Page, PageHeader } from "@/app/PageHeader";
import { PageStatus } from "@/app/PageStatus";
import { sectionFor } from "@/app/sections";
import { PlacesTabs } from "@/features/webcams/PlacesTabs";

import { CameraTemplatesSection } from "./CameraTemplatesSection";
import { DemoClipsSection } from "./DemoClipsSection";

/**
 * Camera templates (sets of questions for a kind of camera, used with your own stream link) with
 * the demo clips in their own small section below.
 */
export function TemplatesPage() {
  const section = sectionFor("/templates");
  return (
    <Page>
      <PageHeader title={section.label} summary={section.summary} />
      <PlacesTabs />
      <PageStatus pausedText="You can still make streams and templates; questions are answered once a model is back." />
      <CameraTemplatesSection />
      <DemoClipsSection />
    </Page>
  );
}
