'use client'

import { useMemo, useState } from 'react'
import { fmtCN, fmtCNFull } from '@/lib/time'
import { SheetHeader, SheetTitle, SheetDescription } from '@/components/ui/sheet'
import {
  TempChart, PowerChart, EffChart, VIChart, interpEnvelope, type Series, type Envelope,
} from '@/components/erp/LoadTestCharts'
import { Loader2, CheckCircle2, AlertTriangle, Info, ChevronDown, ChevronRight } from 'lucide-react'
import { SITE } from '@/lib/site'

export type Level = 'alert' | 'warn' | 'info'
export interface Flag { code: string; level: Level; text: string }
export interface RunView {
  run_key: string; product_code: string; core_number: string | null; deployment_id: string | null
  slot?: string | null; slot_id?: string | null; can_serial?: string | null
  company: string | null; line: string | null; station: string | null
  started_at: string; ended_at: string | null; voltage: number | null; current: number | null
  planned_min: number | null; dur_min: number | null
  outcome: string; outcome_label: string; reason: string; stop_unconfirmed: boolean; valid: boolean
  eff: number | null; in_w: number | null; out_w: number | null
  t_start: number | null; t_end: number | null; t_max: number | null
  dT: Record<string, number>; rate_end: number | null
  vbat_start?: number | null; vbat_end?: number | null
  ntc: { faults: number; types: Record<string, number>; all: boolean; mid: number; lead_sec: number } | null
  flags: Flag[]; metrics_pending: boolean; samples: number
}
export interface TestStat { n: number; last_overall: string | null; last_at: string | null }
export interface ProductRow {
  product_code: string; verdict: 'done' | 'incomplete' | 'running'; attempts: number; run: RunView
  last_started_at: string; core_numbers: string[]; flags: Flag[]; tests: Record<string, TestStat>
}
export interface Ref { median: number; sigma: number; n: number }
export interface Fleet { n: number; setpoint: string; eff?: Ref; dT: Record<string, Ref> }
export interface Ev { seq: number; ts: string; phase: string; message: string; cycle: number | null }
export interface Sibling {
  run_key: string; started_at: string; deployment_id: string | null; outcome: string; outcome_label: string
  slot?: string | null; can_serial?: string | null
  dur_min: number | null; planned_min: number | null; valid: boolean; eff: number | null; t_end: number | null
}
export interface LoadTestDetailData {
  run: RunView; config: { interval_seconds?: number | null; require_meter?: boolean; [key: string]: unknown }; calibration_id: string | null; ntc2_profile_id: string | null
  events: Ev[]; series: Series; envelope: Envelope; fleet: Fleet; siblings: Sibling[]; tests: Record<string, TestStat>
}

export const CHECKPOINTS = ['5', '10', '15', '18', '20', '25']
export const OUTCOME_LABEL: Record<string, string> = {
  complete: '完成', stopped: '中止', fault: '设备故障', comm: '通信中断', interrupted: '运行中断',
  error: '异常结束', not_started: '未启动', running: '上传中', unknown: '未知', pending: '待计算',
}
const OUTCOME_CLS: Record<string, string> = {
  complete: 'bg-emerald-100 text-emerald-700', stopped: 'bg-slate-100 text-slate-600',
  fault: 'bg-red-100 text-red-700', comm: 'bg-orange-100 text-orange-700', interrupted: 'bg-orange-100 text-orange-700',
  error: 'bg-red-100 text-red-700', not_started: 'bg-slate-100 text-slate-500', running: 'bg-sky-100 text-sky-700',
  unknown: 'bg-slate-100 text-slate-500', pending: 'bg-slate-100 text-slate-500',
}
const PHASE: Record<string, string> = {
  starting_cllc: 'CLLC 开机', checking_power: '检查供电与通信', await_power: '等待供电', starting_sinexcel: `${SITE.LOAD_POWER_BRAND}开机`,
  running: '运行记录', stopping_sinexcel: `${SITE.LOAD_POWER_BRAND}关机`, stopping_cllc: 'CLLC 关机', stopping: '停机',
  complete: '完成', cancelled: '中止', error: '异常',
}
export const pct = (v?: number | null, d = 2) => (v == null ? '—' : `${(v * 100).toFixed(d)}%`)
const kw = (v?: number | null) => (v == null ? '—' : `${(v / 1000).toFixed(2)} kW`)
const fmtMin = (m: number) => (Number.isInteger(m) ? `${m}` : m.toFixed(1))

function lastCp(dT: Record<string, number>) {
  const ks = Object.keys(dT || {}).sort((a, b) => Number(b) - Number(a))
  return ks.length ? { c: ks[0], v: dT[ks[0]] } : null
}
export function durText(r: { dur_min: number | null; planned_min: number | null }) {
  if (r.dur_min == null) return r.planned_min != null ? `— / ${fmtMin(r.planned_min)} 分钟` : '—'
  return `${r.dur_min.toFixed(1)}${r.planned_min != null ? ` / ${fmtMin(r.planned_min)}` : ''} 分钟`
}

export function OutcomeBadge({ outcome, label, reason }: { outcome: string; label?: string; reason?: string }) {
  const bad = ['fault', 'error', 'comm', 'interrupted'].includes(outcome)
  return (
    <span title={reason || undefined}
      className={`inline-flex items-center gap-1 text-[11px] px-1.5 py-0.5 rounded whitespace-nowrap ${OUTCOME_CLS[outcome] || OUTCOME_CLS.unknown}`}>
      {outcome === 'complete' && <CheckCircle2 className="h-3 w-3" />}
      {outcome === 'running' && <Loader2 className="h-3 w-3 animate-spin" />}
      {bad && <AlertTriangle className="h-3 w-3" />}
      {label || OUTCOME_LABEL[outcome] || outcome}
    </span>
  )
}

export function VerdictBadge({ v }: { v: ProductRow['verdict'] }) {
  if (v === 'done') return <span className="inline-flex items-center gap-1 text-[11px] px-1.5 py-0.5 rounded bg-emerald-100 text-emerald-700 whitespace-nowrap"><CheckCircle2 className="h-3 w-3" />已完成拉载</span>
  if (v === 'running') return <span className="inline-flex items-center gap-1 text-[11px] px-1.5 py-0.5 rounded bg-sky-100 text-sky-700 whitespace-nowrap"><Loader2 className="h-3 w-3 animate-spin" />上传中</span>
  return <span className="inline-flex items-center gap-1 text-[11px] px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 whitespace-nowrap"><Info className="h-3 w-3" />未完成</span>
}

export function FlagChips({ flags, max = 3 }: { flags: Flag[]; max?: number }) {
  if (!flags.length) return <span className="text-slate-300">—</span>
  return (
    <div className="flex flex-wrap gap-1">
      {flags.slice(0, max).map(f => (
        <span key={f.code} title={f.text}
          className={`inline-flex items-center gap-1 text-[11px] px-1.5 py-0.5 rounded border max-w-[260px] ${f.level === 'alert' ? 'bg-red-50 text-red-700 border-red-200' : 'bg-amber-50 text-amber-800 border-amber-200'}`}>
          {f.level === 'alert' ? <AlertTriangle className="h-3 w-3 shrink-0" /> : <Info className="h-3 w-3 shrink-0" />}
          <span className="truncate">{f.text}</span>
        </span>
      ))}
      {flags.length > max && <span className="text-[11px] text-slate-400">+{flags.length - max}</span>}
    </div>
  )
}

export function TestChips({ tests }: { tests: Record<string, TestStat> }) {
  const e = Object.entries(tests || {})
  if (!e.length) return <span className="text-[11px] text-amber-700">测试库无记录</span>
  return (
    <div className="flex flex-col gap-0.5">
      {e.map(([st, t]) => (
        <span key={st} className="text-[11px] text-slate-600 whitespace-nowrap">
          {st} <b className={t.last_overall === 'PASS' ? 'text-emerald-700' : 'text-red-600'}>{t.last_overall || '—'}</b>
          {t.n > 1 ? <span className="text-slate-400"> ×{t.n}</span> : null}
        </span>
      ))}
    </div>
  )
}

export function TempCell({ r }: { r: RunView }) {
  if (r.ntc?.all) return <span className="text-[11px] text-amber-700">无温度数据</span>
  if (r.t_end == null || r.t_start == null) return <span className="text-slate-300">—</span>
  const cp = lastCp(r.dT)
  return (
    <div className="leading-tight">
      <div className="font-mono text-xs tabular-nums">{r.t_start.toFixed(1)} → {r.t_end.toFixed(1)} ℃</div>
      {cp && <div className="text-[11px] text-slate-500 tabular-nums">第 {cp.c} 分钟温升 +{cp.v.toFixed(1)} ℃</div>}
    </div>
  )
}

// 这一轮在哪一套设备上跑：工位名（现场在软件里配的）+ USB-CAN 序列号（认设备以它为准）
export function SlotChip({ r }: { r: { slot?: string | null; can_serial?: string | null } }) {
  if (!r.slot) return null
  return (
    <span title={r.can_serial ? `USB-CAN 序列号 ${r.can_serial}` : '没记录 USB-CAN 序列号'}
      className="inline-block text-[11px] px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 border border-indigo-200 whitespace-nowrap">
      {r.slot}
    </span>
  )
}
const slotText = (r: { slot?: string | null; can_serial?: string | null }) =>
  r.slot ? `${r.slot}${r.can_serial ? `（USB-CAN ${r.can_serial}）` : ''}` : ''

export const VBAT_TIP ='电池侧电压 Vbat：开始 = 刚到满载后 30 秒的中位数，末尾 = 满载最后 30 秒的中位数（上电爬升和停机降功率的点不算）'

export function VbatCell({ r }: { r: RunView }) {
  if (r.vbat_start == null || r.vbat_end == null) return <span className="text-slate-300">—</span>
  const d = r.vbat_end - r.vbat_start
  return (
    <div className="leading-tight" title={VBAT_TIP}>
      <div className="font-mono text-xs tabular-nums whitespace-nowrap">{r.vbat_start.toFixed(1)} → {r.vbat_end.toFixed(1)} V</div>
      <div className="text-[11px] text-slate-500 tabular-nums">变化 {d > 0 ? '+' : ''}{d.toFixed(1)} V</div>
    </div>
  )
}

export function EffCell({ r, med }: { r: RunView; med?: number | null }) {
  if (r.eff == null) return <span className="text-slate-300">—</span>
  const d = med != null ? (r.eff - med) * 100 : null
  return (
    <div className="leading-tight">
      <div className="font-mono text-xs tabular-nums">{pct(r.eff)}</div>
      {d != null && r.valid && <div className="text-[11px] text-slate-400 tabular-nums">较中位 {d >= 0 ? '+' : ''}{d.toFixed(2)}%</div>}
    </div>
  )
}

export function Tile({ label, value, sub, alert }: { label: string; value: React.ReactNode; sub?: React.ReactNode; alert?: boolean }) {
  return (
    <div className="bg-white rounded-lg shadow-sm px-4 py-3">
      <div className="text-xs text-slate-500 flex items-center gap-1">{alert && <AlertTriangle className="h-3.5 w-3.5 text-red-500" />}{label}</div>
      <div className={`text-2xl font-semibold mt-0.5 ${alert ? 'text-red-600' : 'text-slate-900'}`}>{value}</div>
      {sub && <div className="text-[11px] text-slate-500 mt-0.5">{sub}</div>}
    </div>
  )
}

function Card({ title, caption, children, right }: { title: string; caption?: string; children: React.ReactNode; right?: React.ReactNode }) {
  return (
    <div className="bg-white rounded-lg border border-slate-200 p-3">
      <div className="flex items-start justify-between gap-2 mb-1">
        <div>
          <div className="text-sm font-medium text-slate-800">{title}</div>
          {caption && <div className="text-[11px] text-slate-500">{caption}</div>}
        </div>
        {right}
      </div>
      {children}
    </div>
  )
}

/** Full ERP run detail; the caller owns loading, authentication and the surrounding sheet. */
export interface LoadTestDetailProps {
  detail: LoadTestDetailData | null
  onOpenRun: (runKey: string) => void
  loading?: boolean
  error?: string
}

/** Render the same run metrics, curves, reference bands and history in either entry point. */
export function LoadTestDetail({ detail, onOpenRun, loading = false, error = '' }: LoadTestDetailProps) {
  const [showVI, setShowVI] = useState(false)
  const effMed = detail?.fleet?.eff?.median ?? null
  // 检查点表：图的表格视图
  const cpRows = useMemo(() => {
    if (!detail || !detail.series.m.length) return []
    const s = detail.series
    const r = detail.run
    const end = s.m[s.m.length - 1]
    const marks: { c: number; label: string }[] = [1, 5, 10, 15, 18, 20, 25, 30]
      .filter(c => c <= end + 0.05).map(c => ({ c, label: `第 ${c} 分钟` }))
    if (!marks.length || Math.abs(marks[marks.length - 1].c - end) > 0.3) marks.push({ c: end, label: `结束 ${end.toFixed(1)}` })
    const near = (arr: (number | null)[], i: number) => {
      for (let d = 0; d < 8; d++) {
        if (arr[i - d] != null) return arr[i - d]
        if (arr[i + d] != null) return arr[i + d]
      }
      return null
    }
    return marks.map(({ c, label }) => {
      let i = s.m.findIndex(x => x >= c)
      if (i < 0) i = s.m.length - 1
      const T = near(s.T, i)
      const hasEnv = detail.envelope.length > 0 && r.t_start != null
      const band = hasEnv ? {
        p10: interpEnvelope(detail.envelope, [c], 1)[0], p50: interpEnvelope(detail.envelope, [c], 2)[0], p90: interpEnvelope(detail.envelope, [c], 3)[0],
      } : null
      return {
        label, T, dT: T != null && r.t_start != null ? T - r.t_start : null, band,
        inW: near(s.in, i), outW: near(s.out, i), eff: near(s.eff, i),
        vbus: near(s.vbus, i), vbat: near(s.vbat, i), ibus: near(s.ibus, i), ibat: near(s.ibat, i),
        fault: s.fault[i],
      }
    })
  }, [detail])

  const dr = detail?.run
  const dCp = dr ? lastCp(dr.dT) : null
  const dRef = dCp && detail?.fleet?.dT?.[dCp.c]

  return (
    <>
      <SheetHeader className="px-5 py-4 border-b bg-slate-50 text-left space-y-1">
        <SheetTitle className="flex items-center gap-2 flex-wrap text-lg">
          <span className="font-mono">{dr?.product_code || '…'}</span>
          {dr && <OutcomeBadge outcome={dr.outcome} label={dr.outcome_label} />}
          {dr?.valid && <span className="text-[11px] px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 border border-emerald-200">有效拉载</span>}
        </SheetTitle>
        <SheetDescription className="text-xs text-slate-500">
          {dr ? [
            dr.core_number ? `磁芯 ${dr.core_number}` : '未录磁芯号',
            dr.deployment_id || '未注册工位',
            slotText(dr),
            fmtCNFull(dr.started_at),
            dr.voltage != null ? `设定 ${dr.voltage} V / ${dr.current} A` : '',
            durText(dr),
          ].filter(Boolean).join(' · ') : '加载中…'}
        </SheetDescription>
      </SheetHeader>

      {loading && !detail && <div className="py-20 text-center"><Loader2 className="h-6 w-6 animate-spin mx-auto text-slate-400" /></div>}
      {error && <div className="m-5 p-3 rounded bg-red-50 text-red-700 text-sm">{error}</div>}

      {detail && dr && (
        <div className={`p-5 space-y-4 ${loading ? 'opacity-60' : ''}`}>
          {dr.outcome !== 'complete' && dr.reason && (
            <div className="text-sm border rounded px-3 py-2 bg-slate-50 border-slate-200 text-slate-700">
              <b className="mr-1">{dr.outcome_label}：</b>{dr.reason}
            </div>
          )}
          {dr.flags.length > 0 && (
            <div className="space-y-1.5">
              {dr.flags.map(f => (
                <div key={f.code} className={`flex items-start gap-2 text-sm border rounded px-3 py-1.5 ${f.level === 'alert' ? 'bg-red-50 border-red-200 text-red-700' : 'bg-amber-50 border-amber-200 text-amber-800'}`}>
                  {f.level === 'alert' ? <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" /> : <Info className="h-4 w-4 shrink-0 mt-0.5" />}
                  <span>{f.text}</span>
                </div>
              ))}
            </div>
          )}

          <div className="grid grid-cols-2 md:grid-cols-3 gap-2">
            <Tile label="稳态效率" value={pct(dr.eff)} sub={effMed != null ? `同条件中位 ${pct(effMed)}` : undefined} />
            <Tile label="输入 / 输出功率" value={<span className="text-lg">{kw(dr.in_w)} / {kw(dr.out_w)}</span>} sub="第 1 分钟起平均" />
            <Tile label="温度" value={dr.t_end != null && dr.t_start != null ? <span className="text-lg">{dr.t_start.toFixed(1)} → {dr.t_end.toFixed(1)} ℃</span> : (dr.ntc?.all ? '无温度' : '—')} sub={dr.t_max != null ? `最高 ${dr.t_max.toFixed(1)} ℃` : undefined} />
            <Tile label={dCp ? `第 ${dCp.c} 分钟温升` : '温升'} value={dCp ? `+${dCp.v.toFixed(1)} ℃` : '—'} sub={dRef ? `同条件中位 +${dRef.median.toFixed(1)} ℃（${dRef.n} 轮）` : '同条件样本不足'} />
            <Tile label="最后 3 分钟升温" value={dr.rate_end != null ? `${dr.rate_end.toFixed(2)} ℃/分` : '—'} sub={dr.rate_end != null ? (dr.rate_end > 0.2 ? '还在升温，没到热稳态' : '接近热稳态') : '时长不足 5 分钟'} />
            <Tile label="NTC2" value={!dr.ntc ? '—' : dr.ntc.all ? '全程断路' : dr.ntc.mid ? `带载中异常 ${dr.ntc.mid} 点` : '正常'} alert={!!dr.ntc && !dr.ntc.all && dr.ntc.mid > 0} sub={dr.ntc?.lead_sec ? `开头 ${dr.ntc.lead_sec} 秒没有有效读数，不算故障` : (detail.ntc2_profile_id || undefined)} />
            <Tile label="Vbat 开始 → 末尾"
              value={dr.vbat_start != null && dr.vbat_end != null ? <span className="text-lg">{dr.vbat_start.toFixed(1)} → {dr.vbat_end.toFixed(1)} V</span> : '—'}
              sub={dr.vbat_start != null && dr.vbat_end != null ? `变化 ${dr.vbat_end - dr.vbat_start > 0 ? '+' : ''}${(dr.vbat_end - dr.vbat_start).toFixed(1)} V · 满载后 30 秒 / 最后 30 秒中位数` : '没有 Vbat 读数'} />
          </div>

          {detail.series.m.length > 0 ? (
            <>
              <Card title="温度" caption={detail.envelope.length && dr.t_start != null ? `灰带是近 30 天同设定有效拉载的温升 10%–90% 范围，按本机起始温度 ${dr.t_start.toFixed(1)} ℃ 对齐` : '同条件有效拉载不足 5 轮，暂无参考带'}>
                {dr.ntc?.all ? <div className="py-10 text-center text-sm text-amber-700">这一轮 NTC2 全程没有读数，没有温度曲线</div>
                  : <TempChart series={detail.series} envelope={detail.envelope} tStart={dr.t_start} />}
              </Card>
              <Card title="输入与输出功率" caption="30 秒滑动平均；纵轴按第 1 分钟之后的稳态段取范围，启动过渡段会超出图框">
                <PowerChart series={detail.series} />
              </Card>
              <Card title="效率" caption="30 秒滑动平均，第 1 分钟起；DSP 单点读数有量化台阶，看趋势不看单点">
                <EffChart series={detail.series} fleetMedian={effMed} />
              </Card>
              <div className="bg-white rounded-lg border border-slate-200">
                <button onClick={() => setShowVI(v => !v)} className="w-full flex items-center gap-1 px-3 py-2 text-sm font-medium text-slate-700">
                  {showVI ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}电压与电流
                </button>
                {showVI && (
                  <div className="grid md:grid-cols-2 gap-3 px-3 pb-3">
                    <VIChart series={detail.series} kind="v" />
                    <VIChart series={detail.series} kind="i" />
                  </div>
                )}
              </div>
            </>
              ) : (
                <div className="py-8 text-center text-sm text-slate-400 bg-white rounded-lg border">这一轮没有采样数据</div>
              )}

              {cpRows.length > 0 && (
                <Card title="检查点数据" caption="上面几张图在关键时刻的读数（功率与效率为 30 秒滑动平均）">
                  <div className="overflow-x-auto">
                    <table className="w-full text-xs tabular-nums">
                      <thead className="text-slate-500 bg-slate-50">
                        <tr>
                          <th className="text-left px-2 py-1.5">时刻</th>
                          <th className="text-right px-2 py-1.5">温度 ℃</th>
                          <th className="text-right px-2 py-1.5">温升 ℃</th>
                          <th className="text-right px-2 py-1.5">同条件温升 10%–90%</th>
                          <th className="text-right px-2 py-1.5">输入 kW</th>
                          <th className="text-right px-2 py-1.5">输出 kW</th>
                          <th className="text-right px-2 py-1.5">效率</th>
                          <th className="text-right px-2 py-1.5">Vbus / Vbat</th>
                          <th className="text-right px-2 py-1.5">Ibus / Ibat</th>
                        </tr>
                      </thead>
                      <tbody>
                        {cpRows.map(row => (
                          <tr key={row.label} className="border-t">
                            <td className="px-2 py-1 text-slate-600 whitespace-nowrap">{row.label}</td>
                            <td className="px-2 py-1 text-right">{row.T != null ? row.T.toFixed(1) : (row.fault ? 'NTC 异常' : '—')}</td>
                            <td className="px-2 py-1 text-right">{row.dT != null ? `+${row.dT.toFixed(1)}` : '—'}</td>
                            <td className="px-2 py-1 text-right text-slate-500">{row.band && row.band.p10 != null && row.band.p90 != null ? `+${row.band.p10.toFixed(1)} ~ +${row.band.p90.toFixed(1)}` : '—'}</td>
                            <td className="px-2 py-1 text-right">{row.inW != null ? (row.inW / 1000).toFixed(2) : '—'}</td>
                            <td className="px-2 py-1 text-right">{row.outW != null ? (row.outW / 1000).toFixed(2) : '—'}</td>
                            <td className="px-2 py-1 text-right">{row.eff != null ? `${(row.eff * 100).toFixed(2)}%` : '—'}</td>
                            <td className="px-2 py-1 text-right">{row.vbus != null ? row.vbus.toFixed(0) : '—'} / {row.vbat != null ? row.vbat.toFixed(0) : '—'}</td>
                            <td className="px-2 py-1 text-right">{row.ibus != null ? row.ibus.toFixed(1) : '—'} / {row.ibat != null ? row.ibat.toFixed(1) : '—'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </Card>
              )}

              <Card title="阶段事件" caption="产线软件记录的开机、运行、关机过程">
                {detail.events.length === 0 ? <div className="text-xs text-slate-400 py-2">没有上传阶段事件</div> : (
                  <ol className="text-xs divide-y">
                    {detail.events.map(e => (
                      <li key={e.seq} className="py-1.5 flex gap-3">
                        <span className="font-mono text-slate-400 w-16 shrink-0">{fmtCNFull(e.ts).slice(11)}</span>
                        <span className={`w-28 shrink-0 ${e.phase === 'error' ? 'text-red-600 font-medium' : e.phase === 'complete' ? 'text-emerald-700 font-medium' : 'text-slate-600'}`}>{PHASE[e.phase] || e.phase}</span>
                        <span className="text-slate-700">{e.message}</span>
                      </li>
                    ))}
                  </ol>
                )}
              </Card>

              <div className="grid md:grid-cols-2 gap-4">
                <Card title="同一产品的拉载轮次" caption={`${detail.siblings.length} 轮，点一行切换`}>
                  <ul className="text-xs divide-y">
                    {detail.siblings.map(s => (
                      <li key={s.run_key} onClick={() => s.run_key !== dr.run_key && onOpenRun(s.run_key)}
                        className={`py-1.5 flex items-center gap-2 ${s.run_key === dr.run_key ? 'bg-sky-50 -mx-1 px-1 rounded' : 'cursor-pointer hover:bg-slate-50'}`}>
                        <span className="tabular-nums text-slate-600 w-24 shrink-0">{fmtCN(s.started_at)}</span>
                        <OutcomeBadge outcome={s.outcome} label={s.outcome_label} />
                        <SlotChip r={s} />
                        {s.valid && <span className="text-[11px] text-emerald-700">有效</span>}
                        <span className="tabular-nums text-slate-500 ml-auto">{durText(s)}</span>
                      </li>
                    ))}
                  </ul>
                </Card>
                <Card title="前序测试与配置">
                  <div className="space-y-2 text-xs">
                    <TestChips tests={detail.tests} />
                    <div className="text-slate-500 space-y-0.5 pt-1 border-t">
                      <div>设备：{dr.slot ? `${dr.slot} · USB-CAN 序列号 ${dr.can_serial || '没记录'}` : '没记录（多工位软件 v1.1.0 之前的轮次）'}</div>
                      <div>标定：{detail.calibration_id || '—'}　NTC2 换算：{detail.ntc2_profile_id || '—'}</div>
                      <div>采样间隔约 1 秒，共 {dr.samples} 点；记录间隔 {detail.config?.interval_seconds ?? '—'} 秒；功率计{detail.config?.require_meter ? '必须接' : '未强制'}</div>
                      <div className="font-mono text-[10px] text-slate-400 break-all">{dr.run_key}</div>
                    </div>
                  </div>
                </Card>
              </div>
            </div>
          )}
    </>
  )
}
