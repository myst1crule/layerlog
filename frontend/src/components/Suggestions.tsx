import { useState } from "react";
import { Link } from "react-router-dom";
import { api, type Category, type OrganizeStatus, type Suggestion } from "../api";
import { useApi } from "../hooks";
import { useLive } from "../live";
import { Icon } from "./Icon";
import { Thumb, useToast } from "./ui";

const SOURCE_LABEL: Record<Suggestion["source"], string> = { rule: "Your rule", learned: "Learned", claude: "Claude", none: "" };

export function folderLabel(sg: Suggestion, categories: Category[] = []): { text: string; isNew: boolean } {
  if (sg.category) return { text: sg.category.path.map((p) => p.name).join(" › "), isNew: false };
  if (sg.new_folder) {
    const parent = categories.find((c) => c.id === sg.new_folder!.parent_id);
    return { text: [...(parent ? parent.path.map((p) => p.name) : []), sg.new_folder.name].join(" › "), isNew: true };
  }
  return { text: "", isNew: false };
}

function Confidence({ sg }: { sg: Suggestion }) {
  return (
    <span className={`suggest-source source-${sg.source}`} title={`${Math.round(sg.confidence * 100)}% confident`}>
      {SOURCE_LABEL[sg.source]} · {Math.round(sg.confidence * 100)}%
    </span>
  );
}

function useDecide(onDone: () => void) {
  const toast = useToast();
  return async (sg: Suggestion, action: "accept" | "dismiss") => {
    try {
      await api.post(`/organize/suggestions/${sg.id}/${action}`);
      if (action === "accept") toast(`Filed “${sg.project.name}”`, "success");
      onDone();
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };
}

function MergeOffer({ sg, onDone }: { sg: Suggestion; onDone: () => void }) {
  const toast = useToast();
  const same = sg.similar.filter((s) => s.same);
  if (!same.length) return null;
  return (
    <div className="suggest-merge">
      {same.map((s) => (
        <span key={s.project_id} className="row small" style={{ gap: 6 }}>
          <Icon name="link" size={13} /> Looks like the same model as <Link to={`/projects/${s.project_id}`}>“{s.name}”</Link>
          <button
            className="link-btn strong"
            onClick={async () => {
              try {
                await api.post(`/projects/${sg.project.id}/merge`, { into: s.project_id });
                toast(`Merged into “${s.name}”`, "success");
                onDone();
              } catch (err) {
                toast((err as Error).message, "error");
              }
            }}
          >
            Merge
          </button>
        </span>
      ))}
    </div>
  );
}

const pathText = (path: { name: string }[]) => path.map((p) => p.name).join(" › ");

/** Pending suggestions with accept / dismiss, for the Library: for new models in Uncategorized,
 * or (with folderId) suggested moves for the models in a folder. */
export function SuggestionsPanel({ categories, folderId }: { categories: Category[]; folderId?: number }) {
  const live = useLive();
  const toast = useToast();
  const moves = folderId !== undefined;
  const list = useApi<Suggestion[]>(moves ? `/organize/suggestions?folder=${folderId}` : "/organize/suggestions?uncategorized=true", [
    live.libraryVersion,
    folderId,
  ]);
  const status = useApi<OrganizeStatus>("/organize/status", [live.libraryVersion]);
  const decide = useDecide(() => list.reload());
  const [busy, setBusy] = useState(false);
  const items = list.data ?? [];
  const run = async () => {
    setBusy(true);
    try {
      const res = await api.post<{ queued: number }>("/organize/run", { claude: "yes" });
      toast(res.queued ? `Looking at ${res.queued} model${res.queued === 1 ? "" : "s"}…` : "Nothing left to look at", "success");
      setTimeout(() => status.reload(), 800);
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setBusy(false);
    }
  };
  const running = status.data?.running;
  if (moves && !items.length) return null;
  return (
    <div className="panel suggestions-panel">
      <div className="panel-title">
        <div>
          <h2>{moves ? "Suggested moves" : "Folder suggestions"}</h2>
          <div className="muted small">
            {running
              ? status.data?.message ?? "Working…"
              : items.length
                ? moves
                  ? `${items.length} model${items.length === 1 ? "" : "s"} here may fit better elsewhere (checked because a subfolder was added). Nothing moves until you accept.`
                  : `${items.length} waiting for you. Nothing moves until you accept.`
                : "No suggestions waiting."}
          </div>
        </div>
        <div className="row">
          {!moves && (
            <button className="btn btn-sm" onClick={run} disabled={busy || running} title="Rules, learning and (if switched on) Claude">
              <Icon name="refresh" size={14} /> {running ? "Working…" : "Suggest folders"}
            </button>
          )}
          {items.length > 1 && (
            <button
              className="btn btn-sm btn-primary"
              onClick={async () => {
                const ids = items.filter((sg) => sg.category || sg.new_folder || sg.tags.length).map((sg) => sg.id);
                const res = await api.post<{ accepted: number }>("/organize/suggestions/accept", { ids });
                toast(`Filed ${res.accepted} model${res.accepted === 1 ? "" : "s"}`, "success");
                list.reload();
              }}
            >
              <Icon name="check" size={14} /> Accept all
            </button>
          )}
          <Link className="btn btn-sm btn-ghost" to="/settings" title="Auto-organize settings">
            <Icon name="sliders" size={14} />
          </Link>
        </div>
      </div>
      {status.data?.last_error && (
        <div className="notice notice-warn" style={{ marginBottom: 10 }}>
          <Icon name="alert" size={16} /> {status.data.last_error}
        </div>
      )}
      {items.length > 0 && (
        <div className="suggest-list">
          {items.map((sg) => {
            const folder = folderLabel(sg, categories);
            return (
              <div key={sg.id} className="suggest-row">
                <Thumb src={sg.project.thumbnail_url} alt="" className="suggest-thumb" />
                <div className="suggest-main">
                  <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                    <Link to={`/projects/${sg.project.id}`} className="strong ellipsis">
                      {sg.project.name}
                    </Link>
                    {folder.text && (
                      <>
                        <Icon name="chevron-right" size={14} className="faint" />
                        {sg.current && <span className="muted small">move from {pathText(sg.current.path)} to</span>}
                        <span className="suggest-folder">
                          <Icon name="folder" size={14} /> {folder.text}
                          {folder.isNew && <span className="source-pill">new</span>}
                        </span>
                      </>
                    )}
                    {sg.tags.map((t) => (
                      <span key={t} className="chip chip-sm">
                        #{t}
                      </span>
                    ))}
                  </div>
                  <div className="muted small">
                    <Confidence sg={sg} /> {sg.reason}
                  </div>
                  <MergeOffer sg={sg} onDone={() => list.reload()} />
                </div>
                <div className="suggest-actions">
                  <button className="btn btn-sm btn-primary" onClick={() => decide(sg, "accept")}>
                    <Icon name="check" size={14} /> Accept
                  </button>
                  <button className="btn btn-sm btn-ghost" onClick={() => decide(sg, "dismiss")} aria-label={`Dismiss suggestion for ${sg.project.name}`}>
                    <Icon name="x" size={14} />
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

/** One line on a model's page when a suggestion is waiting. */
export function SuggestionBar({ projectId, categories, onFiled }: { projectId: number; categories: Category[]; onFiled: () => void }) {
  const live = useLive();
  const list = useApi<Suggestion[]>(`/organize/suggestions?project_id=${projectId}`, [projectId, live.libraryVersion]);
  const decide = useDecide(() => {
    list.reload();
    onFiled();
  });
  const sg = list.data?.[0];
  if (!sg || sg.status !== "pending") return null;
  const folder = folderLabel(sg, categories);
  return (
    <div className="suggest-bar">
      <Icon name="folder" size={16} />
      <span>
        {sg.current ? (
          <>
            Suggested move: {pathText(sg.current.path)} → <strong>{folder.text}</strong>
          </>
        ) : (
          <>
            Suggested: <strong>{folder.text || "no folder"}</strong>
          </>
        )}
        {folder.isNew && " (new folder)"}
        {sg.tags.length > 0 && <> · {sg.tags.map((t) => `#${t}`).join(" ")}</>} <Confidence sg={sg} />
        {sg.reason && <span className="muted"> {sg.reason}</span>}
      </span>
      <span className="grow" />
      <button className="btn btn-sm btn-primary" onClick={() => decide(sg, "accept")}>
        Accept
      </button>
      <button className="btn btn-sm btn-ghost" onClick={() => decide(sg, "dismiss")}>
        Dismiss
      </button>
      <MergeOffer sg={sg} onDone={onFiled} />
    </div>
  );
}
