import { Link } from "react-router";

import { StatusPill } from "@/components/StatusPill";

import { inferenceSummary } from "./inference";
import { useSystemStatus } from "./useSystemStatus";

export function InferencePill() {
  const status = useSystemStatus();
  const { tone, label, detail } = inferenceSummary(status);
  return (
    <Link
      to="/system"
      className="rounded-full"
      aria-label={`${label}${detail ? ` (${detail})` : ""}. Open System`}
      title={detail}
    >
      <StatusPill tone={tone} className="hover:border-border-strong">
        <span className="max-[1359px]:hidden">{label}</span>
        <span className="min-[1360px]:hidden" aria-hidden="true">
          {label.replace(/^Inference /, "").replace(/^Checking inference$/, "Checking")}
        </span>
      </StatusPill>
    </Link>
  );
}
