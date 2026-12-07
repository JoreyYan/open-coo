'use client'

import { useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Loader2, Search, PackageCheck, ExternalLink, AlertTriangle, Truck, Warehouse, Clock, Boxes, CalendarRange } from 'lucide-react'
import { cnDateInput, startOfCNDay as todayMs } from '@/lib/time'

interface Sub { code: string; name: string; factory: number; stock: number; intransit: number; stock_rnd?: number }
interface Missing { supplier: string; balance: number; has_opening: boolean; subitem_code?: string }
interface PoLine { po_no: string; po_record_id: string; ordered: number; received: number; remain: number; due: number | null; supplier: string; arrival_status: string }
interface Pos { position_name: string; position_code: string; category: string; factory: number; stock: number; intransit: number; stock_rnd?: number; eta: number | null; subitems: Sub[]; factory_missing?: Missing[]; intransit_pos?: PoLine[] }
interface Src { src: string; qty: number }
interface Ord { order_no: string; remain: number; qty: number; due: number | null; covered: number; short: number; sources: Src[] }
interface Prod { product: string; demand_total: number; gap: number; makeable: { finished?: number; factory: number; stock: number; intransit: number; total: number }; positions: Pos[]; orders: Ord[] }

function fmtD(ms: number | null) {
  const day = ms ? cnDateInput(ms) : ''
  if (!day) return '—'
  const [, month, date] = day.split('-').map(Number)
  return `${month}/${date}`
}
const r0 = (n: number) => Math.round(n || 0)
const SRC_CLS: Record<string, string> = { '成品在库': 'text-indigo-700', '已发工厂': 'text-blue-700', '在库': 'text-emerald-700', '在途采购': 'text-amber-700' }

export default function PlanningPage() {
  const [products, setProducts] = useState<Prod[]>([])
  const [unbound, setUnbound] = useState<string[]>([])
  const [finNoBom, setFinNoBom] = useState<Record<string, number>>({})
  const [loading, setLoading] = useState(true)
  const [q, setQ] = useState('')

  useEffect(() => {
    fetch('/api/erp/delivery/planning').then(r => r.json()).then(d => {
      if (d.success) {
        setProducts(d.products || []); setUnbound(d.unbound_products || [])
        setFinNoBom(d.finished_no_bom || {})
      }
    }).catch(() => {}).finally(() => setLoading(false))
  }, [])

  const view = useMemo(() => {
    const s = q.trim().toLowerCase()
    return s ? products.filter(p => p.product.toLowerCase().includes(s)) : products
  }, [products, q])

  const totals = useMemo(() => ({
    demand: products.reduce((s, p) => s + p.demand_total, 0),
    gap: products.reduce((s, p) => s + p.gap, 0),
    short: products.filter(p => p.gap > 0).length,
  }), [products])

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-5xl mx-auto space-y-4">
        <div className="flex items-center gap-3 flex-wrap">
          <Link href="/erp/delivery"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" /> 返回交付计划</Button></Link>
          <div className="flex-1">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2"><PackageCheck className="h-6 w-6 text-violet-600" /> 物料规划 / 交付就绪度</h1>
            <p className="text-sm text-slate-500">按产品汇总 成品在库 + 已发工厂 + 材料在库 + 在途采购，按交期把供给分配给订单</p>
          </div>
          <Link href="/erp/delivery/forecast"><Button variant="outline" size="sm" className="gap-1 border-violet-200 text-violet-700"><CalendarRange className="h-4 w-4" />Forecast · 物料需求</Button></Link>
          <Link href="/erp/product-overview"><Button variant="outline" size="sm" className="gap-1 border-indigo-200 text-indigo-700"><PackageCheck className="h-4 w-4" />产品统筹</Button></Link>
          <Link href="/erp/bom-binding"><Button variant="outline" size="sm" className="gap-1"><Boxes className="h-4 w-4" />BOM 绑定</Button></Link>
        </div>

        <div className="grid grid-cols-3 gap-3">
          <div className="bg-white rounded-lg px-4 py-3"><div className="text-xs text-slate-500">总需求（未交）</div><div className="text-2xl font-semibold">{r0(totals.demand)}</div></div>
          <div className="bg-red-50 rounded-lg px-4 py-3"><div className="text-xs text-red-600">总缺口</div><div className="text-2xl font-semibold text-red-700">{r0(totals.gap)}</div></div>
          <div className="bg-amber-50 rounded-lg px-4 py-3"><div className="text-xs text-amber-600">差料产品</div><div className="text-2xl font-semibold text-amber-700">{totals.short}</div></div>
        </div>

        {unbound.length > 0 && (
          <div className="bg-amber-50 text-amber-700 rounded-lg px-4 py-2 text-xs flex items-start gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
            <span>有订单但未绑 BOM（不参与规划）：{unbound.join('、')} —— 去 <Link href="/erp/bom-binding" className="underline">BOM 绑定</Link> 补上</span>
          </div>
        )}

        {Object.keys(finNoBom).length > 0 && (
          <div className="bg-indigo-50 text-indigo-700 rounded-lg px-4 py-2 text-xs flex items-start gap-2">
            <Warehouse className="h-4 w-4 shrink-0 mt-0.5" />
            <span>有成品库存但产品未绑 BOM（未计入上面的规划）：
              {Object.entries(finNoBom).map(([k, v]) => `${k} ${r0(v)}颗`).join('、')}</span>
          </div>
        )}

        <div className="relative max-w-md">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
          <Input placeholder="搜产品" value={q} onChange={e => setQ(e.target.value)} className="pl-9 h-9 bg-white" />
        </div>

        {loading ? <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
          : view.length === 0 ? <div className="text-center py-16 text-slate-400 text-sm">无数据（确认产品已绑 BOM 且有未交订单）</div>
          : <div className="space-y-3">{view.map(p => <ProductCard key={p.product} p={p} />)}</div>}
      </div>
    </div>
  )
}

function ProductCard({ p }: { p: Prod }) {
  const mk = p.makeable
  const ok = p.gap <= 0
  // 在途最晚到货日（用于判断在途能否赶上交期）
  const latestEta = p.positions.reduce<number | null>((m, pos) => pos.eta && (!m || pos.eta > m) ? pos.eta : m, null)
  return (
    <div className={`bg-white rounded-xl shadow-sm border-l-4 ${ok ? 'border-emerald-400' : 'border-red-400'} p-4`}>
      <div className="flex items-start justify-between flex-wrap gap-2">
        <div>
          <div className="flex items-center gap-2 flex-wrap">
            <span className="text-lg font-semibold text-slate-900">{p.product}</span>
            {ok ? <Badge className="bg-emerald-100 text-emerald-700 text-[10px]">可全交</Badge>
              : <Badge className="bg-red-100 text-red-700 text-[10px]">差 {r0(p.gap)}</Badge>}
          </div>
          <div className="text-xs text-slate-400 mt-0.5">未交合计 {r0(p.demand_total)}</div>
        </div>
        <div className="flex gap-2 flex-wrap text-xs">
          <span className="bg-indigo-50 text-indigo-700 rounded px-2 py-1" title="仓库里已入库的成品,可直接发货">
            <PackageCheck className="h-3 w-3 inline mr-0.5" />成品 <b>{r0(mk.finished ?? 0)}</b></span>
          <span className="bg-blue-50 text-blue-700 rounded px-2 py-1"><Truck className="h-3 w-3 inline mr-0.5" />已发工厂 <b>{r0(mk.factory)}</b></span>
          <span className="bg-emerald-50 text-emerald-700 rounded px-2 py-1"><Warehouse className="h-3 w-3 inline mr-0.5" />材料在库 <b>{r0(mk.stock)}</b></span>
          <span className="bg-amber-50 text-amber-700 rounded px-2 py-1"><Clock className="h-3 w-3 inline mr-0.5" />在途 <b>{r0(mk.intransit)}</b></span>
        </div>
      </div>

      {/* 订单分配 */}
      <div className="mt-3 border-t pt-2 space-y-1.5">
        <div className="text-[11px] text-slate-400">按交期分配（早的先拿货）</div>
        {p.orders.map((o, i) => {
          const overdue = o.remain > 0 && o.due != null && o.due < todayMs()
          const usesIntransit = o.sources.some(s => s.src === '在途采购')
          const lateRisk = o.remain > 0 && usesIntransit && latestEta && o.due && latestEta > o.due
          return (
            <div key={i} className={`flex items-center gap-2 text-xs rounded px-2 py-1.5 ${o.short > 0 ? 'bg-red-50' : 'bg-slate-50'}`}>
              <Link href={`/erp/orders?q=${encodeURIComponent(o.order_no)}`} className="font-mono text-violet-700 hover:underline inline-flex items-center gap-0.5 shrink-0">{o.order_no}<ExternalLink className="h-2.5 w-2.5 opacity-50" /></Link>
              <span className="text-slate-500 shrink-0">未交 {r0(o.remain)}</span>
              <span className={`shrink-0 ${overdue ? 'text-red-600 font-medium' : 'text-slate-400'}`}>交 {fmtD(o.due)}</span>
              <span className="flex-1 text-right">
                {o.short > 0
                  ? <span className="text-red-600">满足 {r0(o.covered)}，<b>差 {r0(o.short)}</b></span>
                  : <span className="text-slate-500">{o.sources.map((s, j) => <span key={j} className={SRC_CLS[s.src]}>{s.src} {r0(s.qty)}{j < o.sources.length - 1 ? ' + ' : ''}</span>)}</span>}
                {lateRisk && <span className="text-amber-600 ml-1.5"><AlertTriangle className="h-3 w-3 inline" /> 在途{fmtD(latestEta)}到·恐赶不上</span>}
              </span>
            </div>
          )
        })}
      </div>

      {/* 核心料位置明细 */}
      <details className="mt-2">
        <summary className="text-[11px] text-slate-400 cursor-pointer hover:text-slate-600">核心料位置明细（{p.positions.length} 个位置）</summary>
        <div className="mt-1.5 space-y-1">
          {p.positions.map((pos, i) => {
            const isBottleneck = (k: 'factory' | 'stock' | 'intransit') => pos[k] === Math.min(...p.positions.map(x => x[k]))
            return (
              <div key={i} className="text-[11px] border rounded px-2 py-1.5">
                <div className="flex items-center gap-2 flex-wrap">
                  <Badge className={`text-[9px] ${pos.category?.includes('PCB') ? 'bg-blue-100 text-blue-700' : 'bg-amber-100 text-amber-700'}`}>{(pos.category || '').split(/\s/)[0]}</Badge>
                  <span className="font-medium text-slate-700">{pos.position_name}</span>
                  {pos.position_code && <span className="font-mono text-violet-600">{pos.position_code}</span>}
                  <span className="ml-auto space-x-2">
                    <span className={isBottleneck('factory') ? 'text-red-600 font-medium' : 'text-slate-500'}>
                      工厂{r0(pos.factory)}
                      {(pos.factory_missing?.length ?? 0) > 0 && (
                        <span className="text-amber-600 font-medium ml-0.5"
                          title={pos.factory_missing!.map(m => `${m.supplier}：结存${m.balance}（未录期初盘点，实际数量未知）`).join('\n')}>
                          +?
                        </span>
                      )}
                    </span>
                    <span className={isBottleneck('stock') ? 'text-red-600 font-medium' : 'text-slate-500'}>库{r0(pos.stock)}</span>
                    <span className={isBottleneck('intransit') ? 'text-red-600 font-medium' : 'text-slate-500'}>途{r0(pos.intransit)}{pos.eta ? `(${fmtD(pos.eta)}到)` : ''}</span>
                    {(pos.stock_rnd ?? 0) > 0 && (
                      <span className="text-violet-600"
                        title="研发样品采购入库的料，实物在仓但不计入量产可用量，也不参与瓶颈计算">
                        研发库{r0(pos.stock_rnd!)}
                      </span>
                    )}
                  </span>
                </div>
                <div className="text-slate-400 mt-0.5">{pos.subitems.map(s => `${s.code} ${s.name}`).join(' / ') || '未挂子件'}</div>
                {/* 在途由哪几张采购单构成、各到了多少 */}
                {(pos.intransit_pos?.length ?? 0) > 0 && (
                  <details className="mt-1">
                    <summary className="text-[10px] text-amber-700 cursor-pointer hover:text-amber-900">
                      在途 {r0(pos.intransit)} 来自 {pos.intransit_pos!.length} 张采购单 ▸
                    </summary>
                    <div className="mt-1 rounded border border-amber-200 overflow-hidden">
                      <table className="w-full text-[10px]">
                        <thead className="bg-amber-50 text-amber-800">
                          <tr>
                            <th className="text-left px-1.5 py-1 font-medium">采购单</th>
                            <th className="text-left px-1.5 py-1 font-medium">供应商</th>
                            <th className="text-right px-1.5 py-1 font-medium">订购</th>
                            <th className="text-right px-1.5 py-1 font-medium">已到</th>
                            <th className="text-right px-1.5 py-1 font-medium">在途</th>
                            <th className="text-left px-1.5 py-1 font-medium">交期</th>
                          </tr>
                        </thead>
                        <tbody>
                          {pos.intransit_pos!.map(po => (
                            <tr key={po.po_no + po.po_record_id} className="border-t border-amber-100">
                              <td className="px-1.5 py-1">
                                <a href={`/erp/procurement/dashboard?q=${encodeURIComponent(po.po_no)}`}
                                  target="_blank" rel="noopener noreferrer"
                                  className="font-mono text-blue-600 hover:underline">{po.po_no || '—'}</a>
                              </td>
                              <td className="px-1.5 py-1 text-slate-500 truncate max-w-[120px]" title={po.supplier}>{po.supplier || '—'}</td>
                              <td className="px-1.5 py-1 text-right font-mono">{r0(po.ordered)}</td>
                              <td className="px-1.5 py-1 text-right font-mono text-emerald-700">{po.received ? r0(po.received) : '—'}</td>
                              <td className="px-1.5 py-1 text-right font-mono text-amber-700 font-medium">{r0(po.remain)}</td>
                              <td className="px-1.5 py-1 text-slate-500">{po.due ? fmtD(po.due) : '—'}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </details>
                )}
                {(pos.factory_missing?.length ?? 0) > 0 && (
                  <div className="mt-1 text-[10px] text-amber-700 bg-amber-50 border border-amber-200 rounded px-1.5 py-1">
                    ⚠ 工厂数不完整：
                    {pos.factory_missing!.map(m => `${m.supplier}(${m.subitem_code} 账面${m.balance})`).join('、')}
                    　未录期初盘点，这部分料的真实数量未知，**没有**计入上面的「工厂」数
                  </div>
                )}
              </div>
            )
          })}
          <div className="text-[10px] text-slate-400">红色=该池瓶颈位置（决定可成数量）。位置内多子件已取合计。</div>
        </div>
      </details>
    </div>
  )
}
