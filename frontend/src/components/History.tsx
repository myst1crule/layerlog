import { useState } from "react";
import { Link } from "react-router-dom";
import type { Change, Diff, HistoryPrint, ProjectHistory, Revision } from "../api";
import { date, dateTime, duration, grams } from "../format";
import { Icon } from "./Icon";
import { jobDuration } from "./JobCard";
import { FilamentDots, ResultBadge, Stars, Swatch, Thumb } from "./ui";

const MODEL_ICON: Record<string, string> = {
  objects_added: "plus",
  objects_removed: "x",
  copies: "layers",
  scaled: "cube",
  resized: "cube",
  height: "cube",
  geometry: "cube",
  model_file: "file",
  project_file: "edit",
  mesh: "cube",
  printer: "printer",
  filament: "spool",
};

function ChangeLine({ change }: { change: Change }) {
  return (
    <li className="change-line">
      <Icon name={MODEL_ICON[change.kind] ?? "info"} size={14} />
      <span>{change.text}</span>
      {change.kind === "filament" && change.before !== undefined && (
        <span className="row" style={{ gap: 4 }}>
          <Swatch color={change.before || null} size={12} />
          <Icon name="chevron-right" size={12} />
          <Swatch color={change.after || null} size={12} />
        </span>
      )}
    </li>
  );
}

function Delta({ label, before, after, format }: { label: string; before: number; after: number; format: (v: number) => string }) {
  const diff = after - before;
  return (
    <span className="delta">
      {label} {format(before)} → {format(after)}{" "}
      <span className={diff > 0 ? "delta-up" : "delta-down"}>
        ({diff > 0 ? "+" : "−"}
        {format(Math.abs(diff))})
      </span>
    </span>
  );
}

function Value({ value, className }: { value: string | null; className: string }) {
  const color = value && /^#[0-9a-f]{6}$/i.test(value) ? value : null;
  return (
    <td className={`mono ${className}`}>
      {color && <Swatch color={color} size={11} />} {value ?? "—"}
    </td>
  );
}

/** What changed between two prints/revisions: settings, model, estimates, printer/filament. */
export function ChangeList({ diff, limit = 8 }: { diff: Diff; limit?: number }) {
  const [expanded, setExpanded] = useState(false);
  const settings = diff.settings ?? [];
  const shown = expanded ? settings : settings.slice(0, limit);
  const nothing = !diff.same_slice && settings.length === 0 && diff.model.length === 0 && !diff.slicer;
  return (
    <div className="changes">
      {diff.same_slice ? (
        <div className="muted small">
          <Icon name="repeat" size={14} /> Same slice as before — no setting or model edits.
        </div>
      ) : nothing ? (
        <div className="muted small">
          {diff.settings === null
            ? "Re-sliced. Settings weren't recorded for one of these prints, so changes can't be listed."
            : "Re-sliced, but no setting or model changes were detected (objects may have been moved on the plate)."}
        </div>
      ) : null}
      {settings.length > 0 && (
        <table className="change-table">
          <tbody>
            {shown.map((c) => (
              <tr key={c.key} title={c.key}>
                <td className="muted">{c.label}</td>
                <Value value={c.before} className="before" />
                <td className="arrow">
                  <Icon name="chevron-right" size={12} />
                </td>
                <Value value={c.after} className="after" />
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {settings.length > limit && (
        <button className="btn btn-sm btn-ghost" onClick={() => setExpanded(!expanded)}>
          {expanded ? "Show fewer" : `Show ${settings.length - limit} more setting changes`}
        </button>
      )}
      {(diff.model.length > 0 || diff.context.length > 0 || diff.slicer) && (
        <ul className="change-list">
          {diff.model.map((c, i) => (
            <ChangeLine key={`m${i}`} change={c} />
          ))}
          {diff.slicer && <ChangeLine change={{ kind: "slicer", text: `Slicer ${diff.slicer[0]} → ${diff.slicer[1]}` }} />}
          {diff.context.map((c, i) => (
            <ChangeLine key={`c${i}`} change={c} />
          ))}
        </ul>
      )}
      {(diff.estimates.time || diff.estimates.filament_g) && (
        <div className="row small muted" style={{ gap: 14 }}>
          {diff.estimates.time && <Delta label="Est. time" before={diff.estimates.time[0]} after={diff.estimates.time[1]} format={(v) => duration(v, { short: true })} />}
          {diff.estimates.filament_g && <Delta label="Filament" before={diff.estimates.filament_g[0]} after={diff.estimates.filament_g[1]} format={grams} />}
        </div>
      )}
    </div>
  );
}

function PrintTile({ job }: { job: HistoryPrint }) {
  return (
    <Link to={`/jobs/${job.id}`} className="print-tile card-link">
      <Thumb src={job.thumbnail_url} alt="" className="thumb-sm" />
      <div className="print-tile-body">
        <div className="row" style={{ gap: 6 }}>
          <ResultBadge result={job.result} size="sm" />
          <Stars value={job.rating} size={11} />
        </div>
        <div className="small">
          {date(job.start_time)} · {job.printer_name ?? "?"}
        </div>
        <div className="small muted row" style={{ gap: 6 }}>
          <FilamentDots filaments={job.filaments} max={2} />
          <span className="mono">{jobDuration(job)}</span>
        </div>
        {job.failure_reason && <div className="small tone-error ellipsis">{job.failure_reason}</div>}
        {job.context.map((c, i) => (
          <div key={i} className="small tone-accent ellipsis" title={c.text}>
            {c.text}
          </div>
        ))}
      </div>
    </Link>
  );
}

function RevisionItem({ rev, latest }: { rev: Revision; latest: boolean }) {
  const outcomes = (["success", "failed", "cancelled", "printing"] as const).filter((r) => rev.counts[r] > 0);
  return (
    <li className={`revision ${latest ? "is-latest" : ""}`}>
      <span className="revision-marker" aria-hidden>
        R{rev.number}
      </span>
      <div className="revision-card">
        <header className="revision-head">
          <div className="row" style={{ gap: 8 }}>
            <h3>Revision {rev.number}</h3>
            {latest && <span className="chip chip-accent">latest</span>}
            {outcomes.map((r) => (
              <span key={r} className={`badge badge-sm badge-${r}`}>
                {rev.counts[r]} {r}
              </span>
            ))}
          </div>
          <div className="row small muted" style={{ gap: 10 }}>
            <span title={dateTime(rev.first_print)}>
              {rev.first_print === rev.last_print ? date(rev.first_print) : `${date(rev.first_print)} – ${date(rev.last_print)}`}
            </span>
            {rev.project_file && (
              <span>
                <Icon name="edit" size={13} /> {rev.project_file.name} v{rev.project_file.version}
              </span>
            )}
            {rev.previous_job_id && (
              <Link to={`/compare?a=${rev.previous_job_id}&b=${rev.job_id}`} className="small">
                <Icon name="compare" size={13} /> Compare with R{rev.number - 1}
              </Link>
            )}
          </div>
        </header>
        {rev.changes ? (
          <div className="revision-changes">
            <div className="revision-summary">{rev.changes.summary}</div>
            <ChangeList diff={rev.changes} />
          </div>
        ) : (
          <div className="revision-changes muted small">First version of this model.</div>
        )}
        <div className="print-tiles">
          {rev.prints.map((p) => (
            <PrintTile key={p.id} job={p} />
          ))}
        </div>
      </div>
    </li>
  );
}

export function RevisionTimeline({ history }: { history: ProjectHistory }) {
  const multi = history.tracks.length > 1;
  return (
    <div className="stack" style={{ gap: 28 }}>
      {history.tracks.map((track) => (
        <section key={track.name} className="stack" style={{ gap: 12 }}>
          {multi && (
            <div className="track-head">
              <Icon name="layers" size={15} />
              <strong>{track.name}</strong>
              <span className="muted small">
                {track.revision_count} revision{track.revision_count === 1 ? "" : "s"} · {track.print_count} print{track.print_count === 1 ? "" : "s"}
              </span>
            </div>
          )}
          <ol className="timeline">
            {track.revisions.map((rev, i) => (
              <RevisionItem key={rev.key} rev={rev} latest={i === 0} />
            ))}
          </ol>
        </section>
      ))}
    </div>
  );
}
