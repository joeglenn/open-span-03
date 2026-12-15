import { cn } from "@/lib/utils";

/**
 * A small line of recent values (0..1), drawn in the muted colour: it shows the
 * shape of the last answers without competing with the answer chip.
 */
export function Sparkline({
  values,
  width = 96,
  height = 24,
  className,
}: {
  values: number[];
  width?: number;
  height?: number;
  className?: string;
}) {
  const pad = 2;
  const n = values.length;
  const points =
    n < 2
      ? ""
      : values
          .map((v, i) => {
            const x = pad + (i / (n - 1)) * (width - pad * 2);
            const y = pad + (1 - Math.min(1, Math.max(0, v))) * (height - pad * 2);
            return `${x.toFixed(1)},${y.toFixed(1)}`;
          })
          .join(" ");
  return (
    <svg
      aria-hidden="true"
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      preserveAspectRatio="none"
      className={cn("w-16 shrink-0 overflow-visible xl:w-24", className)}
      data-points={n}
    >
      <line
        x1={pad}
        x2={width - pad}
        y1={height / 2}
        y2={height / 2}
        className="stroke-border"
        strokeDasharray="2 3"
        vectorEffect="non-scaling-stroke"
      />
      {points ? (
        <polyline
          points={points}
          fill="none"
          className="stroke-muted"
          strokeWidth={1.5}
          strokeLinejoin="round"
          vectorEffect="non-scaling-stroke"
        />
      ) : null}
    </svg>
  );
}
