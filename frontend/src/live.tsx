import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import type { PrinterStatus } from "./api";

interface LiveState {
  printers: Record<number, PrinterStatus>;
  connected: boolean;
  /** Increments whenever jobs change; pages include it in their fetch deps to refresh. */
  jobsVersion: number;
  projectsVersion: number;
  printersVersion: number;
  libraryVersion: number;
}

const LiveContext = createContext<LiveState>({
  printers: {},
  connected: false,
  jobsVersion: 0,
  projectsVersion: 0,
  printersVersion: 0,
  libraryVersion: 0,
});

export function LiveProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<LiveState>({
    printers: {},
    connected: false,
    jobsVersion: 0,
    projectsVersion: 0,
    printersVersion: 0,
    libraryVersion: 0,
  });
  const pending = useRef<{ jobs: boolean; projects: boolean; library: boolean; timer: number | null }>({
    jobs: false,
    projects: false,
    library: false,
    timer: null,
  });

  const flush = useCallback(() => {
    const p = pending.current;
    p.timer = null;
    setState((s) => ({
      ...s,
      jobsVersion: p.jobs ? s.jobsVersion + 1 : s.jobsVersion,
      projectsVersion: p.projects ? s.projectsVersion + 1 : s.projectsVersion,
      libraryVersion: p.library ? s.libraryVersion + 1 : s.libraryVersion,
    }));
    p.jobs = false;
    p.projects = false;
    p.library = false;
  }, []);

  const schedule = useCallback(
    (what: "jobs" | "projects" | "library") => {
      const p = pending.current;
      p[what] = true;
      if (p.timer === null) p.timer = window.setTimeout(flush, 400);
    },
    [flush],
  );

  useEffect(() => {
    const source = new EventSource("/api/events");
    source.onopen = () => setState((s) => ({ ...s, connected: true }));
    source.onerror = () => setState((s) => ({ ...s, connected: false }));
    source.addEventListener("printer_status", (e) => {
      const status = JSON.parse((e as MessageEvent).data) as PrinterStatus;
      setState((s) => {
        const prev = s.printers[status.printer_id];
        const stateChanged = prev?.state !== status.state || prev?.connection !== status.connection;
        return {
          ...s,
          printers: { ...s.printers, [status.printer_id]: status },
          printersVersion: stateChanged ? s.printersVersion + 1 : s.printersVersion,
        };
      });
    });
    for (const name of ["job_updated", "job_deleted", "jobs_synced"]) {
      source.addEventListener(name, () => {
        schedule("jobs");
        schedule("library");
      });
    }
    for (const name of ["projects_changed", "library_changed"]) {
      source.addEventListener(name, () => {
        schedule("projects");
        schedule("jobs");
        schedule("library");
      });
    }
    return () => source.close();
  }, [schedule]);

  return <LiveContext.Provider value={state}>{children}</LiveContext.Provider>;
}

export function useLive() {
  return useContext(LiveContext);
}
