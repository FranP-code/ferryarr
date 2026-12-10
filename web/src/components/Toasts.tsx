import { createContext, type ReactNode, useCallback, useContext, useState } from "react";
import { Icon } from "./icons";

interface Toast {
  id: number;
  text: string;
  tone: "ok" | "error";
}

const ToastContext = createContext<(text: string, tone?: Toast["tone"]) => void>(() => {});

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const dismiss = useCallback((id: number) => setToasts((t) => t.filter((x) => x.id !== id)), []);
  const push = useCallback(
    (text: string, tone: Toast["tone"] = "ok") => {
      const id = Date.now() + Math.random();
      setToasts((t) => [...t.slice(-3), { id, text, tone }]);
      setTimeout(() => dismiss(id), tone === "error" ? 8000 : 3500);
    },
    [dismiss],
  );
  return (
    <ToastContext.Provider value={push}>
      {children}
      <div
        className="pointer-events-none fixed inset-x-4 bottom-4 z-50 flex flex-col items-end gap-2 sm:left-auto sm:max-w-sm"
        aria-live="polite"
      >
        {toasts.map((t) => (
          <div
            key={t.id}
            role={t.tone === "error" ? "alert" : "status"}
            data-testid="toast"
            data-tone={t.tone}
            className={`pointer-events-auto flex w-full items-start gap-3 rounded-md border px-4 py-2.5 text-sm shadow-black/25 shadow-lg ${
              t.tone === "error" ? "border-flare/60 bg-hull text-foam" : "border-rope bg-hull-2 text-foam"
            }`}
          >
            <Icon
              name={t.tone === "error" ? "warn" : "check"}
              className={`mt-0.5 h-4 w-4 ${t.tone === "error" ? "text-flare" : "text-tide"}`}
            />
            <span className="min-w-0 flex-1 break-words">{t.text}</span>
            <button
              type="button"
              onClick={() => dismiss(t.id)}
              className="-mr-1 rounded p-0.5 text-mist hover:text-foam"
              aria-label="Dismiss"
            >
              <Icon name="close" className="h-3.5 w-3.5" />
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast() {
  return useContext(ToastContext);
}
