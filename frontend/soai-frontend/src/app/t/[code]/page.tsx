'use client'

// 成品码二维码落地页:https://<PUBLIC_SITE_HOST>/t/<9位码>
// 业主 2026-10-27 决定要登录才能看(之前是扫码即看):没登录先跳登录页,登录完回到这台产品。
// 接口那头同样拦(unit_trace_api._signed_in),只在页面上挡是挡不住的。
import { useCallback, useEffect, useState } from 'react'
import Link from 'next/link'
import { useParams, usePathname, useRouter } from 'next/navigation'
import { ArrowLeft, Loader2, AlertTriangle, ChevronDown, ChevronRight, RefreshCw } from 'lucide-react'
import { getApiUrl } from '@/lib/api-config'
import { useAuth } from '@/contexts/AuthContext'
import { wwAuthFetch } from '@/lib/ww-auth-fetch'
import { UnitTestDetailSheet, type UnitTestSelection } from '@/components/erp/UnitTestDetailSheet'
import { SITE } from '@/lib/site'

const LOGIN_EXPIRED = '登录已失效,请重新登录'

interface Batch {
  ww_no: string; po_no: string | null; po_line_no: number | null
  supplier_name: string | null; item_name: string | null; zb_code: string | null
  service_project: string | null; qty: number; seq_start: number; status: string; created_at: string
  first_code: string; last_code: string; in_range: boolean; seq: number
}
interface TestRec {
  timestamp: string; product_code: string | null
  company: string | null; line: string | null; station: string | null
  overall: string | null; is_valid: boolean | null; core_number: string | null
  items: Record<string, number>
  hot?: boolean              // 热机测试(NTC 7-8 在 1–50 kΩ)
  station_overall?: string   // 仅在按热机规则改判时出现(工位原判 FAIL)
}

const HOT_TIP = '热机测试：NTC（7-8 脚）在 1–50 kΩ，说明刚拉载完还热；DCR 按 ≤70 mΩ 判定'
interface LoadRun {
  run_key?: string
  started_at: string; ended_at: string | null; product_code: string | null; core_number?: string | null
  company: string | null; line: string | null; station: string | null
  voltage: number | null; current: number | null
  planned_min: number | null; dur_min: number | null
  outcome: string; outcome_label: string; reason: string; valid: boolean
  eff: number | null; in_w: number | null; out_w: number | null
  t_start: number | null; t_max: number | null
}
interface CoreInfo {
  core_number: string; source: string; entered_at: string[]
  other_units: string[]; tests: TestRec[]
}
interface PdStage {
  stage: number | null; voltage_v: number | null; frequency_hz: number | null
  rise_s: number | null; test_s: number | null; fall_s: number | null
  pd_limit_pc: number | null; current_limit_ma: number | null
}
interface PdRun {
  run_id?: string
  started_at: string; ended_at: string | null
  company: string | null; line: string | null; station: string | null
  status: string | null; status_label: string; judgment: string | null; method: number | null
  pd_max_pc: number | null; sample_count: number | null; module_model: string | null; stages: PdStage[]
}
interface UnitData {
  ok: boolean; code: string; error?: string
  batch: Batch | null; tests: TestRec[]; loadtests: LoadRun[]; cores?: CoreInfo[]; pd_tests?: PdRun[]
  errors?: Record<string, string>
}
interface IqcCheck { item?: string; standard?: string; value?: string; unit?: string; pass?: boolean; judge?: string }
interface Iqc {
  iqc_no: string; result: string | null; status: string | null
  qty: number | null; accepted_qty: number | null; rejected_qty: number | null
  date: string | null; po_no: string | null; supplier_name: string | null; checks: IqcCheck[]
}
interface IssueLine {
  material: string; material_code: string | null; qty: number; batch_number: string
  issued_at: string | null
  link_kind?: 'historical'; counterparty?: string | null
  inbound: { supplier: string | null; received_at: string | null; qty_in: number | null; iqc_tag: string | null; revoked: boolean } | null
  iqc: Iqc[]
}
interface HistoricalMaterial {
  material_code: string; name: string; unit?: string
  planned_qty?: number; received_qty?: number; returned_qty?: number; net_retained_qty?: number
  batch_number?: string; batch_kind?: 'historical_aggregation' | 'supplier'
}
interface MaterialHistory {
  schema_version: 1; ww_no: string; materials: HistoricalMaterial[]
}
interface RelatedMaterialSource {
  outbound_no: string; material: string; material_code: string; qty: number
  issued_at: string | null; counterparty: string | null; batch_number: string
}
interface Materials {
  ok: boolean; error?: string; ww_no: string | null
  plan: { material_no: string; name: string; qty: number; issued_qty: number; remaining_qty: number; has_issue_records?: boolean; related_source_count?: number }[]
  issues: { outbound_no: string; lines: IssueLine[] }[]
  history?: MaterialHistory | null; history_error?: string
  related_sources?: RelatedMaterialSource[]
}

const fmtTime = (s?: string | null) => {
  if (!s) return '—'
  const d = new Date(s)
  if (isNaN(d.getTime())) return s
  return d.toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai', hour12: false,
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  }).replace(/\//g, '-')
}

const fmtNum = (v: number) => {
  const a = Math.abs(v)
  if (a === 0) return '0'
  if (a >= 1000) return v.toFixed(1)
  if (a >= 1) return v.toFixed(3)
  if (a >= 0.001) return v.toPrecision(4)
  return v.toExponential(3)
}

const where = (r: { company: string | null; line: string | null; station: string | null }) =>
  [r.company, r.line, r.station].filter(Boolean).join(' / ') || '未标工位'

// 扫码页口径(业主 2026-10-26):同一工位(公司/产线/工段)测了多次,只展示最后一次合格的记录;
// 一次都没合格过才展示最后一次不合格。出厂端磁芯测试、代工厂磁芯检、代工厂成品、自家 FQC、PD 局放都如此。
// ERP 里照常展示全部记录(PD 在 ERP 以最后一次为准)。
interface Picked<T> { r: T; total: number; passes: number }
type Stationed = { company: string | null; line: string | null; station: string | null }
function pickLastPass<T extends Stationed>(items: T[], time: (t: T) => string, passed: (t: T) => boolean): Picked<T>[] {
  const groups = new Map<string, T[]>()
  for (const t of items) {
    const key = [t.company, t.line, t.station].map(v => v || '').join('|')
    const list = groups.get(key)
    if (list) list.push(t); else groups.set(key, [t])
  }
  const picked: Picked<T>[] = []
  for (const list of groups.values()) {
    const sorted = [...list].sort((a, b) => (time(a) || '').localeCompare(time(b) || ''))
    const passes = sorted.filter(passed)
    picked.push({ r: passes.length ? passes[passes.length - 1] : sorted[sorted.length - 1], total: sorted.length, passes: passes.length })
  }
  return picked.sort((a, b) => (time(b.r) || '').localeCompare(time(a.r) || ''))
}

// 产线/磁芯测试:标为无效数据的合格不算
const pickPerStation = (tests: TestRec[]) => pickLastPass(tests, t => t.timestamp,
  t => (t.overall || '').toUpperCase() === 'PASS' && t.is_valid !== false)
const pickPd = (runs: PdRun[]) => pickLastPass(runs, r => r.started_at, r => (r.judgment || '').toUpperCase() === 'PASS')

function pickedNote(p: Picked<unknown>) {
  if (p.total <= 1) return undefined
  return p.passes
    ? `本工位共测 ${p.total} 次，其中合格 ${p.passes} 次，显示最后一次合格`
    : `本工位共测 ${p.total} 次，均未合格，显示最后一次`
}

function Section({ title, count, unit = '条', children }: { title: string; count?: number; unit?: string; children: React.ReactNode }) {
  return (
    <section className="bg-white rounded-xl border border-slate-200 shadow-sm">
      <h2 className="px-4 pt-4 pb-2 text-[15px] font-semibold text-slate-900 flex items-center gap-2">
        {title}
        {count !== undefined && <span className="text-xs font-normal text-slate-500">{count} {unit}</span>}
      </h2>
      <div className="px-4 pb-4">{children}</div>
    </section>
  )
}

function Row({ k, v, mono }: { k: string; v?: React.ReactNode; mono?: boolean }) {
  if (v === undefined || v === null || v === '') return null
  return (
    <div className="flex gap-3 py-1.5 border-b border-slate-100 last:border-0 text-sm">
      <div className="w-[5.5rem] shrink-0 text-slate-500">{k}</div>
      <div className={`min-w-0 break-words text-slate-900 ${mono ? 'font-mono' : ''}`}>{v}</div>
    </div>
  )
}

function ResultChip({ ok, label }: { ok: boolean | null; label: string }) {
  const cls = ok === null ? 'bg-slate-100 text-slate-600'
    : ok ? 'bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200'
      : 'bg-rose-50 text-rose-700 ring-1 ring-rose-200'
  return <span className={`inline-block rounded-md px-2 py-0.5 text-xs font-semibold ${cls}`}>{label}</span>
}

function TestCard({ r, note }: { r: TestRec; note?: string }) {
  const [open, setOpen] = useState(false)
  const entries = Object.entries(r.items || {})
  const overall = (r.overall || '').toUpperCase()
  return (
    <div className={`rounded-lg border p-3 ${r.is_valid === false ? 'border-dashed border-slate-300 opacity-70' : 'border-slate-200'}`}>
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="text-sm font-medium text-slate-900">{where(r)}</div>
          <div className="text-xs text-slate-500 mt-0.5">{fmtTime(r.timestamp)}{r.product_code ? ` · ${r.product_code}` : ''}</div>
        </div>
        <div className="flex flex-col items-end gap-1 shrink-0">
          <ResultChip ok={overall === 'PASS' ? true : overall === 'FAIL' ? false : null}
            label={overall === 'PASS' ? '合格' : overall === 'FAIL' ? '不合格' : (r.overall || '无结果')} />
          {r.hot && (
            <span className="text-[11px] px-1.5 py-0.5 rounded bg-orange-50 text-orange-700 border border-orange-200"
              title={HOT_TIP + (r.station_overall ? '（工位原判 FAIL，按热机规则合格）' : '')}>热机</span>
          )}
          {r.is_valid === false && <span className="text-[11px] text-slate-500">无效数据</span>}
        </div>
      </div>
      {note && <div className="text-[11px] text-slate-500 mt-1">{note}</div>}
      {r.hot && r.station_overall && (
        <div className="text-[11px] text-orange-700 mt-1">工位原判 FAIL，热机测试按 DCR ≤70 mΩ 判为合格</div>
      )}
      {r.core_number && <div className="text-xs text-slate-500 mt-1">磁芯编号 <span className="font-mono">{r.core_number}</span></div>}
      {entries.length > 0 && (
        <>
          <button onClick={() => setOpen(o => !o)}
            className="mt-2 flex items-center gap-1 text-xs text-blue-600 active:text-blue-800">
            {open ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
            {open ? '收起测试值' : `查看 ${entries.length} 项测试值`}
          </button>
          {open && (
            <div className="mt-2 grid grid-cols-1 gap-x-4 sm:grid-cols-2">
              {entries.map(([k, v]) => (
                <div key={k} className="flex justify-between gap-2 py-1 border-b border-slate-100 text-xs font-mono">
                  <span className="text-slate-600 break-all">{k}</span>
                  <span className="text-slate-900 font-semibold">{fmtNum(v)}</span>
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  )
}

function LoadCard({ r, onOpen }: { r: LoadRun; onOpen: () => void }) {
  const good = r.outcome === 'complete'
  return (
    <div className="rounded-lg border border-slate-200 p-3">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="text-sm font-medium text-slate-900">{where(r)}</div>
          <div className="text-xs text-slate-500 mt-0.5">{fmtTime(r.started_at)}</div>
        </div>
        <div className="flex flex-col items-end gap-1 shrink-0">
          <ResultChip ok={r.outcome === 'running' ? null : good} label={r.outcome_label || r.outcome} />
          <span className={`text-[11px] ${r.valid ? 'text-emerald-700' : 'text-slate-500'}`}>{r.valid ? '有效拉载' : '非有效拉载'}</span>
        </div>
      </div>
      <div className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
        {r.voltage != null && <div><span className="text-slate-500">设定 </span>{r.voltage} V / {r.current} A</div>}
        {r.dur_min != null && <div><span className="text-slate-500">时长 </span>{r.dur_min.toFixed(1)}{r.planned_min ? ` / ${r.planned_min}` : ''} 分钟</div>}
        {r.eff != null && <div><span className="text-slate-500">稳态效率 </span>{(r.eff * 100).toFixed(2)}%</div>}
        {r.out_w != null && <div><span className="text-slate-500">输出 </span>{(r.out_w / 1000).toFixed(2)} kW</div>}
        {r.t_max != null && <div><span className="text-slate-500">最高温度 </span>{r.t_max.toFixed(1)} ℃</div>}
        {r.t_start != null && <div><span className="text-slate-500">起始温度 </span>{r.t_start.toFixed(1)} ℃</div>}
        {r.core_number && <div><span className="text-slate-500">录入磁芯号 </span><span className="font-mono">{r.core_number}</span></div>}
      </div>
      {r.reason && <div className="mt-2 text-xs text-slate-600">{r.reason}</div>}
      <button type="button" onClick={onOpen} disabled={!r.run_key}
        className="mt-3 rounded-md border border-blue-200 px-3 py-1.5 text-xs font-medium text-blue-700 hover:bg-blue-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-600 disabled:cursor-not-allowed disabled:opacity-50">
        查看拉载完整详情
      </button>
    </div>
  )
}

// 一段测试条件写成一句:2100 V · 50 Hz · 升 1s / 测 7s / 降 1s · 局放上限 10 pC · 漏电流上限 3 mA
function pdStageText(s: PdStage) {
  const sec = (v: number | null) => (v == null ? null : `${v}s`)
  const timing = [sec(s.rise_s) && `升 ${sec(s.rise_s)}`, sec(s.test_s) && `测 ${sec(s.test_s)}`, sec(s.fall_s) && `降 ${sec(s.fall_s)}`]
    .filter(Boolean).join(' / ')
  return [s.voltage_v != null && `${s.voltage_v} V`, s.frequency_hz != null && `${s.frequency_hz} Hz`, timing,
    s.pd_limit_pc != null && `局放上限 ${s.pd_limit_pc} pC`, s.current_limit_ma != null && `漏电流上限 ${s.current_limit_ma} mA`]
    .filter(Boolean).join(' · ')
}

function PdCard({ r, note, onOpen }: { r: PdRun; note?: string; onOpen: () => void }) {
  const j = (r.judgment || '').toUpperCase()
  const finished = r.status === 'complete'
  return (
    <div className="rounded-lg border border-slate-200 p-3">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="text-sm font-medium text-slate-900">{where(r)}</div>
          <div className="text-xs text-slate-500 mt-0.5">{fmtTime(r.started_at)}</div>
        </div>
        <div className="flex flex-col items-end gap-1 shrink-0">
          <ResultChip ok={j === 'PASS' ? true : j === 'FAIL' ? false : null}
            label={j === 'PASS' ? '合格' : j === 'FAIL' ? '不合格' : '无判定'} />
          {!finished && <span className="text-[11px] text-amber-700">{r.status_label || r.status}</span>}
        </div>
      </div>
      {note && <div className="text-[11px] text-slate-500 mt-1">{note}</div>}
      <div className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
        {r.pd_max_pc != null && <div><span className="text-slate-500">实测最大局放 </span>{r.pd_max_pc} pC</div>}
        {r.method != null && <div><span className="text-slate-500">测试方法 </span>方法 {r.method}</div>}
        {r.sample_count != null && <div><span className="text-slate-500">采样 </span>{r.sample_count} 点</div>}
        {r.module_model && <div><span className="text-slate-500">仪器模块 </span>{r.module_model}</div>}
      </div>
      {r.stages.length > 0 && (
        <div className="mt-2 space-y-1">
          {r.stages.map((s, i) => (
            <div key={i} className="text-xs text-slate-700">
              <span className="text-slate-500">{r.stages.length > 1 ? `第 ${s.stage ?? i + 1} 段 ` : '测试条件 '}</span>{pdStageText(s)}
            </div>
          ))}
        </div>
      )}
      <button type="button" onClick={onOpen} disabled={!r.run_id}
        className="mt-3 rounded-md border border-blue-200 px-3 py-1.5 text-xs font-medium text-blue-700 hover:bg-blue-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-600 disabled:cursor-not-allowed disabled:opacity-50">
        查看 PD 完整详情
      </button>
    </div>
  )
}

function Notice({ tone, children }: { tone: 'amber' | 'rose'; children: React.ReactNode }) {
  const cls = tone === 'rose' ? 'border-rose-200 bg-rose-50 text-rose-800' : 'border-amber-200 bg-amber-50 text-amber-800'
  return (
    <div className={`rounded-lg border p-3 text-xs flex gap-2 ${cls}`}>
      <AlertTriangle className="h-4 w-4 shrink-0" />
      <div>{children}</div>
    </div>
  )
}

const qty = (v: number | null | undefined) => (v == null ? '—' : Number.isInteger(v) ? String(v) : v.toFixed(2))

function IqcBlock({ q }: { q: Iqc }) {
  const [open, setOpen] = useState(false)
  const ok = q.result ? !/不合格|拒收|退货/.test(q.result) : null
  return (
    <div className="mt-2 rounded-md bg-slate-50 p-2">
      <div className="flex items-center justify-between gap-2">
        <div className="text-xs text-slate-600">来料检验 <span className="font-mono">{q.iqc_no}</span>{q.date ? ` · ${fmtTime(q.date).slice(0, 10)}` : ''}</div>
        <ResultChip ok={ok} label={q.result || q.status || '检验中'} />
      </div>
      <div className="mt-1 text-xs text-slate-600">
        送检 {qty(q.qty)} · 合格 {qty(q.accepted_qty)}{q.rejected_qty ? ` · 不合格 ${qty(q.rejected_qty)}` : ''}{q.po_no ? ` · 采购单 ${q.po_no}` : ''}
      </div>
      {q.checks.length > 0 && (
        <>
          <button onClick={() => setOpen(o => !o)} className="mt-1 flex items-center gap-1 text-xs text-blue-600">
            {open ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
            {open ? '收起检验项目' : `查看 ${q.checks.length} 个检验项目`}
          </button>
          {open && (
            <div className="mt-1 space-y-1">
              {q.checks.map((c, i) => (
                <div key={i} className="text-xs border-b border-slate-200 last:border-0 py-1">
                  <div className="flex justify-between gap-2">
                    <span className="text-slate-800">{c.item || '检验项'}</span>
                    <span className={c.pass === false ? 'text-rose-700 font-semibold' : 'text-emerald-700'}>
                      {c.value ? `${c.value}${c.unit || ''} ` : ''}{c.judge || (c.pass === false ? '不合格' : c.pass ? '合格' : '')}
                    </span>
                  </div>
                  {c.standard && <div className="text-slate-500 mt-0.5">标准:{c.standard}</div>}
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  )
}

function HistoricalMaterialCard({ material }: { material: HistoricalMaterial }) {
  const quantities = [
    { label: '计划', value: material.planned_qty },
    { label: '实收', value: material.received_qty },
    { label: '退回', value: material.returned_qty },
    { label: '净留用', value: material.net_retained_qty },
  ].filter(item => item.value != null)
  const hasActualQty = [material.received_qty, material.returned_qty, material.net_retained_qty].some(value => value != null)
  return <div className="rounded-lg border border-blue-100 bg-white p-3">
    <div className="text-sm font-medium text-slate-900">{material.name}</div>
    <div className="mt-0.5 font-mono text-xs text-slate-500">{material.material_code}</div>
    {quantities.length > 0 && <dl className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
      {quantities.map(item => <div key={item.label} className="rounded-md bg-slate-50 px-3 py-2">
        <dt className="text-xs text-slate-500">{item.label}</dt>
        <dd className="mt-0.5 text-lg font-semibold tabular-nums text-slate-900">
          {qty(item.value)}{material.unit && <span className="ml-1 text-xs font-normal text-slate-500">{material.unit}</span>}
        </dd>
      </div>)}
    </dl>}
    {!hasActualQty && <p className="mt-2 text-sm text-slate-500">实际数量待确认。</p>}
    <div className="mt-3 text-xs text-slate-500">
      {material.batch_number ? (material.batch_kind === 'historical_aggregation' ? '历史归集批号' : material.batch_kind === 'supplier' ? '供应商批号' : '批号') : '批号待核对'}
    </div>
    {material.batch_number && <div className="mt-0.5 break-all font-mono text-base font-semibold text-slate-900">{material.batch_number}</div>}
  </div>
}

function RelatedHistoricalIssues({ sources }: { sources: RelatedMaterialSource[] }) {
  const groups = new Map<string, { name: string; code: string; lines: RelatedMaterialSource[] }>()
  for (const source of sources) {
    const key = source.material_code || source.material
    const group = groups.get(key) || { name: source.material, code: source.material_code, lines: [] }
    group.lines.push(source)
    groups.set(key, group)
  }
  return <details className="rounded-lg border border-slate-200 bg-white">
    <summary className="cursor-pointer px-3 py-2 text-sm font-medium text-slate-700">
      相关历史出库 <span className="ml-1 text-xs font-normal text-slate-500">{sources.length} 笔</span>
    </summary>
    <div className="space-y-3 border-t border-slate-100 p-3">
      {[...groups.values()].map(group => <div key={group.code || group.name}>
        <div className="text-sm font-medium text-slate-900">{group.name}</div>
        <div className="mt-0.5 font-mono text-xs text-slate-500">{group.code}</div>
        <ul className="mt-2 divide-y divide-slate-100">
          {group.lines.map((source, index) => <li key={`${source.outbound_no}:${source.batch_number}:${index}`} className="py-2 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
              <span className="break-all font-mono text-slate-700">{source.outbound_no || '出库单号未记录'}</span>
              <span className="font-medium tabular-nums text-slate-900">出库数量 {qty(source.qty)}</span>
            </div>
            <div className="mt-1 leading-relaxed text-slate-500">
              {source.issued_at ? fmtTime(source.issued_at).slice(0, 10) : '日期未记录'} · 去向：{source.counterparty || '未记录'}
            </div>
            {source.batch_number && <div className="mt-1 break-all text-slate-500">批号 <span className="font-mono">{source.batch_number}</span></div>}
          </li>)}
        </ul>
      </div>)}
    </div>
  </details>
}

function MaterialsSection({ raw }: { raw: string }) {
  const { refreshToken } = useAuth()
  const [m, setM] = useState<Materials | null>(null)
  const [busy, setBusy] = useState(true)
  const [err, setErr] = useState('')
  const load = useCallback(async () => {
    setBusy(true); setErr('')
    try {
      const r = await wwAuthFetch(getApiUrl(`/api/public/unit-materials/${encodeURIComponent(raw)}`),
        { cache: 'no-store' }, refreshToken)
      if (r.status === 401) { setErr(LOGIN_EXPIRED); return }
      const d: Materials = await r.json()
      if (!d.ok) setErr(d.error || '发料记录暂时查不到')
      setM(d)
    } catch {
      setErr('网络不通,稍后再试')
    } finally {
      setBusy(false)
    }
  }, [raw, refreshToken])
  useEffect(() => { load() }, [load])

  const lines = (m?.issues || []).flatMap(s => s.lines.map(l => ({ ...l, outbound_no: s.outbound_no })))
  // 同一种物料发了不止一个批次:分不清这一台用的是哪一批
  const multi = Object.entries(lines.reduce<Record<string, Set<string>>>((acc, l) => {
    const k = l.material_code || l.material
    ;(acc[k] ||= new Set()).add(l.batch_number || '未填批号')
    return acc
  }, {})).filter(([, s]) => s.size > 1)

  return (
    <Section title="物料批次">
      {busy && !m && (
        <div className="flex items-center text-sm text-slate-500 py-2"><Loader2 className="h-4 w-4 animate-spin mr-2" />正在查发料记录…</div>
      )}
      {err && (
        <div className="flex items-center justify-between text-sm text-amber-800 py-1">
          <span>{err}</span>
          <button onClick={load} className="flex items-center gap-1 font-medium"><RefreshCw className="h-4 w-4" />重试</button>
        </div>
      )}
      {m?.ok && (
        <div className="space-y-3">
          <div className="text-xs text-slate-500">
            {m.ww_no ? `${m.ww_no} · 本批物料记录` : '没有对应的委外批次。'}
          </div>
          {m.plan.length > 0 && (
            <div>
              <div className="grid grid-cols-[1fr_auto_auto] gap-x-3 text-xs text-slate-500 pb-1 border-b border-slate-100">
                <span>物料</span><span className="text-right">计划</span><span className="text-right">关联出库</span>
              </div>
              {m.plan.map(p => (
                <div key={p.material_no} className="grid grid-cols-[1fr_auto_auto] gap-x-3 text-sm py-1.5 border-b border-slate-100 last:border-0">
                  <span className="min-w-0 break-words">{p.name} <span className="font-mono text-xs text-slate-500 whitespace-nowrap">{p.material_no}</span></span>
                  <span className="text-right">{qty(p.qty)}</span>
                  <span className={`text-right ${p.has_issue_records || p.issued_qty > 0 ? (p.remaining_qty > 0 ? 'text-amber-700' : 'text-emerald-700') : 'text-slate-500'}`}>
                    {p.has_issue_records || p.issued_qty > 0 ? qty(p.issued_qty) : p.related_source_count ? `历史来源 ${p.related_source_count} 笔` : '未关联'}
                  </span>
                </div>
              ))}
            </div>
          )}
          {m.ww_no && m.plan.length === 0 && <div className="text-sm text-slate-500">这一批还没有配料计划。</div>}
          {m.ww_no && !m.history && !m.related_sources?.length && lines.length === 0 && m.plan.length > 0 && (
            <div className="text-sm text-slate-500">暂未查到对应的出库记录。</div>
          )}
          {m.history_error && <div role="alert"><Notice tone="amber">本批部分物料资料暂时无法读取。</Notice></div>}
          {m.history && <section className="space-y-3 rounded-xl border border-blue-100 bg-blue-50/50 p-3">
            {m.history.materials.map(material => <HistoricalMaterialCard key={material.material_code} material={material} />)}
          </section>}
          {multi.length > 0 && (
            <Notice tone="amber">
              {multi.map(([k, s]) => `${lines.find(l => (l.material_code || l.material) === k)?.material} 发了 ${s.size} 个批次`).join(';')},
              无法确定这一台用的是其中哪一批。
            </Notice>
          )}
          {lines.map((l, i) => (
            <div key={i} className="rounded-lg border border-slate-200 p-3">
              <div className="flex flex-wrap items-center gap-2 text-sm font-medium text-slate-900">
                {l.material}
                {l.link_kind === 'historical' && <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-normal text-slate-600">历史关联</span>}
              </div>
              <div className="mt-1 text-xs text-slate-500">入库批号</div>
              <div className="font-mono text-lg font-semibold text-slate-900">{l.batch_number || '未填'}</div>
              <div className="mt-1 text-xs text-slate-600">
                {l.link_kind === 'historical' ? '出库数量' : '本批发料'} {qty(l.qty)}{l.issued_at ? ` · ${fmtTime(l.issued_at).slice(0, 10)}` : ''} · 出库单 <span className="font-mono whitespace-nowrap">{l.outbound_no}</span>
              </div>
              {l.counterparty && <div className="mt-1 text-xs text-slate-600">去向：{l.counterparty}</div>}
              {l.inbound && (
                <div className="mt-1 text-xs text-slate-600">
                  {l.inbound.supplier || '供应商未记'}{l.inbound.received_at ? ` · ${fmtTime(l.inbound.received_at).slice(0, 10)} 入库` : ''}{l.inbound.qty_in != null ? ` ${qty(l.inbound.qty_in)}` : ''}
                </div>
              )}
              {l.iqc.length > 0
                ? l.iqc.map(q => <IqcBlock key={q.iqc_no} q={q} />)
                : <div className="mt-2 text-xs text-slate-500">{l.inbound?.iqc_tag ? `入库记录写的来料检验结果:${l.inbound.iqc_tag}` : '没有查到这一批的来料检验记录。'}</div>}
            </div>
          ))}
          {!!m.related_sources?.length && <RelatedHistoricalIssues sources={m.related_sources} />}
        </div>
      )}
    </Section>
  )
}

function CoreSection({ cores }: { cores: CoreInfo[] }) {
  return (
    <Section title="磁芯">
      {cores.length === 0 ? (
        <div className="text-sm text-slate-500 py-1">还没有录入磁芯号。拉载测试时录入磁芯号后,这里会自动对上。</div>
      ) : (
        <div className="space-y-3">
          <Notice tone="amber">磁芯号来源:拉载测试时手工录入,可能有误。下面这颗磁芯的测试记录是按磁芯号查出来的。</Notice>
          {cores.length > 1 && (
            <Notice tone="rose">
              这台在不同次拉载时录过 {cores.length} 个不同的磁芯号:{cores.map(c => c.core_number).join('、')}。以哪个为准需要人工核对。
            </Notice>
          )}
          {cores.map(c => (
            <CoreCard key={c.core_number} c={c} />
          ))}
        </div>
      )}
    </Section>
  )
}

function CoreCard({ c }: { c: CoreInfo }) {
  const [open, setOpen] = useState(false)
  const picked = pickPerStation(c.tests)
  return (
    <div className="rounded-lg border border-slate-200 p-3">
      <div className="text-xs text-slate-500">磁芯号</div>
      <div className="font-mono text-lg font-semibold text-slate-900">{c.core_number}</div>
      <div className="text-xs text-slate-500 mt-0.5">
        拉载录入 {c.entered_at.map(t => fmtTime(t)).join('、') || '—'}
      </div>
      {c.other_units.length > 0 && (
        <div className="mt-2">
          <Notice tone="rose">这个磁芯号也录在别的成品上:{c.other_units.join('、')}。至少有一处录错了。</Notice>
        </div>
      )}
      {c.tests.length > 0 ? (
        <>
          <button onClick={() => setOpen(o => !o)} className="mt-2 flex items-center gap-1 text-xs text-blue-600">
            {open ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
            {open ? '收起磁芯测试记录' : `查看这颗磁芯的测试记录（${picked.length} 个工位）`}
          </button>
          {open && <div className="mt-2 space-y-2">{picked.map((p, i) => <TestCard key={i} r={p.r} note={pickedNote(p)} />)}</div>}
        </>
      ) : (
        <div className="mt-2 text-xs text-slate-500">没有查到这个磁芯号的测试记录。</div>
      )}
    </div>
  )
}

export default function UnitPage() {
  const params = useParams<{ code: string }>()
  const raw = decodeURIComponent(String(params?.code || ''))
  const { user, loading: authLoading, refreshToken } = useAuth()
  const router = useRouter()
  const pathname = usePathname()
  const loginHref = `/login?returnUrl=${encodeURIComponent(pathname || `/t/${raw}`)}`
  const [data, setData] = useState<UnitData | null>(null)
  const [loading, setLoading] = useState(true)
  const [netErr, setNetErr] = useState('')
  // 显示热机数据:默认显示;关掉则产线测试里的热机记录不参与「每工位取最后一次合格」
  const [showHot, setShowHot] = useState(true)
  const [selectedTest, setSelectedTest] = useState<UnitTestSelection | null>(null)
  useEffect(() => { setSelectedTest(null) }, [raw])

  // 没登录:先去登录,登录完由登录页按 returnUrl 带回这台产品
  useEffect(() => {
    if (!authLoading && !user) router.replace(loginHref)
  }, [authLoading, user, router, loginHref])

  const load = useCallback(async () => {
    setLoading(true); setNetErr('')
    try {
      const r = await wwAuthFetch(getApiUrl(`/api/public/unit/${encodeURIComponent(raw)}`),
        { cache: 'no-store' }, refreshToken)
      if (r.status === 401) { setData(null); setNetErr(LOGIN_EXPIRED); return }
      const d = await r.json()
      setData(d)
    } catch {
      setNetErr('网络不通,稍后再试')
    } finally {
      setLoading(false)
    }
  }, [raw, refreshToken])

  const userId = user?.id
  useEffect(() => { if (userId) load() }, [userId, load])

  const b = data?.batch
  const allTests = data?.tests || []
  const hotCount = allTests.filter(t => t.hot).length
  const tests = showHot ? allTests : allTests.filter(t => !t.hot)
  const pickedTests = pickPerStation(tests)
  const runs = data?.loadtests || []
  const pickedPd = pickPd(data?.pd_tests || [])

  if (authLoading || !user) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-slate-50 text-sm text-slate-500">
        <Loader2 className="h-5 w-5 animate-spin mr-2" />{authLoading ? '加载中…' : '请先登录,正在跳转登录页…'}
      </div>
    )
  }

  return (
    <div className="min-h-screen bg-slate-50">
      <header className="bg-slate-900 text-white">
        <div className="mx-auto max-w-2xl px-4 py-5">
          <Link href="/erp" className="mb-3 inline-flex items-center gap-1 rounded text-sm text-slate-200 hover:text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-white">
            <ArrowLeft className="h-4 w-4" />返回 ERP
          </Link>
          <div className="text-xs tracking-wide text-slate-400">{SITE.COMPANY_BRAND} {SITE.COMPANY_SHORT} · 产品追溯</div>
          <div className="mt-1 font-mono text-3xl font-semibold tracking-wider">{data?.code || raw.toUpperCase()}</div>
          {b && b.in_range && (
            <div className="mt-2 text-sm text-slate-300">
              {b.ww_no} 批 · 第 {b.seq - (b.seq_start || 1) + 1} 台 / 共 {b.qty} 台
            </div>
          )}
        </div>
      </header>

      <main className="mx-auto max-w-2xl px-4 py-4 space-y-4">
        {loading && !data && (
          <div className="flex items-center justify-center py-20 text-slate-500">
            <Loader2 className="h-5 w-5 animate-spin mr-2" />正在查询…
          </div>
        )}

        {netErr && (
          <div className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-800 flex items-center justify-between">
            <span>{netErr}</span>
            {netErr === LOGIN_EXPIRED
              ? <a href={loginHref} className="text-amber-900 font-medium">去登录</a>
              : <button onClick={load} className="flex items-center gap-1 text-amber-900 font-medium">
                <RefreshCw className="h-4 w-4" />重试
              </button>}
          </div>
        )}

        {data && !data.ok && (
          <div className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800 flex gap-2">
            <AlertTriangle className="h-5 w-5 shrink-0" />
            <div>
              <div className="font-semibold">查不到这个码</div>
              <div className="mt-1">{data.error || '码不对'}。请核对产品上的 9 位码。</div>
            </div>
          </div>
        )}

        {data?.ok && (
          <>
            {!b && (
              <div className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-800 flex gap-2">
                <AlertTriangle className="h-5 w-5 shrink-0" />
                <div>这个码格式正确,但还没有对应的委外批次登记。</div>
              </div>
            )}
            {b && !b.in_range && (
              <div className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800 flex gap-2">
                <AlertTriangle className="h-5 w-5 shrink-0" />
                <div>这个码不在 {b.ww_no} 批的号段内(本批 {b.first_code} ~ {b.last_code}),请核对。</div>
              </div>
            )}
            {b && b.status !== '有效' && (
              <div className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800 flex gap-2">
                <AlertTriangle className="h-5 w-5 shrink-0" />
                <div>{b.ww_no} 批的状态是「{b.status}」。</div>
              </div>
            )}

            {b && (
              <Section title="批次信息">
                <Row k="委外单" v={b.ww_no} mono />
                <Row k="组合加工单" v={b.po_no ? <><span className="font-mono">{b.po_no}</span>{b.po_line_no ? ` 第 ${b.po_line_no} 行` : ''}</> : ''} />
                <Row k="代工厂" v={b.supplier_name} />
                <Row k="加工内容" v={b.item_name} />
                <Row k="项目" v={b.service_project} />
                <Row k="子件编码" v={b.zb_code} mono />
                <Row k="本批数量" v={`${b.qty} 台`} />
                <Row k="本批号段" v={`${b.first_code} ~ ${b.last_code}`} mono />
                <Row k="开单日期" v={fmtTime(b.created_at).slice(0, 10)} />
              </Section>
            )}

            {b && <MaterialsSection raw={raw} />}

            <CoreSection cores={data.cores || []} />

            <Section title="产线测试" count={pickedTests.length} unit="个工位">
              {hotCount > 0 && (
                <div className="mb-2 flex items-center justify-between gap-2 flex-wrap text-xs">
                  <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer select-none" title={HOT_TIP}>
                    <input type="checkbox" checked={showHot} onChange={e => setShowHot(e.target.checked)} />
                    显示热机数据
                  </label>
                  <span className="text-slate-500">
                    {showHot ? `含 ${hotCount} 条热机测试（刚拉载完还热时复测）` : `已隐藏 ${hotCount} 条热机测试`}
                  </span>
                </div>
              )}
              {pickedTests.length === 0
                ? <div className="text-sm text-slate-500 py-2">{allTests.length > 0 ? '除热机测试外没有测试记录。' : '还没有测试记录。'}</div>
                : <>
                  <div className="mb-2 text-xs text-slate-500">每个工位显示最后一次合格的记录；一次都没合格过才显示最后一次不合格。</div>
                  <div className="space-y-2">{pickedTests.map((p, i) => <TestCard key={i} r={p.r} note={pickedNote(p)} />)}</div>
                </>}
            </Section>

            <Section title="PD 局放测试" count={pickedPd.length} unit="个工位">
              {pickedPd.length === 0
                ? <div className="text-sm text-slate-500 py-2">还没有局放测试记录。</div>
                : <div className="space-y-2">{pickedPd.map((p, i) => <PdCard key={i} r={p.r} note={pickedNote(p)}
                  onOpen={() => { if (p.r.run_id) setSelectedTest({ kind: 'pd', runId: p.r.run_id }) }} />)}</div>}
            </Section>

            <Section title="拉载测试" count={runs.length}>
              {runs.length === 0
                ? <div className="text-sm text-slate-500 py-2">还没有拉载记录。</div>
                : <div className="space-y-2">{[...runs].reverse().map((r, i) => <LoadCard key={i} r={r}
                  onOpen={() => { if (r.run_key) setSelectedTest({ kind: 'load', runKey: r.run_key }) }} />)}</div>}
            </Section>

            {data.errors && Object.keys(data.errors).length > 0 && (
              <div className="text-xs text-amber-700">部分数据暂时没查到,稍后刷新再看。</div>
            )}
          </>
        )}

        <footer className="pt-2 pb-8 text-center text-xs text-slate-400">
          数据来自 {SITE.COMPANY_BRAND} ERP · 最新记录在上
        </footer>
      </main>
      <UnitTestDetailSheet selected={selectedTest} onSelect={setSelectedTest} onClose={() => setSelectedTest(null)} />
    </div>
  )
}
