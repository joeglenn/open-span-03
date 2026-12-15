import { composeStories } from "@storybook/react-vite";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import * as stories from "@/stories/DecisionTrace.stories";

const { Rows, Empty, Failed } = composeStories(stories);

describe("DecisionTrace", () => {
  it("shows covered mass and readout route per reading, newest first", async () => {
    render(<Rows />);
    const cells = await screen.findAllByRole("row");
    // header + 5 readings, newest (60.8 s, scan) first
    expect(cells).toHaveLength(6);
    expect(cells[1]).toHaveTextContent("scan");
    expect(cells[1]).toHaveTextContent("0.81");
    expect(cells[3]).toHaveTextContent("cannot tell");
    expect(cells[2]).toHaveTextContent("carried");
  });

  it("has designed empty and error states", async () => {
    const { unmount } = render(<Empty />);
    expect(await screen.findByText("No readings in the last 10 s of the run.")).toBeInTheDocument();
    unmount();
    render(<Failed />);
    expect(await screen.findByTestId("decision-trace")).not.toHaveTextContent("Loading");
  });
});
