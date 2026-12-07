'use client'

import { useMemo } from 'react'
import {
  Chart as ChartJS, LinearScale, PointElement, LineElement, Filler, Tooltip, Legend,
} from 'chart.js'
import { Line } from 'react-chartjs-2'

ChartJS.register(LinearScale, PointElement, LineElement, Filler, Tooltip, Legend)

/** 拉载测试曲线配色：两色系列已用 dataviz 校验器验过（白底，相邻色盲 ΔE 24.7，对比度均 ≥3:1）。
 *  参考带/中位线用中性灰，NTC 异常点用状态红并在图例里写明，不单靠颜色。 */
export const VIZ = {
  s1: '#2a78d6',
  s2: '#eb6834',
  critical: '#d03b3b',
  band: 'rgba(137,135,129,0.16)',
  ref: '#898781',
  grid: '#e1e0d9',
  axis: '#c3c2b7',
  muted: '#898781',
  ink: '#0b0b0b',
  ink2: '#52514e',
  tipBorder: 'rgba(11,11,11,0.10)',
}

export interface Series {
  m: number[]
  T: (number | null)[]
  R: (number | null)[]
  in: (number | null)[]
  out: (number | null)[]
  eff: (number | null)[]
  vbus: (number | null)[]
  ibus: (number | null)[]
  vbat: (number | null)[]
  ibat: (number | null)[]
  fault: (string | null)[]
}
/** [分钟, P10 温升, 中位温升, P90 温升] */
export type Envelope = [number, number, number, number][]

type Pt = { x: number; y: number | null }

const FAULT_LABEL: Record<string, string> = { open: '开路', short: '短路', out_of_range: '超范围', disconnected: '断线' }

/** 包络是 0.5 分钟一格，线性插值到本机采样点的 x 上：所有序列共用同一组 x，悬停时一次读出全部数值 */
export function interpEnvelope(env: Envelope, xs: number[], col: 1 | 2 | 3): (number | null)[] {
  if (!env.length) return xs.map(() => null)
  const first = env[0][0]
  const last = env[env.length - 1][0]
  const out: (number | null)[] = []
  let j = 0
  for (const x of xs) {
    if (x < first || x > last) { out.push(null); continue }
    while (j < env.length - 2 && env[j + 1][0] < x) j++
    const a = env[j]
    const b = env[Math.min(j + 1, env.length - 1)]
    const t = b[0] === a[0] ? 0 : Math.min(1, Math.max(0, (x - a[0]) / (b[0] - a[0])))
    out.push(a[col] + (b[col] - a[col]) * t)
  }
  return out
}

/** 悬停竖线：跟着指针吸附到最近的采样时刻 */
const crosshair = {
  id: 'ltCrosshair',
  afterDatasetsDraw(chart: any) {
    const act = chart.tooltip?.getActiveElements?.() || []
    if (!act.length) return
    const x = act[0].element?.x
    if (x == null) return
    const { top, bottom } = chart.chartArea
    const ctx = chart.ctx
    ctx.save()
    ctx.beginPath()
    ctx.moveTo(x, top)
    ctx.lineTo(x, bottom)
    ctx.lineWidth = 1
    ctx.strokeStyle = VIZ.axis
    ctx.stroke()
    ctx.restore()
  },
}

/** 线尾数值：只标主序列的最后一个点 */
const endLabel = {
  id: 'ltEndLabel',
  afterDatasetsDraw(chart: any, _args: any, opts: any) {
    if (!opts || opts.datasetIndex == null) return
    const ds = chart.data.datasets[opts.datasetIndex]
    const meta = chart.getDatasetMeta(opts.datasetIndex)
    if (!ds || !meta || meta.hidden) return
    for (let i = ds.data.length - 1; i >= 0; i--) {
      const p = ds.data[i] as Pt
      if (p && p.y != null) {
        const el = meta.data[i]
        if (!el) return
        const ctx = chart.ctx
        ctx.save()
        ctx.font = '600 12px system-ui, -apple-system, "Segoe UI", sans-serif'
        ctx.fillStyle = VIZ.ink2
        ctx.textBaseline = 'middle'
        ctx.fillText(opts.format(p.y), el.x + 8, el.y)
        ctx.restore()
        return
      }
    }
  },
}

function baseOptions(o: {
  xMax: number; yTitle: string; yMin?: number; yMax?: number; yStep?: number
  endIdx?: number; endFmt?: (v: number) => string
  tipFmt: (v: number, ds: any, index: number) => string
}): any {
  return {
    responsive: true,
    maintainAspectRatio: false,
    animation: false,
    normalized: true,
    interaction: { mode: 'index', intersect: false },
    layout: { padding: { right: o.endIdx != null ? 60 : 8, top: 4 } },
    scales: {
      x: {
        type: 'linear', min: 0, max: o.xMax,
        grid: { color: VIZ.grid, lineWidth: 1 }, border: { color: VIZ.axis },
        ticks: { color: VIZ.muted, font: { size: 11 }, maxTicksLimit: 12 },
        title: { display: true, text: '分钟', color: VIZ.muted, font: { size: 11 } },
      },
      y: {
        min: o.yMin, max: o.yMax,
        grid: { color: VIZ.grid, lineWidth: 1 }, border: { color: VIZ.axis },
        ticks: { color: VIZ.muted, font: { size: 11 }, maxTicksLimit: 8, stepSize: o.yStep },
        title: { display: true, text: o.yTitle, color: VIZ.muted, font: { size: 11 } },
      },
    },
    plugins: {
      legend: {
        display: true, position: 'top', align: 'start',
        labels: {
          color: VIZ.ink2, font: { size: 12 }, usePointStyle: true, boxWidth: 18, boxHeight: 8,
          filter: (item: any, data: any) => !data.datasets[item.datasetIndex]?.hideInLegend,
        },
      },
      tooltip: {
        backgroundColor: '#ffffff', borderColor: VIZ.tipBorder, borderWidth: 1,
        titleColor: VIZ.ink, bodyColor: VIZ.ink2, padding: 10,
        usePointStyle: true, boxWidth: 14, boxHeight: 2,
        filter: (it: any) => it.raw && it.raw.y != null,
        itemSort: (a: any, b: any) => (a.dataset.tipOrder ?? 9) - (b.dataset.tipOrder ?? 9),
        callbacks: {
          title: (items: any[]) => (items.length ? `第 ${Number(items[0].raw.x).toFixed(1)} 分钟` : ''),
          label: (it: any) => `${o.tipFmt(it.raw.y, it.dataset, it.dataIndex)}  ${it.dataset.tipLabel || it.dataset.label}`,
        },
      },
      ltEndLabel: o.endIdx != null ? { datasetIndex: o.endIdx, format: o.endFmt } : undefined,
    },
  }
}

const lineStyle = (color: string, width = 2) => ({
  borderColor: color, backgroundColor: color, borderWidth: width,
  pointRadius: 0, pointHoverRadius: 4, pointHoverBorderColor: '#ffffff', pointHoverBorderWidth: 2,
  pointStyle: 'line', borderJoinStyle: 'round', borderCapStyle: 'round', spanGaps: false,
})

/** 纵轴取整：按 1-2-2.5-5 步长把上下限落在整刻度上，刻度标签不出现 568.2 这类数 */
function niceBounds(lo: number, hi: number, ticks = 5) {
  if (!(hi > lo)) hi = lo + 1
  const raw = (hi - lo) / ticks
  const p = Math.pow(10, Math.floor(Math.log10(raw)))
  const n = raw / p
  const step = (n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10) * p
  return { min: Math.floor(lo / step) * step, max: Math.ceil(hi / step) * step, step }
}

function steadyRange(xs: number[], arrs: (number | null)[][], padFrac: number, padMin: number) {
  const vals: number[] = []
  arrs.forEach(a => a.forEach((v, i) => { if (v != null && xs[i] >= 1) vals.push(v) }))
  if (!vals.length) return { min: undefined, max: undefined, step: undefined }
  const lo = Math.min(...vals)
  const hi = Math.max(...vals)
  const pad = Math.max(padMin, (hi - lo) * padFrac)
  return niceBounds(lo - pad, hi + pad)
}

/** 温度：本机曲线压在「近 30 天同设定有效拉载」的温升带上（按本机起始温度对齐） */
export function TempChart({ series, envelope, tStart, height = 300 }: {
  series: Series; envelope: Envelope; tStart: number | null; height?: number
}) {
  const cfg = useMemo(() => {
    const xs = series.m
    const hasEnv = envelope.length > 0 && tStart != null
    const shift = (arr: (number | null)[]): Pt[] =>
      xs.map((x, i) => ({ x, y: arr[i] == null ? null : (arr[i] as number) + (tStart as number) }))
    let last: number | null = null
    const faultPts: Pt[] = xs.map((x, i) => {
      if (series.T[i] != null) last = series.T[i]
      return { x, y: series.fault[i] ? last : null }
    })
    const nFault = series.fault.filter(Boolean).length
    const datasets: any[] = []
    const p90 = hasEnv ? interpEnvelope(envelope, xs, 3) : []
    if (hasEnv) {
      datasets.push({ label: '同条件 90%', tipLabel: '同条件 90%', tipOrder: 2, hideInLegend: true,
        data: shift(p90), borderWidth: 0, pointRadius: 0, pointHoverRadius: 0, fill: false })
      datasets.push({ label: '同条件 10%–90%', tipLabel: '同条件 10%', tipOrder: 4,
        data: shift(interpEnvelope(envelope, xs, 1)), borderWidth: 0, pointRadius: 0, pointHoverRadius: 0,
        fill: '-1', backgroundColor: VIZ.band, pointStyle: 'rect' })
      datasets.push({ label: '同条件中位', tipLabel: '同条件中位', tipOrder: 3,
        data: shift(interpEnvelope(envelope, xs, 2)), ...lineStyle(VIZ.ref, 1.5), pointHoverRadius: 0 })
    }
    const unitIdx = datasets.length
    datasets.push({ label: '本机温度', tipLabel: '本机', tipOrder: 1,
      data: xs.map((x, i) => ({ x, y: series.T[i] })), ...lineStyle(VIZ.s1) })
    if (nFault) {
      datasets.push({ label: `NTC2 异常 ${nFault} 点`, tipLabel: 'NTC2 异常', tipOrder: 0, isFault: true,
        data: faultPts, showLine: false, pointStyle: 'crossRot', pointRadius: 5, pointHoverRadius: 6,
        borderColor: VIZ.critical, backgroundColor: VIZ.critical, borderWidth: 2 })
    }
    const temps = series.T.filter((v): v is number => v != null)
    const bandHi = hasEnv ? p90.filter((v): v is number => v != null).map(v => v + (tStart as number)) : []
    const hi = Math.max(...(temps.length ? temps : [30]), ...bandHi)
    const lo = Math.min(...(temps.length ? temps : [20]))
    const options = baseOptions({
      xMax: xs.length ? Math.ceil(xs[xs.length - 1]) : 1, yTitle: '℃',
      ...(() => { const b = niceBounds(lo - 1, hi + 1, 6); return { yMin: b.min, yMax: b.max, yStep: b.step } })(),
      endIdx: unitIdx, endFmt: v => `${v.toFixed(1)} ℃`,
      tipFmt: (v, ds, idx) => ds.isFault ? (FAULT_LABEL[series.fault[idx] || ''] || series.fault[idx] || '异常') : `${v.toFixed(1)} ℃`,
    })
    return { data: { datasets }, options }
  }, [series, envelope, tStart])
  return <div style={{ height }}><Line data={cfg.data as any} options={cfg.options} plugins={[crosshair, endLabel] as any} /></div>
}

/** 输入与输出功率（kW，30 秒滑动平均）；纵轴按第 1 分钟之后的稳态段取范围 */
export function PowerChart({ series, height = 230 }: { series: Series; height?: number }) {
  const cfg = useMemo(() => {
    const xs = series.m
    const kw = (arr: (number | null)[]) => arr.map(v => (v == null ? null : v / 1000))
    const inK = kw(series.in)
    const outK = kw(series.out)
    const r = steadyRange(xs, [inK, outK], 0.4, 0.15)
    const datasets = [
      { label: '输入功率', tipOrder: 1, data: xs.map((x, i) => ({ x, y: inK[i] })), ...lineStyle(VIZ.s1) },
      { label: '输出功率', tipOrder: 2, data: xs.map((x, i) => ({ x, y: outK[i] })), ...lineStyle(VIZ.s2) },
    ]
    const options = baseOptions({
      xMax: xs.length ? Math.ceil(xs[xs.length - 1]) : 1, yTitle: 'kW', yMin: r.min, yMax: r.max, yStep: r.step,
      tipFmt: v => `${v.toFixed(2)} kW`,
    })
    return { data: { datasets }, options }
  }, [series])
  return <div style={{ height }}><Line data={cfg.data as any} options={cfg.options} plugins={[crosshair] as any} /></div>
}

/** 效率（%，30 秒滑动平均，第 1 分钟起），带同条件中位参考线 */
export function EffChart({ series, fleetMedian, height = 210 }: { series: Series; fleetMedian?: number | null; height?: number }) {
  const cfg = useMemo(() => {
    const xs = series.m
    const eff = series.eff.map(v => (v == null ? null : v * 100))
    const ref = fleetMedian != null ? fleetMedian * 100 : null
    const r = steadyRange(xs, ref != null ? [eff, xs.map(() => ref)] : [eff], 0.5, 0.15)
    const datasets: any[] = [
      { label: '本机效率', tipLabel: '本机', tipOrder: 1, data: xs.map((x, i) => ({ x, y: eff[i] })), ...lineStyle(VIZ.s1) },
    ]
    if (ref != null) {
      datasets.push({ label: '同条件中位', tipOrder: 2, data: xs.map(x => ({ x, y: ref })), ...lineStyle(VIZ.ref, 1.5), pointHoverRadius: 0 })
    }
    const options = baseOptions({
      xMax: xs.length ? Math.ceil(xs[xs.length - 1]) : 1, yTitle: '%', yMin: r.min, yMax: r.max, yStep: r.step,
      endIdx: 0, endFmt: v => `${v.toFixed(2)}%`, tipFmt: v => `${v.toFixed(2)}%`,
    })
    return { data: { datasets }, options }
  }, [series, fleetMedian])
  return <div style={{ height }}><Line data={cfg.data as any} options={cfg.options} plugins={[crosshair, endLabel] as any} /></div>
}

/** 电压或电流：输入侧（bus）与输出侧（bat）分开两张图，不共用纵轴 */
export function VIChart({ series, kind, height = 210 }: { series: Series; kind: 'v' | 'i'; height?: number }) {
  const cfg = useMemo(() => {
    const xs = series.m
    const a = kind === 'v' ? series.vbus : series.ibus
    const b = kind === 'v' ? series.vbat : series.ibat
    const unit = kind === 'v' ? 'V' : 'A'
    const r = steadyRange(xs, [a, b], 0.3, kind === 'v' ? 5 : 0.5)
    const datasets = [
      { label: kind === 'v' ? '输入侧 Vbus' : '输入侧 Ibus', tipOrder: 1, data: xs.map((x, i) => ({ x, y: a[i] })), ...lineStyle(VIZ.s1) },
      { label: kind === 'v' ? '输出侧 Vbat' : '输出侧 Ibat', tipOrder: 2, data: xs.map((x, i) => ({ x, y: b[i] })), ...lineStyle(VIZ.s2) },
    ]
    const options = baseOptions({
      xMax: xs.length ? Math.ceil(xs[xs.length - 1]) : 1, yTitle: unit, yMin: r.min, yMax: r.max, yStep: r.step,
      tipFmt: v => `${v.toFixed(1)} ${unit}`,
    })
    return { data: { datasets }, options }
  }, [series, kind])
  return <div style={{ height }}><Line data={cfg.data as any} options={cfg.options} plugins={[crosshair] as any} /></div>
}
