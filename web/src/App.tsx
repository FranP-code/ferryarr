import { type MouseEvent, useEffect, useState } from "react";
import { Icon, type IconName } from "./components/icons";
import { TideGauge } from "./components/TideGauge";
import { ToastProvider, useToast } from "./components/Toasts";
import { ErrorBoundary } from "./components/ui";
import { api } from "./lib/api";
import { speed } from "./lib/format";
import { href, type Route, useRoute } from "./lib/router";
import { liveSpeed, useQueue, useSamples } from "./lib/store";
import { useTheme } from "./lib/theme";
import { AddPage } from "./pages/Add";
import { HistoryPage } from "./pages/History";
import { HostsPage } from "./pages/Hosts";
import { QueuePage } from "./pages/Queue";
import { ReviewPage } from "./pages/Review";
import { SettingsPage } from "./pages/Settings";
import { SystemPage } from "./pages/System";

const NAV: { route: Route; label: string; icon: IconName }[] = [
  { route: "queue", label: "Queue", icon: "queue" },
  { route: "add", label: "Add", icon: "add" },
  { route: "review", label: "Needs review", icon: "review" },
  { route: "history", label: "History", icon: "history" },
  { route: "hosts", label: "Hosts", icon: "hosts" },
  { route: "settings", label: "Settings", icon: "settings" },
  { route: "system", label: "System", icon: "system" },
];

const TITLES: Record<Route, string> = {
  queue: "Queue",
  add: "Add",
  review: "Needs review",
  history: "History",
  hosts: "Hosts",
  settings: "Settings",
  system: "System",
};

export function App() {
  return (
    <ToastProvider>
      <Shell />
    </ToastProvider>
  );
}

function Shell() {
  const [route, go] = useRoute();
  const queue = useQueue();
  const toast = useToast();
  const [theme, toggleTheme] = useTheme();
  const [menuOpen, setMenuOpen] = useState(false);
  const [graceOver, setGraceOver] = useState(false);
  const current = queue.queue?.speed || liveSpeed(queue.packages);
  const samples = useSamples(current);
  const paused = Boolean(queue.queue?.paused);

  useEffect(() => {
    const t = setTimeout(() => setGraceOver(true), 4000);
    return () => clearTimeout(t);
  }, []);
  useEffect(() => {
    document.title = `${TITLES[route]} · ferryarr`;
  }, [route]);

  const active = queue.packages.filter((p) => !["done", "failed"].includes(p.status)).length;
  const reviewCount = queue.packages.filter((p) =>
    ["needs_review", "failed", "partial"].includes(p.import_state ?? ""),
  ).length;
  const offline = !queue.connected && (queue.everConnected || graceOver);

  const nav = (r: Route) => (e: MouseEvent) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
    e.preventDefault();
    setMenuOpen(false);
    go(r);
  };

  const toggleQueue = async () => {
    try {
      await api.queue(paused ? "resume" : "pause");
      toast(paused ? "Queue resumed" : "Queue paused");
    } catch (e) {
      toast((e as Error).message, "error");
    }
  };

  const badge = (r: Route) =>
    r === "queue" && active > 0 ? (
      <span
        className="ml-auto rounded bg-rope px-1.5 text-foam text-xs"
        data-testid="active-count"
        title={`${active} active`}
      >
        {active}
      </span>
    ) : r === "review" && reviewCount > 0 ? (
      <span className="ml-auto rounded bg-haze/30 px-1.5 text-foam text-xs" data-testid="review-count">
        {reviewCount}
      </span>
    ) : null;

  const brand = (
    <a
      href={href("queue")}
      onClick={nav("queue")}
      className="flex items-baseline rounded px-1"
      aria-label="ferryarr home"
    >
      <span className="wide font-extrabold text-foam text-xl tracking-tight">ferry</span>
      <span className="wide font-extrabold text-buoy text-xl tracking-tight">arr</span>
    </a>
  );

  const themeButton = (
    <button
      type="button"
      onClick={toggleTheme}
      className="rounded-md p-2 text-mist hover:bg-hull-2 hover:text-foam"
      aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
      title={theme === "dark" ? "Light theme" : "Dark theme"}
      data-testid="theme-toggle"
    >
      <Icon name={theme === "dark" ? "sun" : "moon"} />
    </button>
  );

  const liveDot = (
    <span className="flex items-center gap-2 text-mist text-xs">
      <span
        className={`h-2 w-2 rounded-full ${queue.connected ? "bg-tide" : "bg-flare"}`}
        aria-hidden="true"
      />
      <span>{queue.connected ? "Live" : "Reconnecting"}</span>
    </span>
  );

  return (
    <div
      className="min-h-screen md:grid md:grid-cols-[15rem_minmax(0,1fr)]"
      data-testid="shell"
      data-live={queue.connected}
    >
      <a
        href="#main"
        className="sr-only z-50 rounded bg-buoy px-3 py-2 text-buoy-ink focus:not-sr-only focus:fixed focus:top-2 focus:left-2"
      >
        Skip to content
      </a>

      {/* Phone / tablet: a top bar with speed, pause-all and a menu drawer. */}
      <header className="sticky top-0 z-30 flex items-center gap-2 border-rope border-b bg-hull px-3 py-2 md:hidden">
        {brand}
        <span className="condensed ml-auto font-semibold text-foam text-sm" data-testid="global-speed-mobile">
          {current > 0 ? speed(current) : paused ? "paused" : "idle"}
        </span>
        <button
          type="button"
          onClick={toggleQueue}
          className="rounded-md p-2 text-mist hover:bg-hull-2 hover:text-foam"
          aria-label={paused ? "Resume all downloads" : "Pause all downloads"}
        >
          <Icon name={paused ? "play" : "pause"} />
        </button>
        <button
          type="button"
          onClick={() => setMenuOpen(!menuOpen)}
          className="rounded-md p-2 text-foam hover:bg-hull-2"
          aria-expanded={menuOpen}
          aria-controls="mobile-nav"
          aria-label="Menu"
        >
          <Icon name={menuOpen ? "close" : "menu"} />
          {reviewCount > 0 && !menuOpen && (
            <span className="sr-only">{reviewCount} packages need review</span>
          )}
        </button>
      </header>
      {menuOpen && (
        <nav
          id="mobile-nav"
          aria-label="Menu"
          className="sticky top-[53px] z-20 flex flex-col gap-0.5 border-rope border-b bg-hull px-3 py-2 shadow-black/30 shadow-lg md:hidden"
        >
          {NAV.map((n) => (
            <a
              key={n.route}
              href={href(n.route)}
              onClick={nav(n.route)}
              aria-current={route === n.route ? "page" : undefined}
              className={`flex items-center gap-3 rounded-md px-3 py-2.5 text-sm ${
                route === n.route ? "bg-hull-2 text-foam" : "text-mist hover:text-foam"
              }`}
            >
              <Icon name={n.icon} />
              {n.label}
              {badge(n.route)}
            </a>
          ))}
          <div className="flex items-center justify-between px-3 pt-2">
            {liveDot}
            {themeButton}
          </div>
        </nav>
      )}

      {/* Desktop: the arr-style left sidebar. */}
      <div className="hidden border-rope border-r bg-hull md:block">
        <aside className="sticky top-0 flex h-screen flex-col gap-1 px-3 py-5">
          <div className="mb-6 px-1">{brand}</div>
          <nav aria-label="Main" className="flex flex-col gap-0.5">
            {NAV.map((n) => (
              <a
                key={n.route}
                href={href(n.route)}
                onClick={nav(n.route)}
                aria-current={route === n.route ? "page" : undefined}
                className={`flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors ${
                  route === n.route
                    ? "bg-hull-2 text-foam shadow-[inset_3px_0_0_var(--color-buoy)]"
                    : "text-mist hover:bg-hull-2/60 hover:text-foam"
                }`}
              >
                <Icon name={n.icon} />
                {n.label}
                {badge(n.route)}
              </a>
            ))}
          </nav>
          <div className="mt-auto flex flex-col gap-3">
            <TideGauge
              samples={samples}
              current={current}
              paused={paused}
              limit={queue.queue?.speed_limit ?? 0}
            />
            <button
              type="button"
              onClick={toggleQueue}
              className={`flex items-center justify-center gap-2 rounded-md border px-3 py-1.5 text-sm transition-colors ${
                paused
                  ? "border-buoy bg-buoy font-semibold text-buoy-ink hover:bg-buoy-hi"
                  : "border-rope text-foam hover:border-mist hover:bg-hull-2"
              }`}
              data-testid="pause-all"
            >
              <Icon name={paused ? "play" : "pause"} className="h-3.5 w-3.5" />
              {paused ? "Resume all" : "Pause all"}
            </button>
            <div className="flex items-center justify-between px-1">
              {liveDot}
              {themeButton}
            </div>
          </div>
        </aside>
      </div>

      <div className="min-w-0">
        {offline && (
          <div
            role="status"
            className="flex items-center gap-2 border-flare/40 border-b bg-flare/10 px-4 py-2 text-foam text-sm md:px-8"
            data-testid="offline-banner"
          >
            <Icon name="warn" className="h-4 w-4 text-flare" />
            Offline: the live connection to ferryarr dropped. Reconnecting… What you see may be out of date.
          </div>
        )}
        <main id="main" className="mx-auto w-full max-w-[1120px] px-4 py-6 md:px-8 md:py-8">
          <ErrorBoundary resetKey={route}>
            {route === "queue" && (
              <QueuePage queue={queue} onAdd={() => go("add")} onReview={() => go("review")} />
            )}
            {route === "review" && <ReviewPage packages={queue.packages} loaded={queue.loaded} />}
            {route === "add" && <AddPage onStarted={() => go("queue")} />}
            {route === "history" && <HistoryPage />}
            {route === "hosts" && <HostsPage />}
            {route === "settings" && <SettingsPage />}
            {route === "system" && <SystemPage />}
          </ErrorBoundary>
        </main>
      </div>
    </div>
  );
}
