import { useCallback, useEffect, useState } from "react";

export type Theme = "dark" | "light";
const KEY = "ferryarr.theme";

/** Dark unless the viewer picked light (remembered per browser). */
export function initialTheme(): Theme {
  try {
    return localStorage.getItem(KEY) === "light" ? "light" : "dark";
  } catch {
    return "dark";
  }
}

export function applyTheme(theme: Theme): void {
  document.documentElement.dataset.theme = theme;
  document
    .querySelector('meta[name="theme-color"]')
    ?.setAttribute("content", theme === "light" ? "#e9f0ef" : "#0e1b22");
}

export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(initialTheme);
  useEffect(() => applyTheme(theme), [theme]);
  const toggle = useCallback(() => {
    setTheme((t) => {
      const next = t === "dark" ? "light" : "dark";
      try {
        localStorage.setItem(KEY, next);
      } catch {
        // private mode: not remembered
      }
      return next;
    });
  }, []);
  return [theme, toggle];
}
