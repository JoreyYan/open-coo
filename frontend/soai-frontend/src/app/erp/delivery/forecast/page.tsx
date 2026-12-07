'use client'

// 客户 Forecast → 物料需求与采购建议(第一期)。
// 不动 /erp/delivery/planning 的结果(每日派工靠它催料),这里另算一层:
// 真实未交订单 + 状态「预测」的 Forecast(同产品同月份订单先抵预测)→ 成品先抵 → BOM 展开 →
// 按子件跨产品汇总 → 扣 在库/已发工厂/在途(按交期落月)→ 每月净缺口 = 建议采购量。
// 第一期不考虑采购周期和起订量,建议量不取整。

import { useCallback, useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { Textarea } from '@/components/ui/textarea'
import { ArrowLeft, Loader2, RefreshCw, Download, AlertTriangle, CalendarRange, Upload, Plus, Trash2, Search } from 'lucide-react'
import { useWwApi } from '@/lib/ww-kitting'

// ---------- 类型 ----------
interface Forecast { id: string; product_name: string | null; part_no: string | null; customer: string | null; month: string; qty: number; status: string; note: string | null; created_by: string | null; updated_at?: string }
interface CatalogItem { product_name: string; part_no: string; customer: string; has_bom: boolean }
interface ImportRow { product_name: string; part_no: string | null; customer: string | null; month: string; qty: number; old_qty: number | null; action: 'create' | 'update' | 'same'; has_bom: boolean; line: number }
interface ImportErr { line: number; text: string; error: string }
interface PoRow { po_no: string; supplier: string; remain: number; due: number | null; month: string | null; kind: string; concession: boolean }
interface SubSupply { code: string; name: string; approved: boolean; stock: number; factory: number; intransit: number; intransit_after: number; no_eta: number; overdue_po: number; stock_rnd: number; allocated: number; left: number; factory_missing: { supplier: string; balance: number }[]; pos: PoRow[]; supplier: { supplier: string; po_no: string; date: number | null } | null }
interface UseRow { product: string; position_name: string; position_code: string; category: string; unit_qty: number; loss_rate: number; euq: number; order_qty: number; forecast_qty: number }
interface MatMonth { month: string; order: number; forecast: number; gross: number; used: number; short: number; need_buy: number; expedite: number }
interface Material {
  key: string; kind: 'single' | 'alternate' | 'unapproved'; codes: string[]; conc_codes: string[]; name: string; category: string
  buy_code: string | null; buy_name: string; supplier: { supplier: string; po_no: string; date: number | null } | null
  used_in: UseRow[]; months: MatMonth[]; order_total: number; forecast_total: number; gross_total: number
  supply: { stock: number; factory: number; intransit: number; concession: number; intransit_after: number; stock_rnd: number }
  allocated: number; net_shortage: number; suggest_qty: number; expedite_max: number; subitems: SubSupply[]; flags: string[]
}
interface ProdMonth { month: string; order: number; forecast: number; consumed: number; forecast_open: number; finished_used: number; net_order: number; net_forecast: number }
interface ProdRow { product: string; part_no: string; has_bom: boolean; finished: number; finished_used: number; months: ProdMonth[]; order_total: number; forecast_total: number; forecast_open_total: number; net_total: number; overdue_qty: number; no_due_qty: number; beyond_qty: number }
interface Excluded extends UseRow { reason: string; codes: string[]; names: string[]; months: { month: string; order: number; forecast: number }[] }
interface SupItem { key: string; code: string | null; name: string; kind: string; alternates: string[]; need_by: number[]; gross: number[]; suggest_qty: number; gross_total: number; last_po: string | null }
interface SupRow { supplier: string; items: SupItem[]; suggest_total: number; gross_total: number }
interface FcBrief { id: string; product_name: string | null; part_no: string | null; customer: string | null; month: string; qty: number }
interface Req {
  months: string[]; products: ProdRow[]; materials: Material[]; excluded: Excluded[]; no_source: (UseRow & { codes: string[] })[]
  suppliers: SupRow[]; unbound_products: string[]; generated_at: string
  forecasts: { counted: number; stale: FcBrief[]; beyond: FcBrief[]; unresolved: FcBrief[]; inactive: number }
  totals: { order: number; forecast: number; forecast_open: number; materials_short: number; materials_expedite: number }
  forecast_table_missing?: boolean; warning?: string
}

// ---------- 小工具 ----------
const STATUSES = ['预测', '已转正式', '取消']
const fq = (n: number | null | undefined) => {
  const v = Number(n || 0)
  if (Math.abs(v) < 1e-9) return '0'
  return Number.isInteger(v) ? v.toLocaleString() : v.toLocaleString(undefined, { maximumFractionDigits: 2 })
}
const ml = (m: string) => `${m.slice(2, 4)}/${m.slice(5)}`
function fmtD(ms: number | null) { if (!ms) return '—'; const d = new Date(ms); return `${d.getFullYear() % 100}/${d.getMonth() + 1}/${d.getDate()}` }
function thisMonth() { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}` }
function addMonths(ym: string, k: number) { const t = Number(ym.slice(0, 4)) * 12 + Number(ym.slice(5)) - 1 + k; return `${Math.floor(t / 12)}-${String(t % 12 + 1).padStart(2, '0')}` }
function csvCell(v: string | number | null | undefined) { const s = v === null || v === undefined ? '' : String(v); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s }
function downloadCsv(name: string, rows: (string | number | null)[][]) {
  const blob = new Blob(['﻿' + rows.map(r => r.map(csvCell).join(',')).join('\n')], { type: 'text/csv;charset=utf-8' })
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name; a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 1000)
}
const KIND_BADGE: Record<string, { label: string; cls: string }> = {
  single: { label: '单一来源', cls: 'bg-slate-100 text-slate-600' },
  alternate: { label: '替代位', cls: 'bg-blue-100 text-blue-700' },
  unapproved: { label: '未承认·特采', cls: 'bg-red-100 text-red-700' },
}

type Tab = 'forecast' | 'materials' | 'suppliers'

export default function ForecastPage() {
  const { authenticatedFetch } = useWwApi()
  const api = useCallback(async (path: string, init?: { method?: string; body?: unknown }) => {
    const r = await authenticatedFetch(path, {
      method: init?.method || 'GET', cache: 'no-store',
      headers: { 'Content-Type': 'application/json' },
      ...(init?.body === undefined ? {} : { body: JSON.stringify(init.body) }),
    })
    const d = await r.json().catch(() => ({ success: false, error: `请求失败(${r.status})` }))
    return { ok: r.ok && d.success !== false, status: r.status, data: d }
  }, [authenticatedFetch])

  const [tab, setTab] = useState<Tab>('materials')
  const [months, setMonths] = useState(6)
  const [req, setReq] = useState<Req | null>(null)
  const [reqLoading, setReqLoading] = useState(true)
  const [reqErr, setReqErr] = useState('')
  const [fcs, setFcs] = useState<Forecast[]>([])
  const [fcErr, setFcErr] = useState('')
  const [tableMissing, setTableMissing] = useState(false)
  const [catalog, setCatalog] = useState<CatalogItem[]>([])

  const loadReq = useCallback(async () => {
    setReqLoading(true); setReqErr('')
    try {
      const { ok, data } = await api(`/api/erp/delivery/material-requirements?months=${months}`)
      if (ok) setReq(data as Req); else setReqErr(data.error || '加载失败')
    } catch (e) { setReqErr(String(e)) } finally { setReqLoading(false) }
  }, [api, months])

  const loadFcs = useCallback(async () => {
    setFcErr('')
    try {
      const { ok, status, data } = await api('/api/erp/forecast-orders')
      if (ok) { setFcs(data.items || []); setTableMissing(false) }
      else { setFcErr(data.error || '加载失败'); setTableMissing(status === 503 && !!data.table_missing) }
    } catch (e) { setFcErr(String(e)) }
  }, [api])

  useEffect(() => { loadReq() }, [loadReq])
  useEffect(() => { loadFcs() }, [loadFcs])
  useEffect(() => {
    api('/api/erp/forecast-orders/catalog').then(({ ok, data }) => { if (ok) setCatalog(data.items || []) }).catch(() => {})
  }, [api])

  const onForecastChanged = useCallback(() => { loadFcs(); loadReq() }, [loadFcs, loadReq])

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-7xl mx-auto space-y-4">
        <div className="flex items-center gap-3 flex-wrap">
          <Link href="/erp/delivery/planning"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" /> 物料规划</Button></Link>
          <div className="flex-1 min-w-[260px]">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2"><CalendarRange className="h-6 w-6 text-violet-600" /> Forecast · 物料需求</h1>
            <p className="text-sm text-slate-500">真实未交订单 + 客户 Forecast（同产品同月份订单先抵预测）→ 成品先抵 → BOM 展开 → 按子件跨产品汇总扣供给 → 按月净缺口</p>
          </div>
          <label className="text-xs text-slate-500 flex items-center gap-1">规划期
            <select value={months} onChange={e => setMonths(Number(e.target.value))} className="h-8 border rounded px-1 text-sm bg-white">
              {[3, 6, 9, 12].map(n => <option key={n} value={n}>{n} 个月</option>)}
            </select>
          </label>
          <Button variant="outline" size="sm" className="gap-1" onClick={() => { loadReq(); loadFcs() }} disabled={reqLoading}>
            <RefreshCw className={`h-4 w-4 ${reqLoading ? 'animate-spin' : ''}`} />刷新
          </Button>
        </div>

        {(tableMissing || req?.forecast_table_missing) && (
          <div className="bg-amber-50 text-amber-800 rounded-lg px-4 py-2 text-sm flex items-start gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
            <span>Forecast 表还没建（需要仓库负责人在 Supabase 执行 <code className="font-mono">backend/sql/forecast_order.sql</code>）。物料需求暂时只按真实订单算，Forecast 录入不可用。</span>
          </div>
        )}

        <div className="flex gap-1 border-b">
          {([['forecast', `Forecast 录入（${fcs.filter(f => f.status === '预测').length}）`], ['materials', '物料需求表'], ['suppliers', '按供应商汇总']] as [Tab, string][]).map(([k, label]) => (
            <button key={k} onClick={() => setTab(k)}
              className={`px-4 py-2 text-sm -mb-px border-b-2 ${tab === k ? 'border-violet-600 text-violet-700 font-medium' : 'border-transparent text-slate-500 hover:text-slate-700'}`}>{label}</button>
          ))}
        </div>

        {tab === 'forecast' && <ForecastTab api={api} fcs={fcs} err={fcErr} disabled={tableMissing} catalog={catalog} onChanged={onForecastChanged} />}
        {tab !== 'forecast' && (
          reqLoading && !req ? <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /><div className="text-xs mt-2">要读飞书仓库/采购/订单表，通常要一两分钟，请别关页面</div></div>
            : reqErr ? <div className="bg-red-50 text-red-700 rounded-lg px-4 py-3 text-sm">{reqErr}</div>
              : req ? (tab === 'materials' ? <MaterialsTab req={req} /> : <SuppliersTab req={req} />) : null
        )}
      </div>
    </div>
  )
}

// ==================== Forecast 录入 ====================

type Api = (path: string, init?: { method?: string; body?: unknown }) => Promise<{ ok: boolean; status: number; data: any }>  // eslint-disable-line @typescript-eslint/no-explicit-any

function ForecastTab({ api, fcs, err, disabled, catalog, onChanged }: { api: Api; fcs: Forecast[]; err: string; disabled: boolean; catalog: CatalogItem[]; onChanged: () => void }) {
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)
  // 单条新增
  const [product, setProduct] = useState('')
  const [customer, setCustomer] = useState('')
  const [month, setMonth] = useState(addMonths(thisMonth(), 1))
  const [qty, setQty] = useState('')
  const [note, setNote] = useState('')
  // 粘贴导入
  const [text, setText] = useState('')
  const [impCustomer, setImpCustomer] = useState('')
  const [preview, setPreview] = useState<{ rows: ImportRow[]; errors: ImportErr[]; summary: Record<string, number> } | null>(null)
  // 列表
  const [showAll, setShowAll] = useState(false)
  const [q, setQ] = useState('')

  const cat = useMemo(() => Object.fromEntries(catalog.map(c => [c.product_name, c])), [catalog])

  const add = async () => {
    if (!product || !qty) { setMsg('请选产品并填数量'); return }
    setBusy(true); setMsg('')
    const { ok, data } = await api('/api/erp/forecast-orders', { method: 'POST', body: { product_name: product, part_no: cat[product]?.part_no || null, customer: customer || cat[product]?.customer || null, month, qty, note } })
    setBusy(false)
    if (!ok) { setMsg(data.error || '保存失败'); return }
    setQty(''); setNote(''); setMsg(`已添加：${product} ${month} ${fq(Number(data.item?.qty))}`); onChanged()
  }

  const runImport = async (dry: boolean) => {
    if (!text.trim()) { setMsg('先粘贴内容'); return }
    setBusy(true); setMsg('')
    const { ok, data } = await api('/api/erp/forecast-orders/import', { method: 'POST', body: { text, customer: impCustomer || null, dry_run: dry } })
    setBusy(false)
    if (dry) {
      if (data.rows) setPreview({ rows: data.rows, errors: data.errors || [], summary: data.summary || {} })
      else setMsg(data.error || '解析失败')
      return
    }
    if (!ok && !data.written) { setMsg(data.error || (data.failed?.length ? `有 ${data.failed.length} 条没写进去` : '导入失败')); return }
    setMsg(`已导入：新增 ${data.summary?.create || 0}，覆盖 ${data.summary?.update || 0}，未变 ${data.summary?.same || 0}${data.failed?.length ? `；失败 ${data.failed.length}` : ''}`)
    setPreview(null); setText(''); onChanged()
  }

  const update = async (f: Forecast, body: Partial<Forecast>) => {
    const { ok, data } = await api(`/api/erp/forecast-orders/${f.id}`, { method: 'PUT', body })
    if (!ok) { setMsg(data.error || '保存失败'); return }
    onChanged()
  }
  const remove = async (f: Forecast) => {
    if (!window.confirm(`删除 ${f.product_name} ${f.month} 的 Forecast（${fq(f.qty)}）？`)) return
    const { ok, data } = await api(`/api/erp/forecast-orders/${f.id}`, { method: 'DELETE' })
    if (!ok) { setMsg(data.error || '删除失败'); return }
    onChanged()
  }

  // 矩阵:产品+客户 × 月份(只看「预测」)
  const active = fcs.filter(f => f.status === '预测')
  const cur = thisMonth()
  const mats = useMemo(() => {
    const s = q.trim().toLowerCase()
    const rows = new Map<string, { product: string; customer: string; part_no: string; cells: Record<string, Forecast> }>()
    for (const f of active) {
      const p = f.product_name || f.part_no || '?'
      if (s && !`${p} ${f.part_no || ''} ${f.customer || ''}`.toLowerCase().includes(s)) continue
      const k = `${p}\u0000${f.customer || ''}`
      if (!rows.has(k)) rows.set(k, { product: p, customer: f.customer || '', part_no: f.part_no || '', cells: {} })
      rows.get(k)!.cells[f.month] = f
    }
    return [...rows.values()].sort((a, b) => a.product.localeCompare(b.product) || a.customer.localeCompare(b.customer))
  }, [active, q])
  const cols = useMemo(() => {
    const set = new Set(active.map(f => f.month))
    for (let i = 0; i < 6; i++) set.add(addMonths(cur, i))
    return [...set].sort()
  }, [active, cur])
  const others = fcs.filter(f => f.status !== '预测' || f.month < cur)

  return (
    <div className="space-y-4">
      {err && !disabled && <div className="bg-red-50 text-red-700 rounded-lg px-4 py-2 text-sm">{err}</div>}
      {msg && <div className="bg-violet-50 text-violet-800 rounded-lg px-4 py-2 text-sm">{msg}</div>}

      <div className="grid md:grid-cols-2 gap-4">
        <div className="bg-white rounded-xl shadow-sm p-4 space-y-3">
          <div className="font-medium text-slate-800 flex items-center gap-1.5"><Plus className="h-4 w-4" />添加一条</div>
          <div className="grid grid-cols-2 gap-2 text-sm">
            <label className="col-span-2 text-xs text-slate-500">产品
              <select value={product} onChange={e => { setProduct(e.target.value); setCustomer(cat[e.target.value]?.customer || '') }}
                className="mt-0.5 w-full h-9 border rounded px-2 text-sm bg-white" disabled={disabled}>
                <option value="">— 选产品 —</option>
                {catalog.map(c => <option key={c.product_name} value={c.product_name}>{c.product_name}{c.part_no ? ` · ${c.part_no}` : ''}{c.has_bom ? '' : '（未绑BOM）'}</option>)}
              </select>
            </label>
            <label className="text-xs text-slate-500">月份<Input type="month" value={month} onChange={e => setMonth(e.target.value)} className="mt-0.5 h-9" disabled={disabled} /></label>
            <label className="text-xs text-slate-500">数量（成品）<Input value={qty} onChange={e => setQty(e.target.value)} placeholder="如 5000" className="mt-0.5 h-9" disabled={disabled} /></label>
            <label className="text-xs text-slate-500">客户<Input value={customer} onChange={e => setCustomer(e.target.value)} className="mt-0.5 h-9" disabled={disabled} /></label>
            <label className="text-xs text-slate-500">备注<Input value={note} onChange={e => setNote(e.target.value)} className="mt-0.5 h-9" disabled={disabled} /></label>
          </div>
          {product && cat[product] && !cat[product].has_bom && <div className="text-xs text-amber-700">这个产品还没绑 BOM，会列在「未绑 BOM」里，不展开到物料。</div>}
          <Button size="sm" onClick={add} disabled={busy || disabled}>{busy ? <Loader2 className="h-4 w-4 animate-spin" /> : '添加'}</Button>
        </div>

        <div className="bg-white rounded-xl shadow-sm p-4 space-y-3">
          <div className="font-medium text-slate-800 flex items-center gap-1.5"><Upload className="h-4 w-4" />粘贴客户 Forecast</div>
          <div className="text-xs text-slate-500 leading-relaxed">
            从 Excel 直接复制。两种格式都认：<b>矩阵</b>（首行 料号 + 各月份，如 <code>2026-11</code> / <code>Nov-26</code> / <code>11月</code>；中间的品名、合计列会忽略）或<b>逐行</b>（料号或产品、月份、数量[、客户]）。
            料号可以是智子料号、客户料号或产品名。<b>同客户同产品同月份已有的会被覆盖</b>（新一版顶掉旧版），空格子不动，填 0 表示该月清零。
          </div>
          <Textarea value={text} onChange={e => { setText(e.target.value); setPreview(null) }} rows={6} className="font-mono text-xs"
            placeholder={'料号\t2026-11\t2026-12\t2027-01\nSP-0001\t5000\t6000\t4000'} disabled={disabled} />
          <div className="flex items-center gap-2 flex-wrap">
            <Input value={impCustomer} onChange={e => setImpCustomer(e.target.value)} placeholder="客户（每行没写客户时用这个）" className="h-8 w-56 text-sm" disabled={disabled} />
            <Button size="sm" variant="outline" onClick={() => runImport(true)} disabled={busy || disabled}>预览</Button>
            {preview && preview.rows.some(r => r.action !== 'same') && <Button size="sm" onClick={() => runImport(false)} disabled={busy}>确认导入</Button>}
          </div>
          {preview && (
            <div className="text-xs space-y-1.5">
              <div className="text-slate-600">新增 {preview.summary.create || 0} · 覆盖 {preview.summary.update || 0} · 未变 {preview.summary.same || 0}{preview.errors.length ? ` · 认不出 ${preview.errors.length}` : ''}</div>
              <div className="max-h-56 overflow-auto border rounded">
                <table className="w-full">
                  <thead className="bg-slate-50 text-slate-500 sticky top-0"><tr><th className="text-left px-2 py-1">产品</th><th className="text-left px-2 py-1">客户</th><th className="px-2 py-1">月份</th><th className="text-right px-2 py-1">数量</th><th className="text-left px-2 py-1">动作</th></tr></thead>
                  <tbody>
                    {preview.rows.map((r, i) => (
                      <tr key={i} className="border-t">
                        <td className="px-2 py-0.5">{r.product_name}{!r.has_bom && <span className="text-amber-600 ml-1">未绑BOM</span>}</td>
                        <td className="px-2 py-0.5 text-slate-500">{r.customer || '—'}</td>
                        <td className="px-2 py-0.5 text-center font-mono">{r.month}</td>
                        <td className="px-2 py-0.5 text-right font-mono">{fq(r.qty)}</td>
                        <td className="px-2 py-0.5">{r.action === 'create' ? <span className="text-emerald-700">新增</span> : r.action === 'update' ? <span className="text-amber-700">覆盖（原 {fq(r.old_qty)}）</span> : <span className="text-slate-400">未变</span>}</td>
                      </tr>
                    ))}
                    {preview.errors.map((e, i) => (
                      <tr key={`e${i}`} className="border-t bg-red-50 text-red-700"><td className="px-2 py-0.5" colSpan={5}>第 {e.line} 行：{e.error}{e.text ? `（${e.text}）` : ''}</td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      </div>

      <div className="bg-white rounded-xl shadow-sm p-4 space-y-2">
        <div className="flex items-center gap-2 flex-wrap">
          <div className="font-medium text-slate-800">当前 Forecast（状态「预测」）</div>
          <span className="text-xs text-slate-400">格子里改数量，离开格子即保存；清空 = 删除该月</span>
          <div className="relative ml-auto">
            <Search className="absolute left-2 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-slate-400" />
            <Input value={q} onChange={e => setQ(e.target.value)} placeholder="搜产品/料号/客户" className="h-8 pl-7 w-52 text-sm" />
          </div>
        </div>
        {mats.length === 0 ? <div className="text-sm text-slate-400 py-6 text-center">还没有 Forecast</div> : (
          <div className="overflow-x-auto">
            <table className="text-xs w-full">
              <thead className="text-slate-500 bg-slate-50">
                <tr><th className="text-left px-2 py-1.5 sticky left-0 bg-slate-50">产品</th><th className="text-left px-2 py-1.5">客户</th>
                  {cols.map(m => <th key={m} className={`px-1 py-1.5 font-mono ${m < cur ? 'text-slate-300' : ''}`}>{ml(m)}</th>)}
                  <th className="text-right px-2 py-1.5">合计</th></tr>
              </thead>
              <tbody>
                {mats.map(r => (
                  <tr key={r.product + r.customer} className="border-t">
                    <td className="px-2 py-1 sticky left-0 bg-white"><div className="font-medium text-slate-800">{r.product}</div>{r.part_no && <div className="text-[10px] text-slate-400 font-mono">{r.part_no}</div>}</td>
                    <td className="px-2 py-1 text-slate-500">{r.customer || '—'}</td>
                    {cols.map(m => <MatrixCell key={m} f={r.cells[m]} stale={m < cur} onSave={async v => {
                      const f = r.cells[m]
                      if (f && v === null) { await api(`/api/erp/forecast-orders/${f.id}`, { method: 'DELETE' }); onChanged(); return }
                      if (f && v !== null) { await update(f, { qty: v }); return }
                      if (!f && v !== null) {
                        const { ok, data } = await api('/api/erp/forecast-orders', { method: 'POST', body: { product_name: r.product, part_no: r.part_no || null, customer: r.customer || null, month: m, qty: v } })
                        if (!ok) setMsg(data.error || '保存失败'); else onChanged()
                      }
                    }} />)}
                    <td className="px-2 py-1 text-right font-mono font-medium" title="本月起(已过期的月份不算)">{fq(Object.values(r.cells).filter(f => f.month >= cur).reduce((s, f) => s + Number(f.qty || 0), 0))}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <div className="pt-2">
          <button className="text-xs text-slate-500 hover:text-slate-700" onClick={() => setShowAll(!showAll)}>{showAll ? '▾' : '▸'} 全部记录（含已转正式 / 取消 / 已过期，{fcs.length} 条）· 改状态 / 删除</button>
          {showAll && (
            <div className="mt-2 overflow-x-auto">
              <table className="text-xs w-full">
                <thead className="bg-slate-50 text-slate-500"><tr><th className="text-left px-2 py-1">月份</th><th className="text-left px-2 py-1">产品</th><th className="text-left px-2 py-1">料号</th><th className="text-left px-2 py-1">客户</th><th className="text-right px-2 py-1">数量</th><th className="px-2 py-1">状态</th><th className="text-left px-2 py-1">备注</th><th className="text-left px-2 py-1">录入</th><th /></tr></thead>
                <tbody>
                  {[...fcs].sort((a, b) => (a.month + (a.product_name || '')).localeCompare(b.month + (b.product_name || ''))).map(f => (
                    <tr key={f.id} className={`border-t ${others.includes(f) ? 'text-slate-400' : ''}`}>
                      <td className="px-2 py-1 font-mono">{f.month}{f.month < cur && f.status === '预测' && <span className="ml-1 text-amber-600">已过期</span>}</td>
                      <td className="px-2 py-1">{f.product_name || '—'}</td>
                      <td className="px-2 py-1 font-mono">{f.part_no || '—'}</td>
                      <td className="px-2 py-1">{f.customer || '—'}</td>
                      <td className="px-2 py-1 text-right font-mono">{fq(f.qty)}</td>
                      <td className="px-2 py-1 text-center">
                        <select value={f.status} onChange={e => update(f, { status: e.target.value })} className="h-6 border rounded px-1 text-xs bg-white">
                          {STATUSES.map(s => <option key={s}>{s}</option>)}
                        </select>
                      </td>
                      <td className="px-2 py-1">{f.note || ''}</td>
                      <td className="px-2 py-1">{f.created_by || ''}</td>
                      <td className="px-2 py-1"><button onClick={() => remove(f)} className="text-slate-400 hover:text-red-600" title="删除"><Trash2 className="h-3.5 w-3.5" /></button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <div className="text-[11px] text-slate-400 mt-1">「已转正式」= 已变成订单表里的真订单，需求由订单带，不再计入；「取消」不计入。</div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

function MatrixCell({ f, stale, onSave }: { f?: Forecast; stale: boolean; onSave: (v: number | null) => Promise<void> }) {
  const init = f ? String(Number(f.qty)) : ''
  const [v, setV] = useState(init)
  const [saving, setSaving] = useState(false)
  useEffect(() => { setV(init) }, [init])
  const commit = async () => {
    const t = v.replace(/[,\s，]/g, '')
    if (t === init) return
    if (t !== '' && !(Number(t) >= 0)) { setV(init); return }
    setSaving(true)
    try { await onSave(t === '' ? null : Number(t)) } finally { setSaving(false) }
  }
  return (
    <td className="px-0.5 py-0.5">
      <input value={v} onChange={e => setV(e.target.value)} onBlur={commit} onKeyDown={e => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur() }}
        className={`w-16 h-7 text-right font-mono text-xs border rounded px-1 ${saving ? 'bg-violet-50' : f ? 'bg-white' : 'bg-slate-50'} ${stale ? 'text-slate-400' : ''}`} />
    </td>
  )
}

// ==================== 物料需求表 ====================

function MaterialsTab({ req }: { req: Req }) {
  const [q, setQ] = useState('')
  const [onlyShort, setOnlyShort] = useState(true)
  const [open, setOpen] = useState<string | null>(null)
  const t = req.totals
  const view = useMemo(() => {
    const s = q.trim().toLowerCase()
    return req.materials.filter(m => (!onlyShort || m.suggest_qty > 0 || m.expedite_max > 0)
      && (!s || `${m.key} ${m.name} ${m.supplier?.supplier || ''} ${m.used_in.map(u => u.product).join(' ')}`.toLowerCase().includes(s)))
  }, [req.materials, q, onlyShort])
  const fs = req.forecasts

  return (
    <div className="space-y-4">
      {req.warning && <div className="bg-amber-50 text-amber-800 rounded-lg px-4 py-2 text-xs">{req.warning}</div>}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <div className="bg-white rounded-lg px-4 py-3"><div className="text-xs text-slate-500">真实订单未交（规划期内）</div><div className="text-2xl font-semibold">{fq(t.order)}</div></div>
        <div className="bg-violet-50 rounded-lg px-4 py-3"><div className="text-xs text-violet-600" title="Forecast 合计里超出同月真实订单的部分">Forecast 新增需求</div><div className="text-2xl font-semibold text-violet-700">{fq(t.forecast_open)}<span className="text-xs font-normal text-violet-500 ml-1">/ 预测 {fq(t.forecast)}</span></div></div>
        <div className="bg-red-50 rounded-lg px-4 py-3"><div className="text-xs text-red-600">要新采购的料</div><div className="text-2xl font-semibold text-red-700">{t.materials_short}</div></div>
        <div className="bg-amber-50 rounded-lg px-4 py-3"><div className="text-xs text-amber-600" title="在途够数但交期晚于需要的月份">要催交期的料</div><div className="text-2xl font-semibold text-amber-700">{t.materials_expedite}</div></div>
      </div>

      {(req.unbound_products.length > 0 || fs.stale.length > 0 || fs.unresolved.length > 0 || fs.beyond.length > 0) && (
        <div className="bg-amber-50 text-amber-800 rounded-lg px-4 py-2 text-xs space-y-0.5">
          {req.unbound_products.length > 0 && <div><AlertTriangle className="h-3 w-3 inline mr-1" />有需求但没绑 BOM（不展开到物料）：{req.unbound_products.join('、')} —— 去 <Link href="/erp/bom-binding" className="underline">BOM 绑定</Link></div>}
          {fs.unresolved.length > 0 && <div>Forecast 对不上产品 {fs.unresolved.length} 条（料号不认识）：{fs.unresolved.map(f => f.part_no).join('、')}</div>}
          {fs.stale.length > 0 && <div>已过期的 Forecast {fs.stale.length} 条（月份早于本月，不计入）：可在「Forecast 录入 → 全部记录」改成已转正式或取消</div>}
          {fs.beyond.length > 0 && <div>规划期之后的 Forecast {fs.beyond.length} 条未计入（把规划期调长可看到）</div>}
        </div>
      )}

      <ProductsTable req={req} />

      <div className="bg-white rounded-xl shadow-sm p-4 space-y-2">
        <div className="flex items-center gap-3 flex-wrap">
          <div className="font-medium text-slate-800">物料需求（子件 × 月份）</div>
          <label className="text-xs text-slate-600 flex items-center gap-1"><input type="checkbox" checked={onlyShort} onChange={e => setOnlyShort(e.target.checked)} />只看要采购/要催的</label>
          <div className="relative ml-auto">
            <Search className="absolute left-2 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-slate-400" />
            <Input value={q} onChange={e => setQ(e.target.value)} placeholder="搜 ZB / 物料 / 供应商 / 产品" className="h-8 pl-7 w-60 text-sm" />
          </div>
        </div>
        <div className="text-[11px] text-slate-400">每格：上 = 毛需求（<span className="text-slate-600">订单</span> + <span className="text-violet-600">Forecast</span>），下 = <span className="text-red-600">该月要新买</span> / <span className="text-amber-600">该月缺但后面在途会到（催交期）</span>。供给 = 在库 + 已发工厂 + 规划期内在途，按子件跨产品只扣一次。</div>
        <div className="overflow-x-auto">
          <table className="text-xs w-full">
            <thead className="bg-slate-50 text-slate-500">
              <tr>
                <th className="text-left px-2 py-1.5 sticky left-0 bg-slate-50 min-w-[200px]">物料</th>
                <th className="text-left px-2 py-1.5">默认供应商</th>
                {req.months.map(m => <th key={m} className="px-2 py-1.5 font-mono text-right">{ml(m)}</th>)}
                <th className="text-right px-2 py-1.5">毛需求</th>
                <th className="text-right px-2 py-1.5" title="在库 + 已发工厂 + 规划期内在途(+特采)">可用供给</th>
                <th className="text-right px-2 py-1.5 text-red-600">建议采购</th>
              </tr>
            </thead>
            <tbody>
              {view.length === 0 && <tr><td colSpan={req.months.length + 5} className="text-center py-8 text-slate-400">{onlyShort ? '规划期内没有缺料 🎉' : '无数据'}</td></tr>}
              {view.map(m => {
                const sup = m.supply
                const totalSupply = sup.stock + sup.factory + sup.intransit + sup.concession
                const isOpen = open === m.key
                return [
                  <tr key={m.key} className={`border-t align-top cursor-pointer hover:bg-slate-50 ${isOpen ? 'bg-violet-50/40' : ''}`} onClick={() => setOpen(isOpen ? null : m.key)}>
                    <td className="px-2 py-1.5 sticky left-0 bg-white">
                      <div className="flex items-center gap-1 flex-wrap">
                        <span className="font-mono text-violet-700">{m.codes.join(' / ') || m.conc_codes.join(' / ')}</span>
                        {m.kind !== 'single' && <Badge className={`text-[9px] ${KIND_BADGE[m.kind].cls}`}>{KIND_BADGE[m.kind].label}</Badge>}
                      </div>
                      <div className="text-slate-700">{m.name}</div>
                      <div className="text-[10px] text-slate-400">{[...new Set(m.used_in.map(u => u.product))].join('、')}</div>
                      {m.flags.length > 0 && <div className="text-[10px] text-amber-600"><AlertTriangle className="h-2.5 w-2.5 inline" /> {m.flags.length} 条提示</div>}
                    </td>
                    <td className="px-2 py-1.5 text-slate-600">{m.supplier?.supplier || <span className="text-slate-300">未知</span>}{m.supplier?.po_no && <div className="text-[10px] text-slate-400 font-mono">{m.supplier.po_no}</div>}</td>
                    {m.months.map(r => (
                      <td key={r.month} className="px-2 py-1.5 text-right font-mono whitespace-nowrap">
                        {r.gross > 0 ? <div>{r.order > 0 && <span className="text-slate-700">{fq(r.order)}</span>}{r.order > 0 && r.forecast > 0 && <span className="text-slate-300">+</span>}{r.forecast > 0 && <span className="text-violet-600">{fq(r.forecast)}</span>}</div> : <div className="text-slate-200">·</div>}
                        {r.need_buy > 0 && <div className="text-red-600 font-medium">买 {fq(r.need_buy)}</div>}
                        {r.expedite > 0 && <div className="text-amber-600">催 {fq(r.expedite)}</div>}
                      </td>
                    ))}
                    <td className="px-2 py-1.5 text-right font-mono">{fq(m.gross_total)}</td>
                    <td className="px-2 py-1.5 text-right font-mono text-emerald-700">{fq(totalSupply)}</td>
                    <td className="px-2 py-1.5 text-right font-mono font-semibold text-red-700">{m.suggest_qty > 0 ? fq(m.suggest_qty) : <span className="text-slate-300">0</span>}</td>
                  </tr>,
                  isOpen && <tr key={m.key + ':d'}><td colSpan={req.months.length + 5} className="px-3 pb-3 pt-1 bg-violet-50/40"><MaterialDetail m={m} /></td></tr>,
                ]
              })}
            </tbody>
          </table>
        </div>
      </div>

      {(req.excluded.length > 0 || req.no_source.length > 0) && (
        <details className="bg-white rounded-xl shadow-sm p-4">
          <summary className="text-sm font-medium text-slate-700 cursor-pointer">不进我方采购的位置（厂供 {req.excluded.filter(e => e.reason === '厂供').length} · 服务位 {req.excluded.filter(e => e.reason === '服务位').length}{req.no_source.length ? ` · 没挂子件 ${req.no_source.length}` : ''}）</summary>
          <table className="text-xs w-full mt-2">
            <thead className="bg-slate-50 text-slate-500"><tr><th className="text-left px-2 py-1">产品</th><th className="text-left px-2 py-1">位置</th><th className="text-left px-2 py-1">子件</th><th className="text-left px-2 py-1">原因</th><th className="text-right px-2 py-1">订单用量</th><th className="text-right px-2 py-1">Forecast 用量</th></tr></thead>
            <tbody>
              {req.excluded.map((e, i) => (
                <tr key={i} className="border-t"><td className="px-2 py-1">{e.product}</td><td className="px-2 py-1">{e.position_name} <span className="font-mono text-slate-400">{e.position_code}</span></td>
                  <td className="px-2 py-1 font-mono text-slate-500">{e.codes.join(' / ') || '—'}</td><td className="px-2 py-1">{e.reason === '厂供' ? '厂供（代工厂包料）' : '服务位（加工/成品件）'}</td>
                  <td className="px-2 py-1 text-right font-mono">{fq(e.order_qty)}</td><td className="px-2 py-1 text-right font-mono text-violet-600">{fq(e.forecast_qty)}</td></tr>
              ))}
              {req.no_source.map((e, i) => (
                <tr key={`n${i}`} className="border-t bg-amber-50"><td className="px-2 py-1">{e.product}</td><td className="px-2 py-1">{e.position_name} <span className="font-mono text-slate-400">{e.position_code}</span></td>
                  <td className="px-2 py-1 font-mono text-slate-500">{e.codes.join(' / ') || '—'}</td><td className="px-2 py-1 text-amber-700">没有已承认子件，无法算要买什么</td>
                  <td className="px-2 py-1 text-right font-mono">{fq(e.order_qty)}</td><td className="px-2 py-1 text-right font-mono text-violet-600">{fq(e.forecast_qty)}</td></tr>
              ))}
            </tbody>
          </table>
        </details>
      )}
      <div className="text-[11px] text-slate-400">生成于 {new Date(req.generated_at).toLocaleString()} · 第一期建议采购量 = 净缺口，不含采购周期和起订量（第二期）。加工单在途不另算供给（用料已在「已发工厂」里）。</div>
    </div>
  )
}

function ProductsTable({ req }: { req: Req }) {
  return (
    <details className="bg-white rounded-xl shadow-sm p-4">
      <summary className="text-sm font-medium text-slate-700 cursor-pointer">产品需求：订单 vs Forecast（{req.products.length} 个产品）</summary>
      <div className="text-[11px] text-slate-400 mt-1">每格：订单 / Forecast（抵消后新增）。同月份订单先抵 Forecast；逾期和没交期的订单放第一个月，不抵 Forecast。成品在库先抵最早的需求。</div>
      <div className="overflow-x-auto mt-2">
        <table className="text-xs w-full">
          <thead className="bg-slate-50 text-slate-500"><tr><th className="text-left px-2 py-1">产品</th>{req.months.map(m => <th key={m} className="px-2 py-1 font-mono text-right">{ml(m)}</th>)}<th className="text-right px-2 py-1">成品抵</th><th className="text-right px-2 py-1">净需求</th></tr></thead>
          <tbody>
            {req.products.map(p => (
              <tr key={p.product} className="border-t align-top">
                <td className="px-2 py-1"><div className="font-medium text-slate-800">{p.product}{!p.has_bom && <span className="text-amber-600 text-[10px] ml-1">未绑BOM</span>}</div>
                  <div className="text-[10px] text-slate-400">{p.part_no}{p.overdue_qty > 0 && <span className="text-red-500 ml-1">逾期 {fq(p.overdue_qty)}</span>}{p.no_due_qty > 0 && <span className="text-amber-600 ml-1">无交期 {fq(p.no_due_qty)}</span>}{p.beyond_qty > 0 && <span className="ml-1">规划期后 {fq(p.beyond_qty)}</span>}</div></td>
                {p.months.map(m => (
                  <td key={m.month} className="px-2 py-1 text-right font-mono whitespace-nowrap" title={m.forecast ? `Forecast ${m.forecast}，被订单抵掉 ${m.consumed}` : ''}>
                    {m.order || m.forecast ? <><span>{fq(m.order)}</span><span className="text-slate-300"> / </span><span className="text-violet-600">{fq(m.forecast_open)}</span>{m.consumed > 0 && <div className="text-[10px] text-slate-400">预测{fq(m.forecast)}·抵{fq(m.consumed)}</div>}</> : <span className="text-slate-200">·</span>}
                  </td>
                ))}
                <td className="px-2 py-1 text-right font-mono text-indigo-600">{p.finished_used ? fq(p.finished_used) : ''}</td>
                <td className="px-2 py-1 text-right font-mono font-medium">{fq(p.net_total)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  )
}

function MaterialDetail({ m }: { m: Material }) {
  return (
    <div className="space-y-2 text-[11px]">
      {m.flags.length > 0 && <div className="text-amber-700 space-y-0.5">{m.flags.map((f, i) => <div key={i}>⚠ {f}</div>)}</div>}
      <div className="grid md:grid-cols-2 gap-3">
        <div>
          <div className="text-slate-500 mb-1">用在哪（有效单耗 = 单耗 ×（1+损耗））</div>
          <table className="w-full border rounded bg-white">
            <thead className="bg-slate-50 text-slate-500"><tr><th className="text-left px-1.5 py-1">产品</th><th className="text-left px-1.5 py-1">位置</th><th className="text-right px-1.5 py-1">有效单耗</th><th className="text-right px-1.5 py-1">订单用量</th><th className="text-right px-1.5 py-1">Forecast 用量</th></tr></thead>
            <tbody>{m.used_in.map((u, i) => (
              <tr key={i} className="border-t"><td className="px-1.5 py-1">{u.product}</td><td className="px-1.5 py-1">{u.position_name} <span className="font-mono text-slate-400">{u.position_code}</span></td>
                <td className="px-1.5 py-1 text-right font-mono">{fq(u.euq)}{u.loss_rate ? <span className="text-slate-400">（{fq(u.unit_qty)}+{Math.round(u.loss_rate * 1000) / 10}%）</span> : ''}</td>
                <td className="px-1.5 py-1 text-right font-mono">{fq(u.order_qty)}</td><td className="px-1.5 py-1 text-right font-mono text-violet-600">{fq(u.forecast_qty)}</td></tr>
            ))}</tbody>
          </table>
        </div>
        <div>
          <div className="text-slate-500 mb-1">各子件供给{m.kind !== 'single' ? '（替代位按位置出需求，各子件分别列）' : ''}</div>
          <table className="w-full border rounded bg-white">
            <thead className="bg-slate-50 text-slate-500"><tr><th className="text-left px-1.5 py-1">子件</th><th className="text-right px-1.5 py-1">在库</th><th className="text-right px-1.5 py-1">已发工厂</th><th className="text-right px-1.5 py-1">在途</th><th className="text-right px-1.5 py-1" title="本行实际分到的量(同一颗料被几行共用时按单一来源优先分配)">本行分到</th><th className="text-right px-1.5 py-1" title="规划期末这颗料还剩多少没被任何需求用掉">期末剩</th></tr></thead>
            <tbody>{m.subitems.map(s => (
              <tr key={s.code} className="border-t">
                <td className="px-1.5 py-1"><span className="font-mono text-violet-700">{s.code}</span> {s.name}{!s.approved && <span className="text-red-600 ml-1">未承认·特采</span>}
                  {s.supplier && <div className="text-[10px] text-slate-400">最近采购：{s.supplier.supplier} {s.supplier.po_no}</div>}</td>
                <td className="px-1.5 py-1 text-right font-mono">{fq(s.stock)}{s.stock_rnd > 0 && <div className="text-[10px] text-violet-500" title="研发样品/未验证在库，不算量产可用">研发{fq(s.stock_rnd)}</div>}</td>
                <td className="px-1.5 py-1 text-right font-mono">{fq(s.factory)}{s.factory_missing.length > 0 && <span className="text-amber-600" title={s.factory_missing.map(x => `${x.supplier} 结存 ${x.balance}(未录期初,实际未知)`).join('\n')}> +?</span>}</td>
                <td className="px-1.5 py-1 text-right font-mono">{fq(s.intransit)}{s.intransit_after > 0 && <div className="text-[10px] text-slate-400">规划期后 {fq(s.intransit_after)}</div>}</td>
                <td className="px-1.5 py-1 text-right font-mono">{fq(s.allocated)}</td>
                <td className="px-1.5 py-1 text-right font-mono text-slate-500">{fq(s.left)}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      </div>
      {m.subitems.some(s => s.pos.length > 0) && (
        <div>
          <div className="text-slate-500 mb-1">在途采购单（按交期落到月份）</div>
          <table className="w-full border rounded bg-white">
            <thead className="bg-amber-50 text-amber-800"><tr><th className="text-left px-1.5 py-1">子件</th><th className="text-left px-1.5 py-1">采购单</th><th className="text-left px-1.5 py-1">供应商</th><th className="text-right px-1.5 py-1">未到</th><th className="text-left px-1.5 py-1">交期</th><th className="text-left px-1.5 py-1">计入</th></tr></thead>
            <tbody>{m.subitems.flatMap(s => s.pos.map((p, i) => (
              <tr key={s.code + i} className="border-t">
                <td className="px-1.5 py-1 font-mono">{s.code}</td>
                <td className="px-1.5 py-1"><a href={`/erp/procurement/dashboard?q=${encodeURIComponent(p.po_no)}`} target="_blank" rel="noopener noreferrer" className="font-mono text-blue-600 hover:underline">{p.po_no || '—'}</a>{p.concession && <span className="text-red-600 ml-1">特采</span>}</td>
                <td className="px-1.5 py-1 text-slate-500">{p.supplier || '—'}</td>
                <td className="px-1.5 py-1 text-right font-mono">{fq(p.remain)}</td>
                <td className="px-1.5 py-1">{fmtD(p.due)}</td>
                <td className="px-1.5 py-1">{p.kind === 'after' ? <span className="text-slate-400">规划期后，未计入</span> : p.kind === 'no_due' ? <span className="text-amber-600">{p.month}（没交期）</span> : p.kind === 'overdue' ? <span className="text-red-600">{p.month}（交期已过）</span> : p.month}</td>
              </tr>
            )))}</tbody>
          </table>
        </div>
      )}
      <div>
        <div className="text-slate-500 mb-1">按月滚动</div>
        <table className="border rounded bg-white">
          <thead className="bg-slate-50 text-slate-500"><tr><th className="text-left px-1.5 py-1" />{m.months.map(r => <th key={r.month} className="px-2 py-1 font-mono text-right">{ml(r.month)}</th>)}</tr></thead>
          <tbody>
            {([['订单需求', 'order', ''], ['Forecast 需求', 'forecast', 'text-violet-600'], ['当月取到料', 'used', 'text-emerald-700'], ['月末欠量', 'short', 'text-slate-500'], ['要新买', 'need_buy', 'text-red-600 font-medium'], ['要催交期', 'expedite', 'text-amber-600']] as [string, keyof MatMonth, string][]).map(([label, k, cls]) => (
              <tr key={k} className="border-t"><td className="px-1.5 py-0.5 text-slate-500">{label}</td>{m.months.map(r => <td key={r.month} className={`px-2 py-0.5 text-right font-mono ${cls}`}>{Number(r[k]) ? fq(Number(r[k])) : <span className="text-slate-200">·</span>}</td>)}</tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

// ==================== 按供应商汇总 ====================

function SuppliersTab({ req }: { req: Req }) {
  const [mode, setMode] = useState<'net' | 'gross'>('net')
  const [onlyNeed, setOnlyNeed] = useState(true)
  const sups = useMemo(() => req.suppliers.map(s => ({
    ...s, items: s.items.filter(it => mode === 'gross' ? it.gross_total > 0 : (!onlyNeed || it.suggest_qty > 0)),
  })).filter(s => s.items.length > 0), [req.suppliers, mode, onlyNeed])

  const vals = (it: SupItem) => mode === 'net' ? it.need_by : it.gross
  const total = (it: SupItem) => mode === 'net' ? it.suggest_qty : it.gross_total
  const csvRows = (list: typeof sups) => {
    const head = ['供应商', 'ZB编码', '物料名称', '可替代', ...req.months, mode === 'net' ? '合计建议采购' : '合计需求', '最近采购单']
    const rows: (string | number | null)[][] = [head]
    for (const s of list) for (const it of s.items) rows.push([s.supplier, it.code, it.name, it.alternates.join(' / '), ...vals(it).map(v => Math.round(v * 1000) / 1000), Math.round(total(it) * 1000) / 1000, it.last_po])
    return rows
  }
  const stamp = new Date().toISOString().slice(0, 10)
  const label = mode === 'net' ? '物料需求_净需求' : '物料需求_毛需求'

  return (
    <div className="space-y-3">
      <div className="bg-white rounded-xl shadow-sm p-3 flex items-center gap-3 flex-wrap text-sm">
        <label className="text-xs text-slate-500 flex items-center gap-1">口径
          <select value={mode} onChange={e => setMode(e.target.value as 'net' | 'gross')} className="h-8 border rounded px-1 text-sm bg-white">
            <option value="net">净需求（扣完库存/在途后要新下单的量，按需要到货的月份）</option>
            <option value="gross">毛需求（全部用量，给供应商备产能参考）</option>
          </select>
        </label>
        {mode === 'net' && <label className="text-xs text-slate-600 flex items-center gap-1"><input type="checkbox" checked={onlyNeed} onChange={e => setOnlyNeed(e.target.checked)} />只列要新下单的料</label>}
        <Button size="sm" variant="outline" className="gap-1 ml-auto" disabled={sups.length === 0} onClick={() => downloadCsv(`${label}_全部供应商_${stamp}.csv`, csvRows(sups))}><Download className="h-4 w-4" />全部导出 CSV</Button>
      </div>
      <div className="text-[11px] text-slate-400">供应商 = 这颗料最近一次采购单的供应商（量产单优先）。未承认只能特采的料不在这里，见物料需求表。催交期看物料需求表里各张在途单自己的供应商。</div>
      {sups.length === 0 && <div className="text-center py-12 text-slate-400 text-sm">规划期内没有要新下单的料</div>}
      {sups.map(s => (
        <div key={s.supplier} className="bg-white rounded-xl shadow-sm p-4">
          <div className="flex items-center gap-2 mb-2">
            <div className="font-semibold text-slate-800">{s.supplier}</div>
            <span className="text-xs text-slate-500">{s.items.length} 颗料 · {mode === 'net' ? `建议采购合计 ${fq(s.suggest_total)}` : `需求合计 ${fq(s.gross_total)}`}</span>
            <Button size="sm" variant="ghost" className="gap-1 ml-auto h-7 text-xs" onClick={() => downloadCsv(`${label}_${s.supplier}_${stamp}.csv`, csvRows([s]))}><Download className="h-3.5 w-3.5" />导出 CSV</Button>
          </div>
          <div className="overflow-x-auto">
            <table className="text-xs w-full">
              <thead className="bg-slate-50 text-slate-500"><tr><th className="text-left px-2 py-1">ZB</th><th className="text-left px-2 py-1">物料</th>{req.months.map(m => <th key={m} className="px-2 py-1 font-mono text-right">{ml(m)}</th>)}<th className="text-right px-2 py-1">合计</th><th className="text-left px-2 py-1">最近采购单</th></tr></thead>
              <tbody>{s.items.map(it => (
                <tr key={it.key} className="border-t">
                  <td className="px-2 py-1 font-mono text-violet-700">{it.code}</td>
                  <td className="px-2 py-1">{it.name}{it.alternates.length > 0 && <div className="text-[10px] text-blue-600">替代位，也可用 {it.alternates.join(' / ')}</div>}</td>
                  {vals(it).map((v, i) => <td key={i} className={`px-2 py-1 text-right font-mono ${v > 0 && mode === 'net' ? 'text-red-600' : ''}`}>{v > 0 ? fq(v) : <span className="text-slate-200">·</span>}</td>)}
                  <td className="px-2 py-1 text-right font-mono font-semibold">{fq(total(it))}</td>
                  <td className="px-2 py-1 font-mono text-slate-400">{it.last_po || '—'}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        </div>
      ))}
    </div>
  )
}
