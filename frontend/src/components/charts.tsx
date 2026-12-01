import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";

export interface Series {
  key: string;
  label: string;
  color: string;
}

export interface Column {
  label: string;
  title?: string;
  values: Record<string, number>;
}

/** Round tick steps (1/2/5 × 10^n) so axis labels are clean numbers. */
function niceTicks(max: number, count = 4, integer = false): number[] {
  if (max <= 0) return [0, 1];
  const raw = max / count;
  const exp = Math.pow(10, Math.floor(Math.log10(raw)));
  const f = raw / exp;
  let step = (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * exp;
  if (integer) step = Math.max(1, Math.round(step));
  const top = Math.ceil(max / step - 1e-9) * step;
  const ticks = [];
  for (let v = 0; v <= top + step / 2; v += step) ticks.push(Number(v.toFixed(6)));
  return ticks;
}

function useWidth<T extends HTMLElement>(fallback: number) {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(fallback);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const observer = new ResizeObserver(() => setWidth(el.clientWidth || fallback));
    observer.observe(el);
    setWidth(el.clientWidth || fallback);
    return () => observer.disconnect();
  }, [fallback]);
  return [ref, width] as const;
}

/** Stacked (or single-series) column chart with a hover tooltip per column. */
export function ColumnChart({
  columns,
  series,
  height = 220,
  format = (v: number) => String(Math.round(v)),
  legend = true,
  integer = true,
}: {
  columns: Column[];
  series: Series[];
  height?: number;
  format?: (v: number) => string;
  legend?: boolean;
  integer?: boolean;
}) {
  const [wrap, width] = useWidth<HTMLDivElement>(600);
  const [hover, setHover] = useState<number | null>(null);
  const pad = { top: 10, right: 4, bottom: 26, left: 36 };
  const innerW = Math.max(10, width - pad.left - pad.right);
  const innerH = height - pad.top - pad.bottom;
  const totals = columns.map((c) => series.reduce((sum, s) => sum + (c.values[s.key] ?? 0), 0));
  const ticks = niceTicks(Math.max(0, ...totals), 4, integer);
  const max = ticks[ticks.length - 1] || 1;
  const slot = innerW / Math.max(1, columns.length);
  const barW = Math.min(36, Math.max(3, slot * 0.62));
  const y = (v: number) => pad.top + innerH - (v / max) * innerH;
  const labelEvery = Math.max(1, Math.ceil(columns.length / Math.max(2, Math.floor(innerW / 34))));

  return (
    <div className="chart" ref={wrap}>
      {legend && series.length > 1 && (
        <div className="legend">
          {series.map((s) => (
            <span key={s.key} className="legend-item">
              <span className="legend-key" style={{ background: s.color }} />
              {s.label}
            </span>
          ))}
        </div>
      )}
      <svg width={width} height={height} role="img" aria-label="Column chart" onMouseLeave={() => setHover(null)}>
        {ticks.map((t) => (
          <g key={t}>
            <line className="grid-line" x1={pad.left} x2={width - pad.right} y1={y(t)} y2={y(t)} />
            <text className="axis-label" x={pad.left - 8} y={y(t) + 4} textAnchor="end">
              {format(t)}
            </text>
          </g>
        ))}
        {columns.map((c, i) => {
          const x = pad.left + slot * i + (slot - barW) / 2;
          let acc = 0;
          const visible = series.filter((s) => (c.values[s.key] ?? 0) > 0);
          return (
            <g key={c.label + i} className={`bar-group ${hover === i ? "hover" : ""}`}>
              {visible.map((s, si) => {
                const value = c.values[s.key] ?? 0;
                const top = y(acc + value);
                const bottom = y(acc);
                acc += value;
                const isTop = si === visible.length - 1;
                const h = Math.max(0, bottom - top - (si > 0 ? 2 : 0)); // 2px surface gap between segments
                const r = isTop ? Math.min(4, barW / 2, h) : 0;
                return (
                  <path
                    key={s.key}
                    fill={s.color}
                    d={`M${x},${top + h} V${top + r} Q${x},${top} ${x + r},${top} H${x + barW - r} Q${x + barW},${top} ${x + barW},${top + r} V${top + h} Z`}
                  />
                );
              })}
              {i % labelEvery === 0 && (
                <text className="axis-label" x={x + barW / 2} y={height - 8} textAnchor="middle">
                  {c.label}
                </text>
              )}
              <rect
                x={pad.left + slot * i}
                y={pad.top}
                width={slot}
                height={innerH}
                fill="transparent"
                onMouseEnter={() => setHover(i)}
              />
            </g>
          );
        })}
      </svg>
      {hover !== null && (
        <Tooltip
          left={Math.min(Math.max(pad.left + slot * hover + slot / 2, 70), width - 70)}
          top={y(totals[hover]) + (legend && series.length > 1 ? 30 : 0)}
          title={columns[hover].title ?? columns[hover].label}
        >
          {series.map((s) => (
            <div key={s.key} className="tooltip-row">
              <span className="legend-key" style={{ background: s.color }} />
              {s.label}
              <span className="mono">{format(columns[hover].values[s.key] ?? 0)}</span>
            </div>
          ))}
        </Tooltip>
      )}
    </div>
  );
}

function Tooltip({ left, top, title, children }: { left: number; top: number; title: ReactNode; children: ReactNode }) {
  return (
    <div className="tooltip" style={{ left, top }}>
      <div className="tooltip-title">{title}</div>
      {children}
    </div>
  );
}

/** Horizontal bars for ranked magnitudes; values are direct-labelled. */
export function HBarList({ rows, format }: { rows: { label: ReactNode; value: number; key: string; color?: string }[]; format: (v: number) => string }) {
  const max = useMemo(() => Math.max(1, ...rows.map((r) => r.value)), [rows]);
  return (
    <div className="hbar-list">
      {rows.map((r) => (
        <div key={r.key} className="hbar">
          <span className="ellipsis">{r.label}</span>
          <div className="hbar-track">
            <div className="hbar-fill" style={{ width: `${(r.value / max) * 100}%`, background: r.color }} />
          </div>
          <span className="mono small">{format(r.value)}</span>
        </div>
      ))}
    </div>
  );
}
