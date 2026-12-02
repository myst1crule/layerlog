import { useState } from "react";
import { Link } from "react-router-dom";
import { api, type Printer, type SliceInfo, type SystemInfo } from "../api";
import { Icon } from "../components/Icon";
import { connectionLabel } from "../components/PrinterCard";
import { ConfirmButton, Empty, ErrorBox, Loading, Modal, ProgressBar, Toggle, useToast } from "../components/ui";
import { bytes, hours, relative } from "../format";
import { useApi, useDocumentTitle } from "../hooks";
import { useLive } from "../live";

interface TestResult {
  ok: boolean;
  url?: string;
  moonraker_version?: string;
  klipper_version?: string;
  klippy_state?: string;
  hostname?: string;
  components?: string[];
  warnings?: string[];
  errors?: string[];
}

export default function PrintersPage() {
  useDocumentTitle("Printers");
  const live = useLive();
  const toast = useToast();
  const printers = useApi<Printer[]>("/printers", [live.printersVersion]);
  const system = useApi<SystemInfo>("/system", [live.jobsVersion]);
  const [editing, setEditing] = useState<Printer | "new" | null>(null);

  if (printers.error) return <ErrorBox message={printers.error} onRetry={printers.reload} />;
  if (!printers.data) return <Loading />;

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Printers</h1>
          <div className="subtitle">Klipper printers Layerlog watches through Moonraker.</div>
        </div>
        <button className="btn btn-primary" onClick={() => setEditing("new")}>
          <Icon name="plus" size={16} /> Add printer
        </button>
      </div>

      {printers.data.length === 0 ? (
        <Empty icon="printer" title="No printers yet">
          Add a printer with its Moonraker address (the same one Mainsail, Fluidd or OrcaSlicer uses).
        </Empty>
      ) : (
        <div className="stack">
          {printers.data.map((p) => {
            const status = live.printers[p.id] ?? p.status;
            const { label, tone } = connectionLabel(status);
            return (
              <div key={p.id} className="panel">
                <div className="panel-title">
                  <div className="row">
                    <span className={`dot dot-${tone}`} />
                    <h2>{p.name}</h2>
                    <span className={`state-label tone-${tone}`}>{label}</span>
                  </div>
                  <div className="row">
                    <button
                      className="btn btn-sm"
                      disabled={status.connection !== "online"}
                      onClick={async () => {
                        try {
                          await api.post(`/printers/${p.id}/sync`);
                          toast("Syncing history from Moonraker…", "success");
                        } catch (err) {
                          toast((err as Error).message, "error");
                        }
                      }}
                    >
                      <Icon name="refresh" size={14} /> Sync history
                    </button>
                    <button className="btn btn-sm" onClick={() => setEditing(p)}>
                      <Icon name="edit" size={14} /> Edit
                    </button>
                  </div>
                </div>
                <div className="kv">
                  <div className="kv-item">
                    <span className="kv-label">Moonraker</span>
                    <span className="kv-value mono small">{p.url}</span>
                  </div>
                  <div className="kv-item">
                    <span className="kv-label">Versions</span>
                    <span className="kv-value small">
                      {p.info.klipper_version ? `Klipper ${p.info.klipper_version}` : "—"}
                      {p.info.moonraker_version && <div className="muted">Moonraker {p.info.moonraker_version}</div>}
                    </span>
                  </div>
                  <div className="kv-item">
                    <span className="kv-label">Recorded</span>
                    <span className="kv-value">
                      {p.stats.jobs ?? 0} prints · {hours(p.stats.print_seconds ?? 0)}
                    </span>
                  </div>
                  <div className="kv-item">
                    <span className="kv-label">Last print</span>
                    <span className="kv-value">{relative(p.stats.last_print)}</span>
                  </div>
                  <div className="kv-item">
                    <span className="kv-label">Captures</span>
                    <span className="kv-value small">
                      {[p.archive_gcode && "G-code", p.capture_timelapse && "timelapse", p.snapshot_on_finish && "snapshot"].filter(Boolean).join(", ") || "nothing"}
                    </span>
                  </div>
                  <div className="kv-item">
                    <span className="kv-label">Integrations</span>
                    <span className="kv-value small">
                      {status.features
                        ? [status.features.spoolman && "Spoolman", status.features.timelapse && "Timelapse"].filter(Boolean).join(", ") || "none detected"
                        : "—"}
                    </span>
                  </div>
                </div>
                {status.connection === "offline" && status.error && (
                  <div className="notice notice-warn" style={{ marginTop: 14 }}>
                    <Icon name="wifi-off" /> {status.error}
                  </div>
                )}
                {status.import_progress && (
                  <div className="notice" style={{ marginTop: 14, flexDirection: "column", alignItems: "stretch", gap: 8 }}>
                    <span>
                      <Icon name="history" size={16} /> Importing history: {status.import_progress.done} of {status.import_progress.total}{" "}
                      prints processed (G-code, thumbnails, filament). All prints are already listed; the newest are done first.
                    </span>
                    <ProgressBar value={status.import_progress.total ? status.import_progress.done / status.import_progress.total : 0} />
                  </div>
                )}
                {status.warnings?.map((w) => (
                  <div key={w} className="notice notice-warn" style={{ marginTop: 14 }}>
                    <Icon name="alert" /> {w}
                  </div>
                ))}
              </div>
            );
          })}
        </div>
      )}

      <OrcaPanel authEnabled={system.data?.auth_enabled ?? false} />
      {system.data && <SystemPanel system={system.data} reload={system.reload} />}
      {editing && <PrinterModal printer={editing === "new" ? null : editing} onClose={() => setEditing(null)} onSaved={printers.reload} />}
    </div>
  );
}

function SystemPanel({ system, reload }: { system: SystemInfo; reload: () => void }) {
  const toast = useToast();
  return (
    <div className="panel">
      <h2>Storage & inbox</h2>
      <div className="kv">
        <div className="kv-item">
          <span className="kv-label">Archived files</span>
          <span className="kv-value">
            {system.storage.files.toLocaleString()} · {bytes(system.storage.stored_bytes)} on disk
          </span>
          <span className="muted small">{bytes(system.storage.raw_bytes)} uncompressed</span>
        </div>
        <div className="kv-item">
          <span className="kv-label">Data directory</span>
          <span className="kv-value mono small">{system.storage.data_dir}</span>
        </div>
        <div className="kv-item">
          <span className="kv-label">Inbox folder</span>
          <span className="kv-value mono small">{system.inbox.enabled ? system.inbox.path : "not configured"}</span>
          {system.inbox.enabled && <span className="muted small">scanned {relative(system.inbox.last_scan)}</span>}
        </div>
        <div className="kv-item">
          <span className="kv-label">Version</span>
          <span className="kv-value">Layerlog {system.version}</span>
          <span className="muted small">{system.auth_enabled ? "Password protected" : "No login required"}</span>
        </div>
      </div>
      {system.inbox.last_error && (
        <div className="notice notice-warn" style={{ marginTop: 14 }}>
          <Icon name="alert" /> Inbox scan failed: {system.inbox.last_error}
        </div>
      )}
      {system.inbox.enabled && (
        <div className="row" style={{ marginTop: 14 }}>
          <button
            className="btn btn-sm"
            onClick={async () => {
              const res = await api.post<{ added: number }>("/system/inbox/scan");
              toast(res.added ? `Filed ${res.added} new file${res.added === 1 ? "" : "s"}` : "No new files in the inbox", "success");
              reload();
            }}
          >
            <Icon name="inbox" size={14} /> Scan inbox now
          </button>
          <button
            className="btn btn-sm"
            onClick={async () => {
              const res = await api.post<{ linked: number }>("/system/relink");
              toast(`Linked ${res.linked} print${res.linked === 1 ? "" : "s"} to projects`, "success");
            }}
          >
            <Icon name="link" size={14} /> Re-match prints to projects
          </button>
        </div>
      )}
    </div>
  );
}

const SLICE_STATUS: Record<SliceInfo["status"], string> = {
  linked: "Linked",
  waiting: "Waiting for print",
  mismatch: "Not linked",
  no_project: "No project saved",
};

function OrcaPanel({ authEnabled }: { authEnabled: boolean }) {
  const live = useLive();
  const slices = useApi<SliceInfo[]>("/slices?limit=8", [live.projectsVersion, live.jobsVersion]);
  const address = window.location.origin;
  return (
    <div className="panel">
      <div className="panel-title">
        <div>
          <h2>OrcaSlicer plugin</h2>
          <div className="muted small">
            Saves the project (3MF) behind every slice automatically and attaches it to the print it produces. Needs OrcaSlicer 2.5 or newer.
          </div>
        </div>
        <a className="btn btn-primary btn-sm" href={`/api/plugins/orcaslicer?url=${encodeURIComponent(address)}`} download="layerlog_sync.py">
          <Icon name="download" size={14} /> Download plugin
        </a>
      </div>
      <ol className="steps">
        <li>
          <strong>Download the plugin.</strong> It's already set to send to <span className="code">{address}</span>. If OrcaSlicer runs on another
          computer and can't reach that address, change <span className="code">layerlog_url</span> in the plugin's Config tab.
        </li>
        <li>
          <strong>Install it.</strong> In OrcaSlicer open the Plugins dialog and install <span className="code">layerlog_sync.py</span> as a local
          plugin.
        </li>
        {authEnabled && (
          <li>
            <strong>Add your login.</strong> This Layerlog needs a password: fill in <span className="code">username</span> and{" "}
            <span className="code">password</span> in the plugin's Config tab.
          </li>
        )}
        <li>
          <strong>Run “Layerlog: test connection”</strong> once from the Plugins menu, and allow network access when OrcaSlicer asks.
        </li>
        <li>
          <strong>Save before you slice.</strong> The plugin sends the project as last saved (plugins can't export unsaved changes). OrcaSlicer asks once
          per project file whether the plugin may read it.
        </li>
      </ol>
      <div className="divider" style={{ margin: "14px 0 6px" }} />
      <div className="file-group-title">Recent slices</div>
      {slices.error && <div className="muted small">{slices.error}</div>}
      {slices.data && slices.data.length === 0 && (
        <div className="muted small">Nothing received yet. Once the plugin is installed, every slice appears here within a few seconds.</div>
      )}
      {slices.data && slices.data.length > 0 && (
        <div className="slice-list">
          {slices.data.map((sl) => (
            <div key={sl.id} className="slice-row">
              <div style={{ minWidth: 0 }}>
                <div className="strong ellipsis" title={sl.output_name}>
                  {sl.output_name}
                </div>
                <div className="muted small">
                  {sl.project_id ? (
                    <Link to={`/projects/${sl.project_id}`}>{sl.project_name}</Link>
                  ) : (
                    sl.project_name ?? "Unsaved project"
                  )}
                  {sl.project_file && ` · ${sl.project_file.name} v${sl.project_file.version}`}
                  {sl.project_dirty && " · had unsaved changes"}
                  {sl.job_ids.map((id) => (
                    <span key={id}>
                      {" · "}
                      <Link to={`/jobs/${id}`}>print #{id}</Link>
                    </span>
                  ))}
                </div>
                {sl.note && <div className="muted small">{sl.note}</div>}
              </div>
              <div className="stack" style={{ gap: 3, alignItems: "flex-end" }}>
                <span className={`slice-status slice-status-${sl.status}`}>{SLICE_STATUS[sl.status] ?? sl.status}</span>
                <span className="faint small">{relative(sl.sliced_at)}</span>
              </div>
            </div>
          ))}
        </div>
      )}
      <details className="small" style={{ marginTop: 12 }}>
        <summary className="muted">More OrcaSlicer tips</summary>
        <ul className="steps" style={{ marginTop: 8 }}>
          <li>
            <strong>Enable “Label objects”</strong> (Others → Label objects, with <span className="code">[exclude_object]</span> in Klipper): object
            names are recorded for each print and used for parts tracking and matching.
          </li>
          <li>
            <strong>Keep the model name in the output filename.</strong> Orca's default <span className="code">{"{input_filename_base}"}</span> lets
            Layerlog file prints under the right model even without the plugin.
          </li>
          <li>
            <strong>No plugin?</strong> Save projects into the folder mounted as the inbox instead (one sub-folder per model, downloads in an{" "}
            <span className="code">originals/</span> sub-folder).
          </li>
        </ul>
      </details>
    </div>
  );
}

function PrinterModal({ printer, onClose, onSaved }: { printer: Printer | null; onClose: () => void; onSaved: () => void }) {
  const toast = useToast();
  const [form, setForm] = useState({
    name: printer?.name ?? "",
    url: printer?.url ?? "",
    api_key: "",
    enabled: printer?.enabled ?? true,
    archive_gcode: printer?.archive_gcode ?? true,
    capture_timelapse: printer?.capture_timelapse ?? true,
    snapshot_on_finish: printer?.snapshot_on_finish ?? true,
    snapshot_url: printer?.snapshot_url ?? "",
    import_history: printer?.import_history ?? true,
  });
  const [clearKey, setClearKey] = useState(false);
  const [test, setTest] = useState<TestResult | null>(null);
  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);
  const set = <K extends keyof typeof form>(key: K, value: (typeof form)[K]) => setForm((f) => ({ ...f, [key]: value }));

  const runTest = async () => {
    setTesting(true);
    try {
      const result = await api.post<TestResult>("/printers/test", { url: form.url, api_key: form.api_key || null });
      setTest(result);
      if (result.ok && result.url) {
        setForm((f) => ({ ...f, url: result.url!, name: f.name || result.hostname || "" }));
      }
    } catch (err) {
      setTest({ ok: false, errors: [(err as Error).message] });
    } finally {
      setTesting(false);
    }
  };

  const save = async () => {
    setSaving(true);
    try {
      if (printer) {
        const body: Record<string, unknown> = { ...form };
        delete body.import_history;
        if (!form.api_key && !clearKey) delete body.api_key;
        if (clearKey) body.api_key = "";
        await api.patch(`/printers/${printer.id}`, body);
        toast("Printer updated", "success");
      } else {
        await api.post("/printers", { ...form, api_key: form.api_key || null, snapshot_url: form.snapshot_url || null });
        toast(form.import_history ? "Printer added — importing its history" : "Printer added", "success");
      }
      onSaved();
      onClose();
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      title={printer ? `Edit ${printer.name}` : "Add printer"}
      onClose={onClose}
      footer={
        <>
          {printer && (
            <ConfirmButton
              onConfirm={async () => {
                await api.del(`/printers/${printer.id}`);
                toast("Printer removed (its print history was kept)", "success");
                onSaved();
                onClose();
              }}
              confirmLabel="Remove printer?"
            >
              Remove
            </ConfirmButton>
          )}
          <span className="grow" />
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" disabled={!form.name.trim() || !form.url.trim() || saving} onClick={save}>
            {printer ? "Save" : "Add printer"}
          </button>
        </>
      }
    >
      <div className="form-grid">
        <label className="field span-2">
          <span>
            Moonraker address <span className="field-hint">e.g. 192.168.1.50, voron.local or http://192.168.1.50:7125</span>
          </span>
          <div className="row" style={{ flexWrap: "nowrap" }}>
            <input className="input grow" value={form.url} onChange={(e) => (set("url", e.target.value), setTest(null))} placeholder="192.168.1.50" autoFocus={!printer} />
            <button className="btn" onClick={runTest} disabled={!form.url.trim() || testing}>
              {testing ? "Testing…" : "Test"}
            </button>
          </div>
        </label>
        {test && (
          <div className="span-2">
            {test.ok ? (
              <div className="notice">
                <Icon name="check" className="tone-success" />
                <div>
                  <div>
                    Connected to <strong>{test.hostname ?? "printer"}</strong> — Klipper {test.klipper_version ?? "?"}, Moonraker {test.moonraker_version}
                    {test.klippy_state !== "ready" && ` (Klipper is ${test.klippy_state})`}
                  </div>
                  {test.warnings?.map((w) => (
                    <div key={w} className="tone-warn small">
                      {w}
                    </div>
                  ))}
                </div>
              </div>
            ) : (
              <ErrorBox message={`Couldn't connect. ${test.errors?.join(" · ") ?? ""}`} />
            )}
          </div>
        )}
        <label className="field">
          <span>Name</span>
          <input className="input" value={form.name} onChange={(e) => set("name", e.target.value)} placeholder="Voron 2.4" />
        </label>
        <label className="field">
          <span>
            API key <span className="field-hint">Only if Moonraker requires one (not a trusted client).</span>
          </span>
          <input
            className="input"
            type="password"
            value={form.api_key}
            onChange={(e) => set("api_key", e.target.value)}
            placeholder={printer?.has_api_key ? "•••••• (unchanged)" : "optional"}
            autoComplete="off"
          />
          {printer?.has_api_key && (
            <label className="row small muted">
              <input type="checkbox" checked={clearKey} onChange={(e) => setClearKey(e.target.checked)} /> Remove saved key
            </label>
          )}
        </label>
        <div className="span-2 stack" style={{ gap: 12 }}>
          {!printer && (
            <Toggle checked={form.import_history} onChange={(v) => set("import_history", v)} label="Import existing print history" hint="Pulls in everything Moonraker already remembers, with G-code and timelapses that still exist." />
          )}
          <Toggle checked={form.archive_gcode} onChange={(v) => set("archive_gcode", v)} label="Archive G-code" hint="Keep a compressed copy of every printed file (enables settings, compare and reprint)." />
          <Toggle checked={form.capture_timelapse} onChange={(v) => set("capture_timelapse", v)} label="Collect timelapses" hint="Needs moonraker-timelapse; the rendered video is copied when it's ready." />
          <Toggle checked={form.snapshot_on_finish} onChange={(v) => set("snapshot_on_finish", v)} label="Webcam snapshot when a print ends" />
          {form.snapshot_on_finish && (
            <label className="field">
              <span>
                Snapshot URL <span className="field-hint">Leave empty to use the first webcam configured in Moonraker.</span>
              </span>
              <input className="input" value={form.snapshot_url} onChange={(e) => set("snapshot_url", e.target.value)} placeholder="http://192.168.1.50/webcam/?action=snapshot" />
            </label>
          )}
          {printer && <Toggle checked={form.enabled} onChange={(v) => set("enabled", v)} label="Enabled" hint="Disable to stop connecting without losing settings." />}
        </div>
      </div>
    </Modal>
  );
}
