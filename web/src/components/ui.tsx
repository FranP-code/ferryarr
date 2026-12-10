import type { ButtonHTMLAttributes, ReactNode } from "react";

type Variant = "primary" | "quiet" | "danger";

export function Button({
  variant = "quiet",
  className = "",
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant }) {
  const styles: Record<Variant, string> = {
    primary: "bg-buoy text-buoy-ink hover:bg-[#f5b65a] font-semibold",
    quiet: "border border-rope text-foam hover:border-mist hover:bg-hull-2",
    danger: "border border-flare/50 text-flare hover:bg-flare/10",
  };
  return (
    <button
      type="button"
      className={`inline-flex items-center justify-center gap-1.5 rounded-md px-3 py-1.5 text-sm transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${styles[variant]} ${className}`}
      {...props}
    />
  );
}

export function PageHeader({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <header className="mb-6 flex flex-wrap items-end justify-between gap-3 border-rope border-b pb-4">
      <h1 className="condensed font-bold text-3xl text-foam">{title}</h1>
      {children && <div className="flex flex-wrap items-center gap-2">{children}</div>}
    </header>
  );
}

export function Waterline({ value, state, moving }: { value: number; state: string; moving: boolean }) {
  return (
    <div
      className="waterline"
      data-state={state}
      data-moving={moving}
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(value)}
    >
      <span style={{ width: `${value}%` }} />
    </div>
  );
}

const STATE_STYLE: Record<string, string> = {
  done: "text-tide",
  downloading: "text-buoy",
  resolving: "text-buoy",
  queued: "text-mist",
  paused: "text-haze",
  waiting: "text-haze",
  failed: "text-flare",
  offline: "text-flare",
};

export function StateLabel({ state }: { state: string }) {
  return (
    <span className={`text-sm ${STATE_STYLE[state] ?? "text-mist"}`} data-state={state}>
      {state}
    </span>
  );
}
