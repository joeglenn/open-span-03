import { Component, type ErrorInfo, type ReactNode } from "react";

import { ErrorState } from "@/components/states";

/**
 * Catches a page that threw while drawing, so the header and the other pages stay usable.
 * Plain words and a way out: reload this page. Reset by changing `resetKey` (the route).
 */
export class ErrorBoundary extends Component<{ children: ReactNode; resetKey?: string }, { failed: boolean }> {
  override state = { failed: false };

  static getDerivedStateFromError(): { failed: boolean } {
    return { failed: true };
  }

  override componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error("page failed to draw", error, info.componentStack);
  }

  override componentDidUpdate(prev: { resetKey?: string }): void {
    if (this.state.failed && prev.resetKey !== this.props.resetKey) this.setState({ failed: false });
  }

  override render(): ReactNode {
    if (!this.state.failed) return this.props.children;
    return (
      <div className="mx-auto w-full max-w-[1440px] px-4 py-8 sm:px-8" data-testid="page-crashed">
        <ErrorState
          title="This page could not be drawn"
          onRetry={() => {
            window.location.reload();
          }}
        >
          Something on this page went wrong. The rest of Open-Span-03 still works: use the menu to go elsewhere, or reload this page.
        </ErrorState>
      </div>
    );
  }
}
