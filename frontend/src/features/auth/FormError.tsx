import { ProblemAlert } from "@/components/ProblemAlert";
import { ApiError } from "@/lib/api/client";
import { describeError, formatWait } from "@/lib/api/messages";

/** The error banner of the auth forms; counts down a rate-limit wait live. */
export function FormError({
  error,
  context,
  secondsLeft,
}: {
  error: unknown;
  context: "login" | "setup";
  secondsLeft: number;
}) {
  if (error instanceof ApiError && error.code === "auth.rate_limited" && error.retryAfterS !== undefined) {
    return (
      <ProblemAlert title="Too many attempts">
        {secondsLeft > 0 ? (
          <span>
            Try again in <span className="font-mono tabular-nums">{formatWait(secondsLeft)}</span>.
          </span>
        ) : (
          "You can try again now."
        )}
      </ProblemAlert>
    );
  }
  const message = describeError(error, context);
  return <ProblemAlert title={message.title}>{message.detail}</ProblemAlert>;
}
