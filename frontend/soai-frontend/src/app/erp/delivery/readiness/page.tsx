'use client'

import { useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Loader2, Search, PackageCheck, ExternalLink, AlertTriangle, Clock, Info } from 'lucide-react'

interface Mat {
  name: string
  type: string
  stock: number | null
  self_proc: string
  lead_weeks: number | null
  maker_spec: string
  cover: boolean | null
  short: number | null
  bottleneck: boolean
}
interface Item {
  order_no: string
  product: string
  part_no: string
  customer: string
  qty: number
  shipped: number
  remain: number
  due: number | null
  readiness: 'enough' | 'short' | 'untracked' | 'no_bom'
  makeable: number | null
  shortfall: number | null
  materials: Mat[]
}

function fmtD(ms: number | null) {
  if (!ms) return '—'
  const d = new Date(ms)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}
function todayMs() { const d = new Date(); d.setHours(0, 0, 0, 0); return d.getTime() }
function n(v: number | null | undefined) { return v == null ? 0 : Math.round(v) }

const READY: Record<string, { label: string; cls: string; border: string }> = {
  enough: { label: '库存够交', cls: 'bg-emerald-100 text-emerald-700', border: 'border-emerald-400' },
  short: { label: '差料', cls: 'bg-red-100 text-red-700', border: 'border-red-400' },
  untracked: { label: '库存未填', cls: 'bg-slate-100 text-slate-500', border: 'border-slate-200' },
  no_bom: { label: '无BOM', cls: 'bg-amber-100 text-amber-700', border: 'border-amber-400' },
}
const TYPE_TAG = (t: string) => (t || '').split(/\s|\|/)[0]

export default function ReadinessPage() {
  const [items, setItems] = useState<Item[]>([])
  const [summary, setSummary] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('all')

  useEffect(() => {
    fetch('/api/erp/delivery/readiness')
      .then(r => r.json())
      .then(d => { if (d.success) { setItems(d.items || []); setSummary(d.summary) } })
      .catch(() => {})
      .finally(() => setLoading(false))
  }, [])

  const view = useMemo(() => {
    const q = query.trim().toLowerCase()
    return items.filter(it => {
      if (filter !== 'all' && it.readiness !== filter) return false
      if (q && !(it.order_no.toLowerCase().includes(q) || it.product.toLowerCase().includes(q)
        || it.part_no.toLowerCase().includes(q) || (it.customer || '').toLowerCase().includes(q))) return false
      return true
    })
  }, [items, query, filter])

  const Stat = ({ label, val, cls, id }: { label: string; val: number; cls?: string; id: string }) => (
    <button onClick={() => setFilter(id)} className={`text-left rounded-lg px-4 py-3 ${cls || 'bg-white'} ${filter === id ? 'ring-2 ring-violet-300' : 'hover:ring-2 hover:ring-violet-200'}`}>
      <div className="text-xs text-slate-500">{label}</div>
      <div className="text-2xl font-semibold">{val ?? 0}</div>
    </button>
  )

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-5xl mx-auto space-y-4">
        <div className="flex items-center gap-3">
          <Link href="/erp/delivery"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" /> 返回交付计划</Button></Link>
          <div>
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2"><PackageCheck className="h-6 w-6 text-violet-600" /> 交付就绪度</h1>
            <p className="text-sm text-slate-500">每张未交订单：现有核心料（铁芯 / PCB）库存够交多少、还差多少</p>
          </div>
        </div>

        <div className="flex items-start gap-2 bg-blue-50 text-blue-700 rounded-lg px-3 py-2 text-xs">
          <Info className="h-4 w-4 shrink-0 mt-0.5" />
          <span>按 <b>1 个成品 = 1 个核心料</b> 估算（BOM 暂无单位用量）。"可交"取库存最少的那个核心料（瓶颈）。如某产品用量不是 1:1，告诉我可单独调整。</span>
        </div>

        {summary && (
          <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
            <Stat label="待交付订单" val={summary.total} id="all" />
            <Stat label="库存够交" val={summary.enough} cls="bg-emerald-50" id="enough" />
            <Stat label="差料" val={summary.short} cls="bg-red-50" id="short" />
            <Stat label="库存未填" val={summary.untracked} cls="bg-slate-100" id="untracked" />
            <Stat label="无BOM" val={summary.no_bom} cls="bg-amber-50" id="no_bom" />
          </div>
        )}

        <div className="flex items-center gap-3 bg-white rounded-lg shadow-sm px-4 py-3">
          <div className="relative flex-1 max-w-md">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
            <Input placeholder="搜 订单号 / 产品 / 料号 / 客户" value={query} onChange={e => setQuery(e.target.value)} className="pl-9 h-9" />
          </div>
          {filter !== 'all' && <Button variant="outline" size="sm" onClick={() => setFilter('all')}>清除筛选（{READY[filter]?.label || filter}）</Button>}
          <div className="text-xs text-slate-400 ml-auto">{view.length} / {items.length} 单</div>
        </div>

        {loading ? (
          <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
        ) : view.length === 0 ? (
          <div className="text-center py-16 text-slate-400 text-sm">无符合条件的订单</div>
        ) : (
          <div className="space-y-3">
            {view.map((it, i) => {
              const overdue = it.due && it.due < todayMs()
              const rd = READY[it.readiness]
              return (
                <div key={it.order_no + i} className={`bg-white rounded-xl shadow-sm border-l-4 ${rd?.border} p-4`}>
                  <div className="flex items-start justify-between flex-wrap gap-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2 flex-wrap">
                        <Link href={`/erp/orders?q=${encodeURIComponent(it.order_no)}`} className="font-mono font-semibold text-violet-700 hover:underline inline-flex items-center gap-0.5">
                          {it.order_no}<ExternalLink className="h-3 w-3 opacity-50" />
                        </Link>
                        <span className="text-sm text-slate-700">{it.product}</span>
                        <span className="text-xs text-slate-400">{it.part_no}</span>
                        <Badge className={`text-[10px] ${rd?.cls}`}>{rd?.label}</Badge>
                        {overdue && <Badge className="text-[10px] bg-red-100 text-red-700"><Clock className="h-2.5 w-2.5 mr-0.5" />逾期</Badge>}
                      </div>
                      <div className="text-xs text-slate-400 mt-0.5">{it.customer} · 未交 {n(it.remain)} / {n(it.qty)} · 交期 <b className={overdue ? 'text-red-600' : 'text-slate-600'}>{fmtD(it.due)}</b></div>
                    </div>
                    {/* 大白话结论 */}
                    <div className="text-right shrink-0">
                      {it.readiness === 'enough' && <div className="text-emerald-700 text-sm font-semibold">库存够交 {n(it.remain)} 件</div>}
                      {it.readiness === 'short' && <div className="text-red-600 text-sm font-semibold">最多可交 {n(it.makeable)}，还差 {n(it.shortfall)} 件</div>}
                      {it.readiness === 'untracked' && <div className="text-slate-500 text-sm">核心料没填库存，无法估算</div>}
                      {it.readiness === 'no_bom' && <div className="text-amber-600 text-sm">没找到该产品 BOM</div>}
                    </div>
                  </div>

                  {it.materials.length > 0 ? (
                    <div className="mt-2.5 border-t pt-2 space-y-1.5">
                      {it.materials.map((m, j) => (
                        <div key={j} className={`flex items-center gap-2 text-xs ${m.bottleneck ? 'text-red-600' : ''}`}>
                          <span className="text-slate-400 w-9 shrink-0">{TYPE_TAG(m.type)}</span>
                          <span className="flex-1 truncate text-slate-700" title={m.maker_spec ? m.name + ' · ' + m.maker_spec : m.name}>{m.name}</span>
                          {m.self_proc && <span className="text-[10px] text-slate-400 hidden sm:inline">{m.self_proc}</span>}
                          <span className="font-mono text-slate-500 w-20 text-right">在库 {m.stock == null ? '—' : n(m.stock)}</span>
                          <span className="w-24 text-right font-medium">
                            {m.cover == null ? <span className="text-slate-400">未填库存</span>
                              : m.cover ? <span className="text-emerald-600">够</span>
                              : <span className="text-red-600">差 {n(m.short)}</span>}
                          </span>
                          <span className="text-[10px] text-slate-400 w-9 text-right">{m.lead_weeks ? n(m.lead_weeks) + '周' : ''}</span>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <div className="mt-2 text-xs text-amber-600 flex items-center gap-1"><AlertTriangle className="h-3 w-3" />未在 BOM(子件列表)找到该产品的核心物料，可能产品名与 BOM「从属产品」对不上，需统一命名或加别名</div>
                  )}
                </div>
              )
            })}
          </div>
        )}
      </div>
    </div>
  )
}
