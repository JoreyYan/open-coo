'use client'

import { useMemo } from 'react'

interface RowLike {
  identifier: string
  delta_pct: Record<string, number>
}

/** 两站对比的五维联动图(平行坐标):每颗一条线,群体灰、离群红。
 * 离群判定:leave-one-out z——量某颗时把它自己从均值/σ里剔掉,
 * 避免大离群把σ撑大后掩蔽自己(全体σ算法会漏判)。任一项 |z|≥2.5 即标红。 */
export default function DriftParallelChart({ rows, cols }: { rows: RowLike[]; cols: string[] }) {
  const model = useMemo(() => {
    if (rows.length < 5 || cols.length < 2) return null
    const colVals: Record<string, number[]> = {}
    for (const c of cols) {
      const vs = rows.map(r => r.delta_pct[c]).filter(v => v !== undefined) as number[]
      if (vs.length >= 4) colVals[c] = vs
    }
    const usable = cols.filter(c => colVals[c])
    if (usable.length < 2) return null
    // 每颗的最大|z|(leave-one-out)及其所在维度
    const scored = rows.map(r => {
      let maxZ = 0, worstCol = ''
      for (const c of usable) {
        const v = r.delta_pct[c]
        if (v === undefined) continue
        // 剔除自己这一个值(只剔一次)
        const rest = [...colVals[c]]
        const self = rest.indexOf(v)
        if (self >= 0) rest.splice(self, 1)
        if (rest.length < 3) continue
        const mean = rest.reduce((a, b) => a + b, 0) / rest.length
        const sd = Math.sqrt(rest.reduce((a, b) => a + (b - mean) ** 2, 0) / (rest.length - 1))
        if (sd === 0) continue
        const z = (v - mean) / sd
        if (Math.abs(z) > Math.abs(maxZ)) { maxZ = z; worstCol = c }
      }
      return { ...r, maxZ, worstCol }
    })
    const outliers = scored.filter(r => Math.abs(r.maxZ) >= 2.5)
    // 值域
    let lo = 0, hi = 0
    for (const r of scored) for (const c of usable) {
      const v = r.delta_pct[c]
      if (v !== undefined) { lo = Math.min(lo, v); hi = Math.max(hi, v) }
    }
    const pad = Math.max((hi - lo) * 0.08, 0.1)
    return { usable, scored, outliers, lo: lo - pad, hi: hi + pad }
  }, [rows, cols])

  if (!model) return null
  const { usable, scored, outliers, lo, hi } = model
  const W = 900, H = 360, T = 24, B = 44, L = 56, R = 30
  const xs = usable.map((_, i) => L + i * (W - L - R) / (usable.length - 1))
  const y = (v: number) => T + (hi - v) / (hi - lo) * (H - T - B)
  const ticks: number[] = []
  const step = (hi - lo) > 4 ? 1 : 0.5
  for (let t = Math.ceil(lo / step) * step; t <= hi; t += step) ticks.push(Math.round(t * 10) / 10)
  const outSet = new Set(outliers.map(o => o.identifier))
  const line = (r: RowLike) =>
    usable.map((c, i) => r.delta_pct[c] !== undefined ? `${xs[i]},${y(r.delta_pct[c]).toFixed(1)}` : '').filter(Boolean).join(' ')

  return (
    <div className="space-y-2">
      {outliers.length > 0 ? (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-rose-700 font-bold">自动识别离群点（|z|≥2.5σ）：</span>
          {outliers.slice(0, 8).map(o => (
            <span key={o.identifier} className="px-2 py-0.5 rounded bg-rose-50 border border-rose-300 text-rose-700 font-mono text-xs">
              {o.identifier}（{o.worstCol} {o.maxZ > 0 ? '+' : ''}{o.maxZ.toFixed(1)}σ）
            </span>
          ))}
          {outliers.length > 8 && <span className="text-xs text-slate-400">…共 {outliers.length} 颗</span>}
        </div>
      ) : (
        <div className="text-sm text-emerald-700">未发现离群点（全部在 ±2.5σ 内，群体走势一致）</div>
      )}
      <div className="rounded border bg-white p-2 overflow-auto">
        <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img"
          aria-label="各磁芯多维漂移平行坐标图,灰线为群体,红线为离群点">
          {ticks.map(t => (
            <g key={t}>
              <line x1={L - 6} x2={W - R} y1={y(t)} y2={y(t)}
                stroke={t === 0 ? '#64748b' : '#e2e8f0'} strokeWidth={1}
                strokeDasharray={t === 0 ? '5 4' : undefined} />
              <text x={L - 10} y={y(t) + 4} textAnchor="end" fontSize={11} fill="#94a3b8">
                {t > 0 ? '+' : ''}{t}%
              </text>
            </g>
          ))}
          {xs.map((x, i) => (
            <g key={usable[i]}>
              <line x1={x} x2={x} y1={T} y2={H - B} stroke="#cbd5e1" strokeWidth={1} />
              <text x={x} y={H - B + 18} textAnchor="middle" fontSize={12} fill="#475569" className="font-mono">
                {usable[i]}
              </text>
            </g>
          ))}
          {scored.filter(r => !outSet.has(r.identifier)).map(r => (
            <polyline key={r.identifier} points={line(r)} fill="none"
              stroke="#94a3b8" strokeWidth={1.4} strokeOpacity={0.5} strokeLinejoin="round">
              <title>{r.identifier}: {usable.map(c => `${c} ${r.delta_pct[c] !== undefined ? (r.delta_pct[c] > 0 ? '+' : '') + r.delta_pct[c] + '%' : '—'}`).join('，')}</title>
            </polyline>
          ))}
          {outliers.map(r => (
            <g key={r.identifier}>
              <polyline points={line(r)} fill="none" stroke="#e11d48" strokeWidth={3} strokeLinejoin="round">
                <title>{r.identifier}（离群 {r.maxZ > 0 ? '+' : ''}{r.maxZ.toFixed(1)}σ）: {usable.map(c => `${c} ${r.delta_pct[c] !== undefined ? (r.delta_pct[c] > 0 ? '+' : '') + r.delta_pct[c] + '%' : '—'}`).join('，')}</title>
              </polyline>
              {usable.map((c, i) => r.delta_pct[c] !== undefined && (
                <circle key={c} cx={xs[i]} cy={y(r.delta_pct[c])} r={4.5} fill="#e11d48" stroke="#fff" strokeWidth={2} />
              ))}
              <text x={xs[usable.length - 1] - 8} y={y(r.delta_pct[usable[usable.length - 1]] ?? 0) + 20}
                textAnchor="end" fontSize={13} fontWeight={600} fill="#e11d48" className="font-mono">
                {r.identifier}
              </text>
            </g>
          ))}
          <text x={L} y={T - 8} fontSize={11} fill="#94a3b8">纵轴：A → B 漂移 Δ%（虚线=0，无漂移）</text>
        </svg>
      </div>
      <p className="text-xs text-slate-400">
        每颗磁芯一条线横穿所选对比项；灰线束=群体走势（同向偏移多为两站测量条件差异），红线=离群点（以"其余所有芯"为尺子偏离 ≥2.5σ，防掩蔽，建议实物复测）。悬停线条可看各项数值。
      </p>
    </div>
  )
}
