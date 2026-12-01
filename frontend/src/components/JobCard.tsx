import { Link } from "react-router-dom";
import type { JobBrief } from "../api";
import { date, duration, grams, relative } from "../format";
import { Icon } from "./Icon";
import { FilamentDots, ResultBadge, Stars, Thumb } from "./ui";

/** Print time so far for running jobs (Moonraker only reports it once the job ends). */
export function jobDuration(job: JobBrief): string {
  return duration(job.result === "printing" ? Date.now() / 1000 - job.start_time : job.print_duration, { short: true });
}

export function JobCard({ job }: { job: JobBrief }) {
  return (
    <Link to={`/jobs/${job.id}`} className="job-card card-link">
      <div className="job-card-media">
        <Thumb src={job.thumbnail_url} alt={job.title} />
        <div className="job-card-badges">
          <ResultBadge result={job.result} size="sm" />
        </div>
        {job.timelapse_state === "found" && (
          <span className="media-flag" title="Timelapse available">
            <Icon name="video" size={14} />
          </span>
        )}
      </div>
      <div className="job-card-body">
        <div className="job-card-title" title={job.filename}>
          {job.title}
        </div>
        <div className="job-card-meta muted small">
          <span>{job.printer_name ?? "Unknown printer"}</span>
          <span aria-hidden>·</span>
          <span title={date(job.start_time)}>{relative(job.start_time)}</span>
        </div>
        <div className="job-card-foot small">
          <span className="mono">
            <Icon name="clock" size={13} /> {jobDuration(job)}
          </span>
          {job.filament_g !== null && <span className="mono">{grams(job.filament_g)}</span>}
          <FilamentDots filaments={job.filaments} max={3} />
          <span className="grow" />
          <Stars value={job.rating} size={12} />
        </div>
      </div>
    </Link>
  );
}

export function JobRow({ job }: { job: JobBrief }) {
  return (
    <tr>
      <td className="cell-thumb">
        <Link to={`/jobs/${job.id}`}>
          <Thumb src={job.thumbnail_url} alt="" className="thumb-xs" />
        </Link>
      </td>
      <td>
        <Link to={`/jobs/${job.id}`} className="strong">
          {job.title}
        </Link>
        {job.project_name && <div className="muted small">{job.project_name}</div>}
      </td>
      <td>
        <ResultBadge result={job.result} size="sm" />
      </td>
      <td className="nowrap">{job.printer_name ?? "—"}</td>
      <td className="nowrap" title={relative(job.start_time)}>
        {date(job.start_time)}
      </td>
      <td className="mono nowrap">{jobDuration(job)}</td>
      <td className="nowrap">
        <FilamentDots filaments={job.filaments} max={3} /> <span className="mono">{grams(job.filament_g)}</span>
      </td>
      <td className="mono">{job.layer_height ? `${job.layer_height} mm` : "—"}</td>
      <td>
        <Stars value={job.rating} size={12} />
      </td>
    </tr>
  );
}
