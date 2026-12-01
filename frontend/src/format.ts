export function duration(seconds: number | null | undefined, opts: { short?: boolean } = {}): string {
  if (seconds === null || seconds === undefined || !isFinite(seconds)) return "—";
  const s = Math.max(0, Math.round(seconds));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return `${d}d ${h}h`;
  if (h > 0) return opts.short ? `${h}h ${m}m` : `${h}h ${m.toString().padStart(2, "0")}m`;
  if (m > 0) return `${m}m`;
  return `${s}s`;
}

export function hours(seconds: number): string {
  const h = seconds / 3600;
  return h >= 100 ? `${Math.round(h).toLocaleString()} h` : `${h.toFixed(1)} h`;
}

const dateFmt = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });
const dateTimeFmt = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const timeFmt = new Intl.DateTimeFormat(undefined, { timeStyle: "short" });

export function date(ts: number | null | undefined): string {
  return ts ? dateFmt.format(new Date(ts * 1000)) : "—";
}

export function dateTime(ts: number | null | undefined): string {
  return ts ? dateTimeFmt.format(new Date(ts * 1000)) : "—";
}

export function time(ts: number | null | undefined): string {
  return ts ? timeFmt.format(new Date(ts * 1000)) : "—";
}

const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });

export function relative(ts: number | null | undefined): string {
  if (!ts) return "never";
  const diff = ts - Date.now() / 1000;
  const abs = Math.abs(diff);
  if (abs < 60) return "just now";
  if (abs < 3600) return rtf.format(Math.round(diff / 60), "minute");
  if (abs < 86400) return rtf.format(Math.round(diff / 3600), "hour");
  if (abs < 86400 * 30) return rtf.format(Math.round(diff / 86400), "day");
  if (abs < 86400 * 365) return rtf.format(Math.round(diff / (86400 * 30)), "month");
  return rtf.format(Math.round(diff / (86400 * 365)), "year");
}

export function grams(g: number | null | undefined): string {
  if (g === null || g === undefined) return "—";
  if (g >= 1000) return `${(g / 1000).toFixed(2)} kg`;
  if (g >= 100) return `${Math.round(g)} g`;
  return `${g.toFixed(1)} g`;
}

export function meters(mm: number | null | undefined): string {
  if (mm === null || mm === undefined) return "—";
  return `${(mm / 1000).toFixed(2)} m`;
}

export function bytes(n: number | null | undefined): string {
  if (n === null || n === undefined) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = n;
  let i = 0;
  while (value >= 1024 && i < units.length - 1) {
    value /= 1024;
    i++;
  }
  return `${value >= 10 || i === 0 ? Math.round(value) : value.toFixed(1)} ${units[i]}`;
}

export function money(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

export function percent(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined) return "—";
  return `${(value * 100).toFixed(digits)}%`;
}

export function basename(path: string): string {
  return path.split("/").pop() ?? path;
}

export const RESULT_LABEL: Record<string, string> = {
  success: "Success",
  failed: "Failed",
  cancelled: "Cancelled",
  printing: "Printing",
};

export const FAILURE_REASONS = [
  "Bed adhesion",
  "Spaghetti",
  "Layer shift",
  "Warping",
  "Clogged nozzle",
  "Under-extrusion",
  "Stringing",
  "Filament ran out",
  "Filament tangle",
  "Power loss",
  "Klipper error",
  "Bad dimensions",
  "Support failure",
  "User cancelled",
];
