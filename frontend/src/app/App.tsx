import { Route, Routes } from "react-router";

import { LoginPage } from "@/features/auth/LoginPage";
import { LibraryPage } from "@/features/library/LibraryPage";
import { RequireSession } from "@/features/auth/RequireSession";
import { SessionProvider } from "@/features/auth/SessionProvider";
import { SetupPage } from "@/features/auth/SetupPage";
import { EventsPage } from "@/features/events/EventsPage";
import { OverviewPage } from "@/features/overview/OverviewPage";
import { WebcamsPage } from "@/features/webcams/WebcamsPage";
import { TemplatesPage } from "@/features/templates/TemplatesPage";
import { MemoryPage } from "@/features/memory/MemoryPage";
import { MonitorsPage } from "@/features/monitors/MonitorsPage";
import { ModelsPage } from "@/features/models/ModelsPage";
import { SettingsPage } from "@/features/settings/SettingsPage";
import { LivePage } from "@/features/watch/LivePage";

import { AppShell } from "./AppShell";
import { NotFoundPage } from "./NotFoundPage";
import { SECTIONS } from "./sections";
import { SectionPage } from "./SectionPage";
import { SystemPage } from "./SystemPage";

/** Sections with their own page; the rest show their designed empty state. */
const OWN_PAGES = new Set(["/", "/templates", "/live", "/monitors", "/library", "/memory", "/events", "/system"]);

export function App() {
  return (
    <SessionProvider>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/setup" element={<SetupPage />} />
        <Route
          element={
            <RequireSession>
              <AppShell />
            </RequireSession>
          }
        >
          <Route index element={<OverviewPage />} />
          <Route path="/live" element={<LivePage />} />
          <Route path="/live/:streamId" element={<LivePage />} />
          <Route path="/monitors" element={<MonitorsPage />} />
          <Route path="/library" element={<LibraryPage />} />
          <Route path="/templates" element={<TemplatesPage />} />
          <Route path="/webcams" element={<WebcamsPage />} />
          <Route path="/memory" element={<MemoryPage />} />
          <Route path="/events" element={<EventsPage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="/settings/models" element={<ModelsPage />} />
          {SECTIONS.filter((s) => !OWN_PAGES.has(s.path)).map((s) => (
            <Route key={s.path} path={s.path} element={<SectionPage path={s.path} />} />
          ))}
          <Route path="/system" element={<SystemPage />} />
          <Route path="*" element={<NotFoundPage />} />
        </Route>
      </Routes>
    </SessionProvider>
  );
}
