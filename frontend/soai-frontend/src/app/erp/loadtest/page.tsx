'use client'

import { useCallback, useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { API_BASE_URL } from '@/lib/api-config'
import { fmtCN, fmtCNFull } from '@/lib/time'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Sheet, SheetContent, SheetHeader, SheetTitle, SheetDescription } from '@/components/ui/sheet'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import {
  LoadTestDetail, OutcomeBadge, VerdictBadge, FlagChips, TestChips, TempCell, SlotChip,
  VbatCell, EffCell, Tile, durText, pct, CHECKPOINTS, OUTCOME_LABEL, VBAT_TIP,
  type RunView, type ProductRow, type Fleet, type LoadTestDetailData,
} from '@/components/erp/LoadTestDetail'
import {
  ArrowLeft, RefreshCw, Loader2, Flame, FileText, Search,
} from 'lucide-react'

// ─────────────────────────── 类型 ───────────────────────────
interface Overview {
  kpi: {
    runs: number; units: number; units_done: number; outcomes: Record<string, number>
    ntc_fault_units: number; ntc_missing_runs: number; alert_units: number
    eff_median: number | null; dT10_median: number | null
  }
  products: ProductRow[]; runs: RunView[]; stations: string[]; pending_metrics: number; fleet: Fleet
}
interface StationItem {
  deployment_id: string; company: string | null; line: string | null; station: string | null
  runs: number; units: number; outcomes: Record<string, number>; last_run_at: string | null
  diag: { id: number; created_at: string; version: string | null; errors: number | null; warns: number | null; pending_uploads: number } | null
  diag_count: number
}

// ─────────────────────────── 常量与小工具 ───────────────────────────
const DAYS: [string, string][] = [['0', '今天'], ['7', '近 7 天'], ['30', '近 30 天'], ['all', '全部']]
const api = (p: string) => `${API_BASE_URL}${p}`

// ─────────────────────────── 页面 ───────────────────────────
export default function LoadTestPage() {
  const [tab, setTab] = useState<'product' | 'run' | 'station'>('product')
  const [days, setDays] = useState('7')
  const [dep, setDep] = useState('')
  const [qInput, setQInput] = useState('')
  const [q, setQ] = useState('')
  const [onlyFlagged, setOnlyFlagged] = useState(false)
  const [data, setData] = useState<Overview | null>(null)
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')
  const [stations, setStations] = useState<StationItem[] | null>(null)
  const [stLoading, setStLoading] = useState(false)
  const [selKey, setSelKey] = useState<string | null>(null)
  const [detail, setDetail] = useState<LoadTestDetailData | null>(null)
  const [dLoading, setDLoading] = useState(false)
  const [dErr, setDErr] = useState('')
  const [diagOpen, setDiagOpen] = useState(false)
  const [diag, setDiag] = useState<any | null>(null)

  useEffect(() => {
    const t = setTimeout(() => setQ(qInput.trim()), 400)
    return () => clearTimeout(t)
  }, [qInput])

  const load = useCallback(async () => {
    setLoading(true)
    setErr('')
    try {
      const p = new URLSearchParams({ days })
      if (dep) p.set('deployment', dep)
      if (q) p.set('q', q)
      const d = await fetch(api(`/api/erp/loadtest/overview?${p.toString()}`)).then(r => r.json())
      if (!d.success) throw new Error(d.error || '加载失败')
      setData(d)
    } catch (e: any) {
      setErr(e?.message || String(e))
    } finally {
      setLoading(false)
    }
  }, [days, dep, q])
  useEffect(() => { load() }, [load])

  const loadStations = useCallback(async () => {
    setStLoading(true)
    try {
      const d = await fetch(api(`/api/erp/loadtest/stations?days=${days}`)).then(r => r.json())
      if (d.success) setStations(d.items || [])
    } finally {
      setStLoading(false)
    }
  }, [days])
  useEffect(() => { if (tab === 'station') loadStations() }, [tab, loadStations])

  const openRun = useCallback((key: string) => {
    if (key === selKey) return
    setDetail(null)
    setDErr('')
    setSelKey(key)
  }, [selKey])

  useEffect(() => {
    if (!selKey) {
      setDetail(null)
      setDErr('')
      setDLoading(false)
      return
    }
    const key = selKey
    const controller = new AbortController()
    setDetail(null)
    setDLoading(true)
    setDErr('')
    async function loadDetail() {
      try {
        const response = await fetch(api(`/api/erp/loadtest/run/${encodeURIComponent(key)}`), {
          signal: controller.signal,
        })
        const d = await response.json()
        if (!response.ok || !d.success) throw new Error(d.error || '加载失败')
        if (d.run?.run_key !== key) throw new Error('详情记录与当前选择不一致，请刷新后重试。')
        if (!controller.signal.aborted) setDetail(d)
      } catch (error) {
        if (!controller.signal.aborted) setDErr(error instanceof Error ? error.message : '加载失败')
      } finally {
        if (!controller.signal.aborted) setDLoading(false)
      }
    }
    void loadDetail()
    return () => controller.abort()
  }, [selKey])

  async function openDiag(id: number) {
    setDiagOpen(true)
    setDiag(null)
    try {
      const d = await fetch(api(`/api/erp/loadtest/diagnostics/${id}`)).then(r => r.json())
      setDiag(d.success ? d.item : { error: d.error || '加载失败' })
    } catch (e: any) {
      setDiag({ error: e?.message || String(e) })
    }
  }

  const products = useMemo(() => (data?.products || []).filter(p => !onlyFlagged || p.flags.some(f => f.level === 'alert')), [data, onlyFlagged])
  const runs = useMemo(() => (data?.runs || []).filter(r => !onlyFlagged || r.flags.some(f => f.level === 'alert')), [data, onlyFlagged])
  const k = data?.kpi
  const oc = k?.outcomes || {}
  const failN = (oc.fault || 0) + (oc.comm || 0) + (oc.interrupted || 0) + (oc.error || 0) + (oc.unknown || 0)
  const fl = data?.fleet
  const effMed = fl?.eff?.median ?? null


  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-7xl mx-auto space-y-4">
        {/* 标题 */}
        <div className="flex items-center justify-between flex-wrap gap-2">
          <div className="flex items-center gap-3">
            <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
            <div>
              <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2"><Flame className="h-6 w-6 text-orange-600" />拉载测试</h1>
              <p className="text-sm text-slate-500">满载运行时的温升和效率。一台产品只认最近一次跑满时长的有效拉载，中止和故障的轮次算作尝试；温度和近 30 天同设定的有效拉载比较。</p>
            </div>
          </div>
        </div>

        {/* 视图切换 + 筛选：一行，作用于下面所有内容 */}
        <div className="bg-white rounded-lg shadow-sm px-3 py-2 flex items-center gap-2 flex-wrap">
          <Tabs value={tab} onValueChange={v => setTab(v as any)}>
            <TabsList className="h-8">
              <TabsTrigger value="product" className="text-xs">按产品</TabsTrigger>
              <TabsTrigger value="run" className="text-xs">按轮次</TabsTrigger>
              <TabsTrigger value="station" className="text-xs">工位与诊断</TabsTrigger>
            </TabsList>
          </Tabs>
          <div className="h-5 w-px bg-slate-200 mx-1" />
          <div className="flex rounded-md border border-slate-200 overflow-hidden">
            {DAYS.map(([v, label]) => (
              <button key={v} onClick={() => setDays(v)}
                className={`px-2.5 h-8 text-xs ${days === v ? 'bg-slate-800 text-white' : 'bg-white text-slate-600 hover:bg-slate-50'}`}>{label}</button>
            ))}
          </div>
          {tab !== 'station' && (
            <>
              <select value={dep} onChange={e => setDep(e.target.value)} className="h-8 border border-slate-200 rounded-md px-2 text-xs bg-white max-w-[220px]">
                <option value="">全部工位</option>
                {(data?.stations || []).map(s => <option key={s} value={s}>{s}</option>)}
              </select>
              <div className="relative">
                <Search className="h-3.5 w-3.5 absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
                <Input value={qInput} onChange={e => setQInput(e.target.value)} placeholder="序列号 / 磁芯号" className="h-8 w-44 pl-7 text-xs" />
              </div>
              <label className="flex items-center gap-1.5 text-xs text-slate-600 cursor-pointer select-none">
                <input type="checkbox" checked={onlyFlagged} onChange={e => setOnlyFlagged(e.target.checked)} />只看需关注
              </label>
            </>
          )}
          <Button size="sm" variant="outline" className="h-8 ml-auto" disabled={loading || stLoading}
            onClick={() => (tab === 'station' ? loadStations() : load())}>
            {loading || stLoading ? <Loader2 className="h-3.5 w-3.5 mr-1 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5 mr-1" />}刷新
          </Button>
        </div>

        {err && <div className="p-3 rounded-md bg-red-50 text-red-700 text-sm">{err}</div>}

        {tab !== 'station' && (
          <div className={`space-y-4 ${loading && data ? 'opacity-60' : ''}`}>
            {!data && loading && <div className="py-20 text-center"><Loader2 className="h-6 w-6 animate-spin mx-auto text-slate-400" /></div>}
            {data && k && (
              <>
                <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-3">
                  <Tile label="拉载产品" value={`${k.units} 台`} sub={`有效拉载 ${k.units_done} 台`} />
                  <Tile label="测试轮次" value={k.runs} sub={`完成 ${oc.complete || 0} · 中止 ${oc.stopped || 0} · 故障 ${failN} · 未启动 ${oc.not_started || 0}`} />
                  <Tile label="需关注产品" value={`${k.alert_units} 台`} alert={k.alert_units > 0} sub="NTC 异常、磁芯号重复、温升或效率偏离" />
                  <Tile label="NTC2 运行中异常" value={`${k.ntc_fault_units} 台`} alert={k.ntc_fault_units > 0} sub={`带载中断路、短路或温度突变；另有 ${k.ntc_missing_runs} 轮全程无温度`} />
                  <Tile label="稳态效率中位" value={pct(k.eff_median)} sub="有效拉载，第 1 分钟起" />
                  <Tile label="第 10 分钟温升中位" value={k.dT10_median != null ? `+${k.dT10_median.toFixed(1)} ℃` : '—'} sub="有效拉载" />
                </div>

                {fl && (
                  <div className="bg-white rounded-lg shadow-sm px-4 py-2.5 text-xs text-slate-600 space-y-1">
                    <div>
                      <span className="font-medium text-slate-800">同条件参考</span>：{fl.setpoint}，近 30 天 {fl.n} 轮有效拉载
                      {fl.eff && <> · 稳态效率中位 <b className="tabular-nums">{pct(fl.eff.median)}</b></>}
                      {CHECKPOINTS.filter(c => fl.dT?.[c]).length > 0 && <> · 温升中位 {CHECKPOINTS.filter(c => fl.dT?.[c]).map(c => (
                        <span key={c} className="tabular-nums mr-2">第 {c} 分钟 <b>+{fl.dT[c].median.toFixed(1)} ℃</b></span>
                      ))}</>}
                    </div>
                    <div className="text-[11px] text-slate-400">
                      判定口径：有效拉载 = 跑满计划时长且不短于 5 分钟。NTC 只在真正带载、并且出过有效读数之后判断：断路 = 断线标志 -41 或上传值 ≤ -35；短路 = 电阻低于 1 kΩ（约 150 ℃）；温度突变 = 相邻读数 5 秒内跳 5 ℃ 以上；曲线偏移 = 连续 1 分钟以上偏出同条件温升范围。开头几秒还没出读数不算。另外标出磁芯号重复、效率比同条件中位低 3σ 以上（至少 0.3%）。同条件有效拉载不足 5 轮时不做偏离判断。
                    </div>
                    {data.pending_metrics > 0 && <div className="text-[11px] text-amber-700">还有 {data.pending_metrics} 轮的指标在计算，稍后点刷新。</div>}
                  </div>
                )}

                {tab === 'product' ? (
                  <div className="bg-white rounded-lg shadow-sm overflow-hidden">
                    <div className="max-h-[68vh] overflow-auto">
                      <table className="w-full text-xs">
                        <thead className="bg-slate-50 text-slate-500 sticky top-0 z-10">
                          <tr>
                            <th className="text-left px-3 py-2">序列号</th>
                            <th className="text-left px-2 py-2">结论</th>
                            <th className="text-left px-2 py-2">依据轮次</th>
                            <th className="text-left px-2 py-2">时长</th>
                            <th className="text-left px-2 py-2">稳态效率</th>
                            <th className="text-left px-2 py-2">温度</th>
                            <th className="text-left px-2 py-2" title={VBAT_TIP}>Vbat 开始 → 末尾</th>
                            <th className="text-left px-2 py-2">需关注</th>
                            <th className="text-right px-2 py-2">尝试</th>
                            <th className="text-left px-3 py-2">前序测试</th>
                          </tr>
                        </thead>
                        <tbody>
                          {products.map(p => (
                            <tr key={p.product_code} onClick={() => openRun(p.run.run_key)}
                              className="border-t cursor-pointer hover:bg-slate-50 align-top">
                              <td className="px-3 py-2">
                                <div className="font-mono font-semibold text-slate-800">{p.product_code}</div>
                                <div className="font-mono text-[11px] text-slate-400">{p.core_numbers.length ? `磁芯 ${p.core_numbers.join(' / ')}` : '未录磁芯号'}</div>
                              </td>
                              <td className="px-2 py-2"><VerdictBadge v={p.verdict} /></td>
                              <td className="px-2 py-2">
                                <div className="flex items-center gap-1.5"><OutcomeBadge outcome={p.run.outcome} label={p.run.outcome_label} reason={p.run.reason} /><span className="text-slate-600 tabular-nums">{fmtCN(p.run.started_at)}</span></div>
                                <div className="flex items-center gap-1.5 mt-0.5">
                                  <SlotChip r={p.run} />
                                  <span className="text-[11px] text-slate-400 truncate max-w-[200px]" title={p.run.deployment_id || ''}>{p.run.deployment_id || '未注册工位'}</span>
                                </div>
                              </td>
                              <td className="px-2 py-2 tabular-nums whitespace-nowrap">{durText(p.run)}</td>
                              <td className="px-2 py-2"><EffCell r={p.run} med={effMed} /></td>
                              <td className="px-2 py-2"><TempCell r={p.run} /></td>
                              <td className="px-2 py-2"><VbatCell r={p.run} /></td>
                              <td className="px-2 py-2"><FlagChips flags={p.flags} /></td>
                              <td className="px-2 py-2 text-right tabular-nums">{p.attempts}</td>
                              <td className="px-3 py-2"><TestChips tests={p.tests} /></td>
                            </tr>
                          ))}
                          {products.length === 0 && <tr><td colSpan={10}className="py-10 text-center text-slate-400">{onlyFlagged ? '没有需关注的产品' : '这个时间段没有拉载记录'}</td></tr>}
                        </tbody>
                      </table>
                    </div>
                  </div>
                ) : (
                  <div className="bg-white rounded-lg shadow-sm overflow-hidden">
                    <div className="max-h-[68vh] overflow-auto">
                      <table className="w-full text-xs">
                        <thead className="bg-slate-50 text-slate-500 sticky top-0 z-10">
                          <tr>
                            <th className="text-left px-3 py-2">开始</th>
                            <th className="text-left px-2 py-2">序列号</th>
                            <th className="text-left px-2 py-2">工位</th>
                            <th className="text-left px-2 py-2">结局</th>
                            <th className="text-left px-2 py-2">时长</th>
                            <th className="text-left px-2 py-2">稳态效率</th>
                            <th className="text-left px-2 py-2">温度</th>
                            <th className="text-left px-2 py-2" title={VBAT_TIP}>Vbat 开始 → 末尾</th>
                            <th className="text-left px-2 py-2">NTC2</th>
                            <th className="text-left px-3 py-2">需关注</th>
                          </tr>
                        </thead>
                        <tbody>
                          {runs.map(r => (
                            <tr key={r.run_key} onClick={() => openRun(r.run_key)} className="border-t cursor-pointer hover:bg-slate-50 align-top">
                              <td className="px-3 py-2 tabular-nums whitespace-nowrap">{fmtCN(r.started_at)}</td>
                              <td className="px-2 py-2">
                                <div className="font-mono font-semibold text-slate-800">{r.product_code}</div>
                                <div className="font-mono text-[11px] text-slate-400">{r.core_number ? `磁芯 ${r.core_number}` : '未录磁芯号'}</div>
                              </td>
                              <td className="px-2 py-2">
                                <SlotChip r={r} />
                                <div className="text-slate-600 max-w-[180px] truncate mt-0.5" title={r.deployment_id || ''}>{r.deployment_id || '未注册工位'}</div>
                              </td>
                              <td className="px-2 py-2">
                                <OutcomeBadge outcome={r.outcome} label={r.outcome_label} reason={r.reason} />
                                {r.reason && <div className="text-[11px] text-slate-400 mt-0.5 max-w-[220px] truncate" title={r.reason}>{r.reason}</div>}
                              </td>
                              <td className="px-2 py-2 tabular-nums whitespace-nowrap">{durText(r)}</td>
                              <td className="px-2 py-2"><EffCell r={r} med={effMed} /></td>
                              <td className="px-2 py-2"><TempCell r={r} /></td>
                              <td className="px-2 py-2"><VbatCell r={r} /></td>
                              <td className="px-2 py-2 whitespace-nowrap">
                                {!r.ntc ? <span className="text-slate-300">—</span>
                                  : r.ntc.all ? <span className="text-amber-700">全程断路</span>
                                    : r.ntc.mid ? <span className="text-red-600">带载中异常 {r.ntc.mid} 点</span>
                                      : <span className="text-emerald-700">正常</span>}
                              </td>
                              <td className="px-3 py-2"><FlagChips flags={r.flags} max={2} /></td>
                            </tr>
                          ))}
                          {runs.length === 0 && <tr><td colSpan={10}className="py-10 text-center text-slate-400">{onlyFlagged ? '没有需关注的轮次' : '这个时间段没有拉载记录'}</td></tr>}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        )}

        {tab === 'station' && (
          <div className={`bg-white rounded-lg shadow-sm overflow-hidden ${stLoading && stations ? 'opacity-60' : ''}`}>
            <div className="px-3 py-2 border-b text-sm font-medium text-slate-700">各拉载工位（结局按阶段事件判断；诊断包是产线「运行日志 → 上传诊断到 ERP」传上来的）</div>
            {!stations && stLoading ? <div className="py-16 text-center"><Loader2 className="h-5 w-5 animate-spin mx-auto text-slate-400" /></div> : (
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead className="bg-slate-50 text-slate-500">
                    <tr>
                      <th className="text-left px-3 py-2">工位</th>
                      <th className="text-right px-2 py-2">轮次</th>
                      <th className="text-right px-2 py-2">产品</th>
                      <th className="text-left px-2 py-2">结局</th>
                      <th className="text-left px-2 py-2">最近一轮</th>
                      <th className="text-left px-2 py-2">最近诊断包</th>
                      <th className="text-right px-3 py-2"></th>
                    </tr>
                  </thead>
                  <tbody>
                    {(stations || []).map(s => (
                      <tr key={s.deployment_id} className="border-t align-top">
                        <td className="px-3 py-2">
                          <div className="font-medium text-slate-800">{s.deployment_id}</div>
                          <div className="text-[11px] text-slate-400">{[s.company, s.line, s.station].filter(Boolean).join(' / ')}</div>
                        </td>
                        <td className="px-2 py-2 text-right tabular-nums">{s.runs}</td>
                        <td className="px-2 py-2 text-right tabular-nums">{s.units}</td>
                        <td className="px-2 py-2">
                          <div className="flex flex-wrap gap-1">
                            {Object.entries(s.outcomes).sort((a, b) => b[1] - a[1]).map(([code, n]) => (
                              <OutcomeBadge key={code} outcome={code} label={`${OUTCOME_LABEL[code] || code} ${n}`} />
                            ))}
                            {!Object.keys(s.outcomes).length && <span className="text-slate-300">—</span>}
                          </div>
                        </td>
                        <td className="px-2 py-2 tabular-nums whitespace-nowrap">{s.last_run_at ? fmtCN(s.last_run_at) : '—'}</td>
                        <td className="px-2 py-2">
                          {s.diag ? (
                            <div className="leading-tight">
                              <div className="tabular-nums">{fmtCN(s.diag.created_at)} · v{s.diag.version || '?'}</div>
                              <div className="text-[11px] text-slate-500">
                                {s.diag.errors ? <span className="text-red-600">错误 {s.diag.errors}</span> : '无错误'}
                                {s.diag.pending_uploads ? <span className="text-amber-700"> · 待上传 {s.diag.pending_uploads} 轮</span> : ''}
                                {s.diag_count > 1 ? ` · 共 ${s.diag_count} 份` : ''}
                              </div>
                            </div>
                          ) : <span className="text-slate-300">—</span>}
                        </td>
                        <td className="px-3 py-2 text-right">
                          {s.diag && <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => openDiag(s.diag!.id)}><FileText className="h-3.5 w-3.5 mr-1" />看诊断</Button>}
                        </td>
                      </tr>
                    ))}
                    {stations && stations.length === 0 && <tr><td colSpan={7} className="py-10 text-center text-slate-400">这个时间段没有工位记录</td></tr>}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </div>

      {/* ───── 单轮详情 ───── */}
      <Sheet open={!!selKey} onOpenChange={o => { if (!o) setSelKey(null) }}>
        <SheetContent side="right" className="w-full sm:max-w-4xl overflow-y-auto p-0">
          <LoadTestDetail detail={detail} loading={dLoading} error={dErr} onOpenRun={openRun} />
        </SheetContent>
      </Sheet>

      {/* ───── 诊断包 ───── */}
      <Sheet open={diagOpen} onOpenChange={setDiagOpen}>
        <SheetContent side="right" className="w-full sm:max-w-3xl overflow-y-auto">
          <SheetHeader className="text-left">
            <SheetTitle>诊断包</SheetTitle>
            <SheetDescription>
              {diag && !diag.error ? `${diag.deployment_id || '未注册工位'} · ${fmtCNFull(diag.created_at)} · ${diag.software || ''} v${diag.version || '?'}` : (diag?.error || '加载中…')}
            </SheetDescription>
          </SheetHeader>
          {!diag && <div className="py-16 text-center"><Loader2 className="h-5 w-5 animate-spin mx-auto text-slate-400" /></div>}
          {diag && !diag.error && (
            <div className="space-y-3 mt-4 text-xs">
              <div className="text-slate-600">日志：错误 {diag.log_counts?.error ?? '—'} · 警告 {diag.log_counts?.warn ?? '—'} · 共 {diag.log_counts?.total ?? '—'} 条　标定 {diag.calibration_id || '—'}</div>
              {[['上传状态', diag.upload_status], ['串口 / USB 设备', diag.ports], ['工位设置', diag.settings]].map(([label, val]) => (
                <details key={label as string} className="border rounded">
                  <summary className="px-2 py-1.5 cursor-pointer text-slate-700">{label as string}</summary>
                  <pre className="px-2 pb-2 whitespace-pre-wrap break-all text-[11px] text-slate-600">{JSON.stringify(val, null, 2)}</pre>
                </details>
              ))}
              <div className="font-medium text-slate-700">运行日志</div>
              <pre className="bg-slate-900 text-slate-100 p-3 rounded max-h-[60vh] overflow-auto whitespace-pre-wrap break-all text-[11px] leading-relaxed">{diag.log_text || '（空）'}</pre>
            </div>
          )}
        </SheetContent>
      </Sheet>
    </div>
  )
}
