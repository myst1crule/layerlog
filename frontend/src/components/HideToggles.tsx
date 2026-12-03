import type { HiddenResults } from "../hooks";

/** File-browser style view options: tick to leave failed / cancelled prints out of the list. */
export function HideToggles({
  hidden,
  onChange,
  showing,
}: {
  hidden: HiddenResults;
  onChange: (v: HiddenResults) => void;
  showing?: string; // a result filter that's explicitly selected (its toggle doesn't apply)
}) {
  return (
    <div className="hide-toggles" role="group" aria-label="Hide prints">
      {(["failed", "cancelled"] as const).map((r) => (
        <label key={r} className={`check-chip ${hidden[r] && showing !== r ? "on" : ""}`} title={showing === r ? `Showing ${r} prints` : undefined}>
          <input type="checkbox" checked={hidden[r] && showing !== r} disabled={showing === r} onChange={(e) => onChange({ ...hidden, [r]: e.target.checked })} />
          Hide {r}
        </label>
      ))}
    </div>
  );
}
