import { useCallback, useEffect, useState } from "react";

export type Route = "queue" | "add" | "review" | "system";
const ROUTES: Route[] = ["queue", "add", "review", "system"];

function current(): Route {
  const base = new URL(document.baseURI).pathname;
  const rel = window.location.pathname.startsWith(base)
    ? window.location.pathname.slice(base.length)
    : window.location.pathname.replace(/^\//, "");
  const first = rel.split("/")[0] as Route;
  return ROUTES.includes(first) ? first : "queue";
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
  }, []);
  return [route, go];
}

export function href(r: Route): string {
  return new URL(r === "queue" ? "./" : r, document.baseURI).pathname;
}
