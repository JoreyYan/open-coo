'use client'

import { useMemo } from 'react'

interface RowLike {
  identifier: string
  b_values: Record<string, number>
  dev_a_pct?: Record<string, number>
  dev_b_pct?: Record<string, number>
}
interface SpecStd { standard: number; lo: number | null; hi: number | null }

/** 偏中心两站斜率图:每个对比项一块小图,左轴A站、右轴B站,纵轴=相对规格中心的偏差%。
 * 每颗磁芯一条线;规格上下限红虚线;B站超限的芯整线标红。 */
export default function CenterDriftSlopes({ rows, cols, standards }: {
  rows: RowLike[]; cols: string[]; standards: Record<string, SpecStd>
}) {
  const panels = useMemo(() => {
    const out = []
    for (const c of cols) {
      const std = standards[c]
      if (!std || !std.standard) continue
      const loPct = std.lo !== null ? (std.lo - std.standard) / Math.abs(std.standard) * 100 : null
      const hiPct = std.hi !== null ? (std.hi - std.standard) / Math.abs(std.standard) * 100 : null
      const lines = rows
        .filter(r => r.dev_a_pct?.[c] !== undefined && r.dev_b_pct?.[c] !== undefined)
        .map(r => {
          const bv = r.b_values[c]
          const out_ = (std.lo !== null && bv < std.lo) || (std.hi !== null && bv > std.hi)
          const a = r.dev_a_pct![c], bb = r.dev_b_pct![c]
          // 关键指标:|偏中心|变大=恶化(向限值跑),变小=好转(向中心收)
          const dAbs = Math.abs(bb) - Math.abs(a)
          return { id: r.identifier, a, b: bb, out: out_, dAbs,
                   worse: dAbs > 0.1, better: dAbs < -0.1 }
        })
      if (lines.length < 3) continue
      let lo = 0, hi = 0
      for (const l of lines) { lo = Math.min(lo, l.a, l.b); hi = Math.max(hi, l.a, l.b) }
      if (loPct !== null) lo = Math.min(lo, loPct)
      if (hiPct !== null) hi = Math.max(hi, hiPct)
      const pad = Math.max((hi - lo) * 0.08, 0.2)
      out.push({ col: c, lines, loPct, hiPct, min: lo - pad, max: hi + pad,
                 outliers: lines.filter(l => l.out),
                 nWorse: lines.filter(l => l.worse).length,
                 nBetter: lines.filter(l => l.better).length })
    }
    return out
  }, [rows, cols, standards])

  if (panels.length === 0) return null
  const PW = 190, PH = 280, T = 34, B = 26, L = 46, R = 16
  const allOut = panels.flatMap(p => p.outliers.map(o => ({ ...o, col: p.col })))

  return (
    <div className="space-y-2">
      <div className="text-sm font-semibold text-slate-700">偏中心趋势（A站 → B站，相对规格中心值）</div>
      {allOut.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-rose-700 font-bold">B站超限：</span>
          {[...new Map(allOut.map(o => [o.id, o])).values()].slice(0, 10).map(o => (
            <span key={o.id} className="px-2 py-0.5 rounded bg-rose-50 border border-rose-300 text-rose-700 font-mono text-xs">{o.id}</span>
          ))}
        </div>
      )}
      <div className="rounded border bg-white p-2 overflow-x-auto">
        <div className="flex gap-1" style={{ minWidth: panels.length * PW }}>
          {panels.map(p => {
            const y = (v: number) => T + (p.max - v) / (p.max - p.min) * (PH - T - B)
            const xa = L, xb = PW - R
            return (
              <svg key={p.col} viewBox={`0 0 ${PW} ${PH}`} width={PW} height={PH} role="img"
                aria-label={`${p.col} 两站相对中心值偏差斜率图`}>
                <text x={PW / 2} y={14} textAnchor="middle" fontSize={12} fill="#334155" className="font-mono">{p.col}</text>
                <text x={PW / 2} y={28} textAnchor="middle" fontSize={10}>
                  <tspan fill="#d97706">恶化 {p.nWorse}↑</tspan>
                  <tspan fill="#94a3b8"> / </tspan>
                  <tspan fill="#059669">好转 {p.nBetter}↓</tspan>
                </text>
                <line x1={xa} x2={xa} y1={T} y2={PH - B} stroke="#cbd5e1" />
                <line x1={xb} x2={xb} y1={T} y2={PH - B} stroke="#cbd5e1" />
                <line x1={xa} x2={xb} y1={y(0)} y2={y(0)} stroke="#64748b" strokeDasharray="4 3" />
                <text x={xa - 4} y={y(0) + 4} textAnchor="end" fontSize={10} fill="#94a3b8">0%</text>
                {p.loPct !== null && p.loPct > p.min && (
                  <g>
                    <line x1={xa} x2={xb} y1={y(p.loPct)} y2={y(p.loPct)} stroke="#f43f5e" strokeDasharray="5 3" strokeOpacity={0.7} />
                    <text x={xa - 4} y={y(p.loPct) + 4} textAnchor="end" fontSize={9} fill="#f43f5e">{p.loPct.toFixed(1)}%</text>
                  </g>
                )}
                {p.hiPct !== null && p.hiPct < p.max && (
                  <g>
                    <line x1={xa} x2={xb} y1={y(p.hiPct)} y2={y(p.hiPct)} stroke="#f43f5e" strokeDasharray="5 3" strokeOpacity={0.7} />
                    <text x={xa - 4} y={y(p.hiPct) + 4} textAnchor="end" fontSize={9} fill="#f43f5e">+{p.hiPct.toFixed(1)}%</text>
                  </g>
                )}
                {p.lines.filter(l => !l.out).map(l => (
                  <line key={l.id} x1={xa} x2={xb} y1={y(l.a)} y2={y(l.b)}
                    stroke={l.worse ? '#f59e0b' : '#94a3b8'} strokeWidth={l.worse ? 1.6 : 1.2}
                    strokeOpacity={l.worse ? 0.75 : 0.4}>
                    <title>{l.id}: A {l.a > 0 ? '+' : ''}{l.a}% → B {l.b > 0 ? '+' : ''}{l.b}%（|偏中心|{l.dAbs > 0 ? '扩大' : '缩小'} {Math.abs(l.dAbs).toFixed(2)}%）</title>
                  </line>
                ))}
                {p.lines.filter(l => l.out).map(l => (
                  <g key={l.id}>
                    <line x1={xa} x2={xb} y1={y(l.a)} y2={y(l.b)} stroke="#e11d48" strokeWidth={2.5}>
                      <title>{l.id}（B站超限）: A {l.a > 0 ? '+' : ''}{l.a}% → B {l.b > 0 ? '+' : ''}{l.b}%</title>
                    </line>
                    <circle cx={xb} cy={y(l.b)} r={4} fill="#e11d48" stroke="#fff" strokeWidth={1.5} />
                    <text x={xb - 6} y={y(l.b) - 6} textAnchor="end" fontSize={10} fontWeight={600} fill="#e11d48" className="font-mono">{l.id}</text>
                  </g>
                ))}
                <text x={xa} y={PH - 8} textAnchor="middle" fontSize={11} fill="#64748b">A站</text>
                <text x={xb} y={PH - 8} textAnchor="middle" fontSize={11} fill="#64748b">B站</text>
              </svg>
            )
          })}
        </div>
      </div>
      <p className="text-xs text-slate-400">
        每块小图一个对比项：左端=A站相对产品规格中心的偏差，右端=B站。核心看颜色：
        <span className="text-amber-600 font-medium">琥珀线=恶化</span>（|偏中心|扩大&gt;0.1%，向限值跑）、
        灰线=好转或基本不变（向中心收）、
        <span className="text-rose-600 font-medium">红线=B站已超限</span>。
        红虚线=规格上下限。每块图顶部有恶化/好转计数。悬停看数值。
      </p>
    </div>
  )
}
