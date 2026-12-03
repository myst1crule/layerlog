import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, type AppSettings, type CategoryList, type ClaudeSettings, type OrganizeRule, type OrganizeSettings, type OrganizeStatus } from "../api";
import { CategorySelect } from "../components/CategorySelect";
import { Icon } from "../components/Icon";
import { ErrorBox, Loading, TagInput, Toggle, useToast } from "../components/ui";
import { useApi, useDocumentTitle } from "../hooks";
import { useLive } from "../live";

export default function SettingsPage() {
  useDocumentTitle("Settings");
  const live = useLive();
  const toast = useToast();
  const settings = useApi<AppSettings>("/settings");
  const categories = useApi<CategoryList>("/categories", [live.libraryVersion]);
  const status = useApi<OrganizeStatus>("/organize/status", [live.libraryVersion]);
  if (settings.error) return <ErrorBox message={settings.error} onRetry={settings.reload} />;
  if (!settings.data) return <Loading />;
  const data = settings.data;

  const save = async (section: "organize" | "claude", patch: Partial<OrganizeSettings> | Partial<ClaudeSettings> | { api_key: string }) => {
    try {
      settings.setData(await api.patch<AppSettings>(`/settings/${section}`, patch));
      return true;
    } catch (err) {
      toast((err as Error).message, "error");
      return false;
    }
  };
  const org = data.organize;
  const cats = categories.data?.categories ?? [];

  return (
    <div className="page settings-page">
      <div className="page-head">
        <div>
          <h1>Settings</h1>
          <div className="subtitle">Auto-organize: where new models get filed.</div>
        </div>
      </div>

      <div className="panel">
        <div className="panel-title">
          <div>
            <h2>Auto-organize</h2>
            <div className="muted small">
              New models without a folder get a suggestion from your keyword rules, from how you've filed things so far, and from Claude if
              you switch it on.
            </div>
          </div>
          {status.data && (
            <div className="row">
              <Link className="btn btn-sm" to="/library">
                <Icon name="folder" size={14} /> {status.data.pending} waiting
              </Link>
              <Link className="btn btn-sm" to="/duplicates" title="Models you seem to have twice (found on this server, no AI)">
                <Icon name="link" size={14} />{" "}
                {status.data.duplicates === null
                  ? "Checking for duplicates…"
                  : `${status.data.duplicates} possible duplicate${status.data.duplicates === 1 ? "" : "s"}`}
              </Link>
            </div>
          )}
        </div>
        <div className="settings-grid">
          <div className="field">
            <span>When there's a suggestion</span>
            <div className="segmented" style={{ alignSelf: "flex-start" }}>
              <button className={org.mode === "suggest" ? "active" : ""} onClick={() => save("organize", { mode: "suggest" })}>
                Ask me first
              </button>
              <button className={org.mode === "auto" ? "active" : ""} onClick={() => save("organize", { mode: "auto" })}>
                File it automatically
              </button>
            </div>
            <span className="field-hint">
              {org.mode === "auto"
                ? "Confident suggestions are filed straight away; the rest wait for you in Library › Uncategorized."
                : "Suggestions wait for you in Library › Uncategorized and on each model's page."}
            </span>
          </div>
          {org.mode === "auto" && (
            <label className="field">
              <span>File automatically when at least</span>
              <select className="select" value={org.auto_threshold} onChange={(e) => save("organize", { auto_threshold: Number(e.target.value) })}>
                {[0.7, 0.8, 0.85, 0.9, 0.95, 1].map((v) => (
                  <option key={v} value={v}>
                    {Math.round(v * 100)}% confident{v === 1 ? " (keyword rules only)" : ""}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
      </div>

      <RulesPanel org={org} categories={cats} onSave={(patch) => save("organize", patch)} />

      <div className="panel">
        <div className="panel-title">
          <h2>Learn from your filing</h2>
        </div>
        <Toggle
          checked={org.learning_enabled}
          onChange={(v) => save("organize", { learning_enabled: v })}
          label="Suggest folders based on where you've put similar models"
          hint="Compares the words in names, file names and object names with the models already in each folder. Runs on this server; nothing is sent anywhere."
        />
        {org.learning_enabled && (
          <label className="field" style={{ maxWidth: 360, marginTop: 12 }}>
            <span>Only suggest folders with at least</span>
            <select className="select" value={org.learning_min_examples} onChange={(e) => save("organize", { learning_min_examples: Number(e.target.value) })}>
              {[1, 2, 3, 5, 8].map((n) => (
                <option key={n} value={n}>
                  {n} model{n === 1 ? "" : "s"} you filed
                </option>
              ))}
            </select>
          </label>
        )}
      </div>

      <ClaudePanel data={data} onSave={(patch) => save("claude", patch)} />
    </div>
  );
}

function RulesPanel({
  org,
  categories,
  onSave,
}: {
  org: OrganizeSettings;
  categories: CategoryList["categories"];
  onSave: (patch: Partial<OrganizeSettings>) => Promise<boolean>;
}) {
  const toast = useToast();
  const [rules, setRules] = useState<OrganizeRule[]>(org.rules);
  const [drafts, setDrafts] = useState<string[]>(org.rules.map((r) => r.keywords.join(", ")));
  useEffect(() => {
    setRules(org.rules);
    setDrafts(org.rules.map((r) => r.keywords.join(", ")));
  }, [org.rules]);
  const dirty = JSON.stringify(rules) !== JSON.stringify(org.rules) || drafts.join("|") !== org.rules.map((r) => r.keywords.join(", ")).join("|");
  const update = (i: number, patch: Partial<OrganizeRule>) => setRules(rules.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  return (
    <div className="panel">
      <div className="panel-title">
        <div>
          <h2>Keyword rules</h2>
          <div className="muted small">
            If a model's name, file names or object names contain a keyword, it goes to that folder (and gets those tags). Rules are checked
            in order and always win. End a keyword with * to match the start of a word, e.g. <span className="code">calib*</span>.
          </div>
        </div>
        <Toggle checked={org.rules_enabled} onChange={(v) => onSave({ rules_enabled: v })} label="On" />
      </div>
      <div className="rules">
        {rules.map((rule, i) => (
          <div key={rule.id ?? `new-${i}`} className={`rule-row ${rule.enabled ? "" : "disabled"}`}>
            <label className="field">
              <span>Keywords</span>
              <input
                className="input"
                value={drafts[i] ?? ""}
                placeholder="voron, stealthburner"
                onChange={(e) => setDrafts(drafts.map((d, j) => (j === i ? e.target.value : d)))}
              />
            </label>
            <label className="field">
              <span>Folder</span>
              <CategorySelect categories={categories} value={rule.category_id} noneLabel="(tags only)" onChange={(id) => update(i, { category_id: id })} ariaLabel="Folder" />
            </label>
            <div className="field">
              <span>Tags</span>
              <TagInput value={rule.tags} onChange={(tags) => update(i, { tags })} />
            </div>
            <div className="rule-actions">
              <Toggle checked={rule.enabled} onChange={(v) => update(i, { enabled: v })} label="" />
              <button
                className="icon-btn"
                aria-label="Delete rule"
                onClick={() => {
                  setRules(rules.filter((_, j) => j !== i));
                  setDrafts(drafts.filter((_, j) => j !== i));
                }}
              >
                <Icon name="trash" size={16} />
              </button>
            </div>
          </div>
        ))}
        {rules.length === 0 && <div className="muted small">No rules yet.</div>}
      </div>
      <div className="row" style={{ marginTop: 12 }}>
        <button
          className="btn btn-sm"
          onClick={() => {
            setRules([...rules, { keywords: [], category_id: null, tags: [], enabled: true }]);
            setDrafts([...drafts, ""]);
          }}
        >
          <Icon name="plus" size={14} /> Add rule
        </button>
        <button
          className="btn btn-sm btn-primary"
          disabled={!dirty}
          onClick={async () => {
            const cleaned = rules.map((r, i) => ({ ...r, keywords: (drafts[i] ?? "").split(",").map((k) => k.trim()).filter(Boolean) }));
            if (cleaned.some((r) => !r.keywords.length)) return toast("Every rule needs at least one keyword", "error");
            if (cleaned.some((r) => r.category_id === null && !r.tags.length)) return toast("Every rule needs a folder or tags", "error");
            if (await onSave({ rules: cleaned })) toast("Rules saved", "success");
          }}
        >
          Save rules
        </button>
      </div>
    </div>
  );
}

function ClaudePanel({ data, onSave }: { data: AppSettings; onSave: (patch: Partial<ClaudeSettings> | { api_key: string }) => Promise<boolean> }) {
  const toast = useToast();
  const cl = data.claude;
  const [key, setKey] = useState("");
  const [limit, setLimit] = useState(String(cl.monthly_limit_usd));
  const [testing, setTesting] = useState(false);
  useEffect(() => setLimit(String(cl.monthly_limit_usd)), [cl.monthly_limit_usd]);
  const model = data.claude_models.find((m) => m.id === cl.model);
  return (
    <div className="panel">
      <div className="panel-title">
        <div>
          <h2>Claude</h2>
          <div className="muted small">
            Claude looks at each model's slicer thumbnail and names, compares them with your folders, and can propose new folders and spot
            models you already have. Uses your Anthropic API key and is billed to it.
          </div>
        </div>
        <Toggle checked={cl.enabled} onChange={(v) => onSave({ enabled: v })} label="On" />
      </div>

      <div className="settings-grid">
        <div className="field">
          <span>API key</span>
          {cl.api_key_source === "environment" ? (
            <span className="muted small">
              <Icon name="check" size={14} /> Set by <span className="code">ANTHROPIC_API_KEY</span> in the container's environment.
            </span>
          ) : (
            <div className="row" style={{ flexWrap: "nowrap" }}>
              <input
                className="input"
                type="password"
                autoComplete="off"
                placeholder={cl.api_key_set ? "•••••••• (saved)" : "sk-ant-…"}
                value={key}
                onChange={(e) => setKey(e.target.value)}
                style={{ flex: 1 }}
              />
              <button
                className="btn btn-sm"
                disabled={!key.trim()}
                onClick={async () => {
                  if (await onSave({ api_key: key.trim() })) {
                    setKey("");
                    toast("API key saved", "success");
                  }
                }}
              >
                Save
              </button>
              {cl.api_key_set && (
                <button className="btn btn-sm btn-ghost" onClick={() => onSave({ api_key: "" })}>
                  Remove
                </button>
              )}
            </div>
          )}
          <span className="field-hint">Stored on this server only and never shown again. You can also set ANTHROPIC_API_KEY in the compose file.</span>
        </div>
        <label className="field">
          <span>Model</span>
          <select className="select" value={cl.model} onChange={(e) => onSave({ model: e.target.value })}>
            {data.claude_models.map((m) => (
              <option key={m.id} value={m.id}>
                {m.label}: ${m.input_per_mtok} in / ${m.output_per_mtok} out per M tokens
              </option>
            ))}
          </select>
          <span className="field-hint">{model?.label} is used for every request. Smaller models are cheaper and a little less careful.</span>
        </label>
        <label className="field">
          <span>Ask Claude</span>
          <select className="select" value={cl.when} onChange={(e) => onSave({ when: e.target.value as ClaudeSettings["when"] })}>
            <option value="unsure">Only when rules and learning aren't sure</option>
            <option value="always">For every new model (rules still win)</option>
          </select>
        </label>
        <label className="field">
          <span>Monthly spending limit (USD)</span>
          <div className="row" style={{ flexWrap: "nowrap" }}>
            <input className="input" inputMode="decimal" value={limit} onChange={(e) => setLimit(e.target.value)} style={{ maxWidth: 120 }} />
            <button
              className="btn btn-sm"
              disabled={Number(limit) === cl.monthly_limit_usd || Number.isNaN(Number(limit)) || Number(limit) < 0}
              onClick={() => onSave({ monthly_limit_usd: Number(limit) })}
            >
              Save
            </button>
          </div>
          <span className="field-hint">
            This month: ${cl.usage.cost_usd.toFixed(2)} estimated, {cl.usage.models} model{cl.usage.models === 1 ? "" : "s"} in {cl.usage.requests} request
            {cl.usage.requests === 1 ? "" : "s"}. 0 means no limit.
          </span>
        </label>
      </div>

      <div className="stack" style={{ gap: 10, marginTop: 14 }}>
        <Toggle checked={cl.use_images} onChange={(v) => onSave({ use_images: v })} label="Send thumbnails" hint="Pictures help a lot when file names are vague. Each one costs a few hundred tokens." />
        <Toggle
          checked={cl.folder_examples}
          onChange={(v) => onSave({ folder_examples: v })}
          label="Show Claude example pictures from each folder"
          hint="Up to two per folder (24 in total), cached between requests."
        />
        <Toggle checked={cl.new_folders} onChange={(v) => onSave({ new_folders: v })} label="Allow new folders" hint="Created only when you accept the suggestion." />
        <Toggle checked={cl.suggest_tags} onChange={(v) => onSave({ suggest_tags: v })} label="Suggest tags" />
      </div>

      <div className="row" style={{ marginTop: 14 }}>
        <button
          className="btn btn-sm"
          disabled={testing || !cl.api_key_set}
          onClick={async () => {
            setTesting(true);
            try {
              const res = await api.post<{ ok: boolean; model?: string; error?: string }>("/settings/claude/test");
              toast(res.ok ? `Connected: ${res.model} is available` : res.error ?? "Failed", res.ok ? "success" : "error");
            } finally {
              setTesting(false);
            }
          }}
        >
          <Icon name="refresh" size={14} /> {testing ? "Checking…" : "Test key"}
        </button>
        <span className="muted small">
          Free: only checks that the key works. Once Claude is on, models already in Uncategorized are worked through in the background too, 12
          at a time, until they're done or the monthly limit is reached.
        </span>
      </div>
    </div>
  );
}
