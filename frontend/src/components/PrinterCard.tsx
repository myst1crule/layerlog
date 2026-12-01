import { Link } from "react-router-dom";
import type { PrinterStatus } from "../api";
import { basename, duration, relative } from "../format";
import { Icon } from "./Icon";
import { ProgressBar, Thumb } from "./ui";

const STATE_LABEL: Record<string, string> = {
  printing: "Printing",
  paused: "Paused",
  standby: "Idle",
  complete: "Finished",
  cancelled: "Cancelled",
  error: "Error",
};

export function connectionLabel(status: PrinterStatus | undefined): { label: string; tone: string } {
  if (!status || status.connection === "disabled") return { label: "Disabled", tone: "muted" };
  if (status.connection === "connecting") return { label: "Connecting…", tone: "warn" };
  if (status.connection === "offline") return { label: "Offline", tone: "error" };
  if (status.klippy_state && status.klippy_state !== "ready") return { label: `Klipper ${status.klippy_state}`, tone: "warn" };
  const state = status.state ?? "standby";
  const tone = state === "printing" ? "accent" : state === "paused" ? "warn" : state === "error" ? "error" : state === "complete" ? "success" : "muted";
  return { label: STATE_LABEL[state] ?? state, tone };
}

function Temp({ label, value }: { label: string; value?: { temperature: number | null; target: number | null } }) {
  if (!value || value.temperature === null) return null;
  return (
    <span className="temp" title={label}>
      <Icon name={label === "Nozzle" ? "nozzle" : "thermometer"} size={14} />
      <span className="mono">{Math.round(value.temperature)}°</span>
      {value.target ? <span className="muted mono">/{Math.round(value.target)}°</span> : null}
    </span>
  );
}

export function PrinterCard({ name, status, lastPrint }: { name: string; status: PrinterStatus | undefined; lastPrint?: number | null }) {
  const { label, tone } = connectionLabel(status);
  const active = status?.state === "printing" || status?.state === "paused";
  const thumb = status?.thumbnail_file_id ? `/api/files/${status.thumbnail_file_id}` : null;
  return (
    <div className={`printer-card ${active ? "is-active" : ""}`}>
      <header className="printer-card-head">
        <span className={`dot dot-${tone}`} />
        <h3>{name}</h3>
        <span className={`state-label tone-${tone}`}>{label}</span>
      </header>
      {active && status ? (
        <div className="printer-job">
          <Thumb src={thumb} alt="" className="thumb-sm" />
          <div className="printer-job-info">
            {status.current_job_id ? (
              <Link to={`/jobs/${status.current_job_id}`} className="strong ellipsis">
                {basename(status.filename ?? "")}
              </Link>
            ) : (
              <span className="strong ellipsis">{basename(status.filename ?? "")}</span>
            )}
            <ProgressBar value={status.progress ?? 0} tone={status.state === "paused" ? "warn" : "accent"} />
            <div className="printer-job-stats small">
              <span className="mono strong">{Math.round((status.progress ?? 0) * 100)}%</span>
              {status.current_layer && status.total_layer ? (
                <span className="muted">
                  <Icon name="layers" size={13} /> {status.current_layer}/{status.total_layer}
                </span>
              ) : null}
              <span className="muted">
                <Icon name="timer" size={13} /> {status.eta ? `${duration(status.eta, { short: true })} left` : duration(status.print_duration, { short: true })}
              </span>
            </div>
          </div>
        </div>
      ) : (
        <div className="printer-idle muted small">
          {status?.connection === "offline" ? (
            <span className="ellipsis" title={status.error ?? undefined}>
              <Icon name="wifi-off" size={14} /> {status.error ?? "Can't reach Moonraker"}
            </span>
          ) : (
            <span>Last print {relative(lastPrint)}</span>
          )}
        </div>
      )}
      <footer className="printer-card-foot small">
        <Temp label="Nozzle" value={status?.temps?.extruder} />
        <Temp label="Bed" value={status?.temps?.heater_bed} />
        {status?.warnings?.map((w) => (
          <span key={w} className="tone-warn" title={w}>
            <Icon name="alert" size={14} />
          </span>
        ))}
      </footer>
    </div>
  );
}
