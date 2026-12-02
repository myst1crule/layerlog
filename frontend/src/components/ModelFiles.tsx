import { useState } from "react";
import { Link } from "react-router-dom";
import type { ModelFile, ModelObject, ProjectDetail } from "../api";
import { basename, bytes, relative } from "../format";
import { useApi } from "../hooks";
import { Icon } from "./Icon";
import { ModelViewer } from "./ModelViewer";
import { Modal, Thumb } from "./ui";

export const objectStlUrl = (fileId: number, index: number, download = false) =>
  `/api/model-files/${fileId}/objects/${index}/stl${download ? "?download=1" : ""}`;

export const fileDownloadUrl = (f: { url: string; name: string }) => `${f.url}?download=1&name=${encodeURIComponent(basename(f.name))}`;

export const isProjectFile = (f: { ext: string }) => f.ext === ".3mf";

function dims(size: [number, number, number]) {
  return size.map((v) => (v >= 100 ? Math.round(v) : Math.round(v * 10) / 10)).join(" × ") + " mm";
}

/** "x_carriage.stl_id_1_copy_0" (G-code object label) -> "x_carriage.stl" */
export const plateObjectName = (label: string) => label.replace(/_id_\d+_copy_\d+$/, "");

/** Objects inside a 3MF, listed under it like files in a folder. The 3MF is the only stored
 * copy: each object's STL is generated from it when you preview or download it.
 * `marked`: object names that were on a particular print's plate (listed first, flagged). */
export function ObjectTree({
  file,
  selected = null,
  onSelect,
  marked,
  limit,
}: {
  file: ModelFile;
  selected?: number | null;
  onSelect?: (index: number, object: ModelObject) => void;
  marked?: string[];
  limit?: number;
}) {
  const { data, error, loading } = useApi<ModelObject[]>(`/model-files/${file.id}/objects`, [file.id]);
  const [showAll, setShowAll] = useState(false);
  if (error) return <div className="object-tree-note">Couldn't read the objects in this file: {error}</div>;
  if (!data) return <div className="object-tree-note">{loading ? "Reading objects…" : null}</div>;
  if (data.length === 0) return <div className="object-tree-note">No printable objects in this file.</div>;
  const onPlate = new Set((marked ?? []).map((n) => n.toLowerCase()));
  const isMarked = (o: ModelObject) => onPlate.has(o.name.toLowerCase());
  const marking = data.some(isMarked);
  const list = marking ? [...data.filter(isMarked), ...data.filter((o) => !isMarked(o))] : data;
  const visible = limit && !showAll ? list.slice(0, limit) : list;
  return (
    <ul className="object-tree" aria-label={`Objects in ${file.name}`}>
      {visible.map((o) => (
        <li key={o.index} className={[selected === o.index && "selected", marking && !isMarked(o) && "dim"].filter(Boolean).join(" ")}>
          <button
            type="button"
            className="object-main"
            onClick={() => onSelect?.(o.index, o)}
            disabled={!onSelect}
            title={onSelect ? `Show ${o.name} in 3D` : o.name}
          >
            <Icon name="cube" size={14} className="faint" />
            <span className="ellipsis">{o.name}</span>
            {o.instances > 1 && <span className="object-count">×{o.instances}</span>}
            {marking && isMarked(o) && <span className="object-flag">on this plate</span>}
            <span className="object-size">{dims(o.size)}</span>
          </button>
          <a className="icon-btn icon-btn-sm" href={objectStlUrl(file.id, o.index, true)} aria-label={`Download ${o.name} as STL`} title="Download as STL">
            <Icon name="download" size={14} />
          </a>
        </li>
      ))}
      {visible.length < list.length && (
        <li>
          <button type="button" className="object-main muted" onClick={() => setShowAll(true)}>
            <Icon name="chevron-down" size={14} /> Show all {list.length} objects
          </button>
        </li>
      )}
    </ul>
  );
}

/** Compact list of a model's files (newest version of each), 3MFs expandable to their objects. */
export function ModelFilesPanel({ projectId, deps = [] }: { projectId: number; deps?: unknown[] }) {
  const project = useApi<ProjectDetail>(`/projects/${projectId}`, [projectId, ...deps]);
  const [preview, setPreview] = useState<{ file: ModelFile; index: number | null; name?: string } | null>(null);
  const files = project.data?.files ?? [];
  const [originalsOpen, setOriginalsOpen] = useState(false);
  const latest = files.filter((f, i, all) => all.findIndex((g) => g.name === f.name && g.role === f.role) === i);
  const edited = latest.filter((f) => f.role === "edited");
  const originals = latest.filter((f) => f.role !== "edited");
  if (!latest.length) return null;
  return (
    <div className="panel model-files-panel">
      <div className="panel-title">
        <h2>Files</h2>
        <Link className="btn btn-sm btn-ghost" to={`/projects/${projectId}`}>
          All versions <Icon name="chevron-right" size={14} />
        </Link>
      </div>
      {edited.map((f) => (
        <FileTreeRow key={f.id} file={f} onPreview={(index, name) => setPreview({ file: f, index, name })} />
      ))}
      {originals.length > 0 && originals.length <= 3 &&
        originals.map((f) => <FileTreeRow key={f.id} file={f} onPreview={(index, name) => setPreview({ file: f, index, name })} />)}
      {originals.length > 3 && (
        <>
          <button type="button" className="file-item folder-row" aria-expanded={originalsOpen} onClick={() => setOriginalsOpen(!originalsOpen)}>
            <span className="file-ext">
              <Icon name="folder" size={18} />
            </span>
            <span style={{ minWidth: 0 }}>
              <span className="strong">Originals</span>
              <span className="muted small" style={{ display: "block" }}>
                {originals.length} files, as downloaded or designed
              </span>
            </span>
            <Icon name={originalsOpen ? "chevron-down" : "chevron-right"} size={16} className="faint" />
          </button>
          {originalsOpen && (
            <div className="folder-children">
              {originals.map((f) => (
                <FileTreeRow key={f.id} file={f} onPreview={(index, name) => setPreview({ file: f, index, name })} />
              ))}
            </div>
          )}
        </>
      )}
      {preview && (
        <Modal title={preview.name ? `${preview.file.name} › ${preview.name}` : preview.file.name} onClose={() => setPreview(null)} wide>
          <ModelViewer
            url={preview.index === null ? `/api/model-files/${preview.file.id}/preview` : objectStlUrl(preview.file.id, preview.index)}
            format={preview.file.ext === ".obj" ? "obj" : "stl"}
          />
        </Modal>
      )}
    </div>
  );
}

function FileTreeRow({ file, onPreview }: { file: ModelFile; onPreview: (index: number | null, name?: string) => void }) {
  const tree = isProjectFile(file);
  const [open, setOpen] = useState(tree);
  const count = file.info?.objects?.length ?? 0;
  return (
    <div className="file-tree-row">
      <div className="file-item" onClick={() => file.previewable && onPreview(null)} style={{ cursor: file.previewable ? "pointer" : "default" }}>
        {file.thumbnail_url ? <Thumb src={file.thumbnail_url} alt="" /> : <span className="file-ext">{file.ext.slice(1)}</span>}
        <div style={{ minWidth: 0 }}>
          <div className="strong ellipsis" title={file.name}>
            {file.name}
          </div>
          <div className="muted small">
            {file.role === "edited" ? "Edited" : "Original"} · v{file.version} · {bytes(file.size)} · {relative(file.source_mtime ?? file.created_at)}
            {tree && (
              <>
                {" · "}
                <ObjectToggle open={open} count={count} onToggle={() => setOpen(!open)} />
              </>
            )}
          </div>
        </div>
        <a className="icon-btn" href={fileDownloadUrl(file)} onClick={(e) => e.stopPropagation()} aria-label={`Download ${file.name}`}>
          <Icon name="download" size={16} />
        </a>
      </div>
      {tree && open && <ObjectTree file={file} limit={8} onSelect={(i, o) => onPreview(i, o.name)} />}
    </div>
  );
}

export function ObjectToggle({ open, count, onToggle }: { open: boolean; count: number; onToggle: () => void }) {
  return (
    <button
      type="button"
      className="link-btn"
      aria-expanded={open}
      onClick={(e) => {
        e.stopPropagation();
        onToggle();
      }}
    >
      {count ? `${count} object${count === 1 ? "" : "s"}` : "objects"} <Icon name={open ? "chevron-down" : "chevron-right"} size={12} />
    </button>
  );
}
