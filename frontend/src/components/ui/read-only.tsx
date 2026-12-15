import { createContext, useContext } from "react";

/**
 * Whether this sign-in may change things. A read-only credential (`scope: "read"` on `/auth/me`)
 * gets 403 `token.read_only` on every change, so the controls that change something are turned
 * off up front, with one line of reason as their tooltip, instead of failing when pressed.
 */
export const READ_ONLY_REASON = "This sign-in is read-only, so it cannot change anything.";

export const ReadOnlyContext = createContext(false);

export function useReadOnly(): boolean {
  return useContext(ReadOnlyContext);
}
