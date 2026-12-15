import type { Meta, StoryObj } from "@storybook/react-vite";
import { useEffect } from "react";
import { MemoryRouter } from "react-router";

import { DatabaseAwayNotice } from "@/app/DatabaseAwayNotice";
import { ErrorBoundary } from "@/app/ErrorBoundary";
import { ErrorState } from "@/components/states";
import { markDatabaseAway, resetDatabaseAway } from "@/lib/api/databaseAway";
import { describeError } from "@/lib/api/messages";
import { ApiError } from "@/lib/api/client";

const meta = { title: "States/Database away", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

const away = new ApiError({ status: 503, code: "database.unavailable", title: "The database is not available", retryAfterS: 5 });

function Away({ children }: { children?: React.ReactNode }) {
  useEffect(() => {
    markDatabaseAway("/api/v1/monitors", 5);
    return () => {
      resetDatabaseAway();
    };
  }, []);
  return (
    <MemoryRouter>
      <DatabaseAwayNotice />
      <div className="mx-auto max-w-[1440px] px-4 py-6 sm:px-8">{children}</div>
    </MemoryRouter>
  );
}

export const NoticeAndPage: Story = {
  name: "Notice and a page with no data yet (calm, retries by itself)",
  render: () => (
    <Away>
      <ErrorState title={describeError(away).title} onRetry={() => undefined}>
        {describeError(away).detail}
      </ErrorState>
    </Away>
  ),
};

function Boom(): never {
  throw new Error("boom");
}
export const PageCrashed: Story = {
  name: "A page that could not be drawn (error boundary)",
  render: () => (
    <ErrorBoundary>
      <Boom />
    </ErrorBoundary>
  ),
};
