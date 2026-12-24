/* Dialogs: what closes one, and deleting a stream asks first. */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { Modal } from "@/components/ui/modal";
import { p5Routes } from "@/stories/fixtures/fakeApi";

import { mockApi, renderApp } from "../helpers";

describe("the backdrop of a dialog", () => {
  function open() {
    const onClose = vi.fn();
    render(
      <Modal open onClose={onClose} labelledBy="t" testId="dialog">
        <h2 id="t">Edit</h2>
        <input aria-label="Name" defaultValue="Yard camera" />
      </Modal>,
    );
    // The browser sends the click to the common ancestor of press and release: the dialog.
    return { onClose, dialog: screen.getByTestId("dialog"), input: screen.getByLabelText("Name") };
  }

  it("selecting text in a field and letting go on the backdrop does not close it", () => {
    const { onClose, dialog, input } = open();
    fireEvent.mouseDown(input);
    fireEvent.mouseUp(dialog);
    fireEvent.click(dialog);
    expect(onClose).not.toHaveBeenCalled();
  });

  it("a press and release on the backdrop closes it, also after such a drag", () => {
    const { onClose, dialog, input } = open();
    fireEvent.mouseDown(input);
    fireEvent.click(dialog);
    fireEvent.mouseDown(dialog);
    fireEvent.mouseUp(dialog);
    fireEvent.click(dialog);
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe("the bin in the Library", () => {
  it("asks first: nothing is deleted until it is confirmed", async () => {
    const deleted: string[] = [];
    const base = p5Routes("data");
    mockApi((method, url, body) => {
      if (method !== "DELETE") return base(method, url, body);
      deleted.push(url);
      return { status: 204 };
    });
    renderApp("/library");
    const bin = await screen.findByRole("button", { name: "Delete Yard camera" });
    fireEvent.click(bin);
    const dialog = within(screen.getByRole("alertdialog", { name: "Delete “Yard camera”?" }));
    expect(deleted).toEqual([]);
    fireEvent.click(dialog.getByRole("button", { name: "Keep it" }));
    expect(screen.queryByRole("alertdialog")).toBeNull();
    fireEvent.click(bin);
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Delete stream" }));
    await waitFor(() => {
      expect(deleted).toEqual(["/api/v1/streams/s-yard"]);
    });
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });
});
