import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { inferenceSummary } from "@/app/inference";
import { AnswerChip } from "@/components/AnswerChip";
import { EmptyState, ErrorState } from "@/components/states";
import { ThemeToggle } from "@/components/ThemeToggle";
import { ApiError } from "@/lib/api/client";
import { Radio } from "lucide-react";

import { STATUS } from "./helpers";

describe("AnswerChip", () => {
  it.each([
    ["yes", "Yes"],
    ["no", "No"],
    ["unsure", "Unsure"],
    ["alert", "Alert"],
  ] as const)("shows %s as a word, not only a colour", (answer, word) => {
    render(<AnswerChip answer={answer} confidence={0.914} />);
    expect(screen.getByText(word)).toBeInTheDocument();
    expect(screen.getByText("91%")).toBeInTheDocument();
  });

  it("shows a value for counts and categories", () => {
    render(<AnswerChip answer="yes" value="2" />);
    expect(screen.getByText("2")).toBeInTheDocument();
  });
});

describe("ThemeToggle", () => {
  it("switches between dark and light and remembers it", async () => {
    render(<ThemeToggle />);
    await userEvent.click(screen.getByRole("button", { name: "Switch to light theme" }));
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(window.localStorage.getItem("openspan03-theme")).toBe("light");
    await userEvent.click(screen.getByRole("button", { name: "Switch to dark theme" }));
    expect(document.documentElement.dataset.theme).toBe("dark");
  });
});

describe("states", () => {
  it("empty state names what will appear", () => {
    render(
      <EmptyState icon={Radio} title="Nothing here">
        Body
      </EmptyState>,
    );
    expect(screen.getByText("Nothing here")).toBeInTheDocument();
  });

  it("error state offers a retry", async () => {
    let retried = false;
    render(
      <ErrorState
        onRetry={() => {
          retried = true;
        }}
      />,
    );
    expect(screen.getByRole("alert")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(retried).toBe(true);
  });
});

describe("inferenceSummary", () => {
  it("reads the fast endpoint", () => {
    expect(inferenceSummary({ state: "ready", data: STATUS })).toMatchObject({ tone: "ok", label: "Inference ready" });
    const down = { ...STATUS, endpoints: [{ name: "fast" as const, configured: true, state: "down" as const }] };
    expect(inferenceSummary({ state: "ready", data: down }).tone).toBe("down");
    const unset = { ...STATUS, endpoints: [] };
    expect(inferenceSummary({ state: "ready", data: unset }).label).toBe("Inference not set up");
    expect(inferenceSummary({ state: "loading" }).tone).toBe("idle");
    const error = new ApiError({ status: 0, code: "network.unreachable", title: "x" });
    expect(inferenceSummary({ state: "error", error }).label).toBe("Status unavailable");
  });

  it("lets the circuit breaker overrule the health state and carries model and detail", () => {
    const fast = { name: "fast" as const, configured: true, state: "ready" as const, model: "qwen3.5-2b", slots: 4 };
    const with_ = (extra: object) => ({ ...STATUS, endpoints: [{ ...fast, ...extra }] });
    expect(inferenceSummary({ state: "ready", data: with_({ breaker: "open", detail: "3 timeouts" }) })).toEqual({
      tone: "down",
      label: "Inference unavailable",
      detail: "qwen3.5-2b · 3 timeouts",
    });
    expect(inferenceSummary({ state: "ready", data: with_({ breaker: "half_open" }) }).label).toBe("Inference recovering");
    expect(inferenceSummary({ state: "ready", data: with_({ breaker: "closed" }) }).tone).toBe("ok");
  });
});
