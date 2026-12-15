import { useEffect, useRef, type RefObject } from "react";

/**
 * A submit button that is `disabled` while saving drops keyboard focus to the page body, and
 * the form's own key handlers (Escape) stop hearing the keyboard. When the busy state ends and
 * focus is no longer inside the form, move it to the first field the user has to look at: the
 * invalid one, else the first control.
 */
export function useRefocusAfterBusy(form: RefObject<HTMLElement | null>, busy: boolean): void {
  const was = useRef(busy);
  useEffect(() => {
    const ended = was.current && !busy;
    was.current = busy;
    const el = form.current;
    if (!ended || !el || el.contains(document.activeElement)) return;
    const target = el.querySelector<HTMLElement>('[aria-invalid="true"]') ?? el.querySelector<HTMLElement>("input, select, textarea");
    target?.focus();
  }, [busy, form]);
}
