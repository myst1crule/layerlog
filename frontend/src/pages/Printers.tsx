import { useState } from "react";
import { api, type Printer, type SystemInfo } from "../api";
import { Icon } from "../components/Icon";
import { connectionLabel } from "../components/PrinterCard";
import { ConfirmButton, Empty, ErrorBox, Loading, Modal, Toggle, useToast } from "../components/ui";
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

      {system.data && <SystemPanel system={system.data} reload={system.reload} />}
      <OrcaHelp />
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

function OrcaHelp() {
  return (
    <div className="panel">
      <h2>Getting the most out of OrcaSlicer</h2>
      <ol className="steps">
        <li>
          <strong>Send prints the usual way.</strong> Layerlog doesn't sit between OrcaSlicer and your printer: it archives the G-code from Moonraker the
          moment a print starts, so every setting Orca embedded in the file is kept even if you delete or re-slice it later.
        </li>
        <li>
          <strong>Keep the model name in the output filename.</strong> Orca's default <span className="code">{"{input_filename_base}"}</span> format lets
          Layerlog match prints to project files automatically.
        </li>
        <li>
          <strong>Save projects into the inbox.</strong> Point Orca's “Save project” at the folder mounted as the inbox (one sub-folder per model, with
          downloads in an <span className="code">originals/</span> sub-folder). Each save becomes a new version, and each print is linked to the version
          that existed when it started.
        </li>
        <li>
          <strong>Enable “Label objects”</strong> (Others → Label objects, with <span className="code">[exclude_object]</span> in Klipper) — object names are
          recorded for each print and also used for matching.
        </li>
      </ol>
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
