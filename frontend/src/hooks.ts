import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";

/** Fetch JSON from the API; keeps showing previous data while refetching. */
export function useApi<T>(path: string | null, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(path !== null);
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    if (path === null) {
      setLoading(false);
      return;
    }
    let cancelled = false;
    // a newer request replaces this one: stop it, so slow responses can't pile up on the server
    const controller = new AbortController();
    setLoading(true);
    api
      .get<T>(path, controller.signal)
      .then((result) => {
        if (!cancelled) {
          setData(result);
          setError(null);
        }
      })
      .catch((err: Error) => {
        if (!cancelled) setError(err.message);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, tick, ...deps]);

  return { data, error, loading, reload, setData };
}

export function useDebounced<T>(value: T, ms = 300): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const t = window.setTimeout(() => setDebounced(value), ms);
    return () => window.clearTimeout(t);
  }, [value, ms]);
  return debounced;
}

export function useLocalStorage<T>(key: string, initial: T): [T, (v: T) => void] {
  const [value, setValue] = useState<T>(() => {
    try {
      const raw = window.localStorage.getItem(key);
      return raw ? (JSON.parse(raw) as T) : initial;
    } catch {
      return initial;
    }
  });
  const set = useCallback(
    (v: T) => {
      setValue(v);
      try {
        window.localStorage.setItem(key, JSON.stringify(v));
      } catch {
        /* storage unavailable */
      }
    },
    [key],
  );
  return [value, set];
}

export type HiddenResults = { failed: boolean; cancelled: boolean };

/** "Hide failed" / "Hide cancelled" view options, shared by Print history and the Library and
 * remembered in this browser. Returns the value, its setter and the `hide` API parameter
 * (leaving out a result that `showing` explicitly asks for, e.g. the Failed filter). */
export function useHiddenResults(showing?: string): [HiddenResults, (v: HiddenResults) => void, string] {
  const [hidden, setHidden] = useLocalStorage<HiddenResults>("layerlog.hide", { failed: false, cancelled: false });
  const param = (["failed", "cancelled"] as const).filter((r) => hidden[r] && showing !== r).join(",");
  return [hidden, setHidden, param];
}

/** Ticks every `ms` so relative times / ETAs stay fresh. */
export function useNow(ms = 30000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), ms);
    return () => window.clearInterval(t);
  }, [ms]);
  return now;
}

export function useDocumentTitle(title: string) {
  const prev = useRef(document.title);
  useEffect(() => {
    const original = prev.current;
    document.title = title ? `${title} · Layerlog` : "Layerlog";
    return () => {
      document.title = original;
    };
  }, [title]);
}
