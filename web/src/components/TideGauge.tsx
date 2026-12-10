import { speed } from "../lib/format";

/** The wave path for `samples` in a `w`×`h` box, filled down to the bottom edge. */
export function wavePath(samples: number[], w: number, h: number): string {
  const max = Math.max(1, ...samples);
  const n = samples.length;
  if (n < 2) return `M0 ${h}H${w}V${h}Z`;
  const step = w / (n - 1);
  const y = (v: number) => (h - 2 - (v / max) * (h - 6)).toFixed(1);
  let d = `M0 ${y(samples[0] ?? 0)}`;
  for (let i = 1; i < n; i++) {
    const x0 = (i - 1) * step;
    const x1 = i * step;
    const xm = ((x0 + x1) / 2).toFixed(1);
    d += ` C${xm} ${y(samples[i - 1] ?? 0)} ${xm} ${y(samples[i] ?? 0)} ${x1.toFixed(1)} ${y(samples[i] ?? 0)}`;
  }
  return `${d} L${w} ${h} L0 ${h} Z`;
}

/** The sidebar's live tide gauge: total download speed over the last minute. */
export function TideGauge({
  samples,
  current,
  paused,
  limit,
}: {
  samples: number[];
  current: number;
  paused: boolean;
  limit: number;
}) {
  const w = 192;
  const h = 44;
  return (
    <div className="rounded-md border border-rope bg-water/50 px-3 pt-2 pb-1" data-testid="tide-gauge">
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-mist text-xs">{paused ? "Queue paused" : "Speed"}</span>
        <span className="condensed font-semibold text-foam text-sm" data-testid="global-speed">
          {current > 0 ? speed(current) : "idle"}
        </span>
      </div>
      <svg
        viewBox={`0 0 ${w} ${h}`}
        className="mt-1 block h-11 w-full"
        preserveAspectRatio="none"
        aria-hidden="true"
      >
        <path
          className="gauge-wave"
          d={wavePath(samples, w, h)}
          fill={paused ? "var(--color-haze)" : "var(--color-tide)"}
          fillOpacity="0.28"
          stroke={paused ? "var(--color-haze)" : "var(--color-tide)"}
          strokeWidth="1.5"
          vectorEffect="non-scaling-stroke"
        />
      </svg>
      {limit > 0 && <p className="pb-1 text-[11px] text-mist">Limit {speed(limit)}</p>}
    </div>
  );
}
