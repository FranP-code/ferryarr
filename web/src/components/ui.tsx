import { type ButtonHTMLAttributes, Component, type ErrorInfo, type ReactNode, useId } from "react";
import { Icon, type IconName } from "./icons";

type Variant = "primary" | "quiet" | "danger" | "ghost";

export function Button({
  variant = "quiet",
  className = "",
  icon,
  children,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; icon?: IconName }) {
  const styles: Record<Variant, string> = {
    primary: "bg-buoy text-buoy-ink hover:bg-buoy-hi font-semibold",
    quiet: "border border-rope text-foam hover:border-mist hover:bg-hull-2",
    danger: "border border-flare/60 text-flare hover:bg-flare/10",
    ghost: "text-mist hover:bg-hull-2 hover:text-foam",
  };
  return (
    <button
      type="button"
      className={`inline-flex items-center justify-center gap-1.5 rounded-md px-3 py-1.5 text-sm transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${styles[variant]} ${className}`}
      {...props}
    >
      {icon && <Icon name={icon} className="h-3.5 w-3.5" />}
      {children}
    </button>
  );
}

export function PageHeader({
  title,
  lede,
  children,
}: {
  title: string;
  lede?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <header className="mb-6 flex flex-wrap items-end justify-between gap-x-6 gap-y-3 border-rope border-b pb-4">
      <div className="min-w-0">
        <h1 className="condensed font-bold text-[2rem] text-foam leading-none">{title}</h1>
        {lede && <p className="mt-2 max-w-prose text-mist text-sm">{lede}</p>}
      </div>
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
      aria-label="Progress"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(value)}
    >
      <span style={{ width: `${value}%` }} />
    </div>
  );
}

const STATE_TONE: Record<string, string> = {
  done: "tide",
  imported: "tide",
  extracted: "tide",
  downloading: "buoy",
  resolving: "buoy",
  importing: "buoy",
  extracting: "buoy",
  queued: "mist",
  pending: "mist",
  paused: "haze",
  waiting: "haze",
  needs_review: "haze",
  partial: "flare",
  failed: "flare",
  offline: "flare",
};

const TONE_CLASS: Record<string, string> = {
  tide: "text-tide border-tide/45 bg-tide/10",
  buoy: "text-buoy border-buoy/45 bg-buoy/10",
  haze: "text-haze border-haze/45 bg-haze/10",
  flare: "text-flare border-flare/45 bg-flare/10",
  mist: "text-mist border-rope bg-transparent",
};

export function stateText(state: string): string {
  return state.replace(/_/g, " ");
}

/** A small pill naming a state; colour follows its meaning (moving, done, waiting, failed). */
export function StatusChip({ state, label }: { state: string; label?: string }) {
  const tone = STATE_TONE[state] ?? "mist";
  return (
    <span
      className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-2 py-px text-xs ${TONE_CLASS[tone]}`}
      data-state={state}
    >
      {tone === "buoy" && <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true" />}
      {label ?? stateText(state)}
    </span>
  );
}

/** Plain coloured state text, for dense rows. */
export function StateLabel({ state }: { state: string }) {
  const tone = STATE_TONE[state] ?? "mist";
  const text: Record<string, string> = {
    tide: "text-tide",
    buoy: "text-buoy",
    haze: "text-haze",
    flare: "text-flare",
    mist: "text-mist",
  };
  return (
    <span className={`text-sm ${text[tone]}`} data-state={state}>
      {stateText(state)}
    </span>
  );
}

export function Skeleton({ className = "h-4 w-full" }: { className?: string }) {
  return <span className={`skeleton block ${className}`} aria-hidden="true" />;
}

/** Placeholder rows shown while a page loads. */
export function SkeletonRows({ rows = 3, label = "Loading" }: { rows?: number; label?: string }) {
  return (
    <div className="flex flex-col gap-3" role="status" aria-label={label} data-testid="skeleton">
      {Array.from({ length: rows }, (_, i) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: static placeholders
        <div key={i} className="flex flex-col gap-2.5 rounded-lg border border-rope bg-hull px-5 py-4">
          <Skeleton className="h-4 w-2/5" />
          <Skeleton className="h-3 w-3/5" />
          <Skeleton className="h-1.5 w-full" />
        </div>
      ))}
    </div>
  );
}

export function EmptyState({
  title,
  children,
  action,
  testId,
}: {
  title: string;
  children?: ReactNode;
  action?: ReactNode;
  testId?: string;
}) {
  return (
    <div className="rounded-lg border border-rope border-dashed px-6 py-14 text-center" data-testid={testId}>
      <p className="condensed mb-1 font-semibold text-foam text-xl">{title}</p>
      {children && <p className="mx-auto max-w-md text-mist text-sm">{children}</p>}
      {action && <div className="mt-5">{action}</div>}
    </div>
  );
}

/** A titled block of a page (Settings, Hosts, System). */
export function Panel({
  title,
  description,
  children,
  actions,
  id,
}: {
  title: string;
  description?: ReactNode;
  children: ReactNode;
  actions?: ReactNode;
  id?: string;
}) {
  return (
    <section className="mb-8" aria-labelledby={id ? `${id}-title` : undefined}>
      <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
        <div className="min-w-0">
          <h2 id={id ? `${id}-title` : undefined} className="condensed font-semibold text-foam text-xl">
            {title}
          </h2>
          {description && <p className="max-w-prose text-mist text-sm">{description}</p>}
        </div>
        {actions}
      </div>
      <div className="rounded-lg border border-rope bg-hull">{children}</div>
    </section>
  );
}

/** A label + control row inside a Panel. The control gets the label through `htmlFor`. */
export function FieldRow({
  label,
  hint,
  locked,
  children,
  htmlFor,
}: {
  label: string;
  hint?: ReactNode;
  locked?: boolean;
  children: ReactNode;
  htmlFor?: string;
}) {
  return (
    <div className="grid gap-x-6 gap-y-1.5 border-rope border-b px-4 py-3.5 last:border-b-0 sm:grid-cols-[14rem_minmax(0,1fr)] sm:px-5">
      <div className="min-w-0">
        <label htmlFor={htmlFor} className="flex items-center gap-1.5 font-medium text-foam text-sm">
          {label}
          {locked && (
            <span
              className="inline-flex items-center gap-1 text-haze text-xs"
              title="Set by an environment variable"
            >
              <Icon name="lock" className="h-3 w-3" />
              env
            </span>
          )}
        </label>
        {hint && <p className="mt-0.5 text-mist text-xs">{hint}</p>}
      </div>
      <div className="flex min-w-0 flex-wrap items-center gap-2">{children}</div>
    </div>
  );
}

/** An accessible on/off switch (a checkbox styled as a switch). */
export function Toggle({
  checked,
  onChange,
  label,
  disabled,
  id,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label: string;
  disabled?: boolean;
  id?: string;
}) {
  const auto = useId();
  const inputId = id ?? auto;
  return (
    <label htmlFor={inputId} className="relative inline-flex cursor-pointer items-center gap-2 text-sm">
      <input
        id={inputId}
        type="checkbox"
        role="switch"
        aria-checked={checked}
        className="peer sr-only"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span
        aria-hidden="true"
        className="relative h-5 w-9 rounded-full border border-rope bg-water transition-colors after:absolute after:top-0.5 after:left-0.5 after:h-3.5 after:w-3.5 after:rounded-full after:bg-mist after:transition-transform peer-checked:border-tide peer-checked:bg-tide/30 peer-checked:after:translate-x-4 peer-checked:after:bg-tide peer-focus-visible:outline-2 peer-focus-visible:outline-buoy peer-focus-visible:outline-offset-2 peer-disabled:opacity-50"
      />
      <span className="sr-only">{label}</span>
    </label>
  );
}

/** Catches render errors in a page so the rest of the app keeps working. */
export class ErrorBoundary extends Component<
  { children: ReactNode; resetKey?: string },
  { error: Error | null; key?: string }
> {
  state: { error: Error | null; key?: string } = { error: null, key: this.props.resetKey };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  static getDerivedStateFromProps(
    props: { resetKey?: string },
    state: { error: Error | null; key?: string },
  ) {
    return props.resetKey !== state.key ? { error: null, key: props.resetKey } : null;
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("ferryarr UI error", error, info.componentStack);
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div
        className="rounded-lg border border-flare/50 bg-hull px-5 py-5"
        role="alert"
        data-testid="error-boundary"
      >
        <p className="condensed font-semibold text-flare text-xl">This page hit an error</p>
        <p className="mt-1 text-mist text-sm">
          The rest of ferryarr keeps running. Reload the page to try again.
        </p>
        <pre className="mt-3 overflow-x-auto whitespace-pre-wrap break-words text-foam text-xs">
          {this.state.error.message}
        </pre>
        <Button className="mt-4" onClick={() => this.setState({ error: null })}>
          Try again
        </Button>
      </div>
    );
  }
}
