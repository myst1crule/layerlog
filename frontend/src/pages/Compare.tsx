import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import type { CompareResult, JobBrief } from "../api";
import { Icon } from "../components/Icon";
import { Empty, ErrorBox, FilamentDots, Loading, ResultBadge, Thumb } from "../components/ui";
import { jobDuration } from "../components/JobCard";
import { dateTime, grams } from "../format";
import { useApi, useDocumentTitle } from "../hooks";

function JobHeader({ job, side }: { job: JobBrief; side: "A" | "B" }) {
  return (
    <Link to={`/jobs/${job.id}`} className="compare-job">
      <Thumb src={job.thumbnail_url} alt="" />
      <div style={{ minWidth: 0 }} className="stack">
        <div className="row" style={{ gap: 8 }}>
          <span className="chip">{side}</span>
          <span className="strong ellipsis">{job.title}</span>
        </div>
        <div className="row small muted" style={{ gap: 10 }}>
          <ResultBadge result={job.result} size="sm" />
          <span>{dateTime(job.start_time)}</span>
          <span className="mono">{jobDuration(job)}</span>
          <span className="mono">{grams(job.filament_g)}</span>
          <FilamentDots filaments={job.filaments} />
        </div>
      </div>
    </Link>
  );
}

export default function ComparePage() {
  useDocumentTitle("Compare settings");
  const [params] = useSearchParams();
  const a = params.get("a");
  const b = params.get("b");
  const { data, error } = useApi<CompareResult>(a && b ? `/compare?a=${a}&b=${b}` : null);
  const [changedOnly, setChangedOnly] = useState(true);
  const [filter, setFilter] = useState("");

  const rows = useMemo(() => {
    if (!data) return [];
    return data.rows.filter(
      (r) => (!changedOnly || r.changed) && (!filter || `${r.key} ${r.a ?? ""} ${r.b ?? ""}`.toLowerCase().includes(filter.toLowerCase())),
    );
  }, [data, changedOnly, filter]);

  if (!a || !b) return <Empty icon="compare" title="Pick two prints to compare">Open a print and use “Compare with…” in its settings panel.</Empty>;
  if (error) return <ErrorBox message={error} />;
  if (!data) return <Loading />;

  let lastGroup = "";
  return (
    <div className="page">
      <div className="page-head">
        <div>
          <Link to={`/jobs/${a}`} className="back-link">
            <Icon name="chevron-left" size={16} /> Back to print
          </Link>
          <h1 style={{ marginTop: 8 }}>Compare settings</h1>
          <div className="subtitle">
            {data.changed_count} setting{data.changed_count === 1 ? "" : "s"} differ between these prints.
          </div>
        </div>
        <Link className="btn" to={`/compare?a=${b}&b=${a}`}>
          <Icon name="repeat" size={15} /> Swap
        </Link>
      </div>
      <div className="compare-head">
        <JobHeader job={data.a} side="A" />
        <JobHeader job={data.b} side="B" />
      </div>
      {(!data.has_settings.a || !data.has_settings.b) && (
        <div className="notice notice-warn">
          <Icon name="alert" /> {!data.has_settings.a ? "Print A" : "Print B"} has no recorded slicer settings, so every value shows as different.
        </div>
      )}
      <div className="filters">
        <div className="segmented">
          <button className={changedOnly ? "active" : ""} onClick={() => setChangedOnly(true)}>
            Differences ({data.changed_count})
          </button>
          <button className={!changedOnly ? "active" : ""} onClick={() => setChangedOnly(false)}>
            All settings ({data.rows.length})
          </button>
        </div>
        <div className="search">
          <Icon name="search" size={15} />
          <input className="input" placeholder="Filter…" value={filter} onChange={(e) => setFilter(e.target.value)} />
        </div>
      </div>
      <div className="panel panel-flush table-wrap">
        <table className="table compare-table">
          <thead>
            <tr>
              <th>Setting</th>
              <th>A</th>
              <th>B</th>
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 && (
              <tr>
                <td colSpan={3} className="muted" style={{ textAlign: "center", padding: 24 }}>
                  {changedOnly ? "These prints used identical settings." : "No settings match."}
                </td>
              </tr>
            )}
            {rows.map((r) => {
              const header = r.group !== lastGroup;
              lastGroup = r.group;
              return [
                header && (
                  <tr key={`g-${r.group}`} className="group-row">
                    <td colSpan={3}>{r.group}</td>
                  </tr>
                ),
                <tr key={r.key} className={r.changed ? "changed" : ""}>
                  <td>{r.key}</td>
                  <td>{r.a ?? <span className="faint">—</span>}</td>
                  <td>{r.b ?? <span className="faint">—</span>}</td>
                </tr>,
              ];
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
