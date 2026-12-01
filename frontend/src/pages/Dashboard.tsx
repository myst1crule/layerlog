import { Link } from "react-router-dom";
import type { Build, JobBrief, Printer, Stats } from "../api";
import { PartsMeter } from "../components/Parts";
import { Icon } from "../components/Icon";
import { JobCard } from "../components/JobCard";
import { PrinterCard } from "../components/PrinterCard";
import { Empty, ErrorBox, Loading } from "../components/ui";
import { grams, hours, percent, relative } from "../format";
import { useApi, useDocumentTitle } from "../hooks";
import { useLive } from "../live";

const THIRTY_DAYS = 30 * 86400;

export function StatTile({ icon, label, value, sub }: { icon: string; label: string; value: string; sub?: string }) {
  return (
    <div className="tile">
      <span className="tile-label">
        <Icon name={icon} size={15} /> {label}
      </span>
      <span className="tile-value">{value}</span>
      {sub && <span className="tile-sub">{sub}</span>}
    </div>
  );
}

export default function Dashboard() {
  useDocumentTitle("Dashboard");
  const live = useLive();
  const printers = useApi<Printer[]>("/printers", [live.printersVersion]);
  const recent = useApi<{ total: number; items: JobBrief[] }>("/jobs?limit=10", [live.jobsVersion]);
  const since = Math.floor(Date.now() / 1000 / 3600) * 3600 - THIRTY_DAYS;
  const stats = useApi<Stats>(`/stats?since=${since}`, [live.jobsVersion]);
  const builds = useApi<Build[]>("/builds", [live.jobsVersion, live.projectsVersion]);

  if (printers.error) return <ErrorBox message={printers.error} onRetry={printers.reload} />;
  if (!printers.data) return <Loading />;

  const t = stats.data?.totals;
  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Dashboard</h1>
          <div className="subtitle">Live printer status and your latest prints.</div>
        </div>
      </div>

      {printers.data.length === 0 ? (
        <Empty icon="printer" title="No printers yet">
          Add your first Klipper printer and Layerlog will start recording every print it makes — and import the history Moonraker already has.
          <div style={{ marginTop: 14 }}>
            <Link to="/printers" className="btn btn-primary">
              <Icon name="plus" /> Add printer
            </Link>
          </div>
        </Empty>
      ) : (
        <section className="printer-grid">
          {printers.data.map((p) => (
            <PrinterCard key={p.id} name={p.name} status={live.printers[p.id] ?? p.status} lastPrint={p.stats.last_print} />
          ))}
        </section>
      )}

      {builds.data && builds.data.length > 0 && (
        <section className="section">
          <div className="section-head">
            <h2>Builds in progress</h2>
          </div>
          <div className="builds">
            {builds.data.map((b) => (
              <Link key={b.id} to={`/projects/${b.id}`} className="build-card card-link">
                <span className="strong ellipsis">{b.name}</span>
                <PartsMeter done={b.parts_done} total={b.parts_total} />
                <span className="muted small">
                  {b.parts_total - b.parts_done} left{b.last_printed ? ` · last print ${relative(b.last_printed)}` : ""}
                </span>
              </Link>
            ))}
          </div>
        </section>
      )}

      {t && t.jobs > 0 && (
        <section className="section">
          <div className="section-head">
            <h2>Last 30 days</h2>
            <Link to="/stats" className="small muted">
              All statistics <Icon name="chevron-right" size={14} />
            </Link>
          </div>
          <div className="tiles">
            <StatTile icon="layers" label="Prints" value={String(t.jobs)} sub={`${t.success} succeeded · ${t.failed} failed`} />
            <StatTile icon="check" label="Success rate" value={percent(t.success_rate)} sub={`${t.cancelled} cancelled`} />
            <StatTile icon="clock" label="Print time" value={hours(t.print_seconds)} />
            <StatTile icon="spool" label="Filament" value={grams(t.filament_g)} sub={t.cost ? `≈ ${t.cost.toFixed(2)} in material` : undefined} />
          </div>
        </section>
      )}

      <section className="section">
        <div className="section-head">
          <h2>Recent prints</h2>
          <Link to="/jobs" className="small muted">
            Full history <Icon name="chevron-right" size={14} />
          </Link>
        </div>
        {recent.data && recent.data.items.length === 0 ? (
          <Empty icon="history" title="No prints recorded yet">
            Prints show up here as soon as they start. Existing Moonraker history is imported when you add a printer.
          </Empty>
        ) : recent.data ? (
          <div className="card-grid">
            {recent.data.items.map((job) => (
              <JobCard key={job.id} job={job} />
            ))}
          </div>
        ) : (
          <Loading />
        )}
      </section>
    </div>
  );
}
