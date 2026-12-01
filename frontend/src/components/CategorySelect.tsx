import type { Category } from "../api";

/** A <select> listing the category tree, indented by depth. */
export function CategorySelect({
  categories,
  value,
  onChange,
  noneLabel = "Uncategorized",
  disabled,
  ariaLabel = "Category",
  className = "select",
}: {
  categories: Category[];
  value: number | null;
  onChange: (id: number | null) => void;
  noneLabel?: string;
  disabled?: Set<number>;
  ariaLabel?: string;
  className?: string;
}) {
  return (
    <select className={className} aria-label={ariaLabel} value={value ?? ""} onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))}>
      <option value="">{noneLabel}</option>
      {categories.map((c) => (
        <option key={c.id} value={c.id} disabled={disabled?.has(c.id)}>
          {"   ".repeat(c.path.length - 1)}
          {c.path.length > 1 ? "↳ " : ""}
          {c.name}
        </option>
      ))}
    </select>
  );
}

export function categoryPath(categories: Category[] | undefined, id: number | null | undefined): string {
  if (!id || !categories) return "";
  const cat = categories.find((c) => c.id === id);
  return cat ? cat.path.map((p) => p.name).join(" › ") : "";
}

/** Ids of a category and everything below it (a category can't move into these). */
export function descendants(categories: Category[], id: number): Set<number> {
  const out = new Set<number>([id]);
  let grew = true;
  while (grew) {
    grew = false;
    for (const c of categories) {
      if (c.parent_id !== null && out.has(c.parent_id) && !out.has(c.id)) {
        out.add(c.id);
        grew = true;
      }
    }
  }
  return out;
}
