import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api, qs, type CategoryList, type Facets, type JobBrief, type Printer } from "../api";
import { HideToggles } from "../components/HideToggles";
import { Icon } from "../components/Icon";
import { JobCard, JobRow } from "../components/JobCard";
import { Empty, ErrorBox, Loading } from "../components/ui";
import { useApi, useDebounced, useDocumentTitle, useHiddenResults, useLocalStorage } from "../hooks";
import { useLive } from "../live";

const PAGE = 48;
const RESULTS = [
  { id: "", label: "All" },
  { id: "success", label: "Success" },
  { id: "failed", label: "Failed" },
  { id: "cancelled", label: "Cancelled" },
  { id: "printing", label: "Printing" },
];

export default function JobsPage() {
  useDocumentTitle("Print history");
  const live = useLive();
  const [params, setParams] = useSearchParams();
  const [search, setSearch] = useState(params.get("q") ?? "");
  const q = useDebounced(search, 300);
  const [view, setView] = useLocalStorage<"grid" | "table">("layerlog.jobs.view", "grid");
  const [items, setItems] = useState<JobBrief[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [limit, setLimit] = useState(PAGE);
  const printers = useApi<Printer[]>("/printers");
  const facets = useApi<Facets>("/jobs/facets", [live.jobsVersion]);
  const categories = useApi<CategoryList>("/categories", [live.libraryVersion]);

  const filters = {
    result: params.get("result") ?? "",
    printer_id: params.get("printer") ?? "",
    material: params.get("material") ?? "",
    tag: params.get("tag") ?? "",
    category: params.get("category") ?? "",
    sort: params.get("sort") ?? "newest",
  };
  const set = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
    setLimit(PAGE);
  };

  useEffect(() => {
    if ((params.get("q") ?? "") !== q) set("q", q);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [q]);

  const [hidden, setHidden, hide] = useHiddenResults(filters.result);
  const query = qs({ ...filters, q, hide, limit, offset: 0 });
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    api
      .get<{ total: number; items: JobBrief[] }>(`/jobs${query}`)
      .then((res) => {
        if (cancelled) return;
        setItems(res.items);
        setTotal(res.total);
        setError(null);
      })
      .catch((err: Error) => !cancelled && setError(err.message))
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, [query, live.jobsVersion]);

  const activeFilters = Object.entries(filters).some(([k, v]) => k !== "sort" && v) || q || hide;

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Print history</h1>
          <div className="subtitle">
            {total.toLocaleString()} print{total === 1 ? "" : "s"}
            {activeFilters ? " matching your filters" : " recorded"}
          </div>
        </div>
        <div className="segmented" role="group" aria-label="View">
          <button className={view === "grid" ? "active" : ""} onClick={() => setView("grid")} aria-label="Grid view">
            <Icon name="grid" size={15} /> Grid
          </button>
          <button className={view === "table" ? "active" : ""} onClick={() => setView("table")} aria-label="Table view">
            <Icon name="list" size={15} /> Table
          </button>
        </div>
      </div>

      <div className="filters">
        <div className="search">
          <Icon name="search" size={16} />
          <input className="input" placeholder="Search name, notes, project…" value={search} onChange={(e) => setSearch(e.target.value)} />
        </div>
        <div className="segmented" role="group" aria-label="Result">
          {RESULTS.map((r) => (
            <button key={r.id} className={filters.result === r.id ? "active" : ""} onClick={() => set("result", r.id)}>
              {r.label}
            </button>
          ))}
        </div>
        <HideToggles hidden={hidden} onChange={(v) => (setHidden(v), setLimit(PAGE))} showing={filters.result} />
        <select className="select" value={filters.printer_id} onChange={(e) => set("printer", e.target.value)} aria-label="Printer">
          <option value="">All printers</option>
          {printers.data?.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
        <select className="select" value={filters.material} onChange={(e) => set("material", e.target.value)} aria-label="Material">
          <option value="">All materials</option>
          {facets.data?.materials.map((m) => (
            <option key={m.value} value={m.value}>
              {m.value} ({m.count})
            </option>
          ))}
        </select>
        {categories.data && categories.data.categories.length > 0 && (
          <select className="select" value={filters.category} onChange={(e) => set("category", e.target.value)} aria-label="Folder">
            <option value="">All folders</option>
            <option value="none">Uncategorized</option>
            {categories.data.categories.map((c) => (
              <option key={c.id} value={c.id}>
                {"\u00a0\u00a0\u00a0".repeat(c.path.length - 1)}
                {c.path.length > 1 ? "↳ " : ""}
                {c.name}
              </option>
            ))}
          </select>
        )}
        {facets.data && facets.data.tags.length > 0 && (
          <select className="select" value={filters.tag} onChange={(e) => set("tag", e.target.value)} aria-label="Tag">
            <option value="">All tags</option>
            {facets.data.tags.map((t) => (
              <option key={t.value} value={t.value}>
                {t.value} ({t.count})
              </option>
            ))}
          </select>
        )}
        <span className="grow" />
        <select className="select" value={filters.sort} onChange={(e) => set("sort", e.target.value)} aria-label="Sort">
          <option value="newest">Newest first</option>
          <option value="oldest">Oldest first</option>
          <option value="longest">Longest print</option>
          <option value="rating">Highest rated</option>
        </select>
      </div>

      {error && <ErrorBox message={error} />}
      {!error && items.length === 0 && !loading ? (
        <Empty icon="search" title={activeFilters ? "No prints match these filters" : "No prints yet"}>
          {activeFilters ? "Try clearing a filter or searching for something else." : "Prints appear here automatically once a printer is connected."}
        </Empty>
      ) : view === "grid" ? (
        <div className="card-grid">
          {items.map((job) => (
            <JobCard key={job.id} job={job} />
          ))}
        </div>
      ) : (
        <div className="panel panel-flush table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th />
                <th>Print</th>
                <th>Result</th>
                <th>Printer</th>
                <th>Date</th>
                <th>Duration</th>
                <th>Filament</th>
                <th>Layer</th>
                <th>Rating</th>
              </tr>
            </thead>
            <tbody>
              {items.map((job) => (
                <JobRow key={job.id} job={job} />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {loading && items.length === 0 && <Loading />}
      {items.length < total && (
        <div className="load-more">
          <button className="btn" onClick={() => setLimit(limit + PAGE)} disabled={loading}>
            {loading ? "Loading…" : `Show more (${total - items.length} remaining)`}
          </button>
        </div>
      )}
    </div>
  );
}
