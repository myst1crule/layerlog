export type Result = "success" | "failed" | "cancelled" | "printing" | string;

export interface FilamentBrief {
  material: string | null;
  color_hex: string | null;
  name: string | null;
  vendor: string | null;
}

export interface Filament extends FilamentBrief {
  id: number;
  slot: number;
  source: "slicer" | "spoolman" | "manual";
  spool_id: number | null;
  spool: Record<string, unknown> | null;
  density: number | null;
  diameter: number | null;
  cost_per_kg: number | null;
  estimated_mm: number | null;
  estimated_g: number | null;
  used_mm: number | null;
  used_g: number | null;
  cost: number | null;
}

export interface JobBrief {
  id: number;
  title: string;
  custom_title: string | null;
  filename: string;
  status: string;
  outcome: "success" | "failed" | null;
  result: Result;
  printer_id: number | null;
  printer_name: string | null;
  start_time: number;
  end_time: number | null;
  print_duration: number | null;
  total_duration: number | null;
  estimated_time: number | null;
  thumbnail_url: string | null;
  filaments: FilamentBrief[];
  filament_g: number | null;
  cost: number | null;
  rating: number | null;
  tags: string[];
  project_id: number | null;
  project_name: string | null;
  category_id: number | null;
  effective_category_id: number | null;
  timelapse_state: string;
  archive_state: string;
  layer_height: number | null;
  failure_reason: string | null;
}

export interface Attachment {
  id: number;
  kind: "timelapse" | "timelapse_preview" | "snapshot" | "photo" | "other";
  name: string;
  url: string;
  mime: string | null;
  size: number | null;
  remote_path: string | null;
  created_at: number;
}

export interface SummaryRow {
  group: string;
  label: string;
  key: string;
  value: string;
}

export interface ModelFile {
  id: number;
  project_id: number;
  name: string;
  role: "original" | "edited";
  version: number;
  ext: string;
  source: "upload" | "inbox" | "orca";
  source_path: string | null;
  source_mtime: number | null;
  size: number | null;
  url: string;
  thumbnail_url: string | null;
  previewable: boolean;
  preview_error: string | null;
  info: {
    application?: string | null;
    objects?: string[];
    source_files?: string[];
    plates?: number;
    has_gcode?: boolean;
    setting_count?: number;
    metadata?: Record<string, string>;
    error?: string;
  } | null;
  notes: string | null;
  created_at: number;
}

export interface JobDetail extends Omit<JobBrief, "filaments"> {
  remote_job_id: string | null;
  notes: string | null;
  slicer: string | null;
  slicer_version: string | null;
  first_layer_height: number | null;
  nozzle_diameter: number | null;
  object_height: number | null;
  layer_count: number | null;
  first_layer_extruder_temp: number | null;
  first_layer_bed_temp: number | null;
  filament_used_mm: number | null;
  filament_estimated_mm: number | null;
  filament_estimated_g: number | null;
  profiles: { print: string | null; filament: string | null; printer: string | null };
  objects: string[];
  archive_error: string | null;
  gcode: { id: number; size: number; mime: string; url: string; sha256: string } | null;
  filaments: Filament[];
  attachments: Attachment[];
  project: { id: number; name: string; category_id: number | null } | null;
  project_file: ModelFile | null;
  link_source: string | null;
  slice: {
    id: number;
    sliced_at: number;
    match: "hash" | "name";
    project_dirty: boolean;
    project_path: string | null;
    slicer_version: string | null;
  } | null;
  settings_summary: SummaryRow[];
  has_settings: boolean;
  printer_online: boolean;
  spool_ids: number[];
  category: { id: number; path: CategoryRef[] } | null;
  category_source: "print" | "model" | null;
  created_at: number;
  updated_at: number;
}

/** One object inside a 3MF (its copies share an index). */
export interface ModelObject {
  index: number;
  name: string;
  instances: number;
  triangles: number;
  size: [number, number, number];
}

/** A slice reported by the OrcaSlicer plugin. */
export interface SliceInfo {
  id: number;
  sliced_at: number;
  received_at: number;
  output_name: string;
  gcode_sha256: string | null;
  host: string | null;
  slicer_version: string | null;
  project_id: number | null;
  project_name: string | null;
  project_path: string | null;
  project_dirty: boolean;
  project_file: { id: number; name: string; version: number } | null;
  objects: string[];
  status: "waiting" | "linked" | "mismatch" | "no_project";
  note: string | null;
  job_ids: number[];
}

export interface OrganizeRule {
  id?: string | null;
  keywords: string[];
  category_id: number | null;
  tags: string[];
  enabled: boolean;
}

export interface OrganizeSettings {
  mode: "suggest" | "auto";
  auto_threshold: number;
  rules_enabled: boolean;
  rules: OrganizeRule[];
  learning_enabled: boolean;
  learning_min_examples: number;
}

export interface ClaudeSettings {
  enabled: boolean;
  enabled_at: number | null;
  model: string;
  when: "unsure" | "always";
  use_images: boolean;
  folder_examples: boolean;
  new_folders: boolean;
  suggest_tags: boolean;
  monthly_limit_usd: number;
  api_key_set: boolean;
  api_key_source: "environment" | "settings" | null;
  usage: { month: string; requests: number; models: number; input_tokens: number; output_tokens: number; cost_usd: number };
}

export interface AppSettings {
  organize: OrganizeSettings;
  claude: ClaudeSettings;
  claude_models: { id: string; label: string; input_per_mtok: number; output_per_mtok: number }[];
}

export interface Suggestion {
  id: number;
  project: { id: number; name: string; category_id: number | null; thumbnail_url: string | null };
  current: { id: number; path: CategoryRef[] } | null; // a filed model: the suggestion is to move it
  source: "rule" | "learned" | "claude" | "none";
  category: { id: number; path: CategoryRef[] } | null;
  new_folder: { name: string; parent_id: number | null } | null;
  tags: string[];
  confidence: number;
  reason: string | null;
  similar: { project_id: number; name: string; same: boolean }[];
  status: "pending" | "applied" | "accepted" | "dismissed" | "none";
  created_at: number;
  decided_at: number | null;
}

export interface DuplicateSide {
  id: number;
  name: string;
  thumbnail_url: string | null;
  folder: CategoryRef[];
  prints: number;
  files: number;
}

export interface DuplicatePair {
  a: DuplicateSide;
  b: DuplicateSide;
  kind: "same" | "likely";
  reason: string;
}

export interface OrganizeStatus {
  running: boolean;
  message: string | null;
  last_error: string | null;
  last_run: number | null;
  pending: number;
  pending_new: number;
  duplicates: number | null; // null until the first background scan has finished
  moves: { folder: { id: number; path: CategoryRef[] }; count: number }[];
  claude_ready: boolean;
  claude_unavailable: string | null;
}

export interface PrinterStatus {
  printer_id: number;
  name?: string;
  connection: "connecting" | "online" | "offline" | "disabled";
  error?: string | null;
  klippy_state?: string | null;
  klippy_message?: string | null;
  state?: string | null;
  filename?: string | null;
  progress?: number;
  print_duration?: number;
  total_duration?: number;
  filament_used?: number;
  eta?: number | null;
  message?: string | null;
  current_layer?: number | null;
  total_layer?: number | null;
  temps?: Record<string, { temperature: number | null; target: number | null }>;
  current_job_id?: number | null;
  thumbnail_file_id?: number | null;
  features?: { history: boolean; spoolman: boolean; timelapse: boolean };
  warnings?: string[];
  import_progress?: { done: number; total: number } | null;
}

export interface Printer {
  id: number;
  name: string;
  url: string;
  has_api_key: boolean;
  enabled: boolean;
  archive_gcode: boolean;
  capture_timelapse: boolean;
  snapshot_on_finish: boolean;
  snapshot_url: string | null;
  import_history: boolean;
  history_imported: boolean;
  info: { moonraker_version?: string; klipper_version?: string; hostname?: string; components?: string[] };
  created_at: number;
  status: PrinterStatus;
  stats: { jobs?: number; print_seconds?: number; last_print?: number | null };
}

export interface ProjectBrief {
  id: number;
  name: string;
  description: string | null;
  source_url: string | null;
  tags: string[];
  file_count: number;
  original_count: number;
  edited_count: number;
  job_count: number;
  revision_count: number;
  auto_created: boolean;
  category_id: number | null;
  parts_total?: number;
  parts_done?: number;
  last_printed: number | null;
  thumbnail_url: string | null;
  created_at: number;
  updated_at: number;
}

export interface ProjectDetail extends ProjectBrief {
  files: ModelFile[];
  jobs: JobBrief[];
}

export interface PartPrint {
  job_id: number;
  quantity: number;
  source: "auto" | "manual";
  counted: boolean;
  status: string;
  outcome: string | null;
  start_time: number;
  title: string;
}

export interface Part {
  id: number;
  name: string;
  quantity: number;
  group: string | null;
  color: string | null;
  notes: string | null;
  extra_count: number;
  done: boolean;
  printed: number;
  status: "done" | "printing" | "partial" | "todo";
  prints: PartPrint[];
  file: { id: number; name: string; version: number; url: string; ext: string } | null;
  file_name: string | null;
  match_keys: string[];
}

export interface PartsResponse {
  parts: Part[];
  progress: { parts_total: number; parts_done: number; units_needed: number; units_printed: number };
  suggestions: { files: number; objects: number };
  created?: number;
}

export interface JobParts {
  locked: boolean;
  items: { part_id: number; name: string; group: string | null; color: string | null; needed: number; quantity: number; source: string }[];
  available: { id: number; name: string; group: string | null }[];
}

export interface Build {
  id: number;
  name: string;
  parts_total: number;
  parts_done: number;
  last_printed: number | null;
}

export interface CategoryRef {
  id: number;
  name: string;
}

export interface Category {
  id: number;
  name: string;
  parent_id: number | null;
  color: string | null;
  path: CategoryRef[];
  child_count: number;
  model_count: number;
  print_count: number;
  direct_model_count: number;
  direct_print_count: number;
}

export interface CategoryList {
  categories: Category[];
  uncategorized: { model_count: number; print_count: number };
}

export interface Folder {
  id: number | null;
  virtual?: "uncategorized";
  name: string;
  color: string | null;
  parent_id?: number | null;
  child_count: number;
  model_count: number;
  print_count: number;
  thumbnails: string[];
}

export interface LibraryListing {
  location: {
    type: "root" | "category" | "uncategorized" | "model" | "tag" | "search" | "all";
    category?: Category;
    model?: { id: number; name: string; category_id: number | null };
    tag?: string;
    q?: string;
  };
  path: CategoryRef[];
  mode: "models" | "prints";
  folders: Folder[];
  models: ProjectBrief[];
  prints: JobBrief[];
  total_prints: number;
}

export interface TagInfo {
  name: string;
  print_count: number;
  model_count: number;
}

export interface Change {
  kind: string;
  text: string;
  before?: string;
  after?: string;
}

export interface SettingChange {
  key: string;
  label: string;
  group: string;
  before: string | null;
  after: string | null;
}

export interface Diff {
  same_slice: boolean;
  settings: SettingChange[] | null;
  model: Change[];
  estimates: { time?: [number, number]; filament_g?: [number, number] };
  slicer: [string, string] | null;
  context: Change[];
  summary: string;
}

export interface HistoryPrint extends JobBrief {
  notes: string | null;
  context: Change[];
}

export interface Revision {
  number: number;
  key: string;
  first_print: number;
  last_print: number;
  counts: Record<"success" | "failed" | "cancelled" | "printing", number>;
  prints: HistoryPrint[];
  job_id: number;
  previous_job_id: number | null;
  project_file: { id: number; name: string; version: number } | null;
  slicer: string | null;
  settings_known: boolean;
  changes: Diff | null;
}

export interface Track {
  name: string;
  revision_count: number;
  print_count: number;
  revisions: Revision[];
}

export interface ProjectHistory {
  tracks: Track[];
  print_count: number;
  revision_count: number;
}

export interface Lineage {
  project: { id: number; name: string; auto_created: boolean } | null;
  track_name?: string;
  print_number?: number;
  print_count?: number;
  revision_number?: number;
  revision_count?: number;
  revision_print_count?: number;
  previous?: JobBrief | null;
  next?: JobBrief | null;
  previous_revision_job_id?: number | null;
  changes?: Diff | null;
}

export interface CompareResult {
  a: JobBrief;
  b: JobBrief;
  has_settings: { a: boolean; b: boolean };
  changed_count: number;
  rows: { key: string; group: string; a: string | null; b: string | null; changed: boolean }[];
}

export interface Stats {
  totals: {
    jobs: number;
    success: number;
    failed: number;
    cancelled: number;
    printing: number;
    print_seconds: number;
    filament_g: number;
    cost: number;
    success_rate: number | null;
  };
  by_month: { month: string; jobs: number; success?: number; failed?: number; cancelled?: number; print_seconds: number; filament_g: number }[];
  by_material: { material: string; filament_g: number; jobs: number }[];
  by_printer: { printer_id: number | null; name: string; jobs: number; success?: number; failed?: number; print_seconds: number; filament_g: number }[];
  by_color: { color_hex: string; filament_g: number }[];
  by_hour: number[];
  failure_reasons: { reason: string; count: number }[];
}

export interface SystemInfo {
  version: string;
  auth_enabled: boolean;
  inbox: { enabled: boolean; path: string | null; interval: number; last_scan: number | null; last_error: string | null };
  storage: { files: number; raw_bytes: number; stored_bytes: number; data_dir: string };
  counts: { jobs: number; projects: number; model_files: number };
  timelapse_wait_minutes: number;
}

export interface Facets {
  tags: { value: string; count: number }[];
  materials: { value: string; count: number }[];
  failure_reasons: { value: string; count: number }[];
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const init: RequestInit = { method, headers: {}, signal };
  if (body instanceof FormData) {
    init.body = body;
  } else if (body !== undefined) {
    init.body = JSON.stringify(body);
    (init.headers as Record<string, string>)["Content-Type"] = "application/json";
  }
  const res = await fetch(`/api${path}`, init);
  if (!res.ok) {
    let message = `${res.status} ${res.statusText}`;
    try {
      const data = await res.json();
      if (typeof data.detail === "string") message = data.detail;
      else if (Array.isArray(data.detail)) message = data.detail.map((d: { msg: string }) => d.msg).join("; ");
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, message);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

export function qs(params: Record<string, string | number | boolean | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export const api = {
  get: <T>(path: string, signal?: AbortSignal) => request<T>("GET", path, undefined, signal),
  post: <T>(path: string, body?: unknown) => request<T>("POST", path, body ?? {}),
  patch: <T>(path: string, body: unknown) => request<T>("PATCH", path, body),
  put: <T>(path: string, body: unknown) => request<T>("PUT", path, body),
  del: (path: string) => request<void>("DELETE", path),
  upload: <T>(path: string, form: FormData) => request<T>("POST", path, form),
};
