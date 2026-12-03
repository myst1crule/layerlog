import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent, type KeyboardEvent, type MouseEvent, type ReactNode } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api, type Category, type CategoryList, type Folder, type JobBrief, type LibraryListing, type OrganizeStatus, type ProjectBrief, type TagInfo } from "../api";
import { CategorySelect, categoryPath, descendants } from "../components/CategorySelect";
import { Icon } from "../components/Icon";
import { ModelFilesPanel } from "../components/ModelFiles";
import { PartsPanel } from "../components/Parts";
import { SuggestionsPanel } from "../components/Suggestions";
import { jobDuration } from "../components/JobCard";
import { PartsMeter } from "../components/Parts";
import { ConfirmButton, Empty, ErrorBox, FilamentDots, Loading, Modal, ResultBadge, Stars, TagInput, Thumb, useToast } from "../components/ui";
import { date, grams, relative } from "../format";
import { HideToggles } from "../components/HideToggles";
import { useApi, useDebounced, useDocumentTitle, useHiddenResults, useLocalStorage } from "../hooks";
import { useLive } from "../live";

type Item =
  | { kind: "folder"; key: string; folder: Folder }
  | { kind: "model"; key: string; model: ProjectBrief }
  | { kind: "print"; key: string; print: JobBrief };

interface DropHandlers {
  onDragOver: (e: DragEvent) => void;
  onDragLeave: () => void;
  onDrop: (e: DragEvent) => void;
}

interface Payload {
  categories: number[];
  projects: number[];
  jobs: number[];
}

const DRAG_TYPE = "application/x-layerlog-items";
const COLORS = ["#f97316", "#eab308", "#22c55e", "#14b8a6", "#3b82f6", "#8b5cf6", "#ec4899", "#94a3b8"];
const SUGGESTED = ["Functional", "Calibration", "Printer parts", "Household", "Toys & gifts", "Decor", "Tools", "Prototypes"];
const coarsePointer = typeof window !== "undefined" && window.matchMedia?.("(pointer: coarse)").matches;

function payloadOf(items: Item[]): Payload {
  return {
    categories: items.flatMap((i) => (i.kind === "folder" && i.folder.id !== null ? [i.folder.id] : [])),
    projects: items.flatMap((i) => (i.kind === "model" ? [i.model.id] : [])),
    jobs: items.flatMap((i) => (i.kind === "print" ? [i.print.id] : [])),
  };
}

function itemName(item: Item): string {
  return item.kind === "folder" ? item.folder.name : item.kind === "model" ? item.model.name : item.print.title;
}

// -- page ------------------------------------------------------------------------------------------

export default function LibraryPage() {
  const live = useLive();
  const toast = useToast();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const [view, setView] = useLocalStorage<"grid" | "list">("layerlog.library.view", "grid");
  const [mode, setMode] = useLocalStorage<"models" | "prints">("layerlog.library.mode", "models");
  const [sort, setSort] = useLocalStorage<string>("layerlog.library.sort", "recent");
  const [search, setSearch] = useState(params.get("q") ?? "");
  const q = useDebounced(search, 300);
  const [limit, setLimit] = useState(300);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [focus, setFocus] = useState<number | null>(null);
  const [anchor, setAnchor] = useState<number | null>(null);
  const [dropKey, setDropKey] = useState<string | null>(null);
  const [modal, setModal] = useState<
    | { type: "new-category"; parent: number | null }
    | { type: "edit-category"; category: Category }
    | { type: "move"; items: Item[] }
    | { type: "tags"; items: Item[] }
    | { type: "tag"; tag: TagInfo }
    | { type: "combine"; items: Item[] }
    | null
  >(null);
  const gridRef = useRef<HTMLDivElement>(null);

  const categories = useApi<CategoryList>("/categories", [live.libraryVersion]);
  const tags = useApi<TagInfo[]>("/tags", [live.libraryVersion]);
  const cats = categories.data?.categories ?? [];

  const location = {
    category: params.get("c"),
    model: params.get("m"),
    tag: params.get("t"),
    all: params.get("all") === "1",
  };
  useEffect(() => {
    // typing a search replaces the current location; clearing it goes back to the library root
    const next = new URLSearchParams(params);
    if (q) {
      if (next.get("q") === q) return;
      ["c", "m", "t", "all"].forEach((k) => next.delete(k));
      next.set("q", q);
    } else if (next.has("q")) {
      next.delete("q");
    } else return;
    setParams(next, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [q]);

  const [hidden, setHidden, hide] = useHiddenResults();
  const query = new URLSearchParams({ mode: location.all && mode === "models" ? "prints" : mode, sort, limit: String(limit) });
  if (hide) query.set("hide", hide);
  if (location.model) query.set("model", location.model);
  else if (location.tag) query.set("tag", location.tag);
  else if (params.get("q")) query.set("q", params.get("q")!);
  else if (location.all) query.set("view", "all");
  else if (location.category) query.set("category", location.category);
  const listing = useApi<LibraryListing>(`/library?${query}`, [live.libraryVersion]);
  const data = listing.data;

  const items: Item[] = useMemo(() => {
    if (!data) return [];
    return [
      ...data.folders.map((f): Item => ({ kind: "folder", key: `f:${f.id ?? "none"}`, folder: f })),
      ...data.models.map((m): Item => ({ kind: "model", key: `m:${m.id}`, model: m })),
      ...data.prints.map((p): Item => ({ kind: "print", key: `p:${p.id}`, print: p })),
    ];
  }, [data]);

  // reset selection when the location changes
  const locationKey = params.toString();
  useEffect(() => {
    setSelected(new Set());
    setFocus(null);
    setAnchor(null);
    setLimit(300);
  }, [locationKey]);

  const title = !data
    ? "Library"
    : data.location.type === "model"
      ? data.location.model!.name
      : data.location.type === "category"
        ? data.location.category!.name
        : data.location.type === "uncategorized"
          ? "Uncategorized"
          : data.location.type === "tag"
            ? `#${data.location.tag}`
            : data.location.type === "search"
              ? `Search: “${data.location.q}”`
              : data.location.type === "all"
                ? "All prints"
                : "Library";
  useDocumentTitle(title);

  const go = useCallback(
    (next: Record<string, string>) => {
      setSearch("");
      setParams(new URLSearchParams(next));
    },
    [setParams],
  );
  const open = (item: Item) => {
    if (item.kind === "folder") go(item.folder.virtual ? { c: "uncategorized" } : { c: String(item.folder.id) });
    else if (item.kind === "model") go({ m: String(item.model.id) });
    else navigate(`/jobs/${item.print.id}`);
  };
  const goUp = () => {
    if (!data) return;
    const loc = data.location;
    if (loc.type === "model") {
      const parent = loc.model!.category_id;
      go(parent ? { c: String(parent) } : { c: "uncategorized" });
    } else if (loc.type === "category" && loc.category!.parent_id) go({ c: String(loc.category!.parent_id) });
    else go({});
  };

  // -- selection ----------------------------------------------------------------------------------
  const selectedItems = items.filter((i) => selected.has(i.key));
  const single = selectedItems.length === 1 ? selectedItems[0] : focus !== null && selected.size === 0 ? items[focus] : null;

  const clickItem = (e: MouseEvent, index: number) => {
    const item = items[index];
    if (coarsePointer && selected.size === 0) return open(item);
    const next = new Set(e.metaKey || e.ctrlKey || coarsePointer ? selected : []);
    if (e.shiftKey && anchor !== null) {
      const [a, b] = [Math.min(anchor, index), Math.max(anchor, index)];
      for (let i = a; i <= b; i++) next.add(items[i].key);
    } else if ((e.metaKey || e.ctrlKey || coarsePointer) && next.has(item.key)) {
      next.delete(item.key);
    } else {
      next.add(item.key);
      setAnchor(index);
    }
    setSelected(next);
    setFocus(index);
  };
  const toggleItem = (index: number) => {
    const next = new Set(selected);
    const key = items[index].key;
    if (next.has(key)) next.delete(key);
    else next.add(key);
    setSelected(next);
    setAnchor(index);
    setFocus(index);
  };

  const columns = () => {
    if (view === "list" || !gridRef.current) return 1;
    return getComputedStyle(gridRef.current).gridTemplateColumns.split(" ").length || 1;
  };
  const onKeyDown = (e: KeyboardEvent) => {
    if ((e.target as HTMLElement).closest("input, textarea, select")) return;
    const count = items.length;
    const move = (delta: number) => {
      e.preventDefault();
      if (!count) return;
      const next = focus === null ? 0 : Math.max(0, Math.min(count - 1, focus + delta));
      setFocus(next);
      setAnchor(next);
      setSelected(new Set([items[next].key]));
      document.querySelector(`[data-index="${next}"]`)?.scrollIntoView({ block: "nearest" });
    };
    if (e.key === "ArrowRight") move(1);
    else if (e.key === "ArrowLeft") move(-1);
    else if (e.key === "ArrowDown") move(columns());
    else if (e.key === "ArrowUp") move(-columns());
    else if (e.key === "Enter" && focus !== null) open(items[focus]);
    else if (e.key === "Backspace") {
      e.preventDefault();
      goUp();
    } else if (e.key === "Escape") setSelected(new Set());
    else if (e.key.toLowerCase() === "a" && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      setSelected(new Set(items.map((i) => i.key)));
    }
  };

  // -- drag & drop ------------------------------------------------------------------------------------
  const dragStart = (e: DragEvent, item: Item) => {
    const dragged = selected.has(item.key) ? selectedItems : [item];
    e.dataTransfer.setData(DRAG_TYPE, JSON.stringify(payloadOf(dragged)));
    e.dataTransfer.setData("text/plain", dragged.map(itemName).join(", "));
    e.dataTransfer.effectAllowed = "move";
  };
  const moveTo = async (payload: Payload, target: number | null, label: string) => {
    const blocked = new Set<number>();
    payload.categories.forEach((id) => descendants(cats, id).forEach((d) => blocked.add(d)));
    if (target !== null && blocked.has(target)) {
      toast("A folder can't be moved inside itself", "error");
      return;
    }
    try {
      for (const id of payload.categories) await api.patch(`/categories/${id}`, { parent_id: target });
      if (payload.projects.length || payload.jobs.length) {
        await api.post("/library/move", { projects: payload.projects, jobs: payload.jobs, category_id: target });
      }
      const n = payload.categories.length + payload.projects.length + payload.jobs.length;
      toast(`Moved ${n} item${n === 1 ? "" : "s"} to ${label}`, "success");
      setSelected(new Set());
      categories.reload();
      listing.reload();
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };
  const dropProps = (key: string, target: number | null, label: string): DropHandlers => ({
    onDragOver: (e: DragEvent) => {
      if (!e.dataTransfer.types.includes(DRAG_TYPE)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "move";
      if (dropKey !== key) setDropKey(key);
    },
    onDragLeave: () => setDropKey((k) => (k === key ? null : k)),
    onDrop: (e: DragEvent) => {
      e.preventDefault();
      setDropKey(null);
      const raw = e.dataTransfer.getData(DRAG_TYPE);
      if (raw) moveTo(JSON.parse(raw) as Payload, target, label);
    },
  });

  // -- render -----------------------------------------------------------------------------------------
  const loc = data?.location;
  const currentCategory = loc?.type === "category" ? loc.category! : null;
  const flatView = loc && ["tag", "search", "all"].includes(loc.type);
  const showModeToggle = loc && loc.type !== "model" && loc.type !== "root";

  return (
    <div className="library">
      <aside className="library-tree" aria-label="Folders">
        <LibraryTree
          categories={cats}
          uncategorized={categories.data?.uncategorized}
          tags={tags.data ?? []}
          location={{ ...location, q: params.get("q") }}
          go={go}
          dropKey={dropKey}
          dropProps={dropProps}
          onNew={() => setModal({ type: "new-category", parent: null })}
          onTag={(tag) => setModal({ type: "tag", tag })}
        />
      </aside>

      <section className="library-main" onKeyDown={onKeyDown} tabIndex={0} aria-label="Folder contents">
        <div className="library-head">
          <nav className="crumbs" aria-label="Location">
            <button className={`crumb ${dropKey === "crumb-root" ? "drop" : ""}`} onClick={() => go({})} {...dropProps("crumb-root", null, "Library")}>
              <Icon name="folder" size={15} /> Library
            </button>
            {data?.path.map((c) => (
              <span key={c.id} className="crumb-wrap">
                <Icon name="chevron-right" size={13} />
                <button className={`crumb ${dropKey === `crumb-${c.id}` ? "drop" : ""}`} onClick={() => go({ c: String(c.id) })} {...dropProps(`crumb-${c.id}`, c.id, c.name)}>
                  {c.name}
                </button>
              </span>
            ))}
            {loc && loc.type !== "root" && loc.type !== "category" && (
              <span className="crumb-wrap">
                <Icon name="chevron-right" size={13} />
                <span className="crumb current">{title}</span>
              </span>
            )}
          </nav>
          <div className="library-title">
            <div className="row" style={{ gap: 10 }}>
              {loc && loc.type !== "root" && (
                <button className="icon-btn" onClick={goUp} aria-label="Up one level" title="Up one level (Backspace)">
                  <Icon name="chevron-left" />
                </button>
              )}
              <h1>{title}</h1>
              {currentCategory?.color && <span className="swatch" style={{ width: 12, height: 12, background: currentCategory.color }} />}
            </div>
            <div className="row">
              {(loc?.type === "root" || currentCategory) && (
                <button className="btn btn-sm" onClick={() => setModal({ type: "new-category", parent: currentCategory?.id ?? null })}>
                  <Icon name="plus" size={14} /> {currentCategory ? "Sub-folder" : "New folder"}
                </button>
              )}
              {currentCategory && (
                <>
                  <button className="btn btn-sm" onClick={() => setModal({ type: "edit-category", category: currentCategory })}>
                    <Icon name="edit" size={14} /> Rename / move
                  </button>
                  <ConfirmButton
                    className="btn btn-sm btn-danger"
                    confirmLabel="Delete folder? Contents move up"
                    onConfirm={async () => {
                      await api.del(`/categories/${currentCategory.id}`);
                      toast(`Deleted “${currentCategory.name}”. Its contents moved up a level.`, "success");
                      go(currentCategory.parent_id ? { c: String(currentCategory.parent_id) } : {});
                    }}
                  >
                    <Icon name="trash" size={14} />
                  </ConfirmButton>
                </>
              )}
              {loc?.type === "model" && (
                <Link className="btn btn-sm" to={`/projects/${loc.model!.id}`}>
                  <Icon name="projects" size={14} /> Project page
                </Link>
              )}
            </div>
          </div>
        </div>

        <div className="filters">
          <div className="search">
            <Icon name="search" size={16} />
            <input className="input" placeholder="Search models and prints…" value={search} onChange={(e) => setSearch(e.target.value)} />
          </div>
          {showModeToggle && (
            <div className="segmented" role="group" aria-label="Show">
              <button className={mode === "models" && !location.all ? "active" : ""} disabled={location.all} onClick={() => setMode("models")} title="Models open like folders">
                <Icon name="projects" size={14} /> Models
              </button>
              <button className={mode === "prints" || location.all ? "active" : ""} onClick={() => setMode("prints")}>
                <Icon name="layers" size={14} /> Prints
              </button>
            </div>
          )}
          <HideToggles hidden={hidden} onChange={setHidden} />
          <span className="grow" />
          <select className="select" value={sort} onChange={(e) => setSort(e.target.value)} aria-label="Sort">
            <option value="recent">Recently printed</option>
            <option value="oldest">Oldest first</option>
            <option value="name">Name</option>
            <option value="count">Most printed</option>
          </select>
          <div className="segmented" role="group" aria-label="View">
            <button className={view === "grid" ? "active" : ""} onClick={() => setView("grid")} aria-label="Icons">
              <Icon name="grid" size={15} />
            </button>
            <button className={view === "list" ? "active" : ""} onClick={() => setView("list")} aria-label="List">
              <Icon name="list" size={15} />
            </button>
          </div>
        </div>

        {selectedItems.length > 0 && (
          <div className="selection-bar">
            <strong>{selectedItems.length} selected</strong>
            <button className="btn btn-sm" onClick={() => setModal({ type: "move", items: selectedItems })}>
              <Icon name="folder" size={14} /> Move to…
            </button>
            {selectedItems.some((i) => i.kind !== "folder") && (
              <button className="btn btn-sm" onClick={() => setModal({ type: "tags", items: selectedItems.filter((i) => i.kind !== "folder") })}>
                <Icon name="tag" size={14} /> Tags…
              </button>
            )}
            {selectedItems.some((i) => i.kind !== "folder") && (
              <button
                className="btn btn-sm"
                title="Link these as parts of one project, with a checklist of everything to print"
                onClick={() => setModal({ type: "combine", items: selectedItems.filter((i) => i.kind !== "folder") })}
              >
                <Icon name="layers" size={14} /> Combine…
              </button>
            )}
            <button className="btn btn-sm btn-ghost" onClick={() => setSelected(new Set())}>
              Clear
            </button>
          </div>
        )}

        {listing.error && <ErrorBox message={listing.error} onRetry={listing.reload} />}
        {loc?.type === "model" && <PartsPanel projectId={loc.model!.id} hideEmpty />}
        {loc?.type === "model" && <ModelFilesPanel projectId={loc.model!.id} deps={[live.projectsVersion]} />}
        {loc?.type === "uncategorized" && <SuggestionsPanel categories={categories.data?.categories ?? []} />}
        {loc?.type === "category" && <SuggestionsPanel categories={categories.data?.categories ?? []} folderId={loc.category!.id} />}
        {loc?.type === "root" && <SuggestionBanner onOpen={go} />}
        {!data ? (
          <Loading />
        ) : items.length === 0 ? (
          <EmptyFolder location={data.location.type} onSuggest={async (name) => {
            await api.post("/categories", { name, parent_id: currentCategory?.id ?? null });
            categories.reload();
            listing.reload();
          }} />
        ) : view === "grid" ? (
          <div className="library-grid" ref={gridRef} role="listbox" aria-multiselectable>
            {items.map((item, index) => (
              <Tile
                key={item.key}
                item={item}
                index={index}
                selected={selected.has(item.key)}
                focused={focus === index}
                dropping={dropKey === item.key}
                showCategory={!!flatView}
                categories={cats}
                onClick={clickItem}
                onToggle={toggleItem}
                onOpen={() => open(item)}
                onDragStart={dragStart}
                dropProps={item.kind === "folder" ? dropProps(item.key, item.folder.id, item.folder.name) : undefined}
              />
            ))}
          </div>
        ) : (
          <div className="panel panel-flush table-wrap">
            <table className="table library-table">
              <thead>
                <tr>
                  <th style={{ width: 36 }} />
                  <th style={{ width: 48 }} />
                  <th className="col-name">Name</th>
                  <th>Status</th>
                  <th>Date</th>
                  <th className="col-details">Details</th>
                  {flatView && <th className="col-folder">Folder</th>}
                </tr>
              </thead>
              <tbody>
                {items.map((item, index) => (
                  <Row
                    key={item.key}
                    item={item}
                    index={index}
                    selected={selected.has(item.key)}
                    focused={focus === index}
                    dropping={dropKey === item.key}
                    showCategory={!!flatView}
                    categories={cats}
                    onClick={clickItem}
                    onToggle={toggleItem}
                    onOpen={() => open(item)}
                    onDragStart={dragStart}
                    dropProps={item.kind === "folder" ? dropProps(item.key, item.folder.id, item.folder.name) : undefined}
                  />
                ))}
              </tbody>
            </table>
          </div>
        )}
        {data && data.prints.length < data.total_prints && (
          <div className="load-more">
            <button className="btn" onClick={() => setLimit(limit + 300)}>
              Show more ({data.total_prints - data.prints.length} more prints)
            </button>
          </div>
        )}
      </section>

      <aside className="library-preview" aria-label="Details">
        <Preview
          item={single}
          categories={cats}
          location={data}
          onOpen={open}
          onMove={(item) => setModal({ type: "move", items: [item] })}
          onTags={(item) => setModal({ type: "tags", items: [item] })}
          onEditCategory={(category) => setModal({ type: "edit-category", category })}
        />
      </aside>

      {modal?.type === "new-category" && (
        <CategoryModal categories={cats} parent={modal.parent} onClose={() => setModal(null)} onSaved={() => (categories.reload(), listing.reload())} />
      )}
      {modal?.type === "edit-category" && (
        <CategoryModal categories={cats} category={modal.category} parent={modal.category.parent_id} onClose={() => setModal(null)} onSaved={() => (categories.reload(), listing.reload())} />
      )}
      {modal?.type === "combine" && (
        <CombineModal
          categories={cats}
          items={modal.items}
          folder={loc?.type === "category" ? loc.category!.id : null}
          onClose={() => setModal(null)}
          onDone={(projectId) => {
            setModal(null);
            setSelected(new Set());
            go({ m: String(projectId) });
          }}
        />
      )}
      {modal?.type === "move" && (
        <MoveModal
          categories={cats}
          items={modal.items}
          onClose={() => setModal(null)}
          onMove={async (target) => {
            const label = target === null ? "Uncategorized" : categoryPath(cats, target);
            await moveTo(payloadOf(modal.items), target, label);
            setModal(null);
          }}
        />
      )}
      {modal?.type === "tags" && (
        <TagsModal
          items={modal.items}
          allTags={tags.data ?? []}
          onClose={() => setModal(null)}
          onSaved={() => {
            tags.reload();
            listing.reload();
          }}
        />
      )}
      {modal?.type === "tag" && <TagModal tag={modal.tag} onClose={() => setModal(null)} onDone={(next) => (tags.reload(), next ? go({ t: next }) : go({}))} />}
    </div>
  );
}

// -- folder tree ----------------------------------------------------------------------------------------

function LibraryTree({
  categories,
  uncategorized,
  tags,
  location,
  go,
  dropKey,
  dropProps,
  onNew,
  onTag,
}: {
  categories: Category[];
  uncategorized?: { model_count: number; print_count: number };
  tags: TagInfo[];
  location: { category: string | null; model: string | null; tag: string | null; all: boolean; q: string | null };
  go: (p: Record<string, string>) => void;
  dropKey: string | null;
  dropProps: (key: string, target: number | null, label: string) => DropHandlers;
  onNew: () => void;
  onTag: (tag: TagInfo) => void;
}) {
  const [collapsed, setCollapsed] = useLocalStorage<number[]>("layerlog.library.collapsed", []);
  const [open, setOpen] = useState(false);
  const children = useMemo(() => {
    const map = new Map<number | null, Category[]>();
    for (const c of categories) map.set(c.parent_id, [...(map.get(c.parent_id) ?? []), c]);
    return map;
  }, [categories]);
  const atRoot = !location.category && !location.model && !location.tag && !location.all && !location.q;

  const node = (c: Category, depth: number): ReactNode => {
    const kids = children.get(c.id) ?? [];
    const isCollapsed = collapsed.includes(c.id);
    const key = `tree-${c.id}`;
    return (
      <li key={c.id}>
        <div className={`tree-row ${location.category === String(c.id) ? "active" : ""} ${dropKey === key ? "drop" : ""}`} style={{ paddingLeft: 6 + depth * 14 }} {...dropProps(key, c.id, c.name)}>
          {kids.length ? (
            <button
              className="tree-toggle"
              aria-label={isCollapsed ? `Expand ${c.name}` : `Collapse ${c.name}`}
              onClick={() => setCollapsed(isCollapsed ? collapsed.filter((x) => x !== c.id) : [...collapsed, c.id])}
            >
              <Icon name={isCollapsed ? "chevron-right" : "chevron-down"} size={12} />
            </button>
          ) : (
            <span className="tree-toggle" />
          )}
          <button className="tree-label" onClick={() => (go({ c: String(c.id) }), setOpen(false))}>
            <Icon name="folder" size={15} className="tree-icon" />
            {c.color && <span className="tree-color" style={{ background: c.color }} />}
            <span className="ellipsis">{c.name}</span>
            <span className="tree-count">{c.print_count}</span>
          </button>
        </div>
        {kids.length > 0 && !isCollapsed && <ul>{kids.map((k) => node(k, depth + 1))}</ul>}
      </li>
    );
  };

  return (
    <div className={`tree ${open ? "open" : ""}`}>
      <button className="tree-mobile-toggle btn btn-sm" onClick={() => setOpen(!open)}>
        <Icon name="folder" size={14} /> Folders <Icon name={open ? "chevron-down" : "chevron-right"} size={12} />
      </button>
      <div className="tree-body">
        <ul>
          <li>
            <div className={`tree-row ${location.all ? "active" : ""}`}>
              <span className="tree-toggle" />
              <button className="tree-label" onClick={() => (go({ all: "1" }), setOpen(false))}>
                <Icon name="layers" size={15} className="tree-icon" />
                <span>All prints</span>
              </button>
            </div>
          </li>
          <li>
            <div className={`tree-row ${atRoot ? "active" : ""} ${dropKey === "tree-root" ? "drop" : ""}`} {...dropProps("tree-root", null, "Library")}>
              <span className="tree-toggle" />
              <button className="tree-label" onClick={() => (go({}), setOpen(false))}>
                <Icon name="inbox" size={15} className="tree-icon" />
                <span>Library</span>
              </button>
            </div>
            <ul>{(children.get(null) ?? []).map((c) => node(c, 1))}</ul>
          </li>
          {uncategorized && (uncategorized.model_count > 0 || uncategorized.print_count > 0) && (
            <li>
              <div className={`tree-row ${location.category === "uncategorized" ? "active" : ""} ${dropKey === "tree-unc" ? "drop" : ""}`} style={{ paddingLeft: 20 }} {...dropProps("tree-unc", null, "Uncategorized")}>
                <span className="tree-toggle" />
                <button className="tree-label" onClick={() => (go({ c: "uncategorized" }), setOpen(false))}>
                  <Icon name="folder" size={15} className="tree-icon faint" />
                  <span className="muted">Uncategorized</span>
                  <span className="tree-count">{uncategorized.print_count}</span>
                </button>
              </div>
            </li>
          )}
        </ul>
        <button className="btn btn-sm btn-ghost tree-new" onClick={onNew}>
          <Icon name="plus" size={14} /> New folder
        </button>
        <div className="tree-heading">Tags</div>
        {tags.length === 0 ? (
          <div className="faint small" style={{ padding: "0 10px" }}>
            Tag prints or models to see them here.
          </div>
        ) : (
          <ul>
            {tags.map((t) => (
              <li key={t.name}>
                <div className={`tree-row ${location.tag === t.name ? "active" : ""}`}>
                  <span className="tree-toggle" />
                  <button className="tree-label" onClick={() => (go({ t: t.name }), setOpen(false))}>
                    <Icon name="tag" size={14} className="tree-icon" />
                    <span className="ellipsis">{t.name}</span>
                    <span className="tree-count">{t.print_count + t.model_count}</span>
                  </button>
                  <button className="tree-more" aria-label={`Rename or delete tag ${t.name}`} onClick={() => onTag(t)}>
                    <Icon name="edit" size={12} />
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

// -- items ---------------------------------------------------------------------------------------------

interface ItemProps {
  item: Item;
  index: number;
  selected: boolean;
  focused: boolean;
  dropping: boolean;
  showCategory: boolean;
  categories: Category[];
  onClick: (e: MouseEvent, index: number) => void;
  onToggle: (index: number) => void;
  onOpen: () => void;
  onDragStart: (e: DragEvent, item: Item) => void;
  dropProps?: DropHandlers;
}

function Mosaic({ thumbnails }: { thumbnails: string[] }) {
  if (!thumbnails.length) {
    return (
      <div className="mosaic mosaic-empty">
        <Icon name="folder" size={34} />
      </div>
    );
  }
  return (
    <div className={`mosaic mosaic-${Math.min(thumbnails.length, 4)}`}>
      {thumbnails.slice(0, 4).map((t) => (
        <img key={t} src={t} alt="" loading="lazy" />
      ))}
    </div>
  );
}

function Checkbox({ checked, onToggle, label }: { checked: boolean; onToggle: () => void; label: string }) {
  return (
    <label className="item-check" onClick={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}>
      <input type="checkbox" checked={checked} onChange={onToggle} aria-label={label} />
    </label>
  );
}

function itemMeta(item: Item): ReactNode {
  if (item.kind === "folder") {
    const f = item.folder;
    return (
      <>
        {f.child_count > 0 && `${f.child_count} folder${f.child_count === 1 ? "" : "s"} · `}
        {f.model_count} model{f.model_count === 1 ? "" : "s"} · {f.print_count} print{f.print_count === 1 ? "" : "s"}
      </>
    );
  }
  if (item.kind === "model") {
    const m = item.model;
    return (
      <>
        {m.job_count} print{m.job_count === 1 ? "" : "s"} · {m.revision_count} rev · {m.last_printed ? relative(m.last_printed) : "never printed"}
      </>
    );
  }
  const p = item.print;
  return (
    <>
      {date(p.start_time)} · {p.printer_name ?? "?"}
    </>
  );
}

function Tile({ item, index, selected, focused, dropping, showCategory, categories, onClick, onToggle, onOpen, onDragStart, dropProps }: ItemProps) {
  const draggable = !(item.kind === "folder" && item.folder.virtual);
  return (
    <div
      className={`lib-tile lib-${item.kind} ${selected ? "selected" : ""} ${focused ? "focused" : ""} ${dropping ? "drop" : ""}`}
      data-index={index}
      role="option"
      aria-selected={selected}
      onClick={(e) => onClick(e, index)}
      onDoubleClick={onOpen}
      draggable={draggable}
      onDragStart={(e) => onDragStart(e, item)}
      {...dropProps}
    >
      <div className="lib-tile-media">
        {item.kind === "folder" ? (
          <>
            <span className="folder-tab" style={item.folder.color ? { background: item.folder.color } : undefined} />
            <Mosaic thumbnails={item.folder.thumbnails} />
          </>
        ) : item.kind === "model" ? (
          <>
            <Thumb src={item.model.thumbnail_url} alt="" fallback="projects" />
            <span className="lib-kind-flag" title="Model — opens like a folder">
              <Icon name="projects" size={12} /> {item.model.job_count}
            </span>
          </>
        ) : (
          <>
            <Thumb src={item.print.thumbnail_url} alt="" />
            <span className="lib-result">
              <ResultBadge result={item.print.result} size="sm" />
            </span>
          </>
        )}
        {draggable && <Checkbox checked={selected} onToggle={() => onToggle(index)} label={`Select ${itemName(item)}`} />}
      </div>
      <div className="lib-tile-body">
        <div className="lib-tile-name" title={itemName(item)}>
          {itemName(item)}
        </div>
        <div className="lib-tile-meta">{itemMeta(item)}</div>
        {item.kind === "model" && item.model.parts_total ? <PartsMeter done={item.model.parts_done ?? 0} total={item.model.parts_total} compact /> : null}
        {showCategory && item.kind !== "folder" && (
          <div className="lib-tile-meta ellipsis">
            <Icon name="folder" size={11} /> {categoryPath(categories, item.kind === "model" ? item.model.category_id : item.print.effective_category_id) || "Uncategorized"}
          </div>
        )}
      </div>
    </div>
  );
}

function Row({ item, index, selected, focused, dropping, showCategory, categories, onClick, onToggle, onOpen, onDragStart, dropProps }: ItemProps) {
  const draggable = !(item.kind === "folder" && item.folder.virtual);
  return (
    <tr
      className={`lib-row ${selected ? "selected" : ""} ${focused ? "focused" : ""} ${dropping ? "drop" : ""}`}
      data-index={index}
      onClick={(e) => onClick(e, index)}
      onDoubleClick={onOpen}
      draggable={draggable}
      onDragStart={(e) => onDragStart(e, item)}
      {...dropProps}
    >
      <td>{draggable && <Checkbox checked={selected} onToggle={() => onToggle(index)} label={`Select ${itemName(item)}`} />}</td>
      <td>
        {item.kind === "folder" ? (
          <span className="row-icon" style={item.folder.color ? { color: item.folder.color } : undefined}>
            <Icon name="folder" size={22} />
          </span>
        ) : (
          <Thumb src={item.kind === "model" ? item.model.thumbnail_url : item.print.thumbnail_url} alt="" className="thumb-xs" fallback={item.kind === "model" ? "projects" : "cube"} />
        )}
      </td>
      <td className="col-name">
        <div className="name-cell">
          <span className="strong ellipsis" title={itemName(item)}>
            {itemName(item)}
          </span>
          {item.kind === "model" && <span className="source-pill">model</span>}
        </div>
      </td>
      <td>
        {item.kind === "print" ? (
          <ResultBadge result={item.print.result} size="sm" />
        ) : item.kind === "model" ? (
          <span className="small">{item.model.job_count} prints</span>
        ) : (
          <span className="small">{item.folder.print_count} prints</span>
        )}
      </td>
      <td className="nowrap small">
        {item.kind === "print" ? date(item.print.start_time) : item.kind === "model" ? (item.model.last_printed ? date(item.model.last_printed) : "—") : ""}
      </td>
      <td className="small muted col-details">
        {item.kind === "print" ? (
          <span className="details-cell">
            <FilamentDots filaments={item.print.filaments} max={2} />
            {item.print.printer_name} · <span className="mono">{jobDuration(item.print)}</span>
          </span>
        ) : (
          itemMeta(item)
        )}
      </td>
      {showCategory && (
        <td className="small muted col-folder">
          {item.kind !== "folder" && (categoryPath(categories, item.kind === "model" ? item.model.category_id : item.print.effective_category_id) || "Uncategorized")}
        </td>
      )}
    </tr>
  );
}

// -- preview pane ------------------------------------------------------------------------------------------

function Preview({
  item,
  categories,
  location,
  onOpen,
  onMove,
  onTags,
  onEditCategory,
}: {
  item: Item | null;
  categories: Category[];
  location: LibraryListing | null;
  onOpen: (item: Item) => void;
  onMove: (item: Item) => void;
  onTags: (item: Item) => void;
  onEditCategory: (c: Category) => void;
}) {
  if (!item) {
    const loc = location?.location;
    const folder = loc?.category;
    return (
      <div className="preview-empty">
        {folder ? (
          <>
            <h3>{folder.name}</h3>
            <div className="muted small">
              {folder.child_count} sub-folder{folder.child_count === 1 ? "" : "s"} · {folder.model_count} models · {folder.print_count} prints (including sub-folders)
            </div>
          </>
        ) : (
          <h3>Library</h3>
        )}
        <ul className="preview-tips">
          <li>Click to select, double-click to open. Models open like folders.</li>
          <li>Drag items onto a folder (or the tree on the left) to move them.</li>
          <li>Moving a model moves all its prints — including future reprints.</li>
          <li>
            <span className="code">↑ ↓ ← →</span> to move, <span className="code">Enter</span> to open, <span className="code">Backspace</span> to go up.
          </li>
        </ul>
      </div>
    );
  }
  if (item.kind === "folder") {
    const f = item.folder;
    const cat = categories.find((c) => c.id === f.id);
    return (
      <div className="preview">
        <div className="preview-media">
          <Mosaic thumbnails={f.thumbnails} />
        </div>
        <h3>{f.name}</h3>
        <div className="muted small">{itemMeta(item)}</div>
        <div className="row">
          <button className="btn btn-sm btn-primary" onClick={() => onOpen(item)}>
            Open
          </button>
          {cat && (
            <button className="btn btn-sm" onClick={() => onEditCategory(cat)}>
              <Icon name="edit" size={14} /> Rename / move
            </button>
          )}
        </div>
      </div>
    );
  }
  if (item.kind === "model") {
    const m = item.model;
    return (
      <div className="preview">
        <div className="preview-media">
          <Thumb src={m.thumbnail_url} alt="" fallback="projects" />
        </div>
        <h3>{m.name}</h3>
        <dl className="preview-facts">
          <dt>Prints</dt>
          <dd>{m.job_count}</dd>
          <dt>Revisions</dt>
          <dd>{m.revision_count}</dd>
          <dt>Files</dt>
          <dd>
            {m.original_count} original · {m.edited_count} edited
          </dd>
          <dt>Last printed</dt>
          <dd>{m.last_printed ? relative(m.last_printed) : "never"}</dd>
          <dt>Folder</dt>
          <dd>{categoryPath(categories, m.category_id) || "Uncategorized"}</dd>
          {m.parts_total ? (
            <>
              <dt>Parts</dt>
              <dd>
                <PartsMeter done={m.parts_done ?? 0} total={m.parts_total} />
              </dd>
            </>
          ) : null}
        </dl>
        {m.tags.length > 0 && (
          <div className="row">
            {m.tags.map((t) => (
              <span key={t} className="chip">
                {t}
              </span>
            ))}
          </div>
        )}
        <div className="row">
          <button className="btn btn-sm btn-primary" onClick={() => onOpen(item)}>
            Browse prints
          </button>
          <Link className="btn btn-sm" to={`/projects/${m.id}`}>
            Project page
          </Link>
        </div>
        <div className="row">
          <button className="btn btn-sm" onClick={() => onMove(item)}>
            <Icon name="folder" size={14} /> Move…
          </button>
          <button className="btn btn-sm" onClick={() => onTags(item)}>
            <Icon name="tag" size={14} /> Tags…
          </button>
        </div>
      </div>
    );
  }
  const p = item.print;
  const inherited = p.category_id === null && p.effective_category_id !== null;
  return (
    <div className="preview">
      <div className="preview-media">
        <Thumb src={p.thumbnail_url} alt="" />
      </div>
      <h3 className="ellipsis" title={p.title}>
        {p.title}
      </h3>
      <div className="row">
        <ResultBadge result={p.result} size="sm" />
        <Stars value={p.rating} size={13} />
      </div>
      <dl className="preview-facts">
        <dt>Printed</dt>
        <dd>
          {date(p.start_time)} · {p.printer_name ?? "?"}
        </dd>
        <dt>Duration</dt>
        <dd className="mono">{jobDuration(p)}</dd>
        <dt>Filament</dt>
        <dd className="row" style={{ gap: 6 }}>
          <FilamentDots filaments={p.filaments} /> {grams(p.filament_g)}
        </dd>
        <dt>Model</dt>
        <dd>{p.project_id ? <Link to={`/projects/${p.project_id}`}>{p.project_name}</Link> : "—"}</dd>
        <dt>Folder</dt>
        <dd>
          {categoryPath(categories, p.effective_category_id) || "Uncategorized"}
          {inherited && <span className="faint"> (from model)</span>}
        </dd>
      </dl>
      {p.failure_reason && <div className="small tone-error">{p.failure_reason}</div>}
      {p.tags.length > 0 && (
        <div className="row">
          {p.tags.map((t) => (
            <span key={t} className="chip">
              {t}
            </span>
          ))}
        </div>
      )}
      <div className="row">
        <button className="btn btn-sm btn-primary" onClick={() => onOpen(item)}>
          Open print
        </button>
        <button className="btn btn-sm" onClick={() => onMove(item)}>
          <Icon name="folder" size={14} /> Move…
        </button>
        <button className="btn btn-sm" onClick={() => onTags(item)}>
          <Icon name="tag" size={14} /> Tags…
        </button>
      </div>
    </div>
  );
}

function EmptyFolder({ location, onSuggest }: { location: string; onSuggest: (name: string) => void }) {
  if (location === "root") {
    return (
      <Empty icon="folder" title="Organise your prints into folders">
        Create folders (and folders inside folders) for the kinds of things you print, then drag models and prints into them. Some ideas:
        <div className="row" style={{ justifyContent: "center", marginTop: 12 }}>
          {SUGGESTED.map((name) => (
            <button key={name} className="btn btn-sm" onClick={() => onSuggest(name)}>
              <Icon name="plus" size={13} /> {name}
            </button>
          ))}
        </div>
      </Empty>
    );
  }
  return (
    <Empty icon="folder" title="Nothing here yet">
      {location === "category" ? "Drag models or prints onto this folder, or use “Move to…” after selecting them." : "No matches."}
    </Empty>
  );
}

// -- modals ----------------------------------------------------------------------------------------------

function CategoryModal({ categories, category, parent, onClose, onSaved }: { categories: Category[]; category?: Category; parent: number | null; onClose: () => void; onSaved: () => void }) {
  const toast = useToast();
  const [name, setName] = useState(category?.name ?? "");
  const [parentId, setParentId] = useState<number | null>(parent);
  const [color, setColor] = useState<string | null>(category?.color ?? null);
  const blocked = category ? descendants(categories, category.id) : undefined;
  const save = async () => {
    try {
      if (category) await api.patch(`/categories/${category.id}`, { name, parent_id: parentId, color });
      else await api.post("/categories", { name, parent_id: parentId, color });
      onSaved();
      onClose();
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };
  return (
    <Modal
      title={category ? `Edit “${category.name}”` : "New folder"}
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" disabled={!name.trim()} onClick={save}>
            {category ? "Save" : "Create"}
          </button>
        </>
      }
    >
      <label className="field">
        <span>Name</span>
        <input className="input" autoFocus value={name} onChange={(e) => setName(e.target.value)} onKeyDown={(e) => e.key === "Enter" && name.trim() && save()} placeholder="e.g. Brackets" />
      </label>
      <label className="field">
        <span>Inside</span>
        <CategorySelect categories={categories} value={parentId} onChange={setParentId} noneLabel="Library (top level)" disabled={blocked} />
      </label>
      <div className="field">
        <span>Color</span>
        <div className="row">
          <button className={`color-pick ${color === null ? "active" : ""}`} onClick={() => setColor(null)} aria-label="No color">
            <Icon name="x" size={12} />
          </button>
          {COLORS.map((c) => (
            <button key={c} className={`color-pick ${color === c ? "active" : ""}`} style={{ background: c }} onClick={() => setColor(c)} aria-label={`Color ${c}`} />
          ))}
        </div>
      </div>
    </Modal>
  );
}

/** "Jewelry box", "jewelry_box_lid" -> "Jewelry box": the leading words two names share, else the first name. */
function suggestProjectName(items: Item[]): string {
  const names = items.map(itemName);
  const words = names.map((n) => n.replace(/[_-]+/g, " ").trim().split(/\s+/).filter(Boolean));
  let best: string[] = [];
  for (let a = 0; a < words.length; a++) {
    for (let b = a + 1; b < words.length; b++) {
      const run: string[] = [];
      while (run.length < Math.min(words[a].length, words[b].length) && words[a][run.length].toLowerCase() === words[b][run.length].toLowerCase()) {
        run.push(words[a][run.length]);
      }
      if (run.length > best.length) best = run;
    }
  }
  const name = (best.length ? best : (words[0] ?? [])).join(" ");
  return name.charAt(0).toUpperCase() + name.slice(1);
}

function CombineModal({
  categories,
  items,
  folder,
  onClose,
  onDone,
}: {
  categories: Category[];
  items: Item[];
  folder: number | null;
  onClose: () => void;
  onDone: (projectId: number) => void;
}) {
  const toast = useToast();
  const projects = useApi<ProjectBrief[]>("/projects");
  const selectedModels = items.flatMap((i) => (i.kind === "model" ? [i.model] : []));
  // One selected model already has parts (the jewelry box, plus a newly printed insert)? Add to it.
  const multiPart = selectedModels.filter((m) => (m.parts_total ?? 0) > 0);
  const [mode, setMode] = useState<"new" | "existing">(multiPart.length === 1 ? "existing" : "new");
  const [name, setName] = useState(() => suggestProjectName(items));
  const [target, setTarget] = useState<number | null>((multiPart[0] ?? selectedModels[0])?.id ?? null);
  // Default folder: the one being viewed, else the one all the items share, else Uncategorized.
  const [category, setCategory] = useState<number | null>(() => {
    if (folder !== null) return folder;
    const folders = new Set(items.map((i) => (i.kind === "model" ? i.model.category_id : i.kind === "print" ? i.print.effective_category_id : null)));
    folders.delete(null);
    return folders.size === 1 ? [...folders][0] : null;
  });
  const [busy, setBusy] = useState(false);
  const others = (projects.data ?? []).filter((p) => !selectedModels.some((m) => m.id === p.id));
  const ready = mode === "new" ? name.trim().length > 0 : target !== null;
  const submit = async () => {
    setBusy(true);
    try {
      const payload = payloadOf(items);
      const body = mode === "new" ? { ...payload, name: name.trim(), category_id: category } : { ...payload, into: target };
      const res = await api.post<{ project_id: number }>("/library/combine", body);
      toast(mode === "new" ? `Created “${name.trim()}” with ${items.length} part${items.length === 1 ? "" : "s"}` : "Added to the project", "success");
      onDone(res.project_id);
    } catch (err) {
      toast((err as Error).message, "error");
      setBusy(false);
    }
  };
  return (
    <Modal
      title="Combine into project"
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" disabled={!ready || busy} onClick={submit}>
            {busy ? "Combining…" : "Combine"}
          </button>
        </>
      }
    >
      <p className="muted small" style={{ margin: 0 }}>
        Each of these becomes a <strong>part</strong> of one project, bringing its prints and files. Opening the project shows a checklist of
        everything to print: done, failed or still to go. You can add parts you haven't printed yet.
      </p>
      <div className="combine-items">
        {items.map((i) => (
          <span key={i.key} className="chip">
            <Icon name={i.kind === "model" ? "projects" : "layers"} size={13} /> {itemName(i)}
          </span>
        ))}
      </div>
      <div className="segmented" style={{ alignSelf: "flex-start" }}>
        <button className={mode === "new" ? "active" : ""} onClick={() => setMode("new")}>
          New project
        </button>
        <button className={mode === "existing" ? "active" : ""} onClick={() => setMode("existing")}>
          Add to an existing one
        </button>
      </div>
      {mode === "new" ? (
        <>
          <label className="field">
            <span>Project name</span>
            <input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="Jewelry box" autoFocus />
          </label>
          <label className="field">
            <span>Folder</span>
            <CategorySelect categories={categories} value={category} onChange={setCategory} />
          </label>
        </>
      ) : (
        <label className="field">
          <span>Project</span>
          <select className="select" value={target ?? ""} onChange={(e) => setTarget(e.target.value ? Number(e.target.value) : null)}>
            <option value="">Choose a project…</option>
            {selectedModels.length > 0 && (
              <optgroup label="Selected">
                {selectedModels.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.name}
                  </option>
                ))}
              </optgroup>
            )}
            <optgroup label="All projects">
              {others.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </optgroup>
          </select>
        </label>
      )}
    </Modal>
  );
}

function MoveModal({ categories, items, onClose, onMove }: { categories: Category[]; items: Item[]; onClose: () => void; onMove: (target: number | null) => Promise<void> }) {
  const payload = payloadOf(items);
  const blocked = new Set<number>();
  payload.categories.forEach((id) => descendants(categories, id).forEach((d) => blocked.add(d)));
  const [target, setTarget] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const hasPrints = payload.jobs.length > 0;
  return (
    <Modal
      title={`Move ${items.length === 1 ? `“${itemName(items[0])}”` : `${items.length} items`}`}
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button
            className="btn btn-primary"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              await onMove(target);
              setBusy(false);
            }}
          >
            Move
          </button>
        </>
      }
    >
      <label className="field">
        <span>Move to</span>
        <CategorySelect categories={categories} value={target} onChange={setTarget} noneLabel={payload.categories.length ? "Library (top level)" : "Uncategorized"} disabled={blocked} />
      </label>
      {payload.projects.length > 0 && <div className="muted small">Models take all their prints along, including future reprints.</div>}
      {hasPrints && (
        <div className="muted small">
          Single prints can live in a different folder from their model. Moving one back to its model's folder makes it follow the model again.
        </div>
      )}
    </Modal>
  );
}

function TagsModal({ items, allTags, onClose, onSaved }: { items: Item[]; allTags: TagInfo[]; onClose: () => void; onSaved: () => void }) {
  const toast = useToast();
  const [add, setAdd] = useState<string[]>([]);
  const [remove, setRemove] = useState<string[]>([]);
  const current = Array.from(
    new Set(items.flatMap((i) => (i.kind === "model" ? i.model.tags : i.kind === "print" ? i.print.tags : []))),
  ).sort();
  const payload = payloadOf(items);
  return (
    <Modal
      title={`Tags for ${items.length === 1 ? `“${itemName(items[0])}”` : `${items.length} items`}`}
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button
            className="btn btn-primary"
            disabled={!add.length && !remove.length}
            onClick={async () => {
              try {
                await api.post("/library/tags", { projects: payload.projects, jobs: payload.jobs, add, remove });
                onSaved();
                onClose();
              } catch (err) {
                toast((err as Error).message, "error");
              }
            }}
          >
            Apply
          </button>
        </>
      }
    >
      <div className="field">
        <span>Add tags</span>
        <TagInput value={add} onChange={setAdd} suggestions={allTags.map((t) => t.name)} />
      </div>
      {current.length > 0 && (
        <div className="field">
          <span>
            Current tags <span className="field-hint">Click to remove from {items.length === 1 ? "this item" : "all selected items"}.</span>
          </span>
          <div className="row">
            {current.map((t) => (
              <button key={t} className={`chip ${remove.includes(t) ? "chip-removed" : ""}`} onClick={() => setRemove(remove.includes(t) ? remove.filter((x) => x !== t) : [...remove, t])}>
                {t} {remove.includes(t) ? <Icon name="refresh" size={11} /> : <Icon name="x" size={11} />}
              </button>
            ))}
          </div>
        </div>
      )}
      {payload.projects.length > 0 && <div className="muted small">Tags on a model also apply when filtering its prints by tag.</div>}
    </Modal>
  );
}

function TagModal({ tag, onClose, onDone }: { tag: TagInfo; onClose: () => void; onDone: (next: string | null) => void }) {
  const toast = useToast();
  const [name, setName] = useState(tag.name);
  return (
    <Modal
      title={`Tag “${tag.name}”`}
      onClose={onClose}
      footer={
        <>
          <ConfirmButton
            confirmLabel={`Remove from ${tag.print_count + tag.model_count} items?`}
            onConfirm={async () => {
              await api.del(`/tags/${encodeURIComponent(tag.name)}`);
              toast(`Deleted tag “${tag.name}”`, "success");
              onDone(null);
              onClose();
            }}
          >
            <Icon name="trash" size={14} /> Delete tag
          </ConfirmButton>
          <span className="grow" />
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button
            className="btn btn-primary"
            disabled={!name.trim() || name.trim() === tag.name}
            onClick={async () => {
              try {
                await api.post("/tags/rename", { old: tag.name, new: name.trim() });
                toast(`Renamed to “${name.trim()}”`, "success");
                onDone(name.trim());
                onClose();
              } catch (err) {
                toast((err as Error).message, "error");
              }
            }}
          >
            Rename
          </button>
        </>
      }
    >
      <div className="muted small">
        Used on {tag.print_count} print{tag.print_count === 1 ? "" : "s"} and {tag.model_count} model{tag.model_count === 1 ? "" : "s"}. Renaming it to an
        existing tag merges the two.
      </div>
      <label className="field">
        <span>Name</span>
        <input className="input" value={name} autoFocus onChange={(e) => setName(e.target.value)} />
      </label>
    </Modal>
  );
}

function SuggestionBanner({ onOpen }: { onOpen: (next: Record<string, string>) => void }) {
  const live = useLive();
  const status = useApi<OrganizeStatus>("/organize/status", [live.libraryVersion, live.projectsVersion]);
  if (!status.data?.pending && !status.data?.duplicates) return null;
  const s = status.data;
  return (
    <>
      {s.pending_new > 0 && (
        <button className="suggest-banner" onClick={() => onOpen({ c: "uncategorized" })}>
          <Icon name="folder" size={16} />
          <span>
            <strong>{s.pending_new}</strong> folder suggestion{s.pending_new === 1 ? "" : "s"} waiting for you in Uncategorized
          </span>
          <Icon name="chevron-right" size={16} />
        </button>
      )}
      {(s.duplicates ?? 0) > 0 && (
        <Link className="suggest-banner" to="/duplicates">
          <Icon name="link" size={16} />
          <span>
            <strong>{s.duplicates}</strong> possible duplicate{s.duplicates === 1 ? "" : "s"}: models you seem to have twice
          </span>
          <Icon name="chevron-right" size={16} />
        </Link>
      )}
      {s.moves.map((m) => (
        <button key={m.folder.id} className="suggest-banner" onClick={() => onOpen({ c: String(m.folder.id) })}>
          <Icon name="folder" size={16} />
          <span>
            <strong>{m.count}</strong> suggested move{m.count === 1 ? "" : "s"} in {m.folder.path.map((p) => p.name).join(" › ")}
          </span>
          <Icon name="chevron-right" size={16} />
        </button>
      ))}
    </>
  );
}
