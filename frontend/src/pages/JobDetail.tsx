import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, type Attachment, type CategoryList, type Facets, type Filament, type JobBrief, type JobDetail, type Lineage, type Printer, type ProjectBrief, type ProjectDetail } from "../api";
import { ChangeList } from "../components/History";
import { JobPartsPanel } from "../components/Parts";
import { CategorySelect, categoryPath } from "../components/CategorySelect";
import { Icon } from "../components/Icon";
import { fileDownloadUrl, isProjectFile, ObjectToggle, ObjectTree, objectStlUrl, plateObjectName } from "../components/ModelFiles";
import { ModelViewer } from "../components/ModelViewer";
import { ConfirmButton, DropZone, Empty, ErrorBox, Loading, Modal, ResultBadge, Stars, Swatch, Tabs, TagInput, Thumb, Toggle, useToast } from "../components/ui";
import { basename, bytes, dateTime, duration, FAILURE_REASONS, grams, meters, money, relative } from "../format";
import { useApi, useDocumentTitle } from "../hooks";
import { useLive } from "../live";

type MediaTab = "timelapse" | "snapshot" | "preview" | "photos";

const ARCHIVE_NOTICE: Record<string, string> = {
  pending: "Archiving the G-code from the printer…",
  missing: "The G-code was deleted from the printer before Layerlog could archive it. Details come from Moonraker's saved metadata.",
  changed: "The file on the printer was overwritten after this print, so it wasn't archived (it would no longer match what was printed).",
  disabled: "G-code archiving is turned off for this printer.",
};

export default function JobDetailPage() {
  const { id } = useParams();
  const live = useLive();
  const toast = useToast();
  const navigate = useNavigate();
  const { data: job, error, reload, setData } = useApi<JobDetail>(`/jobs/${id}`, [live.jobsVersion]);
  useDocumentTitle(job?.title ?? "Print");

  if (error) return <ErrorBox message={error} onRetry={reload} />;
  if (!job) return <Loading />;

  const patch = async (body: Record<string, unknown>) => {
    try {
      setData(await api.patch<JobDetail>(`/jobs/${job.id}`, body));
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };

  return (
    <div className="page">
      <JobHeader job={job} patch={patch} onDeleted={() => navigate("/jobs")} reload={reload} />
      <Notices job={job} />
      <div className="detail-grid">
        <div className="stack">
          <MediaPanel job={job} reload={reload} />
          <SettingsPanel job={job} />
        </div>
        <div className="stack">
          <LineagePanel job={job} />
          <FactsPanel job={job} />
          <FilamentPanel job={job} reload={reload} />
          <ReviewPanel job={job} patch={patch} />
          <ProjectPanel job={job} patch={patch} />
          <JobPartsPanel jobId={job.id} projectId={job.project?.id ?? null} />
          {job.objects.length > 0 && (
            <div className="panel">
              <h2>Objects on the plate</h2>
              <div className="row">
                {job.objects.map((o) => (
                  <span key={o} className="chip">
                    {o.replace(/_id_\d+_copy_\d+$/, "")}
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function JobHeader({ job, patch, onDeleted, reload }: { job: JobDetail; patch: (b: Record<string, unknown>) => Promise<void>; onDeleted: () => void; reload: () => void }) {
  const toast = useToast();
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(job.title);
  const [reprint, setReprint] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const retryable = ["error", "missing", "disabled", "changed"].includes(job.archive_state) || ["not_found", "none"].includes(job.timelapse_state);

  return (
    <div className="detail-head">
      <div className="detail-title">
        <Link to="/jobs" className="back-link">
          <Icon name="chevron-left" size={16} /> Print history
        </Link>
        {editing ? (
          <form
            className="title-edit"
            onSubmit={async (e) => {
              e.preventDefault();
              await patch({ title: title.trim() === basename(job.filename).replace(/\.[^.]+$/, "") ? null : title });
              setEditing(false);
            }}
          >
            <input className="input" value={title} autoFocus onChange={(e) => setTitle(e.target.value)} />
            <button className="btn btn-primary">Save</button>
            <button type="button" className="btn" onClick={() => setEditing(false)}>
              Cancel
            </button>
          </form>
        ) : (
          <div className="row">
            <h1>{job.title}</h1>
            <button className="icon-btn" onClick={() => (setTitle(job.title), setEditing(true))} aria-label="Rename">
              <Icon name="edit" size={16} />
            </button>
          </div>
        )}
        <div className="row muted">
          <ResultBadge result={job.result} />
          <span>
            <Icon name="printer" size={15} /> {job.printer_name ?? "Deleted printer"}
          </span>
          <span>·</span>
          <span title={relative(job.start_time)}>{dateTime(job.start_time)}</span>
          {job.filename !== job.title && (
            <>
              <span>·</span>
              <span className="mono small" title="File on the printer">
                {job.filename}
              </span>
            </>
          )}
        </div>
      </div>
      <div className="row">
        {job.gcode && (
          <a className="btn" href={`${job.gcode.url}?download=1&name=${encodeURIComponent(basename(job.filename))}`}>
            <Icon name="download" size={16} /> G-code <span className="muted small">{bytes(job.gcode.size)}</span>
          </a>
        )}
        {job.gcode && (
          <button className="btn" onClick={() => setReprint(true)}>
            <Icon name="repeat" size={16} /> Reprint
          </button>
        )}
        {retryable && job.printer_online && job.result !== "printing" && (
          <button
            className="btn"
            disabled={refreshing}
            title="Retry archiving the G-code and looking for a timelapse"
            onClick={async () => {
              setRefreshing(true);
              try {
                await api.post(`/jobs/${job.id}/refresh`);
                toast("Checked the printer again", "success");
                reload();
              } catch (err) {
                toast((err as Error).message, "error");
              } finally {
                setRefreshing(false);
              }
            }}
          >
            <Icon name="refresh" size={16} /> {refreshing ? "Checking…" : "Re-check printer"}
          </button>
        )}
        <ConfirmButton
          onConfirm={async () => {
            await api.del(`/jobs/${job.id}`);
            toast("Print deleted", "success");
            onDeleted();
          }}
          confirmLabel="Delete permanently?"
        >
          <Icon name="trash" size={16} /> Delete
        </ConfirmButton>
      </div>
      {reprint && <ReprintModal job={job} onClose={() => setReprint(false)} />}
    </div>
  );
}

function ReprintModal({ job, onClose }: { job: JobDetail; onClose: () => void }) {
  const toast = useToast();
  const live = useLive();
  const printers = useApi<Printer[]>("/printers");
  const [printerId, setPrinterId] = useState<number | null>(job.printer_id);
  const [start, setStart] = useState(false);
  const [busy, setBusy] = useState(false);
  const target = printers.data?.find((p) => p.id === printerId);
  const status = printerId !== null ? live.printers[printerId] ?? target?.status : undefined;
  const busyPrinter = status?.state === "printing" || status?.state === "paused";
  const online = status?.connection === "online";
  return (
    <Modal
      title="Reprint"
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button
            className="btn btn-primary"
            disabled={busy || !online || (start && busyPrinter)}
            onClick={async () => {
              setBusy(true);
              try {
                const res = await api.post<{ path: string; print_started: boolean }>(`/jobs/${job.id}/reprint`, { printer_id: printerId, start });
                toast(res.print_started ? `Print started: ${res.path}` : `Uploaded to ${res.path}`, "success");
                onClose();
              } catch (err) {
                toast((err as Error).message, "error");
              } finally {
                setBusy(false);
              }
            }}
          >
            <Icon name={start ? "play" : "upload"} size={16} /> {start ? "Upload & start" : "Upload"}
          </button>
        </>
      }
    >
      <p className="muted" style={{ margin: 0 }}>
        Sends the exact archived G-code back to the printer as <span className="code">layerlog/{basename(job.filename)}</span>, so nothing
        already on the printer gets overwritten.
      </p>
      <label className="field">
        <span>Printer</span>
        <select className="select" value={printerId ?? ""} onChange={(e) => setPrinterId(Number(e.target.value))}>
          {printers.data?.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name} {live.printers[p.id]?.connection === "online" || p.status.connection === "online" ? "" : "(offline)"}
            </option>
          ))}
        </select>
      </label>
      {printerId !== job.printer_id && (
        <div className="notice notice-warn">
          <Icon name="alert" /> This G-code was sliced for {job.printer_name ?? "another printer"}
          {job.profiles.printer ? ` (${job.profiles.printer})` : ""}. Make sure the target printer is compatible.
        </div>
      )}
      <Toggle checked={start} onChange={setStart} label="Start printing immediately" hint={busyPrinter ? "The printer is busy right now." : "Make sure the bed is clear first."} />
    </Modal>
  );
}

function Notices({ job }: { job: JobDetail }) {
  const notices: { tone: string; text: string }[] = [];
  if (job.archive_state === "error") notices.push({ tone: "warn", text: `Couldn't archive the G-code: ${job.archive_error ?? "unknown error"}` });
  else if (ARCHIVE_NOTICE[job.archive_state]) notices.push({ tone: job.archive_state === "pending" ? "" : "warn", text: ARCHIVE_NOTICE[job.archive_state] });
  if (job.timelapse_state === "waiting") notices.push({ tone: "", text: "Waiting for the timelapse to finish rendering on the printer…" });
  if (!notices.length) return null;
  return (
    <div className="stack" style={{ gap: 8 }}>
      {notices.map((n) => (
        <div key={n.text} className={`notice ${n.tone ? `notice-${n.tone}` : ""}`}>
          <Icon name={n.tone === "warn" ? "alert" : "info"} /> {n.text}
        </div>
      ))}
    </div>
  );
}

function MediaPanel({ job, reload }: { job: JobDetail; reload: () => void }) {
  const toast = useToast();
  const timelapse = job.attachments.find((a) => a.kind === "timelapse");
  const poster = job.attachments.find((a) => a.kind === "timelapse_preview");
  const snapshot = job.attachments.filter((a) => a.kind === "snapshot").at(-1);
  const photos = job.attachments.filter((a) => a.kind === "photo" || a.kind === "other");
  const initial: MediaTab = timelapse ? "timelapse" : snapshot ? "snapshot" : "preview";
  const [tab, setTab] = useState<MediaTab>(initial);
  const [uploading, setUploading] = useState(false);
  useEffect(() => setTab(initial), [job.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const tabs: { id: MediaTab; label: React.ReactNode }[] = [];
  if (timelapse) tabs.push({ id: "timelapse", label: <><Icon name="video" size={15} /> Timelapse</> });
  if (snapshot) tabs.push({ id: "snapshot", label: <><Icon name="camera" size={15} /> Finished</> });
  tabs.push({ id: "preview", label: <><Icon name="cube" size={15} /> Slicer preview</> });
  tabs.push({ id: "photos", label: <><Icon name="image" size={15} /> Photos {photos.length ? `(${photos.length})` : ""}</> });

  const upload = async (files: File[]) => {
    const form = new FormData();
    files.forEach((f) => form.append("files", f));
    form.append("kind", "photo");
    setUploading(true);
    try {
      await api.upload<Attachment[]>(`/jobs/${job.id}/attachments`, form);
      toast(`Added ${files.length} photo${files.length > 1 ? "s" : ""}`, "success");
      reload();
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setUploading(false);
    }
  };

  return (
    <div className="media-panel">
      <Tabs tabs={tabs} value={tab} onChange={setTab} />
      {tab === "timelapse" && timelapse && (
        <div className="media-stage">
          <video key={timelapse.url} src={timelapse.url} poster={poster?.url} controls preload="metadata" />
        </div>
      )}
      {tab === "snapshot" && snapshot && (
        <div className="media-stage">
          <img src={snapshot.url} alt="Printer camera when the print finished" />
        </div>
      )}
      {tab === "preview" && (
        <div className="media-stage" style={{ background: "transparent" }}>
          <Thumb src={job.thumbnail_url} alt={job.title} />
        </div>
      )}
      {tab === "photos" && (
        <div className="photo-grid">
          {photos.map((p) => (
            <a key={p.id} href={p.url} target="_blank" rel="noreferrer">
              {p.mime?.startsWith("image/") ? <img src={p.url} alt={p.name} loading="lazy" /> : <span className="viewer-overlay small">{p.name}</span>}
              <button
                className="icon-btn photo-delete"
                aria-label="Delete photo"
                onClick={async (e) => {
                  e.preventDefault();
                  await api.del(`/attachments/${p.id}`);
                  reload();
                }}
              >
                <Icon name="trash" size={14} />
              </button>
            </a>
          ))}
          <DropZone onFiles={upload} accept="image/*,video/*">
            <Icon name="upload" />
            <span className="small">{uploading ? "Uploading…" : "Add photos"}</span>
          </DropZone>
        </div>
      )}
      {(timelapse || snapshot) && (
        <div className="row small muted" style={{ padding: "10px 14px", borderTop: "1px solid var(--border)" }}>
          {timelapse && (
            <a href={`${timelapse.url}?download=1&name=${encodeURIComponent(timelapse.name)}`}>
              <Icon name="download" size={14} /> Timelapse ({bytes(timelapse.size)})
            </a>
          )}
        </div>
      )}
    </div>
  );
}

function LineagePanel({ job }: { job: JobDetail }) {
  const live = useLive();
  const { data } = useApi<Lineage>(`/jobs/${job.id}/lineage`, [live.jobsVersion, live.projectsVersion]);
  if (!data || !data.project) return null;
  const single = (data.print_count ?? 1) <= 1;
  return (
    <div className="panel">
      <div className="panel-title">
        <h2>Model history</h2>
        <Link to={`/projects/${data.project.id}`} className="small">
          {data.project.name} <Icon name="chevron-right" size={13} />
        </Link>
      </div>
      {single ? (
        <div className="muted small">
          This is the only print of {data.track_name ?? "this model"} so far. Print it again — edited or not — and the changes will show up here.
        </div>
      ) : (
        <>
          <div className="lineage-stats">
            <span>
              <span className="muted small">Print</span>
              <strong>
                {data.print_number} <span className="muted small">of {data.print_count}</span>
              </strong>
            </span>
            <span>
              <span className="muted small">Revision</span>
              <strong>
                {data.revision_number} <span className="muted small">of {data.revision_count}</span>
              </strong>
            </span>
            <span>
              <span className="muted small">Prints of this revision</span>
              <strong>{data.revision_print_count}</strong>
            </span>
          </div>
          {data.previous && data.changes && (
            <div className="revision-changes">
              <div className="revision-summary">
                Since the previous print <span className="muted">({dateTime(data.previous.start_time)})</span>: {data.changes.summary.toLowerCase()}
              </div>
              <ChangeList diff={data.changes} limit={6} />
            </div>
          )}
          {!data.previous && <div className="muted small">This was the first print of {data.track_name}.</div>}
          <div className="lineage-nav" style={{ marginTop: 12 }}>
            {data.previous ? (
              <Link to={`/jobs/${data.previous.id}`} className="btn btn-sm">
                <Icon name="chevron-left" size={14} /> Previous print
              </Link>
            ) : (
              <span />
            )}
            {data.previous_revision_job_id && (
              <Link to={`/compare?a=${data.previous_revision_job_id}&b=${job.id}`} className="btn btn-sm btn-ghost">
                <Icon name="compare" size={14} /> Compare with revision {(data.revision_number ?? 2) - 1}
              </Link>
            )}
            {data.next ? (
              <Link to={`/jobs/${data.next.id}`} className="btn btn-sm">
                Next print <Icon name="chevron-right" size={14} />
              </Link>
            ) : (
              <span />
            )}
          </div>
        </>
      )}
    </div>
  );
}

function Fact({ icon, label, children }: { icon?: string; label: string; children: React.ReactNode }) {
  return (
    <div className="kv-item">
      <span className="kv-label">
        {icon && <Icon name={icon} size={13} />} {label}
      </span>
      <span className="kv-value">{children}</span>
    </div>
  );
}

function FactsPanel({ job }: { job: JobDetail }) {
  const estimateDelta = job.print_duration && job.estimated_time && job.result === "success" ? job.print_duration - job.estimated_time : null;
  return (
    <div className="panel">
      <h2>Details</h2>
      <div className="kv">
        <Fact icon="clock" label="Print time">
          {job.result === "printing" ? `${duration(Date.now() / 1000 - job.start_time)} so far` : duration(job.print_duration)}
          {estimateDelta !== null && Math.abs(estimateDelta) > 60 && (
            <span className="muted small"> ({estimateDelta > 0 ? "+" : "−"}{duration(Math.abs(estimateDelta), { short: true })} vs est.)</span>
          )}
        </Fact>
        <Fact icon="timer" label="Slicer estimate">
          {duration(job.estimated_time)}
        </Fact>
        <Fact icon="calendar" label="Started">
          {dateTime(job.start_time)}
        </Fact>
        <Fact icon="calendar" label="Ended">
          {job.end_time ? dateTime(job.end_time) : "—"}
        </Fact>
        <Fact icon="spool" label="Filament used">
          {grams(job.filament_g)} <span className="muted small">{job.result === "printing" ? "estimated" : meters(job.filament_used_mm)}</span>
        </Fact>
        <Fact icon="coins" label="Material cost">
          {money(job.cost)}
        </Fact>
        <Fact icon="layers" label="Layer height">
          {job.layer_height ? `${job.layer_height} mm` : "—"}
          {job.layer_count ? <span className="muted small"> · {job.layer_count} layers</span> : null}
        </Fact>
        <Fact icon="nozzle" label="Nozzle">
          {job.nozzle_diameter ? `${job.nozzle_diameter} mm` : "—"}
        </Fact>
        <Fact icon="thermometer" label="First layer temps">
          {job.first_layer_extruder_temp ? `${Math.round(job.first_layer_extruder_temp)}° / ${Math.round(job.first_layer_bed_temp ?? 0)}°` : "—"}
        </Fact>
        <Fact icon="cube" label="Object height">
          {job.object_height ? `${job.object_height} mm` : "—"}
        </Fact>
        <Fact icon="sliders" label="Slicer">
          {job.slicer ? `${job.slicer} ${job.slicer_version ?? ""}` : "—"}
        </Fact>
        <Fact icon="history" label="Total time">
          {job.result === "printing" ? "—" : duration(job.total_duration)}
        </Fact>
      </div>
    </div>
  );
}

function FilamentPanel({ job, reload }: { job: JobDetail; reload: () => void }) {
  const [editing, setEditing] = useState<Filament | "new" | null>(null);
  return (
    <div className="panel">
      <div className="panel-title">
        <h2>Filament</h2>
        <button className="btn btn-sm btn-ghost" onClick={() => setEditing("new")}>
          <Icon name="plus" size={14} /> Add
        </button>
      </div>
      {job.filaments.length === 0 && <div className="muted small">No filament information was recorded for this print.</div>}
      {job.filaments.map((f) => (
        <div key={f.id} className="filament-row">
          <Swatch color={f.color_hex} size={28} />
          <div style={{ minWidth: 0 }}>
            <div className="row" style={{ gap: 6 }}>
              <span className="strong">{f.material ?? "Unknown material"}</span>
              <span className={`source-pill source-${f.source}`}>{f.source === "spoolman" ? `Spool #${f.spool_id}` : f.source}</span>
            </div>
            <div className="muted small ellipsis">{[f.vendor, f.name].filter(Boolean).join(" · ") || "—"}</div>
          </div>
          <div className="filament-usage">
            <div className="mono strong">{grams(f.used_g ?? f.estimated_g)}</div>
            <div className="muted small">
              {f.used_g !== null && f.estimated_g ? `of ${grams(f.estimated_g)} est.` : f.used_g === null ? "estimated" : ""}
              {f.cost !== null && ` · ${money(f.cost)}`}
            </div>
          </div>
          <button className="icon-btn" aria-label="Edit filament" onClick={() => setEditing(f)}>
            <Icon name="edit" size={14} />
          </button>
        </div>
      ))}
      {editing && <FilamentModal job={job} filament={editing === "new" ? null : editing} onClose={() => setEditing(null)} onSaved={reload} />}
    </div>
  );
}

function FilamentModal({ job, filament, onClose, onSaved }: { job: JobDetail; filament: Filament | null; onClose: () => void; onSaved: () => void }) {
  const toast = useToast();
  const [form, setForm] = useState({
    material: filament?.material ?? "",
    name: filament?.name ?? "",
    vendor: filament?.vendor ?? "",
    color_hex: filament?.color_hex ?? "#888888",
    used_g: filament?.used_g ?? filament?.estimated_g ?? "",
    cost_per_kg: filament?.cost_per_kg ?? "",
    spool_id: filament?.spool_id ?? "",
  });
  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) => setForm({ ...form, [k]: e.target.value });
  const save = async () => {
    const body = {
      material: form.material || null,
      name: form.name || null,
      vendor: form.vendor || null,
      color_hex: form.color_hex || null,
      used_g: form.used_g === "" ? null : Number(form.used_g),
      cost_per_kg: form.cost_per_kg === "" ? null : Number(form.cost_per_kg),
      spool_id: form.spool_id === "" ? null : Number(form.spool_id),
    };
    try {
      if (filament) await api.patch(`/filaments/${filament.id}`, body);
      else await api.post(`/jobs/${job.id}/filaments`, body);
      onSaved();
      onClose();
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };
  return (
    <Modal
      title={filament ? "Edit filament" : "Add filament"}
      onClose={onClose}
      footer={
        <>
          {filament && (
            <ConfirmButton
              className="btn btn-danger"
              onConfirm={async () => {
                await api.del(`/filaments/${filament.id}`);
                onSaved();
                onClose();
              }}
            >
              Remove
            </ConfirmButton>
          )}
          <span className="grow" />
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" onClick={save}>
            Save
          </button>
        </>
      }
    >
      <div className="form-grid">
        <label className="field">
          <span>Material</span>
          <input className="input" value={form.material} onChange={set("material")} placeholder="PLA, PETG, ASA…" />
        </label>
        <label className="field">
          <span>Color</span>
          <span className="row" style={{ flexWrap: "nowrap" }}>
            <input type="color" value={form.color_hex} onChange={set("color_hex")} style={{ width: 40, height: 34, border: 0, background: "none", padding: 0 }} />
            <input className="input grow" value={form.color_hex} onChange={set("color_hex")} />
          </span>
        </label>
        <label className="field">
          <span>Brand</span>
          <input className="input" value={form.vendor} onChange={set("vendor")} />
        </label>
        <label className="field">
          <span>Name / profile</span>
          <input className="input" value={form.name} onChange={set("name")} />
        </label>
        <label className="field">
          <span>Used (g)</span>
          <input className="input" type="number" step="0.1" min="0" value={form.used_g} onChange={set("used_g")} />
        </label>
        <label className="field">
          <span>Cost per kg</span>
          <input className="input" type="number" step="0.01" min="0" value={form.cost_per_kg} onChange={set("cost_per_kg")} />
        </label>
        <label className="field">
          <span>Spoolman spool ID</span>
          <input className="input" type="number" min="1" value={form.spool_id} onChange={set("spool_id")} />
        </label>
      </div>
    </Modal>
  );
}

function ReviewPanel({ job, patch }: { job: JobDetail; patch: (b: Record<string, unknown>) => Promise<void> }) {
  const live = useLive();
  const facets = useApi<Facets>("/jobs/facets", [live.jobsVersion]);
  const categories = useApi<CategoryList>("/categories", [live.libraryVersion]);
  const [notes, setNotes] = useState(job.notes ?? "");
  const [reason, setReason] = useState(job.failure_reason ?? "");
  useEffect(() => setNotes(job.notes ?? ""), [job.id, job.notes]);
  useEffect(() => setReason(job.failure_reason ?? ""), [job.id, job.failure_reason]);
  const reasons = useMemo(() => Array.from(new Set([...FAILURE_REASONS, ...(facets.data?.failure_reasons.map((r) => r.value) ?? [])])), [facets.data]);
  const auto = job.status === "completed" ? "success" : job.status === "cancelled" ? "cancelled" : job.status === "in_progress" ? "printing" : "failed";

  return (
    <div className="panel stack" style={{ gap: 14 }}>
      <h2 style={{ margin: 0 }}>Review</h2>
      <div className="field">
        <span>How did it turn out?</span>
        <div className="segmented" role="group" aria-label="Outcome">
          <button className={job.outcome === null ? "active" : ""} onClick={() => patch({ outcome: null })} title="Use the printer's status">
            Auto ({auto})
          </button>
          <button className={job.outcome === "success" ? "active" : ""} onClick={() => patch({ outcome: "success" })}>
            <Icon name="check" size={14} /> Good
          </button>
          <button className={job.outcome === "failed" ? "active" : ""} onClick={() => patch({ outcome: "failed" })}>
            <Icon name="x" size={14} /> Failed
          </button>
        </div>
      </div>
      {(job.result === "failed" || job.result === "cancelled") && (
        <label className="field">
          <span>What went wrong?</span>
          <input
            className="input"
            list="failure-reasons"
            value={reason}
            placeholder="Pick or type a reason"
            onChange={(e) => setReason(e.target.value)}
            onBlur={() => reason !== (job.failure_reason ?? "") && patch({ failure_reason: reason || null })}
            onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()}
          />
          <datalist id="failure-reasons">
            {reasons.map((r) => (
              <option key={r} value={r} />
            ))}
          </datalist>
        </label>
      )}
      <div className="field">
        <span>Rating</span>
        <Stars value={job.rating} onChange={(v) => patch({ rating: v ?? 0 })} size={20} />
      </div>
      <div className="field">
        <span>
          Folder{" "}
          <span className="field-hint">
            {job.project ? "Prints follow their model's folder unless you pick a different one here." : "Where this print lives in the Library."}
          </span>
        </span>
        <div className="row" style={{ flexWrap: "nowrap" }}>
          <CategorySelect
            className="select grow"
            categories={categories.data?.categories ?? []}
            value={job.category_id}
            onChange={(v) => patch({ category_id: v })}
            noneLabel={
              job.project
                ? `Same as model (${categoryPath(categories.data?.categories, job.project.category_id) || "Uncategorized"})`
                : "Uncategorized"
            }
          />
          <Link className="btn btn-sm btn-ghost" to={job.category ? `/library?c=${job.category.id}` : "/library?c=uncategorized"} title="Show in Library">
            <Icon name="folder" size={14} />
          </Link>
        </div>
      </div>
      <div className="field">
        <span>Tags</span>
        <TagInput value={job.tags} onChange={(tags) => patch({ tags })} suggestions={facets.data?.tags.map((t) => t.value)} />
      </div>
      <label className="field">
        <span>Notes</span>
        <textarea
          className="textarea"
          value={notes}
          placeholder="Tweaks, observations, what to change next time…"
          onChange={(e) => setNotes(e.target.value)}
          onBlur={() => notes !== (job.notes ?? "") && patch({ notes })}
        />
      </label>
    </div>
  );
}

function ProjectPanel({ job, patch }: { job: JobDetail; patch: (b: Record<string, unknown>) => Promise<void> }) {
  const [editing, setEditing] = useState(false);
  const [preview, setPreview] = useState<{ index: number | null; name?: string } | null>(null);
  const [treeOpen, setTreeOpen] = useState(true);
  const project = useApi<ProjectDetail>(job.project ? `/projects/${job.project.id}` : null, [job.project?.id]);
  const originals = project.data?.files.filter((f) => f.role === "original") ?? [];
  const latestOriginals = originals.filter((f, i, all) => all.findIndex((g) => g.name === f.name) === i);
  const pf = job.project_file;
  const slice = job.slice;
  return (
    <div className="panel">
      <div className="panel-title">
        <h2>Project & models</h2>
        <button className="btn btn-sm btn-ghost" onClick={() => setEditing(true)}>
          <Icon name="link" size={14} /> {job.project ? "Change" : "Link"}
        </button>
      </div>
      {!job.project ? (
        <div className="muted small">
          Not linked to a project. Projects hold the original models and the edited slicer project (3MF) used for a print — link one, install the
          OrcaSlicer plugin (Printers page) to have it done for you, or drop files into the inbox folder.
        </div>
      ) : (
        <div className="stack" style={{ gap: 12 }}>
          <div className="row">
            <Link to={`/projects/${job.project.id}`} className="strong">
              <Icon name="projects" size={15} /> {job.project.name}
            </Link>
            {job.link_source === "auto" && <span className="source-pill">auto-linked</span>}
            {job.link_source === "slicer" && (
              <span className="source-pill" title="Saved by the Layerlog plugin in OrcaSlicer when this G-code was sliced">
                from OrcaSlicer
              </span>
            )}
          </div>
          {pf && (
            <div>
              <div className="file-item" style={{ cursor: "default" }}>
                {pf.thumbnail_url ? <Thumb src={pf.thumbnail_url} alt="" /> : <span className="file-ext">{pf.ext.slice(1)}</span>}
                <div style={{ minWidth: 0 }}>
                  <div className="strong ellipsis">{pf.name}</div>
                  <div className="muted small">
                    Edited project · v{pf.version} · {bytes(pf.size)}
                    {isProjectFile(pf) && (
                      <>
                        {" · "}
                        <ObjectToggle open={treeOpen} count={pf.info?.objects?.length ?? 0} onToggle={() => setTreeOpen(!treeOpen)} />
                      </>
                    )}
                  </div>
                </div>
                <div className="row" style={{ gap: 2 }}>
                  {pf.previewable && (
                    <button className="icon-btn" onClick={() => setPreview({ index: null })} aria-label="3D preview">
                      <Icon name="cube" size={16} />
                    </button>
                  )}
                  <a className="icon-btn" href={fileDownloadUrl(pf)} aria-label="Download">
                    <Icon name="download" size={16} />
                  </a>
                </div>
              </div>
              {isProjectFile(pf) && treeOpen && <ObjectTree file={pf} marked={job.objects.map(plateObjectName)} limit={12} onSelect={(index, o) => setPreview({ index, name: o.name })} />}
            </div>
          )}
          {slice && (
            <div className="muted small">
              Sliced {dateTime(slice.sliced_at)}
              {slice.slicer_version ? ` in OrcaSlicer ${slice.slicer_version}` : ""} · matched by{" "}
              {slice.match === "hash" ? "identical G-code" : "file name"}
            </div>
          )}
          {slice?.project_dirty && (
            <div className="notice notice-warn">
              <Icon name="alert" size={16} />
              <span>
                The project had unsaved changes when this was sliced, so the 3MF here is the last saved version and may not match the print exactly.
                Save before slicing to keep them in step.
              </span>
            </div>
          )}
          {latestOriginals.length > 0 && (
            <div>
              <div className="file-group-title">Originals</div>
              {latestOriginals.map((f) => (
                <a key={f.id} className="row small" style={{ padding: "3px 0" }} href={fileDownloadUrl(f)}>
                  <Icon name="download" size={14} /> {f.name} <span className="muted">{bytes(f.size)}</span>
                </a>
              ))}
            </div>
          )}
        </div>
      )}
      {editing && <LinkProjectModal job={job} onClose={() => setEditing(false)} patch={patch} />}
      {preview && pf && (
        <Modal title={preview.name ? `${pf.name} › ${preview.name}` : pf.name} onClose={() => setPreview(null)} wide>
          <ModelViewer
            url={preview.index === null ? `/api/model-files/${pf.id}/preview` : objectStlUrl(pf.id, preview.index)}
            format={pf.ext === ".obj" ? "obj" : "stl"}
            color={job.filaments[0]?.color_hex ?? undefined}
          />
        </Modal>
      )}
    </div>
  );
}

function LinkProjectModal({ job, onClose, patch }: { job: JobDetail; onClose: () => void; patch: (b: Record<string, unknown>) => Promise<void> }) {
  const projects = useApi<ProjectBrief[]>("/projects");
  const [projectId, setProjectId] = useState<number | null>(job.project?.id ?? null);
  const detail = useApi<ProjectDetail>(projectId ? `/projects/${projectId}` : null, [projectId]);
  const [fileId, setFileId] = useState<number | null>(job.project_file?.id ?? null);
  const [newName, setNewName] = useState(job.title);
  const edited = detail.data?.files.filter((f) => f.role === "edited") ?? [];
  return (
    <Modal
      title="Link to a project"
      onClose={onClose}
      footer={
        <>
          {job.project && (
            <button className="btn btn-danger" onClick={() => patch({ project_id: null }).then(onClose)}>
              Unlink
            </button>
          )}
          <span className="grow" />
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" disabled={!projectId} onClick={() => patch({ project_id: projectId, project_file_id: fileId }).then(onClose)}>
            Save
          </button>
        </>
      }
    >
      <label className="field">
        <span>Project</span>
        <select
          className="select"
          value={projectId ?? ""}
          onChange={(e) => {
            setProjectId(e.target.value ? Number(e.target.value) : null);
            setFileId(null);
          }}
        >
          <option value="">Choose…</option>
          {projects.data?.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
      </label>
      {projectId && (
        <label className="field">
          <span>
            Edited project file used <span className="field-hint">Which saved version of the slicer project produced this print.</span>
          </span>
          <select className="select" value={fileId ?? ""} onChange={(e) => setFileId(e.target.value ? Number(e.target.value) : null)}>
            <option value="">Not specified</option>
            {edited.map((f) => (
              <option key={f.id} value={f.id}>
                {f.name} · v{f.version}
              </option>
            ))}
          </select>
        </label>
      )}
      <div className="divider" />
      <div className="field">
        <span>…or create a new project</span>
        <div className="row" style={{ flexWrap: "nowrap" }}>
          <input className="input grow" value={newName} onChange={(e) => setNewName(e.target.value)} />
          <button
            className="btn"
            disabled={!newName.trim()}
            onClick={async () => {
              const created = await api.post<ProjectBrief>("/projects", { name: newName.trim() });
              await patch({ project_id: created.id });
              onClose();
            }}
          >
            Create & link
          </button>
        </div>
      </div>
    </Modal>
  );
}

function SettingsPanel({ job }: { job: JobDetail }) {
  const navigate = useNavigate();
  const [showAll, setShowAll] = useState(false);
  const [filter, setFilter] = useState("");
  const all = useApi<{ config: Record<string, string> }>(showAll ? `/jobs/${job.id}/settings` : null, [job.id]);
  const candidates = useApi<{ items: JobBrief[] }>(`/jobs?limit=100&sort=newest`, [job.id]);
  const groups = useMemo(() => {
    const out = new Map<string, typeof job.settings_summary>();
    for (const row of job.settings_summary) out.set(row.group, [...(out.get(row.group) ?? []), row]);
    return Array.from(out.entries());
  }, [job]);
  const options = useMemo(() => {
    const list = (candidates.data?.items ?? []).filter((j) => j.id !== job.id && j.archive_state === "archived");
    const same = list.filter((j) => j.title === job.title || (job.project_id && j.project_id === job.project_id));
    const others = list.filter((j) => !same.includes(j));
    return { same, others };
  }, [candidates.data, job]);
  const rows = Object.entries(all.data?.config ?? {}).filter(([k, v]) => !filter || k.toLowerCase().includes(filter.toLowerCase()) || v.toLowerCase().includes(filter.toLowerCase()));

  return (
    <div className="panel">
      <div className="panel-title">
        <h2>Print settings</h2>
        {job.has_settings && (
          <select className="select" value="" onChange={(e) => e.target.value && navigate(`/compare?a=${job.id}&b=${e.target.value}`)} aria-label="Compare with another print">
            <option value="">Compare with…</option>
            {options.same.length > 0 && (
              <optgroup label="Same model">
                {options.same.map((j) => (
                  <option key={j.id} value={j.id}>
                    {j.title} — {dateTime(j.start_time)}
                  </option>
                ))}
              </optgroup>
            )}
            <optgroup label="Recent prints">
              {options.others.slice(0, 40).map((j) => (
                <option key={j.id} value={j.id}>
                  {j.title} — {dateTime(j.start_time)}
                </option>
              ))}
            </optgroup>
          </select>
        )}
      </div>
      {!job.has_settings ? (
        <Empty icon="sliders" title="No slicer settings">
          Settings are read from the archived G-code. {job.archive_state !== "archived" ? "This print's G-code wasn't archived." : "This file didn't include a settings block."}
        </Empty>
      ) : (
        <>
          <div className="settings-columns">
            {groups.map(([group, items]) => (
              <div key={group} className="settings-group">
                <h4>{group}</h4>
                {items.map((r) => (
                  <div key={r.key} className="setting-row" title={r.key}>
                    <span className="muted">{r.label}</span>
                    <span>{r.value}</span>
                  </div>
                ))}
              </div>
            ))}
          </div>
          <div className="row" style={{ marginTop: 16 }}>
            <button className="btn btn-sm" onClick={() => setShowAll(!showAll)}>
              <Icon name={showAll ? "chevron-down" : "chevron-right"} size={14} /> {showAll ? "Hide" : "Show"} all settings
            </button>
            {showAll && (
              <div className="search">
                <Icon name="search" size={15} />
                <input className="input" placeholder="Filter settings…" value={filter} onChange={(e) => setFilter(e.target.value)} />
              </div>
            )}
          </div>
          {showAll && (
            <div className="table-wrap" style={{ marginTop: 12, maxHeight: 480, overflowY: "auto", border: "1px solid var(--border)", borderRadius: 8 }}>
              {all.loading && !all.data ? (
                <Loading />
              ) : (
                <table className="table compare-table">
                  <tbody>
                    {rows.map(([k, v]) => (
                      <tr key={k}>
                        <td>{k}</td>
                        <td>{v.replace(/\\n/g, "\n")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
