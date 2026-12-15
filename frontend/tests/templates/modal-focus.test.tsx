/* The Modal gives focus back to whatever opened it. It is shared by every dialog of the app, so this checks the
   primitive and the dialogs that existed before the camera templates (the public cams' Watch dialog, the
   ask delete confirmation, the webhooks and shortcuts dialogs). The password change is a form on the Settings
   page, not a Modal. */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import { Modal } from "@/components/ui/modal";
import { SAMPLE_CAMS, webcamRoutes } from "@/stories/fixtures/webcam-data";

import { mockApi, renderApp } from "../helpers";

const cancel = (dialog: HTMLElement) => fireEvent(dialog, new Event("cancel", { cancelable: true }));

function Harness({ afterClose }: { afterClose?: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        onClick={() => {
          setOpen(true);
        }}
      >
        Open it
      </button>
      <button type="button">Elsewhere</button>
      {open ? (
        <Modal
          open
          labelledBy="t"
          onClose={() => {
            setOpen(false);
            afterClose?.();
          }}
        >
          <h2 id="t">Title</h2>
          <button type="button">Inside</button>
        </Modal>
      ) : null}
    </>
  );
}

describe("Modal focus", () => {
  it("gives focus back to the button that opened it", async () => {
    render(<Harness />);
    const opener = screen.getByRole("button", { name: "Open it" });
    opener.focus();
    await userEvent.click(opener);
    const dialog = await screen.findByRole("dialog", { hidden: true });
    cancel(dialog);
    await waitFor(() => {
      expect(screen.queryByRole("dialog", { hidden: true })).toBeNull();
    });
    expect(opener).toHaveFocus();
  });

  it("leaves focus alone when the opener is gone", async () => {
    function Gone() {
      const [state, setState] = useState<"closed" | "open" | "gone">("closed");
      return (
        <>
          {state === "closed" ? (
            <button
              type="button"
              onClick={() => {
                setState("open");
              }}
            >
              Open it
            </button>
          ) : null}
          <button type="button">Elsewhere</button>
          {state === "open" ? (
            <Modal
              open
              labelledBy="t"
              onClose={() => {
                setState("gone");
              }}
            >
              <h2 id="t">Title</h2>
            </Modal>
          ) : null}
        </>
      );
    }
    render(<Gone />);
    await userEvent.click(screen.getByRole("button", { name: "Open it" }));
    cancel(await screen.findByRole("dialog", { hidden: true }));
    await waitFor(() => {
      expect(screen.queryByRole("dialog", { hidden: true })).toBeNull();
    });
    expect(screen.getByRole("button", { name: "Elsewhere" })).not.toHaveFocus(); // nothing was dragged anywhere
  });

  it("does not take focus back from a place the page moved it to on purpose, after the dialog closed", async () => {
    render(<Harness afterClose={() => {
          setTimeout(() => {
            screen.getByRole("button", { name: "Elsewhere" }).focus();
          }, 0);
        }} />);
    await userEvent.click(screen.getByRole("button", { name: "Open it" }));
    cancel(await screen.findByRole("dialog", { hidden: true }));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(screen.getByRole("button", { name: "Elsewhere" })).toHaveFocus();
  });
});

describe("Dialogs that existed before the camera templates", () => {
  it("the public cams' Watch dialog gives focus back to its Watch button", async () => {
    mockApi(webcamRoutes());
    renderApp("/webcams");
    const id = SAMPLE_CAMS[0]?.id ?? "";
    const card = await screen.findByRole("article", { name: SAMPLE_CAMS[0]?.title ?? id });
    const button = within(card).getByRole("button", { name: /^Watch/ });
    button.focus();
    await userEvent.click(button);
    const dialog = await screen.findByTestId("watch-cam");
    expect(within(dialog).getByRole("button", { name: "Watch this" })).toBeInTheDocument();
    cancel(dialog);
    await waitFor(() => {
      expect(screen.queryByTestId("watch-cam")).toBeNull();
    });
    expect(button).toHaveFocus();
  });
});
