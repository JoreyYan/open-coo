'use client'

import { useCallback, useEffect, useMemo, useState } from 'react'
import { API_BASE_URL } from '@/lib/api-config'
import { appendHotMode, appendProductionDates, type HotMode } from '@/lib/production-context'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Loader2, TrendingUp } from 'lucide-react'
import {
  Chart as ChartJS, CategoryScale, LinearScale, PointElement, LineElement, Tooltip, Legend,
} from 'chart.js'
import { Line } from 'react-chartjs-2'

ChartJS.register(CategoryScale, LinearScale, PointElement, LineElement, Tooltip, Legend)

const COLORS = ['#2563eb', '#16a34a', '#ea580c', '#9333ea', '#0891b2', '#db2777', '#ca8a04', '#4b5563']

interface SeriesPoint { date: string; n: number; cpk: number | null; mean: number | null }

/** Cpk 按天趋势图：样本口径与质量分析一致（每物件每天取最后一次PASS）。 */
export default function CpkTrendChart({ product, company, line, from, to, base, token, hot, hotMode }: {
  product: string; company: string; line: string; from: string; to: string
  base?: string; token?: string
  hot?: boolean   // 老写法：false = 不用热机数据(带 hot=0)
  hotMode?: HotMode   // 热机三档，给了就以它为准
}) {
  const [days, setDays] = useState<string[]>([])
  const [series, setSeries] = useState<Record<string, SeriesPoint[]>>({})
  const [allLabels, setAllLabels] = useState<string[]>([])
  const [selected, setSelected] = useState<string[]>([])
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')

  const load = useCallback(async () => {
    if (!product || product === 'all') return
    setLoading(true); setErr('')
    try {
      const p = new URLSearchParams()
      p.append('product', product)
      if (company) p.append('company', company)
      if (line) p.append('line', line)
      appendProductionDates(p, from || '', to || '')
      appendHotMode(p, hotMode ?? (hot === false ? 'cold' : 'all'))
      const d = await fetch(`${base || `${API_BASE_URL}/api/erp/production`}/cpk-trend?${p.toString()}`,
        token ? { headers: { Authorization: `Bearer ${token}` } } : undefined).then(r => r.json())
      if (d.error) { setErr(d.error); setDays([]); setSeries({}); return }
      setDays(d.days || [])
      setSeries(d.series || {})
      const labs: string[] = d.labels || []
      setAllLabels(labs)
      // 默认勾选:电感(Lx)各引脚 + 等效n
      setSelected(prev => prev.length ? prev.filter(l => labs.includes(l))
        : labs.filter(l => l.startsWith('Lx') || l === '等效n'))
    } catch (e: any) {
      setErr(e.message)
    } finally { setLoading(false) }
  }, [product, company, line, from, to, hot, hotMode])

  useEffect(() => { load() }, [load])

  const chartData = useMemo(() => ({
    labels: days,
    datasets: [
      ...selected.map((lab, i) => ({
        label: lab,
        data: (series[lab] || []).map(p => p.cpk),
        borderColor: COLORS[i % COLORS.length],
        backgroundColor: COLORS[i % COLORS.length],
        spanGaps: true, tension: 0.25, pointRadius: 3, borderWidth: 2,
      })),
      { label: 'Cpk=1.33(稳定线)', data: days.map(() => 1.33), borderColor: 'rgba(22,163,74,0.45)', borderDash: [6, 4], pointRadius: 0, borderWidth: 1.5 },
      { label: 'Cpk=1.0(告警线)', data: days.map(() => 1.0), borderColor: 'rgba(220,38,38,0.45)', borderDash: [6, 4], pointRadius: 0, borderWidth: 1.5 },
    ],
  }), [days, series, selected])

  const options = useMemo(() => ({
    responsive: true,
    maintainAspectRatio: false,
    interaction: { mode: 'index' as const, intersect: false },
    plugins: {
      legend: { position: 'bottom' as const, labels: { boxWidth: 12, font: { size: 11 } } },
      tooltip: {
        callbacks: {
          label: (ctx: any) => {
            const lab = ctx.dataset.label as string
            const pt = (series[lab] || [])[ctx.dataIndex]
            const v = ctx.parsed.y
            if (pt) return `${lab}: ${v == null ? '—' : v}  (n=${pt.n})`
            return `${lab}: ${v == null ? '—' : v}`
          },
        },
      },
    },
    scales: { y: { title: { display: true, text: 'Cpk' }, suggestedMin: 0 } },
  }), [series])

  if (!product || product === 'all') return null

  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-base flex items-center gap-2">
          <TrendingUp className="h-4 w-4 text-blue-600" />Cpk 按天趋势
          {loading && <Loader2 className="h-4 w-4 animate-spin text-slate-400" />}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {err && <div className="bg-rose-50 border border-rose-200 rounded p-2 text-sm text-rose-700">{err}</div>}
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          {allLabels.map(lab => (
            <label key={lab} className="flex items-center gap-1.5 text-xs cursor-pointer select-none">
              <input type="checkbox" checked={selected.includes(lab)}
                onChange={e => setSelected(prev => e.target.checked ? [...prev, lab] : prev.filter(x => x !== lab))} />
              <span className="font-mono">{lab}</span>
            </label>
          ))}
        </div>
        {days.length === 0 ? (
          <div className="text-sm text-slate-400 py-6 text-center">{loading ? '计算中…' : '所选范围内没有合格记录'}</div>
        ) : (
          <div style={{ height: 340 }}>
            <Line data={chartData} options={options} />
          </div>
        )}
        <p className="text-xs text-slate-400">
          每天按识别号去重（每物件取当天最后一次合格记录）后计算该日 Cpk；当日样本 n&lt;2 或 σ=0 的天不出点（悬浮可见每点 n）。绿虚线 1.33=工艺稳定，红虚线 1.0=能力不足告警。
        </p>
      </CardContent>
    </Card>
  )
}
