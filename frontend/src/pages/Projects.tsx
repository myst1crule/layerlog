import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, type ProjectBrief, type SystemInfo } from "../api";
import { Icon } from "../components/Icon";
import { PartsMeter } from "../components/Parts";
import { Empty, ErrorBox, Loading, Modal, Thumb, useToast } from "../components/ui";
import { relative } from "../format";
import { useApi, useDebounced, useDocumentTitle } from "../hooks";
import { useLive } from "../live";

export default function ProjectsPage() {
  useDocumentTitle("Projects");
  const live = useLive();
  const [search, setSearch] = useState("");
  const q = useDebounced(search);
  const projects = useApi<ProjectBrief[]>(`/projects${q ? `?q=${encodeURIComponent(q)}` : ""}`, [live.projectsVersion]);
  const system = useApi<SystemInfo>("/system");
  const [creating, setCreating] = useState(false);

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Projects</h1>
          <div className="subtitle">Everything you print, grouped by model — with every revision, the original files and your edited projects.</div>
        </div>
        <div className="row">
          <div className="search">
            <Icon name="search" size={16} />
            <input className="input" placeholder="Search projects…" value={search} onChange={(e) => setSearch(e.target.value)} />
          </div>
          <button className="btn btn-primary" onClick={() => setCreating(true)}>
            <Icon name="plus" size={16} /> New project
          </button>
        </div>
      </div>

      {system.data && (
        <div className="notice">
          <Icon name="inbox" />
          {system.data.inbox.enabled ? (
            <span>
              Watching <span className="code">{system.data.inbox.path}</span> — save OrcaSlicer projects (3MF) and downloaded models there and they're filed
              automatically. Put files in a sub-folder per project; files under <span className="code">originals/</span> are marked as originals.
            </span>
          ) : (
            <span>
              Tip: mount your OrcaSlicer projects folder into the container and set <span className="code">LAYERLOG_INBOX_DIR</span> to have 3MF projects
              and model files filed and linked to prints automatically.
            </span>
          )}
        </div>
      )}

      {projects.error && <ErrorBox message={projects.error} onRetry={projects.reload} />}
      {!projects.data ? (
        <Loading />
      ) : projects.data.length === 0 ? (
        <Empty icon="projects" title={q ? "No matching projects" : "No projects yet"}>
          Create a project and upload the original STL/3MF plus your edited project file, or let the inbox folder do it for you.
        </Empty>
      ) : (
        <div className="card-grid">
          {projects.data.map((p) => (
            <Link key={p.id} to={`/projects/${p.id}`} className="project-card card-link">
              <Thumb src={p.thumbnail_url} alt={p.name} fallback="projects" />
              <div className="project-card-body">
                <div className="row" style={{ gap: 6, flexWrap: "nowrap" }}>
                  <span className="strong ellipsis">{p.name}</span>
                  {p.auto_created && <span className="source-pill" title="Created automatically from print names">auto</span>}
                </div>
                <div className="row small muted" style={{ gap: 12 }}>
                  <span title="Original files">
                    <Icon name="file" size={13} /> {p.original_count}
                  </span>
                  <span title="Edited files">
                    <Icon name="edit" size={13} /> {p.edited_count}
                  </span>
                  <span title="Prints">
                    <Icon name="layers" size={13} /> {p.job_count}
                  </span>
                  <span title="Revisions (distinct slices)">
                    <Icon name="history" size={13} /> {p.revision_count}
                  </span>
                  <span className="grow" />
                  <span>{p.last_printed ? `printed ${relative(p.last_printed)}` : "never printed"}</span>
                </div>
                {p.parts_total ? <PartsMeter done={p.parts_done ?? 0} total={p.parts_total} /> : null}
              </div>
            </Link>
          ))}
        </div>
      )}
      {creating && <CreateProjectModal onClose={() => setCreating(false)} />}
    </div>
  );
}

function CreateProjectModal({ onClose }: { onClose: () => void }) {
  const toast = useToast();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [sourceUrl, setSourceUrl] = useState("");
  const create = async () => {
    try {
      const project = await api.post<ProjectBrief>("/projects", { name, description: description || null, source_url: sourceUrl || null });
      navigate(`/projects/${project.id}`);
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };
  return (
    <Modal
      title="New project"
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" disabled={!name.trim()} onClick={create}>
            Create
          </button>
        </>
      }
    >
      <label className="field">
        <span>Name</span>
        <input className="input" autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Voron cable chain" />
      </label>
      <label className="field">
        <span>
          Source link <span className="field-hint">Where the original model came from (Printables, MakerWorld, Thingiverse…)</span>
        </span>
        <input className="input" value={sourceUrl} onChange={(e) => setSourceUrl(e.target.value)} placeholder="https://" />
      </label>
      <label className="field">
        <span>Description</span>
        <textarea className="textarea" value={description} onChange={(e) => setDescription(e.target.value)} />
      </label>
    </Modal>
  );
}
