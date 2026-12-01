import { useMemo, useState } from "react";
import type { Printer, Stats } from "../api";
import { ColumnChart, HBarList, type Series } from "../components/charts";
import { Icon } from "../components/Icon";
import { Empty, ErrorBox, Loading } from "../components/ui";
import { grams, hours, money, percent } from "../format";
import { useApi, useDocumentTitle } from "../hooks";
import { useLive } from "../live";
import { StatTile } from "./Dashboard";

const RANGES = [
  { id: "30", label: "30 days", days: 30 },
  { id: "90", label: "90 days", days: 90 },
  { id: "365", label: "12 months", days: 365 },
  { id: "all", label: "All time", days: 0 },
];

// Print outcome is a status, so it uses the reserved status colors (always shown with a legend).
const RESULT_SERIES: Series[] = [
  { key: "success", label: "Success", color: "var(--good)" },
  { key: "failed", label: "Failed", color: "var(--critical)" },
  { key: "cancelled", label: "Cancelled", color: "var(--neutral)" },
];
const HOURS_SERIES: Series[] = [{ key: "hours", label: "Print hours", color: "var(--series-1)" }];
const COUNT_SERIES: Series[] = [{ key: "prints", label: "Prints started", color: "var(--series-1)" }];

function monthLabel(month: string, long = false): string {
  const [y, m] = month.split("-").map(Number);
  return new Date(y, m - 1, 1).toLocaleDateString(undefined, long ? { month: "long", year: "numeric" } : { month: "short" });
}

export default function StatsPage() {
  useDocumentTitle("Statistics");
  const live = useLive();
  const [range, setRange] = useState("365");
  const [printer, setPrinter] = useState("");
  const [showTable, setShowTable] = useState(false);
  const printers = useApi<Printer[]>("/printers");
  const days = RANGES.find((r) => r.id === range)?.days ?? 0;
  const since = days ? Math.floor(Date.now() / 1000 / 3600) * 3600 - days * 86400 : null;
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const params = new URLSearchParams({ tz, months: "24" });
  if (since) params.set("since", String(since));
  if (printer) params.set("printer_id", printer);
  const { data, error, reload } = useApi<Stats>(`/stats?${params}`, [live.jobsVersion]);

  const months = useMemo(
    () =>
      (data?.by_month ?? []).map((m) => ({
        label: monthLabel(m.month),
        title: monthLabel(m.month, true),
        values: { success: m.success ?? 0, failed: m.failed ?? 0, cancelled: m.cancelled ?? 0, hours: m.print_seconds / 3600 },
      })),
    [data],
  );
  const hourColumns = useMemo(
    () => (data?.by_hour ?? []).map((count, h) => ({ label: String(h), title: `${h}:00 – ${h}:59`, values: { prints: count } })),
    [data],
  );

  if (error) return <ErrorBox message={error} onRetry={reload} />;
  const t = data?.totals;
  const colorTotal = data?.by_color.reduce((s, c) => s + c.filament_g, 0) ?? 0;

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Statistics</h1>
          <div className="subtitle">How much you print, what with, and how often it works.</div>
        </div>
      </div>
      <div className="filters">
        <div className="segmented" role="group" aria-label="Time range">
          {RANGES.map((r) => (
            <button key={r.id} className={range === r.id ? "active" : ""} onClick={() => setRange(r.id)}>
              {r.label}
            </button>
          ))}
        </div>
        <select className="select" value={printer} onChange={(e) => setPrinter(e.target.value)} aria-label="Printer">
          <option value="">All printers</option>
          {printers.data?.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
      </div>

      {!data || !t ? (
        <Loading />
      ) : t.jobs === 0 ? (
        <Empty icon="stats" title="Nothing to chart yet">No prints in this range.</Empty>
      ) : (
        <>
          <div className="tiles">
            <StatTile icon="layers" label="Prints" value={t.jobs.toLocaleString()} sub={`${t.success} ok · ${t.failed} failed · ${t.cancelled} cancelled`} />
            <StatTile icon="check" label="Success rate" value={percent(t.success_rate)} sub="of prints that ran to the end or failed" />
            <StatTile icon="clock" label="Print time" value={hours(t.print_seconds)} />
            <StatTile icon="spool" label="Filament" value={grams(t.filament_g)} />
            <StatTile icon="coins" label="Material cost" value={money(t.cost)} sub="from slicer / Spoolman prices" />
          </div>

          <div className="split">
            <div className="panel">
              <div className="panel-title">
                <h2>Prints per month</h2>
                <button className="btn btn-sm btn-ghost" onClick={() => setShowTable(!showTable)}>
                  <Icon name={showTable ? "stats" : "list"} size={14} /> {showTable ? "Chart" : "Table"}
                </button>
              </div>
              {showTable ? (
                <div className="table-wrap">
                  <table className="table">
                    <thead>
                      <tr>
                        <th>Month</th>
                        <th className="num">Success</th>
                        <th className="num">Failed</th>
                        <th className="num">Cancelled</th>
                        <th className="num">Hours</th>
                        <th className="num">Filament</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.by_month.map((m) => (
                        <tr key={m.month}>
                          <td>{monthLabel(m.month, true)}</td>
                          <td className="num">{m.success ?? 0}</td>
                          <td className="num">{m.failed ?? 0}</td>
                          <td className="num">{m.cancelled ?? 0}</td>
                          <td className="num">{(m.print_seconds / 3600).toFixed(1)}</td>
                          <td className="num">{grams(m.filament_g)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <ColumnChart columns={months} series={RESULT_SERIES} />
              )}
            </div>
            <div className="panel">
              <h2>Filament by material</h2>
              <HBarList
                rows={data.by_material.map((m) => ({ key: m.material, label: m.material, value: m.filament_g }))}
                format={(v) => grams(v)}
              />
            </div>
          </div>

          <div className="split">
            <div className="panel">
              <h2>Print hours per month</h2>
              <ColumnChart columns={months} series={HOURS_SERIES} integer={false} format={(v) => (v >= 10 || v === 0 ? String(Math.round(v)) : v.toFixed(1))} />
            </div>
            <div className="panel">
              <h2>When prints start</h2>
              <ColumnChart columns={hourColumns} series={COUNT_SERIES} height={180} />
            </div>
          </div>

          <div className="split">
            <div className="panel panel-flush">
              <h2 style={{ padding: "18px 18px 0" }}>By printer</h2>
              <div className="table-wrap">
                <table className="table">
                  <thead>
                    <tr>
                      <th>Printer</th>
                      <th className="num">Prints</th>
                      <th className="num">Success</th>
                      <th className="num">Hours</th>
                      <th className="num">Filament</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.by_printer.map((p) => {
                      const finished = (p.success ?? 0) + (p.failed ?? 0);
                      return (
                        <tr key={String(p.printer_id)}>
                          <td className="strong">{p.name}</td>
                          <td className="num">{p.jobs}</td>
                          <td className="num">{finished ? percent((p.success ?? 0) / finished) : "—"}</td>
                          <td className="num">{(p.print_seconds / 3600).toFixed(1)}</td>
                          <td className="num">{grams(p.filament_g)}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
            <div className="stack">
              {data.by_color.length > 0 && (
                <div className="panel">
                  <h2>Colors you print with</h2>
                  <div className="color-strip" role="img" aria-label="Filament colors by amount used">
                    {data.by_color.map((c) => (
                      <span key={c.color_hex} style={{ flex: c.filament_g, background: c.color_hex }} title={`${c.color_hex} · ${grams(c.filament_g)} (${percent(c.filament_g / colorTotal)})`} />
                    ))}
                  </div>
                  <div className="muted small" style={{ marginTop: 8 }}>
                    Width shows how much of each color you used. Hover for amounts.
                  </div>
                </div>
              )}
              <div className="panel">
                <h2>Why prints failed</h2>
                {data.failure_reasons.length === 0 ? (
                  <div className="muted small">Mark failed prints with a reason on their page to see patterns here.</div>
                ) : (
                  <HBarList rows={data.failure_reasons.map((r) => ({ key: r.reason, label: r.reason, value: r.count }))} format={(v) => String(v)} />
                )}
              </div>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
