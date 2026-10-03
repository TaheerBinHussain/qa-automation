"use client";
import { useState } from "react";

// Reserved status palette (never reused for series identity). Status is always paired with a label.
const SERIES = [
  { key: "passed", label: "Passed", color: "#0ca30c", icon: "✓" },
  { key: "failed", label: "Failed", color: "#d03b3b", icon: "✕" },
  { key: "blocked", label: "Blocked", color: "#fab219", icon: "!" },
  { key: "skipped", label: "Skipped", color: "#a8a8a3", icon: "–" },
] as const;

type Point = { run_key: string; id: string; total: number; passed: number; failed: number; blocked: number; skipped: number; status: string };

/** Stacked bars per run: result mix over time. One y-axis (test count), 2px surface gaps between segments. */
export function TrendChart({ data, onSelect }: { data: Point[]; onSelect?: (id: string) => void }) {
  const [hover, setHover] = useState<number | null>(null);
  if (!data.length) return null;
  const W = 640, H = 180, padL = 32, padB = 22, padT = 8;
  const max = Math.max(1, ...data.map((d) => d.passed + d.failed + d.blocked + d.skipped));
  const band = (W - padL) / data.length;
  const bw = Math.min(28, band * 0.6);
  const y = (v: number) => (H - padB) - (v / max) * (H - padB - padT);
  const ticks = [0, Math.round(max / 2), max];
  return (
    <div className="relative">
      <div className="mb-2 flex flex-wrap gap-3 text-xs text-ink-soft" aria-hidden>
        {SERIES.map((s) => (
          <span key={s.key} className="flex items-center gap-1"><span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: s.color }} />{s.icon} {s.label}</span>
        ))}
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img" aria-label="Test results per run">
        {ticks.map((t) => (
          <g key={t}>
            <line x1={padL} x2={W} y1={y(t)} y2={y(t)} stroke="#e3e7ef" strokeWidth={1} />
            <text x={padL - 6} y={y(t) + 3} textAnchor="end" fontSize={10} fill="#6b7385">{t}</text>
          </g>
        ))}
        {data.map((d, i) => {
          const x = padL + i * band + (band - bw) / 2;
          let acc = 0;
          const segs = SERIES.map((s) => {
            const v = (d as any)[s.key] as number;
            const y0 = y(acc), y1 = y(acc + v);
            acc += v;
            return { ...s, v, top: y1, h: Math.max(0, y0 - y1) };
          }).filter((s) => s.v > 0);
          return (
            <g key={d.id} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)} onClick={() => onSelect?.(d.id)} style={{ cursor: onSelect ? "pointer" : "default" }}>
              {/* hit target larger than the mark */}
              <rect x={padL + i * band} y={padT} width={band} height={H - padB - padT} fill={hover === i ? "#f1f3f8" : "transparent"} />
              {segs.map((s, j) => {
                const isTop = j === segs.length - 1;
                const gap = j > 0 ? 2 : 0; // 2px surface gap between stacked segments
                return (
                  <path key={s.key} fill={s.color}
                    d={isTop ? roundedTop(x, s.top, bw, Math.max(0, s.h - gap), Math.min(4, bw / 2)) : `M${x},${s.top}h${bw}v${Math.max(0, s.h - gap)}h${-bw}z`} />
                );
              })}
              {data.length <= 12 && <text x={x + bw / 2} y={H - 6} textAnchor="middle" fontSize={9} fill="#6b7385">{d.run_key.slice(-4)}</text>}
            </g>
          );
        })}
      </svg>
      {hover !== null && (
        <div className="pointer-events-none absolute top-6 z-10 rounded-md border border-line bg-white px-3 py-2 text-xs shadow"
          style={{ left: `${Math.min(75, ((padL + hover * band + band) / W) * 100)}%` }}>
          <div className="font-semibold">{data[hover].run_key}</div>
          {SERIES.map((s) => <div key={s.key} className="flex items-center gap-1"><span className="inline-block h-2 w-2 rounded-sm" style={{ background: s.color }} />{s.label}: <span className="tabular-nums">{(data[hover] as any)[s.key]}</span></div>)}
        </div>
      )}
    </div>
  );
}

function roundedTop(x: number, y: number, w: number, h: number, r: number) {
  if (h <= 0) return "";
  r = Math.min(r, h);
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}
