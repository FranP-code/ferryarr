import { vi } from "vitest";

export interface Call {
  method: string;
  url: string;
  body: unknown;
}

/** Stub fetch with `"METHOD path-fragment": handler` routes. Unknown routes answer `{}`. */
export function mockRoutes(routes: Record<string, (body: unknown, url: string) => unknown>): Call[] {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      const method = init?.method ?? "GET";
      calls.push({ method, url, body });
      const key = Object.keys(routes)
        .filter((k) => `${method} ${url}`.includes(k))
        .sort((a, b) => b.length - a.length)[0];
      const json = key ? routes[key]?.(body, url) : {};
      if (json instanceof Response) return json;
      return new Response(JSON.stringify(json ?? {}), { status: 200 });
    }),
  );
  return calls;
}
