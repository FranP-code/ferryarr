import type { MouseEvent } from "react";
import { ToastProvider } from "./components/Toasts";
import { href, type Route, useRoute } from "./lib/router";
import { useQueue } from "./lib/store";
import { AddPage } from "./pages/Add";
import { QueuePage } from "./pages/Queue";
import { ReviewPage } from "./pages/Review";
import { SystemPage } from "./pages/System";

const NAV: { route: Route; label: string; icon: string }[] = [
  { route: "queue", label: "Queue", icon: "M4 6h16M4 12h16M4 18h10" },
  { route: "add", label: "Add", icon: "M12 5v14M5 12h14" },
  { route: "review", label: "Needs review", icon: "M9 11l3 3 8-8M4 12a8 8 0 1 0 16 0" },
  { route: "system", label: "System", icon: "M12 3v3m0 12v3M3 12h3m12 0h3M6 6l2 2m8 8 2 2M6 18l2-2m8-8 2-2" },
];

export function App() {
  const [route, go] = useRoute();
  const queue = useQueue();
  const active = queue.packages.filter((p) => !["done", "failed"].includes(p.status)).length;
  const reviewCount = queue.packages.filter((p) =>
    ["needs_review", "failed", "partial"].includes(p.import_state ?? ""),
  ).length;

  const nav = (r: Route) => (e: MouseEvent) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
    e.preventDefault();
    go(r);
  };

  return (
    <ToastProvider>
      <div className="flex min-h-screen flex-col md:flex-row">
        <aside className="flex shrink-0 items-center gap-1 border-rope border-b bg-hull px-3 py-2 md:w-56 md:flex-col md:items-stretch md:border-r md:border-b-0 md:px-3 md:py-5">
          <a
            href={href("queue")}
            onClick={nav("queue")}
            className="mr-1 flex items-baseline px-1 md:mr-0 md:mb-6 md:px-2"
          >
            <span className="wide font-extrabold text-xl text-foam tracking-tight">ferry</span>
            <span className="wide font-extrabold text-buoy text-xl tracking-tight">arr</span>
          </a>
          <nav aria-label="Main" className="flex min-w-0 gap-0.5 md:flex-col md:gap-1">
            {NAV.map((n) => (
              <a
                key={n.route}
                href={href(n.route)}
                onClick={nav(n.route)}
                aria-current={route === n.route ? "page" : undefined}
                className={`flex items-center gap-2 rounded-md px-2 py-2 text-sm transition-colors md:gap-3 md:px-3 ${
                  route === n.route
                    ? "bg-hull-2 text-foam shadow-[inset_3px_0_0_var(--color-buoy)]"
                    : "text-mist hover:bg-hull-2/60 hover:text-foam"
                }`}
              >
                <svg
                  viewBox="0 0 24 24"
                  className="hidden h-4 w-4 sm:block"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  aria-hidden="true"
                >
                  <path d={n.icon} />
                </svg>
                {n.label}
                {n.route === "queue" && active > 0 && (
                  <span
                    className="ml-auto rounded bg-rope px-1.5 text-foam text-xs"
                    data-testid="active-count"
                  >
                    {active}
                  </span>
                )}
                {n.route === "review" && reviewCount > 0 && (
                  <span
                    className="ml-auto rounded bg-haze/30 px-1.5 text-foam text-xs"
                    data-testid="review-count"
                  >
                    {reviewCount}
                  </span>
                )}
              </a>
            ))}
          </nav>
          <div className="ml-auto flex items-center gap-2 px-1 text-mist text-xs md:mt-auto md:ml-0 md:px-2">
            <span
              className={`h-2 w-2 rounded-full ${queue.connected ? "bg-tide" : "bg-flare"}`}
              aria-hidden="true"
            />
            <span data-testid="live-status" className="sr-only md:not-sr-only">
              {queue.connected ? "Live" : "Reconnecting"}
            </span>
          </div>
        </aside>
        <main className="mx-auto w-full max-w-[1100px] flex-1 px-4 py-6 md:px-8 md:py-8">
          {route === "queue" && (
            <QueuePage queue={queue} onAdd={() => go("add")} onReview={() => go("review")} />
          )}
          {route === "review" && <ReviewPage packages={queue.packages} />}
          {route === "add" && <AddPage onStarted={() => go("queue")} />}
          {route === "system" && <SystemPage />}
        </main>
      </div>
    </ToastProvider>
  );
}
