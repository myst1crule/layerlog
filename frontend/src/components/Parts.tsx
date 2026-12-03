import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { api, type JobParts, type Part, type PartsResponse } from "../api";
import { date } from "../format";
import { useApi } from "../hooks";
import { useLive } from "../live";
import { Icon } from "./Icon";
import { ConfirmButton, Modal, ProgressBar, Toggle, useToast } from "./ui";

const STATUS: Record<Part["status"], { icon: string; label: string; tone: string }> = {
  done: { icon: "check", label: "Done", tone: "success" },
  printing: { icon: "play", label: "Printing", tone: "accent" },
  partial: { icon: "layers", label: "In progress", tone: "warn" },
  todo: { icon: "clock", label: "To print", tone: "muted" },
};
const COLOR_ROLES = ["Primary", "Accent", "Clear", "Opaque"];

/** "12 / 20 parts" with a small bar; used on project and library tiles. */
export function PartsMeter({ done, total, compact }: { done: number; total: number; compact?: boolean }) {
  if (!total) return null;
  const complete = done >= total;
  return (
    <span className={`parts-meter ${compact ? "compact" : ""}`} title={`${done} of ${total} parts printed`}>
      <span className="parts-meter-bar">
        <span style={{ width: `${(done / total) * 100}%` }} className={complete ? "complete" : ""} />
      </span>
      <span className="mono">
        {done}/{total}
      </span>
      {!compact && <span className="muted">parts</span>}
    </span>
  );
}

/** Parts checklist on a project page. */
/** The parts checklist. ``hideEmpty``: render nothing for a model without parts (the Library). */
export function PartsPanel({ projectId, hideEmpty }: { projectId: number; hideEmpty?: boolean }) {
  const live = useLive();
  const toast = useToast();
  const { data, setData, reload } = useApi<PartsResponse>(`/projects/${projectId}/parts`, [live.projectsVersion, live.jobsVersion]);
  const [remainingOnly, setRemainingOnly] = useState(false);
  const [editing, setEditing] = useState<Part | "new" | null>(null);
  const groups = useMemo(() => {
    const out = new Map<string, Part[]>();
    for (const part of data?.parts ?? []) {
      if (remainingOnly && part.status === "done") continue;
      const key = part.group ?? "";
      out.set(key, [...(out.get(key) ?? []), part]);
    }
    return Array.from(out.entries());
  }, [data, remainingOnly]);

  if (!data) return null;
  const { progress, suggestions } = data;
  const generate = async (source: "files" | "objects") => {
    try {
      const res = await api.post<PartsResponse>(`/projects/${projectId}/parts/generate`, { source });
      setData(res);
      toast(`Added ${res.created} part${res.created === 1 ? "" : "s"}`, "success");
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };

  if (data.parts.length === 0) {
    if (hideEmpty) return null;
    return (
      <section className="panel parts-empty">
        <div>
          <h2 style={{ marginBottom: 4 }}>Parts</h2>
          <div className="muted small">
            Printing something in several pieces? Make a parts list and Layerlog ticks parts off as prints finish, counting every copy on the plate.
          </div>
        </div>
        <div className="row">
          <button className="btn btn-sm" disabled={!suggestions.files} onClick={() => generate("files")} title="One part per model file (Voron [a]_name_x4 names understood)">
            <Icon name="file" size={14} /> From model files ({suggestions.files})
          </button>
          <button className="btn btn-sm" disabled={!suggestions.objects} onClick={() => generate("objects")} title="One part per object seen in this project's prints">
            <Icon name="layers" size={14} /> From printed objects ({suggestions.objects})
          </button>
          <button className="btn btn-sm btn-ghost" onClick={() => setEditing("new")}>
            <Icon name="plus" size={14} /> Add by hand
          </button>
        </div>
        {editing && <PartModal projectId={projectId} part={null} onClose={() => setEditing(null)} onSaved={setData} />}
      </section>
    );
  }

  const complete = progress.parts_done >= progress.parts_total;
  return (
    <section className="section">
      <div className="section-head">
        <div>
          <h2>Parts</h2>
          <div className="muted small">
            {complete ? "Every part is printed." : `${progress.parts_total - progress.parts_done} part${progress.parts_total - progress.parts_done === 1 ? "" : "s"} left to print.`}{" "}
            Successful prints tick parts off automatically.
          </div>
        </div>
        <div className="row">
          <Toggle checked={remainingOnly} onChange={setRemainingOnly} label="Remaining only" />
          {(suggestions.files > 0 || suggestions.objects > 0) && (
            <button className="btn btn-sm" onClick={() => generate(suggestions.files ? "files" : "objects")}>
              <Icon name="plus" size={14} /> Add {suggestions.files || suggestions.objects} new from {suggestions.files ? "files" : "prints"}
            </button>
          )}
          <button className="btn btn-sm" onClick={() => setEditing("new")}>
            <Icon name="plus" size={14} /> Part
          </button>
        </div>
      </div>
      <div className="panel parts-panel">
        <div className="parts-progress">
          <div className="parts-progress-numbers">
            <strong>
              {progress.parts_done} / {progress.parts_total}
            </strong>{" "}
            parts done
            <span className="muted small">
              {" "}
              · {progress.units_printed} / {progress.units_needed} pieces
            </span>
          </div>
          <ProgressBar value={progress.parts_total ? progress.parts_done / progress.parts_total : 0} tone={complete ? "success" : "accent"} />
        </div>
        {groups.length === 0 && <div className="muted small">Nothing left to print.</div>}
        {groups.map(([group, parts]) => (
          <div key={group} className="parts-group">
            {(group || groups.length > 1) && <div className="file-group-title">{group || "Other"}</div>}
            {parts.map((part) => (
              <PartRow key={part.id} part={part} onEdit={() => setEditing(part)} onChanged={setData} />
            ))}
          </div>
        ))}
      </div>
      {editing && <PartModal projectId={projectId} part={editing === "new" ? null : editing} onClose={() => setEditing(null)} onSaved={(res) => (setData(res), reload())} />}
    </section>
  );
}

function PartRow({ part, onEdit, onChanged }: { part: Part; onEdit: () => void; onChanged: (r: PartsResponse) => void }) {
  const status = STATUS[part.status];
  const fraction = Math.min(1, part.printed / part.quantity);
  return (
    <div className={`part-row status-${part.status}`}>
      <button
        className={`part-check tone-${status.tone}`}
        title={part.done ? "Marked done by hand — click to undo" : part.status === "done" ? "Printed" : "Mark as done"}
        onClick={async () => onChanged(await api.patch<PartsResponse>(`/parts/${part.id}`, { done: !part.done }))}
        aria-label={`${status.label}: ${part.name}`}
      >
        <Icon name={status.icon} size={14} />
      </button>
      <div className="part-main">
        <div className="row" style={{ gap: 8 }}>
          <span className="strong">{part.name}</span>
          {part.color && <span className={`chip color-role role-${part.color.toLowerCase()}`}>{part.color}</span>}
          {part.file && (
            <a className="faint small" href={`${part.file.url}?download=1&name=${encodeURIComponent(part.file.name.split("/").pop() ?? part.file.name)}`} title={`Download ${part.file.name}`}>
              <Icon name="download" size={12} /> {part.file.ext.slice(1).toUpperCase()}
            </a>
          )}
        </div>
        {part.notes && <div className="small muted">{part.notes}</div>}
        {(part.prints.length > 0 || part.extra_count > 0) && (
          <div className="part-prints">
            {part.prints.map((p) => (
              <Link key={p.job_id} to={`/jobs/${p.job_id}`} className={`part-print ${p.counted ? "" : "not-counted"}`} title={p.counted ? `${p.title} · ${date(p.start_time)}` : `${p.title} — didn't succeed, not counted`}>
                {p.quantity > 1 && <strong>{p.quantity}×</strong>} {date(p.start_time)}
                {p.source === "manual" && <Icon name="edit" size={10} />}
              </Link>
            ))}
            {part.extra_count > 0 && <span className="part-print">+{part.extra_count} elsewhere</span>}
          </div>
        )}
      </div>
      <div className="part-count">
        <span className="mono strong">
          {Math.min(part.printed, 999)}/{part.quantity}
        </span>
        <span className="part-mini">
          <span style={{ width: `${(part.done ? 1 : fraction) * 100}%` }} className={part.status === "done" ? "complete" : ""} />
        </span>
      </div>
      <button className="icon-btn" onClick={onEdit} aria-label={`Edit ${part.name}`}>
        <Icon name="edit" size={14} />
      </button>
    </div>
  );
}

function PartModal({ projectId, part, onClose, onSaved }: { projectId: number; part: Part | null; onClose: () => void; onSaved: (r: PartsResponse) => void }) {
  const toast = useToast();
  const [form, setForm] = useState({
    name: part?.name ?? "",
    quantity: part?.quantity ?? 1,
    group: part?.group ?? "",
    color: part?.color ?? "",
    notes: part?.notes ?? "",
    extra_count: part?.extra_count ?? 0,
    done: part?.done ?? false,
  });
  const save = async () => {
    try {
      const body = { ...form, group: form.group || null, color: form.color || null, notes: form.notes || null };
      const res = part ? await api.patch<PartsResponse>(`/parts/${part.id}`, body) : await api.post<PartsResponse>(`/projects/${projectId}/parts`, body);
      onSaved(res);
      onClose();
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };
  return (
    <Modal
      title={part ? `Edit “${part.name}”` : "Add a part"}
      onClose={onClose}
      footer={
        <>
          {part && (
            <ConfirmButton
              onConfirm={async () => {
                onSaved(await api.del(`/parts/${part.id}`).then(() => api.get<PartsResponse>(`/projects/${projectId}/parts`)));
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
          <button className="btn btn-primary" disabled={!form.name.trim()} onClick={save}>
            Save
          </button>
        </>
      }
    >
      <div className="form-grid">
        <label className="field span-2">
          <span>
            Name <span className="field-hint">Matched against object names in your prints (e.g. “belt clamp” matches belt_clamp.stl).</span>
          </span>
          <input className="input" autoFocus value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
        </label>
        <label className="field">
          <span>How many needed</span>
          <input className="input" type="number" min={1} value={form.quantity} onChange={(e) => setForm({ ...form, quantity: Math.max(1, Number(e.target.value)) })} />
        </label>
        <label className="field">
          <span>Group</span>
          <input className="input" value={form.group} placeholder="e.g. Gantry" onChange={(e) => setForm({ ...form, group: e.target.value })} />
        </label>
        <label className="field">
          <span>Color</span>
          <input className="input" list="color-roles" value={form.color} placeholder="Primary / Accent…" onChange={(e) => setForm({ ...form, color: e.target.value })} />
          <datalist id="color-roles">
            {COLOR_ROLES.map((c) => (
              <option key={c} value={c} />
            ))}
          </datalist>
        </label>
        <label className="field">
          <span>
            Printed elsewhere <span className="field-hint">Pieces not recorded by Layerlog.</span>
          </span>
          <input className="input" type="number" min={0} value={form.extra_count} onChange={(e) => setForm({ ...form, extra_count: Math.max(0, Number(e.target.value)) })} />
        </label>
        <label className="field span-2">
          <span>Notes</span>
          <input className="input" value={form.notes} placeholder="e.g. print in ASA, 40% infill" onChange={(e) => setForm({ ...form, notes: e.target.value })} />
        </label>
        <div className="span-2">
          <Toggle checked={form.done} onChange={(done) => setForm({ ...form, done })} label="Mark as done" hint="Counts the part as finished regardless of prints." />
        </div>
      </div>
    </Modal>
  );
}

/** Which parts a print produced, on the print page. */
export function JobPartsPanel({ jobId, projectId }: { jobId: number; projectId: number | null }) {
  const live = useLive();
  const toast = useToast();
  const { data, setData } = useApi<JobParts>(projectId ? `/jobs/${jobId}/parts` : null, [live.jobsVersion, live.projectsVersion, jobId]);
  const [editing, setEditing] = useState(false);
  const [counts, setCounts] = useState<Record<number, number>>({});
  if (!data || data.available.length === 0) return null;
  const startEdit = () => {
    setCounts(Object.fromEntries(data.items.map((i) => [i.part_id, i.quantity])));
    setEditing(true);
  };
  const save = async (reset = false) => {
    try {
      const items = Object.entries(counts).map(([part_id, quantity]) => ({ part_id: Number(part_id), quantity }));
      setData(await api.put<JobParts>(`/jobs/${jobId}/parts`, reset ? { reset: true } : { items }));
      setEditing(false);
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };
  return (
    <div className="panel">
      <div className="panel-title">
        <h2>Parts on this plate</h2>
        <button className="btn btn-sm btn-ghost" onClick={startEdit}>
          <Icon name="edit" size={14} /> Edit
        </button>
      </div>
      {data.items.length === 0 ? (
        <div className="muted small">No parts of {"this project's"} parts list were recognised on this plate. Use Edit to set them.</div>
      ) : (
        <ul className="job-parts">
          {data.items.map((item) => (
            <li key={item.part_id}>
              <span className="mono strong">{item.quantity}×</span> {item.name}
              {item.group && <span className="faint small"> · {item.group}</span>}
            </li>
          ))}
        </ul>
      )}
      <div className="faint small" style={{ marginTop: 8 }}>
        {data.locked ? "Set by hand." : "Detected from the object names in the G-code."}
        {projectId && (
          <>
            {" "}
            <Link to={`/projects/${projectId}`}>Parts checklist</Link>
          </>
        )}
      </div>
      {editing && (
        <Modal
          title="Parts on this plate"
          onClose={() => setEditing(false)}
          footer={
            <>
              {data.locked && (
                <button className="btn btn-ghost" onClick={() => save(true)}>
                  Back to automatic
                </button>
              )}
              <span className="grow" />
              <button className="btn" onClick={() => setEditing(false)}>
                Cancel
              </button>
              <button className="btn btn-primary" onClick={() => save(false)}>
                Save
              </button>
            </>
          }
        >
          <div className="muted small">How many good pieces of each part came off this print. Saving turns off automatic detection for this print.</div>
          <div className="job-parts-edit">
            {data.available.map((p) => (
              <label key={p.id} className="row" style={{ justifyContent: "space-between", flexWrap: "nowrap" }}>
                <span className="ellipsis">
                  {p.name}
                  {p.group && <span className="faint small"> · {p.group}</span>}
                </span>
                <input
                  className="input"
                  type="number"
                  min={0}
                  style={{ width: 80 }}
                  value={counts[p.id] ?? 0}
                  onChange={(e) => setCounts({ ...counts, [p.id]: Math.max(0, Number(e.target.value)) })}
                />
              </label>
            ))}
          </div>
        </Modal>
      )}
    </div>
  );
}
