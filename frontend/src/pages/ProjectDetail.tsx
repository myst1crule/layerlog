import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, type CategoryList, type ModelFile, type ProjectBrief, type ProjectDetail, type ProjectHistory } from "../api";
import { CategorySelect } from "../components/CategorySelect";
import { RevisionTimeline } from "../components/History";
import { PartsPanel } from "../components/Parts";
import { SuggestionBar } from "../components/Suggestions";
import { Icon } from "../components/Icon";
import { JobCard } from "../components/JobCard";
import { fileDownloadUrl, isProjectFile, ObjectToggle, ObjectTree, objectStlUrl } from "../components/ModelFiles";
import { ModelViewer } from "../components/ModelViewer";
import { ConfirmButton, DropZone, Empty, ErrorBox, Loading, Modal, TagInput, Thumb, useToast } from "../components/ui";
import { bytes, dateTime, relative } from "../format";
import { useApi, useDocumentTitle, useLocalStorage } from "../hooks";
import { useLive } from "../live";

function groupByName(files: ModelFile[]): ModelFile[][] {
  const groups = new Map<string, ModelFile[]>();
  for (const f of files) groups.set(f.name, [...(groups.get(f.name) ?? []), f]);
  return Array.from(groups.values()).map((g) => g.sort((a, b) => b.version - a.version));
}

export default function ProjectDetailPage() {
  const { id } = useParams();
  const live = useLive();
  const toast = useToast();
  const navigate = useNavigate();
  const { data: project, error, reload, setData } = useApi<ProjectDetail>(`/projects/${id}`, [live.projectsVersion, live.jobsVersion]);
  const [selected, setSelected] = useState<number | null>(null);
  const [objectIndex, setObjectIndex] = useState<number | null>(null); // an object inside the selected 3MF
  const [editing, setEditing] = useState(false);
  const [role, setRole] = useState<"original" | "edited">("original");
  const [uploading, setUploading] = useState(false);
  const [merging, setMerging] = useState(false);
  const [view, setView] = useLocalStorage<"timeline" | "grid">("layerlog.project.view", "timeline");
  const history = useApi<ProjectHistory>(`/projects/${id}/history`, [live.projectsVersion, live.jobsVersion]);
  const categories = useApi<CategoryList>("/categories", [live.libraryVersion]);
  const tagSuggestions = useApi<{ name: string }[]>("/tags", [live.libraryVersion]);
  useDocumentTitle(project?.name ?? "Project");

  const groups = useMemo(() => {
    const files = project?.files ?? [];
    return {
      original: groupByName(files.filter((f) => f.role === "original")),
      edited: groupByName(files.filter((f) => f.role === "edited")),
    };
  }, [project]);

  useEffect(() => {
    if (!project || (selected && project.files.some((f) => f.id === selected))) return;
    const first = groups.edited[0]?.[0] ?? groups.original[0]?.[0];
    setObjectIndex(null);
    setSelected(first?.previewable ? first.id : project.files.find((f) => f.previewable)?.id ?? null);
  }, [project, groups, selected]);

  if (error) return <ErrorBox message={error} onRetry={reload} />;
  if (!project) return <Loading />;
  const current = project.files.find((f) => f.id === selected) ?? null;
  const select = (fileId: number, index: number | null = null) => {
    setSelected(fileId);
    setObjectIndex(index);
  };
  const color = project.jobs.find((j) => j.filaments[0]?.color_hex)?.filaments[0]?.color_hex ?? undefined;

  const upload = async (files: File[]) => {
    const form = new FormData();
    files.forEach((f) => form.append("files", f));
    form.append("role", role);
    setUploading(true);
    try {
      const added = await api.upload<ModelFile[]>(`/projects/${project.id}/files`, form);
      toast(`Added ${added.length} file${added.length === 1 ? "" : "s"}`, "success");
      reload();
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setUploading(false);
    }
  };

  const fileList = (title: string, icon: string, list: ModelFile[][], hint: string) => (
    <div>
      <div className="file-group-title">
        <Icon name={icon} size={14} /> {title}
      </div>
      {list.length === 0 && <div className="muted small" style={{ padding: "0 10px 8px" }}>{hint}</div>}
      {list.map((versions) => (
        <FileGroup key={versions[0].name} versions={versions} selected={selected} objectIndex={objectIndex} onSelect={select} />
      ))}
    </div>
  );

  return (
    <div className="page">
      <div className="detail-head">
        <div className="detail-title">
          <Link to="/projects" className="back-link">
            <Icon name="chevron-left" size={16} /> Projects
          </Link>
          <div className="row">
            <h1>{project.name}</h1>
            {project.auto_created && (
              <span className="source-pill" title="Created automatically from print file names. Rename it, merge it, or add model files.">
                auto
              </span>
            )}
          </div>
          <div className="row muted small">
            <span>{project.job_count} print{project.job_count === 1 ? "" : "s"}</span>
            <span>·</span>
            <span>
              {project.revision_count} revision{project.revision_count === 1 ? "" : "s"}
            </span>
            <span>·</span>
            <span>{project.last_printed ? `last printed ${relative(project.last_printed)}` : "never printed"}</span>
            {project.source_url && (
              <>
                <span>·</span>
                <a href={project.source_url} target="_blank" rel="noreferrer">
                  <Icon name="external" size={14} /> Source
                </a>
              </>
            )}
          </div>
          {project.description && <p className="muted" style={{ margin: 0, maxWidth: 720 }}>{project.description}</p>}
          <div className="organize-row">
            <label className="row small" style={{ flexWrap: "nowrap" }}>
              <Icon name="folder" size={15} className="faint" />
              <CategorySelect
                categories={categories.data?.categories ?? []}
                value={project.category_id}
                ariaLabel="Folder"
                onChange={async (category_id) => {
                  try {
                    setData(await api.patch<ProjectDetail>(`/projects/${project.id}`, { category_id }));
                    toast("Moved — its prints follow the model", "success");
                  } catch (err) {
                    toast((err as Error).message, "error");
                  }
                }}
              />
            </label>
            <div className="organize-tags">
              <TagInput
                value={project.tags}
                suggestions={tagSuggestions.data?.map((t) => t.name)}
                onChange={async (tags) => setData(await api.patch<ProjectDetail>(`/projects/${project.id}`, { tags }))}
              />
            </div>
          </div>
        </div>
        <div className="row">
          <button className="btn" onClick={() => setEditing(true)}>
            <Icon name="edit" size={16} /> Edit
          </button>
          <button className="btn" onClick={() => setMerging(true)} title="Move this project's prints and files into another project">
            <Icon name="link" size={16} /> Merge into…
          </button>
          <ConfirmButton
            onConfirm={async () => {
              await api.del(`/projects/${project.id}`);
              navigate("/projects");
            }}
            confirmLabel="Delete project & files?"
          >
            <Icon name="trash" size={16} /> Delete
          </ConfirmButton>
        </div>
      </div>

      {project.category_id === null && (
        <SuggestionBar projectId={project.id} categories={categories.data?.categories ?? []} onFiled={reload} />
      )}
      {project.files.length > 0 && (
      <div className="project-layout">
        <div className="stack">
          {current && objectIndex !== null ? (
            <ModelViewer url={objectStlUrl(current.id, objectIndex)} format="stl" color={color} />
          ) : current?.previewable ? (
            <ModelViewer url={`/api/model-files/${current.id}/preview`} format={current.ext === ".obj" ? "obj" : "stl"} color={color} />
          ) : (
            <div className="viewer">
              <div className="viewer-overlay">
                {current ? (current.preview_error ?? "No 3D preview for this file type.") : "Add an STL, OBJ or 3MF to see a 3D preview."}
              </div>
            </div>
          )}
          {current && <FileInfo file={current} />}
        </div>
        <div className="panel stack" style={{ gap: 10 }}>
          {fileList("Edited", "edit", groups.edited, "No edited files yet — your saved slicer project (3MF) goes here.")}
          {fileList("Originals", "file", groups.original, "No originals yet — the model as you downloaded or designed it.")}
          <div className="divider" />
          <div className="row">
            <span className="small strong">Upload as</span>
            <div className="segmented">
              <button className={role === "original" ? "active" : ""} onClick={() => setRole("original")}>
                Original
              </button>
              <button className={role === "edited" ? "active" : ""} onClick={() => setRole("edited")}>
                Edited
              </button>
            </div>
          </div>
          <DropZone onFiles={upload} accept=".3mf,.stl,.obj,.step,.stp">
            <Icon name="upload" />
            <span>{uploading ? "Uploading…" : "Drop STL / 3MF / OBJ / STEP files or click to browse"}</span>
            <span className="small faint">Uploading a file with the same name adds a new version.</span>
          </DropZone>
        </div>
      </div>
      )}
      <PartsPanel projectId={project.id} />

      <section className="section">
        <div className="section-head">
          <div>
            <h2>History</h2>
            <div className="muted small">
              Each revision is a distinct slice of the model; reprints of the same file stay in the same revision.
            </div>
          </div>
          <div className="segmented" role="group" aria-label="History view">
            <button className={view === "timeline" ? "active" : ""} onClick={() => setView("timeline")}>
              <Icon name="history" size={15} /> Revisions
            </button>
            <button className={view === "grid" ? "active" : ""} onClick={() => setView("grid")}>
              <Icon name="grid" size={15} /> All prints
            </button>
          </div>
        </div>
        {project.jobs.length === 0 ? (
          <Empty icon="layers" title="No prints yet">
            Prints are filed here automatically when the G-code name or object names match this project. You can also link a print from its page.
          </Empty>
        ) : view === "timeline" ? (
          history.data ? <RevisionTimeline history={history.data} /> : <Loading />
        ) : (
          <div className="card-grid">
            {project.jobs.map((job) => (
              <JobCard key={job.id} job={job} />
            ))}
          </div>
        )}
      </section>
      {project.files.length === 0 && (
        <div className="panel files-compact">
          <div>
            <h2 style={{ marginBottom: 6 }}>Model files</h2>
            <div className="muted small">
              No files yet. Add the original model (as downloaded or designed) and your edited OrcaSlicer project to keep them with this history
              — or save them into the inbox folder.
            </div>
            <div className="row" style={{ marginTop: 10 }}>
              <span className="small strong">Upload as</span>
              <div className="segmented">
                <button className={role === "original" ? "active" : ""} onClick={() => setRole("original")}>
                  Original
                </button>
                <button className={role === "edited" ? "active" : ""} onClick={() => setRole("edited")}>
                  Edited
                </button>
              </div>
            </div>
          </div>
          <DropZone onFiles={upload} accept=".3mf,.stl,.obj,.step,.stp">
            <Icon name="upload" />
            <span>{uploading ? "Uploading…" : "Drop STL / 3MF / OBJ / STEP files"}</span>
          </DropZone>
        </div>
      )}
      {editing && <EditProjectModal project={project} onClose={() => setEditing(false)} onSaved={setData} />}
      {merging && <MergeModal project={project} onClose={() => setMerging(false)} onMerged={(target) => navigate(`/projects/${target}`)} />}
    </div>
  );
}

function FileGroup({
  versions,
  selected,
  objectIndex,
  onSelect,
}: {
  versions: ModelFile[];
  selected: number | null;
  objectIndex: number | null;
  onSelect: (id: number, objectIndex?: number | null) => void;
}) {
  const latest = versions[0];
  const [open, setOpen] = useState(false);
  const isSelected = versions.some((v) => v.id === selected);
  // a 3MF is stored once and shown like a folder: its objects are listed beneath it
  const shown = versions.find((v) => v.id === selected) ?? latest;
  const tree = isProjectFile(shown);
  const [treeOpen, setTreeOpen] = useState(true);
  return (
    <>
      <div className={`file-item ${isSelected && objectIndex === null ? "selected" : ""}`} onClick={() => onSelect(latest.id)}>
        {latest.thumbnail_url ? <Thumb src={latest.thumbnail_url} alt="" /> : <span className="file-ext">{latest.ext.slice(1)}</span>}
        <div style={{ minWidth: 0 }}>
          <div className="strong ellipsis" title={latest.name}>
            {latest.name}
          </div>
          <div className="muted small">
            {versions.length > 1 ? (
              <button
                className="link-btn"
                aria-expanded={open}
                onClick={(e) => {
                  e.stopPropagation();
                  setOpen(!open);
                }}
              >
                v{latest.version} · {versions.length} versions <Icon name={open ? "chevron-down" : "chevron-right"} size={12} />
              </button>
            ) : (
              <>v{latest.version}</>
            )}{" "}
            · {bytes(latest.size)} · {relative(latest.source_mtime ?? latest.created_at)}
            {tree && (
              <>
                {" · "}
                <ObjectToggle open={treeOpen} count={shown.info?.objects?.length ?? 0} onToggle={() => setTreeOpen(!treeOpen)} />
              </>
            )}
          </div>
        </div>
        <a className="icon-btn" href={fileDownloadUrl(latest)} onClick={(e) => e.stopPropagation()} aria-label="Download">
          <Icon name="download" size={16} />
        </a>
      </div>
      {open && (
        <div className="version-list">
          {versions.map((v) => (
            <button key={v.id} className={v.id === selected ? "selected" : ""} onClick={() => onSelect(v.id)}>
              v{v.version} · {dateTime(v.source_mtime ?? v.created_at)} · {bytes(v.size)}
            </button>
          ))}
        </div>
      )}
      {tree && treeOpen && (
        <ObjectTree
          key={shown.id}
          file={shown}
          selected={isSelected ? objectIndex : null}
          onSelect={(index) => onSelect(shown.id, index)}
        />
      )}
    </>
  );
}

function FileInfo({ file }: { file: ModelFile }) {
  const toast = useToast();
  const [role, setRole] = useState(file.role);
  useEffect(() => setRole(file.role), [file.id, file.role]);
  const info = file.info ?? {};
  return (
    <div className="panel">
      <div className="panel-title">
        <h2 className="ellipsis">{file.name}</h2>
        <div className="row">
          <select
            className="select"
            value={role}
            aria-label="Role"
            onChange={async (e) => {
              const value = e.target.value as ModelFile["role"];
              setRole(value);
              try {
                await api.patch(`/model-files/${file.id}`, { role: value });
              } catch (err) {
                toast((err as Error).message, "error");
              }
            }}
          >
            <option value="original">Original</option>
            <option value="edited">Edited</option>
          </select>
          <a className="btn" href={fileDownloadUrl(file)}>
            <Icon name="download" size={16} /> Download
          </a>
          <ConfirmButton
            className="btn btn-danger"
            onConfirm={async () => {
              await api.del(`/model-files/${file.id}`);
              toast("File deleted", "success");
            }}
          >
            <Icon name="trash" size={16} />
          </ConfirmButton>
        </div>
      </div>
      <div className="kv">
        <div className="kv-item">
          <span className="kv-label">Version</span>
          <span className="kv-value">v{file.version}</span>
        </div>
        <div className="kv-item">
          <span className="kv-label">Size</span>
          <span className="kv-value">{bytes(file.size)}</span>
        </div>
        <div className="kv-item">
          <span className="kv-label">Added</span>
          <span className="kv-value">{dateTime(file.created_at)}</span>
        </div>
        <div className="kv-item">
          <span className="kv-label">Source</span>
          <span className="kv-value">
            {file.source === "inbox" ? `Inbox: ${file.source_path}` : file.source === "orca" ? "OrcaSlicer plugin" : "Uploaded"}
          </span>
          {file.source === "orca" && file.source_path && <span className="muted small mono ellipsis">{file.source_path}</span>}
        </div>
        {info.application && (
          <div className="kv-item">
            <span className="kv-label">Saved by</span>
            <span className="kv-value">{info.application}</span>
          </div>
        )}
        {info.plates ? (
          <div className="kv-item">
            <span className="kv-label">Plates</span>
            <span className="kv-value">{info.plates}</span>
          </div>
        ) : null}
        {info.setting_count ? (
          <div className="kv-item">
            <span className="kv-label">Project settings</span>
            <span className="kv-value">{info.setting_count} values</span>
          </div>
        ) : null}
      </div>
      {!isProjectFile(file) && info.objects && info.objects.length > 0 && (
        <div className="row" style={{ marginTop: 14 }}>
          {info.objects.map((o) => (
            <span key={o} className="chip">
              {o}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

function EditProjectModal({ project, onClose, onSaved }: { project: ProjectDetail; onClose: () => void; onSaved: (p: ProjectDetail) => void }) {
  const toast = useToast();
  const [name, setName] = useState(project.name);
  const [description, setDescription] = useState(project.description ?? "");
  const [sourceUrl, setSourceUrl] = useState(project.source_url ?? "");
  return (
    <Modal
      title="Edit project"
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button
            className="btn btn-primary"
            disabled={!name.trim()}
            onClick={async () => {
              try {
                onSaved(await api.patch<ProjectDetail>(`/projects/${project.id}`, { name, description: description || null, source_url: sourceUrl || null }));
                onClose();
              } catch (err) {
                toast((err as Error).message, "error");
              }
            }}
          >
            Save
          </button>
        </>
      }
    >
      <label className="field">
        <span>Name</span>
        <input className="input" value={name} onChange={(e) => setName(e.target.value)} />
      </label>
      <label className="field">
        <span>Source link</span>
        <input className="input" value={sourceUrl} onChange={(e) => setSourceUrl(e.target.value)} placeholder="https://" />
      </label>
      <label className="field">
        <span>Description</span>
        <textarea className="textarea" value={description} onChange={(e) => setDescription(e.target.value)} />
      </label>
    </Modal>
  );
}

function MergeModal({ project, onClose, onMerged }: { project: ProjectDetail; onClose: () => void; onMerged: (target: number) => void }) {
  const toast = useToast();
  const projects = useApi<ProjectBrief[]>("/projects");
  const [target, setTarget] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const options = (projects.data ?? []).filter((p) => p.id !== project.id);
  return (
    <Modal
      title={`Merge “${project.name}”`}
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button
            className="btn btn-primary"
            disabled={!target || busy}
            onClick={async () => {
              setBusy(true);
              try {
                await api.post(`/projects/${project.id}/merge`, { into: target });
                toast("Projects merged", "success");
                onMerged(target!);
              } catch (err) {
                toast((err as Error).message, "error");
                setBusy(false);
              }
            }}
          >
            Merge
          </button>
        </>
      }
    >
      <p className="muted" style={{ margin: 0 }}>
        Moves all {project.job_count} print{project.job_count === 1 ? "" : "s"} and {project.file_count} file{project.file_count === 1 ? "" : "s"} into
        another project and removes this one. Future prints that would have matched “{project.name}” go to the merged project.
      </p>
      <label className="field">
        <span>Merge into</span>
        <select className="select" value={target ?? ""} onChange={(e) => setTarget(e.target.value ? Number(e.target.value) : null)}>
          <option value="">Choose a project…</option>
          {options.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name} ({p.job_count} prints)
            </option>
          ))}
        </select>
      </label>
    </Modal>
  );
}
