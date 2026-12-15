import { ExternalLink, TriangleAlert } from "lucide-react";

import type { Webcam } from "./types";
import { TERMS } from "./webcams";

/**
 * The owner's terms for one cam, shown where the cam is chosen: the status in words (never colour
 * alone), the owner, the owner's sentence as quoted in the list, a note, and the page it came from.
 * A cam whose terms restrict this use is marked, not blocked.
 */
export function TermsNote({ cam }: { cam: Webcam }) {
  const terms = TERMS[cam.terms_status];
  const restricts = cam.terms_status === "restricts";
  return (
    <div
      className={`flex flex-col gap-1.5 rounded-md border bg-surface-2 p-3 text-xs text-muted ${restricts ? "border-border-strong" : "border-border"}`}
      data-testid="cam-terms"
    >
      <p className="flex items-center gap-1.5 font-medium text-text" data-testid="cam-terms-status">
        {restricts ? <TriangleAlert aria-hidden="true" className="size-3.5" /> : null}
        {terms.label}
      </p>
      {cam.owner ? <p>Owner: {cam.owner}</p> : null}
      {cam.terms?.statement ? (
        <p data-testid="cam-terms-quote">
          <span className="sr-only">Their words: </span>“{cam.terms.statement}”
        </p>
      ) : (
        <p>{terms.text}</p>
      )}
      {cam.terms?.gist ? <p data-testid="cam-terms-gist">In English: {cam.terms.gist}</p> : null}
      {cam.terms?.note ? <p data-testid="cam-terms-note">{cam.terms.note}</p> : null}
      {cam.terms?.url ? (
        <a href={cam.terms.url} target="_blank" rel="noreferrer noopener" className="inline-flex w-fit items-center gap-1 font-medium text-text underline underline-offset-2">
          Read their terms<ExternalLink aria-hidden="true" className="size-3" />
        </a>
      ) : null}
    </div>
  );
}
