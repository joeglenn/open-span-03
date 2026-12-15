export type Scope = "read" | "write";

/** What each scope may do (docs/api.md, "Tokens and their scope"): one sentence each. */
export const SCOPES: { value: Scope; label: string; sentence: string }[] = [
  { value: "write", label: "Read and change", sentence: "Can do everything a program can do, except manage tokens and the password." },
  { value: "read", label: "Read only", sentence: "Can look at everything and ask questions about the past, but changes nothing: a change gets 403 token.read_only." },
];

export function scopeLabel(scope: string | undefined): string {
  return SCOPES.find((s) => s.value === (scope ?? "write"))?.label ?? "Read and change";
}

