'use client'

import { useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Loader2, Search, Layers, Factory, Warehouse, Truck, Clock, PackageCheck, AlertTriangle } from 'lucide-react'
import { cnDateInput } from '@/lib/time'

interface PoLine { po_no: string; ordered: number; received: number; remain: number; due: number | null; supplier: string; arrival_status?: string }
interface ProcPo { po_no: string; item: string; ordered: number; received: number; remain: number; due: number | null; supplier: string }
interface Sub {
  code: string; name: string; approved?: boolean; approval_status?: string
  factory: number; stock: number; intransit: number; stock_rnd?: number
  intransit_pos?: PoLine[]
}
interface Pos {
  position_name: string; category: string
  factory: number; stock: number; intransit: number; stock_rnd?: number
  unit_qty?: number; loss_rate?: number; self_procured?: boolean
  sets_factory?: number; sets_stock?: number; sets_intransit?: number
  eta: number | null; subitems: Sub[]; intransit_pos?: PoLine[]
}
interface Src { src: string; qty: number }
interface Ord {
  order_no: string; line_no?: string; batch_no?: number | null; remain: number; qty: number; due: number | null
  covered: number; short: number; sources: Src[]
  delivered?: number; overdue?: boolean; gap?: number; cum_qty?: number; cum_delivered?: number; cum_gap?: number
  ship_first?: number | null; ship_last?: number | null; late_days?: number
}
type InfDay = [string, number, number]        // 日期, 还没到下一站的, 当天测OK的
interface InfCore {
  pending: number; core_from?: string; by_day: InfDay[]; ship_company: string; recv_company: string
  ship_last?: string | null; recv_last?: string | null; ship_passed: number; recv_seen: number
  excluded_samples?: string[]
}
interface InfFin {
  pending: number; before_fqc: number; fqc_from: string; by_day: InfDay[]
  line_company: string; line_last?: string | null; fqc_last?: string | null
  line_passed: number; fqc_seen: number; serials?: string[]
}
interface Inflight { core: InfCore | null; finished: InfFin | null }

interface Prod {
  product: string; part_no?: string
  approval?: { rev?: string; status?: string; doc_url?: string } | null
  demand_total: number; gap: number
  makeable: { finished?: number; factory: number; stock: number; intransit: number; total: number }
  positions: Pos[]
  processing_pos?: ProcPo[]
  processing_remain?: number
  orders?: Ord[]
}

// 磁芯位：产线的磁芯检数据对应哪一行（位置名或子件名带「磁芯」）
const isCorePos = (pos: Pos) =>
  /磁芯|铁芯/.test(pos.position_name) || (pos.subitems || []).some(s => /磁芯|铁芯/.test(s.name || ''))

const SRC_CLS: Record<string, string> = { '成品在库': 'text-indigo-700', '已发工厂': 'text-blue-700', '在库': 'text-emerald-700', '在途采购': 'text-amber-700' }

const r1 = (n?: number) => {
  const v = Number(n || 0)
  return Number.isInteger(v) ? v.toLocaleString() : v.toLocaleString(undefined, { maximumFractionDigits: 1 })
}
function fmtD(ms: number | null | undefined) {
  const day = ms ? cnDateInput(ms) : ''
  if (!day) return '未定'
  const [, month, date] = day.split('-').map(Number)
  return `${month}/${date}`
}

const STAGE_CLS: Record<string, string> = {
  '立项研发': 'bg-blue-100 text-blue-700',
  'DVT': 'bg-amber-100 text-amber-700',
  '量产': 'bg-emerald-100 text-emerald-700',
  '停产': 'bg-slate-200 text-slate-500',
}

export default function ProductOverviewPage() {
  const [products, setProducts] = useState<Prod[]>([])
  const [stages, setStages] = useState<Record<string, string>>({})
  const [inflight, setInflight] = useState<Record<string, Inflight>>({})
  const [loading, setLoading] = useState(true)
  const [q, setQ] = useState('')

  useEffect(() => {
    fetch('/api/erp/delivery/planning').then(r => r.json()).then(d => {
      if (d.success) setProducts(d.products || [])
    }).catch(() => {}).finally(() => setLoading(false))
    // 产线数据里的在途(原厂已检未到代工厂的磁芯 / 代工厂已测未FQC的成品)——单独拉，不拖慢主表
    fetch('/api/erp/production/inflight').then(r => r.json()).then(d => {
      if (d.success) setInflight(d.products || {})
    }).catch(() => {})
    fetch('/api/erp/project/list').then(r => r.json()).then(d => {
      if (d.success) {
        const m: Record<string, string> = {}
        for (const it of d.items || []) m[it.product_name] = it.stage
        setStages(m)
      }
    }).catch(() => {})
  }, [])

  const view = useMemo(() => {
    const s = q.trim().toLowerCase()
    return s ? products.filter(p => p.product.toLowerCase().includes(s)) : products
  }, [products, q])

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-6xl mx-auto space-y-4">
        <div className="flex items-center gap-3 flex-wrap">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
          <div className="flex-1">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
              <Layers className="h-6 w-6 text-indigo-600" /> 产品统筹
            </h1>
            <p className="text-sm text-slate-500">一个品一张卡：要交付 · 在手成品 · 加工单在途 · 委外物料 · 我库物料 · 材料采购在途（可做已按单耗折算）</p>
          </div>
          <Link href="/erp/delivery/planning"><Button variant="outline" size="sm">物料规划</Button></Link>
          <Link href="/erp/subcontract"><Button variant="outline" size="sm">委外对账</Button></Link>
        </div>

        <div className="relative max-w-md">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
          <Input placeholder="搜产品" value={q} onChange={e => setQ(e.target.value)} className="pl-9 h-9 bg-white" />
        </div>

        {loading ? <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
          : view.length === 0 ? <div className="text-center py-16 text-slate-400 text-sm">无数据</div>
          : <div className="space-y-4">{view.map(p => (
            <Card1 key={p.product} p={p} stage={stages[p.product]} inf={inflight[p.part_no || '']} />
          ))}</div>}
      </div>
    </div>
  )
}

function DayTable({ rows, a, b }: { rows: InfDay[]; a: string; b: string }) {
  if (!rows?.length) return null
  return (
    <table className="w-full text-[10px] tabular-nums mt-1">
      <thead className="text-slate-400">
        <tr><th className="text-left font-normal">日期</th><th className="text-right font-normal">{a}</th><th className="text-right font-normal">{b}</th></tr>
      </thead>
      <tbody>
        {rows.slice(0, 8).map(([d, pend, tot]) => (
          <tr key={d}>
            <td className="text-slate-500">{d.slice(5)}</td>
            <td className={`text-right font-mono ${pend > 0 ? 'text-slate-800 font-medium' : 'text-slate-300'}`}>{pend || '—'}</td>
            <td className="text-right font-mono text-slate-400">{tot}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function Card1({ p, stage, inf }: { p: Prod; stage?: string; inf?: Inflight }) {
  const [showInf, setShowInf] = useState(false)
  const mk = p.makeable
  const supply = (mk.finished ?? 0) + mk.factory + mk.stock + mk.intransit + (p.processing_remain ?? 0)
  const ok = p.demand_total <= supply
  return (
    <div className={`bg-white rounded-xl shadow-sm border-l-4 ${ok ? 'border-emerald-400' : 'border-red-400'} p-4 space-y-3`}>
      {/* 头部 六块 + 联动入口 */}
      <div className="flex items-start justify-between flex-wrap gap-2">
        <div>
          <span className="text-lg font-semibold text-slate-900">{p.product}</span>
          {p.part_no && <span className="ml-2 font-mono text-xs text-slate-400">{p.part_no}</span>}
          {stage && (
            <Link href="/erp/project">
              <Badge className={`ml-2 text-[10px] cursor-pointer ${STAGE_CLS[stage] || ''}`}>{stage}</Badge>
            </Link>
          )}
          {p.approval?.rev && (
            p.approval.doc_url
              ? <a href={p.approval.doc_url} target="_blank" rel="noopener noreferrer">
                  <Badge className={`ml-2 text-[10px] cursor-pointer ${p.approval.status === '已承认' ? 'bg-emerald-100 text-emerald-700' : 'bg-amber-100 text-amber-700'}`}>
                    承认书 {p.approval.rev} · {p.approval.status}
                  </Badge>
                </a>
              : <Badge className={`ml-2 text-[10px] ${p.approval.status === '已承认' ? 'bg-emerald-100 text-emerald-700' : 'bg-amber-100 text-amber-700'}`}>
                  承认书 {p.approval.rev} · {p.approval.status}
                </Badge>
          )}
          {!ok && <Badge className="ml-2 bg-red-100 text-red-700 text-[10px]">总供给不足</Badge>}
        </div>
        <div className="flex gap-1.5 flex-wrap text-[11px]">
          <Link href={`/erp/delivery?q=${encodeURIComponent(p.part_no || p.product)}`}
            className="px-2 py-1 rounded border border-violet-200 text-violet-700 hover:bg-violet-50">交付计划</Link>
          <Link href="/erp/subcontract"
            className="px-2 py-1 rounded border border-orange-200 text-orange-700 hover:bg-orange-50">委外对账</Link>
          <Link href="/erp/procurement/dashboard"
            className="px-2 py-1 rounded border border-blue-200 text-blue-700 hover:bg-blue-50">采购看板</Link>
        </div>
      </div>
      <div className="grid grid-cols-2 md:grid-cols-6 gap-2 text-center">
        {[
          ['要交付', p.demand_total, 'bg-slate-100 text-slate-800'],
          ['在手成品', mk.finished ?? 0, 'bg-indigo-50 text-indigo-700'],
          ['加工单在途', p.processing_remain ?? 0, 'bg-violet-50 text-violet-700'],
          ['委外料可做', mk.factory, 'bg-blue-50 text-blue-700'],
          ['我库料可做', mk.stock, 'bg-emerald-50 text-emerald-700'],
          ['在途料可做', mk.intransit, 'bg-amber-50 text-amber-700'],
        ].map(([lab, v, cls]) => (
          <div key={lab as string} className={`rounded-lg px-2 py-2 ${cls}`}>
            <div className="text-[10px] opacity-80">{lab}</div>
            <div className="text-lg font-bold font-mono">{r1(v as number)}</div>
          </div>
        ))}
      </div>

      {/* 加工单在途 */}
      {(p.processing_pos?.length ?? 0) > 0 && (
        <div>
          <div className="text-[11px] font-medium text-violet-700 mb-1 flex items-center gap-1">
            <Factory className="h-3.5 w-3.5" />给工厂下的加工单（成品在途 {r1(p.processing_remain)}）
            {(inf?.finished?.pending ?? 0) > 0 && (
              <button onClick={() => setShowInf(v => !v)}
                title={`${inf!.finished!.line_company}成品测试PASS、我方FQC还没扫到的序号数——已经做好、还没入我库的成品。\n产线最后上传 ${inf!.finished!.line_last || '—'}，FQC 最后上传 ${inf!.finished!.fqc_last || '—'}。\n只从 FQC 工位上线日 ${inf!.finished!.fqc_from} 起算；上线前测的 ${inf!.finished!.before_fqc} 颗多半早入库了，没扫过 FQC。`}
                className="px-1.5 py-0.5 rounded bg-sky-50 text-sky-700 border border-sky-200 hover:bg-sky-100">
                其中已测待入库 {r1(inf!.finished!.pending)}
                {(inf!.finished!.before_fqc ?? 0) > 0 && <span className="text-sky-400 ml-1">(FQC上线前另有{r1(inf!.finished!.before_fqc)})</span>}
              </button>
            )}
          </div>
          <div className="flex flex-wrap gap-1.5">
            {p.processing_pos!.map(x => (
              <span key={x.po_no + x.item} className="text-[11px] bg-violet-50 text-violet-800 rounded px-2 py-1">
                <b className="font-mono">{x.po_no}</b> {x.supplier?.slice(0, 4)} · 下单{r1(x.ordered)} 已收{r1(x.received)}
                <b className="text-violet-900"> 未收{r1(x.remain)}</b> · 交期{fmtD(x.due)}
              </span>
            ))}
          </div>
        </div>
      )}

      {/* BOM位置 */}
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="text-slate-400">
            <tr className="border-b">
              <th className="text-left px-2 py-1.5 font-medium">位置(单耗)</th>
              <th className="text-right px-2 py-1.5 font-medium">委外(工厂)</th>
              <th className="text-right px-2 py-1.5 font-medium">我库可用</th>
              <th className="text-right px-2 py-1.5 font-medium">不可用/研发</th>
              <th className="text-right px-2 py-1.5 font-medium" title="产线数据里已检、下一站还没见到的量：在路上或已到厂待检">已检在途</th>
              <th className="text-right px-2 py-1.5 font-medium">材料在途</th>
              <th className="text-right px-2 py-1.5 font-medium">可做(工厂/库/途)</th>
              <th className="text-left px-2 py-1.5 font-medium">材料采购单</th>
            </tr>
          </thead>
          <tbody>
            {p.positions.filter(pos => pos.self_procured !== false).map(pos => {
              // 厂供位(不自采)不展示:供应商包料,与我方统筹无关
              const own = p.positions.filter(x => x.self_procured !== false)
              const uq = pos.unit_qty || 1
              const isBott = (pos.sets_factory ?? pos.factory) === Math.min(...own.map(x => x.sets_factory ?? x.factory))
              return (
                <tr key={pos.position_name} className="border-b border-slate-100 align-top">
                  <td className="px-2 py-1.5">
                    <span className={isBott ? 'font-semibold text-red-600' : 'font-medium text-slate-700'}>{pos.position_name}</span>
                    {uq !== 1 && <span className="ml-1 text-[10px] text-slate-400">×{uq}</span>}
                    {(pos.loss_rate ?? 0) > 0 && <span className="ml-1 text-[10px] text-amber-600" title="损耗率">+{Math.round((pos.loss_rate ?? 0) * 100)}%损耗</span>}
                    {pos.self_procured === false && (
                      <span className="ml-1 text-[10px] px-1 py-0.5 rounded bg-orange-100 text-orange-700"
                        title="供应商包料,不进我方瓶颈/催料">厂供</span>
                    )}
                    <div className="text-[10px] text-slate-400 mt-0.5">
                      {pos.subitems.map(s => (
                        <span key={s.code} className="mr-1.5">
                          {s.name}
                          {s.approved === false && (
                            <span className="ml-0.5 text-amber-600 font-medium" title={`承认状态: ${s.approval_status || '未承认'}——不计入可用供给`}>
                              [未承认]
                            </span>
                          )}
                        </span>
                      ))}
                    </div>
                  </td>
                  <td className="px-2 py-1.5 text-right font-mono text-blue-700">{r1(pos.factory)}</td>
                  <td className="px-2 py-1.5 text-right font-mono text-emerald-700">{r1(pos.stock)}</td>
                  <td className="px-2 py-1.5 text-right font-mono text-violet-600">{(pos.stock_rnd ?? 0) > 0 ? r1(pos.stock_rnd) : '—'}</td>
                  <td className="px-2 py-1.5 text-right font-mono text-sky-700">
                    {isCorePos(pos) && (inf?.core?.pending ?? 0) > 0
                      ? <button onClick={() => setShowInf(v => !v)} className="underline decoration-dotted underline-offset-2 hover:text-sky-900"
                        title={`${inf!.core!.ship_company}磁芯检PASS、${inf!.core!.recv_company}磁芯检还没见过这个编号——在路上或已到厂待检。\n${inf!.core!.ship_company}最后上传 ${inf!.core!.ship_last || '—'}，${inf!.core!.recv_company}磁芯检最后上传 ${inf!.core!.recv_last || '—'}（之后到厂的还没数据）。\n已经算在材料在途里，不重复计入可做。`}>
                        {r1(inf!.core!.pending)}
                      </button>
                      : <span className="text-slate-300">—</span>}
                  </td>
                  <td className="px-2 py-1.5 text-right font-mono text-amber-700">
                    {r1(pos.intransit)}{pos.eta ? <span className="text-[10px] text-slate-400">({fmtD(pos.eta)}到)</span> : null}
                  </td>
                  <td className="px-2 py-1.5 text-right font-mono">
                    <b>{r1(pos.sets_factory)}</b> / {r1(pos.sets_stock)} / {r1(pos.sets_intransit)}
                  </td>
                  <td className="px-2 py-1.5">
                    {(pos.intransit_pos || []).slice(0, 4).map(po => (
                      <div key={po.po_no} className="text-[10px] whitespace-nowrap">
                        <span className="font-mono text-slate-600">{po.po_no}</span>
                        <span className="text-slate-400"> 订{r1(po.ordered)} 到{r1(po.received)} </span>
                        <b className="text-amber-700">余{r1(po.remain)}</b>
                        <span className={po.due ? 'text-slate-400' : 'text-red-500 font-medium'}> {fmtD(po.due)}</span>
                      </div>
                    ))}
                    {(pos.intransit_pos?.length ?? 0) > 4 && <div className="text-[10px] text-slate-400">…共{pos.intransit_pos!.length}张</div>}
                    {(pos.intransit_pos?.length ?? 0) === 0 && <span className="text-[10px] text-slate-300">无在途</span>}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>

      {/* 产线数据里的在途：已检未到的磁芯 / 已测未入库的成品（点上面的数字展开） */}
      {showInf && inf && (
        <div className="border-t pt-2 grid md:grid-cols-2 gap-3">
          {inf.core && (
            <div className="rounded-lg bg-sky-50/60 border border-sky-100 p-2">
              <div className="text-[11px] font-medium text-sky-800 flex items-center gap-1">
                <Truck className="h-3.5 w-3.5" />磁芯 已检在途 {r1(inf.core.pending)}
              </div>
              <div className="text-[10px] text-slate-500 mt-0.5 leading-relaxed">
                {inf.core.ship_company}{inf.core.core_from ? `（${inf.core.core_from}起）` : ''}磁芯检 PASS（{r1(inf.core.ship_passed)} 件）里，{inf.core.recv_company}磁芯检还没见过编号的部分（8–10月旧账已不计）。
                <br />{inf.core.ship_company} 最后上传 {inf.core.ship_last || '—'} · {inf.core.recv_company} 最后上传 {inf.core.recv_last || '—'}
                {(inf.core.excluded_samples?.length ?? 0) > 0 && <> · 已剔标准片 {inf.core.excluded_samples!.join('、')}</>}
              </div>
              <DayTable rows={inf.core.by_day} a="未到" b="当天检OK" />
            </div>
          )}
          {inf.finished && (
            <div className="rounded-lg bg-indigo-50/60 border border-indigo-100 p-2">
              <div className="text-[11px] font-medium text-indigo-800 flex items-center gap-1">
                <PackageCheck className="h-3.5 w-3.5" />成品 已测待入库 {r1(inf.finished.pending)}
                {(inf.finished.before_fqc ?? 0) > 0 && <span className="text-indigo-400 font-normal">· FQC上线前 {r1(inf.finished.before_fqc)} 不计</span>}
              </div>
              <div className="text-[10px] text-slate-500 mt-0.5 leading-relaxed">
                {inf.finished.line_company}成品测试 PASS（{r1(inf.finished.line_passed)} 件）里，我方 FQC 还没扫到序号的部分；FQC 从 {inf.finished.fqc_from} 起有数据（已扫 {r1(inf.finished.fqc_seen)}）。
                <br />产线最后上传 {inf.finished.line_last || '—'} · FQC 最后上传 {inf.finished.fqc_last || '—'}
              </div>
              <DayTable rows={inf.finished.by_day} a="未FQC" b="当天测OK" />
            </div>
          )}
        </div>
      )}

      {/* 按交期分配(原物料规划核心,并入本页) */}
      {(p.orders?.length ?? 0) > 0 && (
        <div className="border-t pt-2">
          <div className="text-[11px] text-slate-400 mb-1">
            交付排程（按交期先后排；累计跨订单累加）· 差距 = 计划 − 已交；累计差为负是缺口、为正是提前 · 实际出货优先取批次实际交付日，未填时取该批关联 INV 日期；仅未归属历史出货按 FIFO 核销 · 供给来源:成品→工厂→我库→在途
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-xs tabular-nums">
              <thead className="text-slate-400">
                <tr className="border-b">
                  <th className="text-left font-normal py-1">订单</th>
                  <th className="text-left font-normal py-1">交期</th>
                  <th className="text-right font-normal py-1">计划</th>
                  <th className="text-right font-normal py-1">已交</th>
                  <th className="text-left font-normal py-1 pl-2">实际出货</th>
                  <th className="text-right font-normal py-1">差距</th>
                  <th className="text-right font-normal py-1">累计已交</th>
                  <th className="text-right font-normal py-1">累计缺口/提前</th>
                  <th className="text-left font-normal py-1 pl-3">供给分配</th>
                </tr>
              </thead>
              <tbody>
                {p.orders!.map((o, oi) => {
                  const overdue = o.remain > 0 && o.overdue === true
                  return (
                  <tr key={oi} className="border-b border-slate-50 align-top">
                    <td className="py-1 whitespace-nowrap">
                      <Link href={`/erp/delivery?q=${encodeURIComponent(o.order_no)}`}
                        className="font-mono text-violet-700 hover:underline">{o.order_no || '—'}</Link>
                      {o.line_no && <span className="text-slate-400 ml-1">项{o.line_no}</span>}
                      {o.batch_no != null && <span className="text-[10px] ml-1 px-1 py-0.5 rounded bg-violet-100 text-violet-700">批{o.batch_no}</span>}
                    </td>
                    <td className={`py-1 whitespace-nowrap ${overdue ? 'text-red-600 font-medium' : 'text-slate-400'}`}>
                      {fmtD(o.due)}{overdue && <span className="ml-1 text-[10px]">逾期</span>}
                    </td>
                    <td className="py-1 text-right">{r1(o.qty)}</td>
                    <td className={`py-1 text-right ${(o.delivered ?? 0) > 0 ? 'text-emerald-700' : 'text-slate-300'}`}>
                      {(o.delivered ?? 0) > 0 ? r1(o.delivered) : '—'}
                    </td>
                    <td className="py-1 pl-2 whitespace-nowrap"
                      title={o.ship_first && o.ship_last && o.ship_first !== o.ship_last
                        ? `实际交付记录跨 ${fmtD(o.ship_first)} ~ ${fmtD(o.ship_last)}` : undefined}>
                      {o.ship_last
                        ? <>
                          <span className="text-slate-500">{fmtD(o.ship_last)}</span>
                          {o.ship_first && o.ship_first !== o.ship_last && <span className="text-slate-300 ml-0.5">起{fmtD(o.ship_first)}</span>}
                          {(o.late_days ?? 0) > 0 && <span className="ml-1 text-[10px] px-1 py-0.5 rounded bg-amber-50 text-amber-700">迟{o.late_days}天</span>}
                        </>
                        : <span className="text-slate-300">{(o.delivered ?? 0) > 0 ? '日期待补' : '—'}</span>}
                    </td>
                    <td className={`py-1 text-right ${(o.gap ?? 0) > 0 ? 'text-slate-700' : 'text-slate-300'}`}>
                      {(o.gap ?? 0) === 0 ? '—' : r1(o.gap)}
                    </td>
                    <td className="py-1 text-right text-slate-600">{r1(o.cum_delivered)}</td>
                    <td className={`py-1 text-right font-medium ${(o.cum_gap ?? 0) < 0 ? 'text-red-600' : 'text-emerald-700'}`}
                      title={`累计计划 ${r1(o.cum_qty)}，累计已交 ${r1(o.cum_delivered)}`}>
                      {(o.cum_gap ?? 0) < 0 ? `缺 ${r1(Math.abs(o.cum_gap ?? 0))}` : ((o.cum_gap ?? 0) > 0 ? `提前 ${r1(o.cum_gap)}` : '0')}
                    </td>
                    <td className="py-1 pl-3">
                      <span className="flex gap-1 flex-wrap items-center">
                        {o.remain > 0
                          ? <span className="text-slate-400">需{r1(o.remain)}：</span>
                          : <span className="text-slate-300">已交完</span>}
                        {o.sources.map((s, i) => (
                          <span key={i} className={`text-[10px] px-1.5 py-0.5 rounded bg-slate-50 ${SRC_CLS[s.src] || 'text-slate-500'}`}>
                            {s.src}×{r1(s.qty)}
                          </span>
                        ))}
                        {o.short > 0 && <span className="text-[10px] px-1.5 py-0.5 rounded bg-red-50 text-red-600 font-medium">缺{r1(o.short)}</span>}
                      </span>
                    </td>
                  </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
      <div className="text-[11px] text-slate-400">
        供需检查：要交付 {r1(p.demand_total)} vs 成品{r1(mk.finished)} + 加工在途{r1(p.processing_remain)} + 可做(工厂{r1(mk.factory)}·库{r1(mk.stock)}·途{r1(mk.intransit)})
        {p.gap > 0 && <span className="text-red-600 font-medium"> → 缺 {r1(p.gap)}（不含加工在途口径）</span>}
      </div>
    </div>
  )
}
