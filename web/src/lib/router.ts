import { useCallback, useEffect, useState } from "react";

export type Route = "queue" | "add" | "review" | "history" | "hosts" | "settings" | "system";
export const ROUTES: Route[] = ["queue", "add", "review", "history", "hosts", "settings", "system"];

export function routeFromPath(pathname: string, basePath: string): Route {
  const rel = pathname.startsWith(basePath) ? pathname.slice(basePath.length) : pathname.replace(/^\//, "");
  const first = rel.split("/")[0] as Route;
  return ROUTES.includes(first) ? first : "queue";
}

function current(): Route {
  return routeFromPath(window.location.pathname, new URL(document.baseURI).pathname);
}

/** A tiny path router that respects <base href> (FERRYARR_URL_BASE). */
export function useRoute(): [Route, (r: Route) => void] {
  const [route, setRoute] = useState<Route>(current);
  useEffect(() => {
    const onPop = () => setRoute(current());
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  const go = useCallback((r: Route) => {
    const url = new URL(r === "queue" ? "./" : r, document.baseURI);
    window.history.pushState(null, "", url);
    setRoute(r);
    window.scrollTo?.(0, 0);
  }, []);
  return [route, go];
}

export function href(r: Route): string {
  return new URL(r === "queue" ? "./" : r, document.baseURI).pathname;
}
