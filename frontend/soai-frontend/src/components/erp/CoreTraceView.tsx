'use client'

import { useEffect, useMemo, useState } from 'react'
import { API_BASE_URL } from '@/lib/api-config'
import { fmtCN } from '@/lib/time'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Loader2, Search, GitCompareArrows, Route } from 'lucide-react'
import DriftParallelChart from '@/components/erp/DriftParallelChart'
import CenterDriftSlopes from '@/components/erp/CenterDriftSlopes'
import { SITE } from '@/lib/site'

interface Station { company: string; line: string; station: string; count: number }
interface JourneyRec {
  timestamp: string; product_code: string; company: string; line: string; station: string
  overall: string; values: Record<string, number>; delta_pct: Record<string, number>
  evals?: Record<string, string>            // 超差项: 标签 -> "63.04 < 下限63.448"
  spec?: Record<string, { lo: number | null; hi: number | null; std: number | null }>
}
interface CompareRow {
  identifier: string; a_time: string; a_overall: string; a_values: Record<string, number>
  b_time: string; b_overall: string; b_values: Record<string, number>
  delta_pct: Record<string, number>; max_abs_delta: number
  dev_a_pct?: Record<string, number>; dev_b_pct?: Record<string, number>
}
interface SpecStd { standard: number; lo: number | null; hi: number | null }

const fmtTs = (ts?: string) => fmtCN(ts)   // 后端存UTC,统一按北京时间显示
function stKey(s: Station) { return `${s.company}|${s.line}|${s.station}` }

function DeltaCell({ v, threshold }: { v: number | undefined; threshold: number }) {
  if (v === undefined) return <span className="text-slate-300">—</span>
  const over = Math.abs(v) > threshold
  return (
    <span className={over ? 'text-rose-600 font-bold' : Math.abs(v) > threshold / 2 ? 'text-amber-600' : 'text-emerald-600'}>
      {v > 0 ? '+' : ''}{v}%
    </span>
  )
}

export default function CoreTraceView({ mode = 'erp', token = '' }: { mode?: 'erp' | 'supplier'; token?: string } = {}) {
  const isSup = mode === 'supplier'
  const BASE = isSup ? `${API_BASE_URL}/api/supplier/core-trace` : `${API_BASE_URL}/api/erp/core-trace`
  const STATIONS_URL = isSup ? `${API_BASE_URL}/api/supplier/production/stations`
                             : `${API_BASE_URL}/api/erp/production/stations`
  const AUTH: HeadersInit = isSup && token ? { Authorization: `Bearer ${token}` } : {}
  const jget = (url: string) => fetch(url, { headers: AUTH }).then(r => r.json())
  const [stations, setStations] = useState<Station[]>([])
  // 单颗档案
  const [number, setNumber] = useState('')
  const [journey, setJourney] = useState<JourneyRec[]>([])
  const [jLabels, setJLabels] = useState<string[]>([])
  const [jLoading, setJLoading] = useState(false)
  const [jErr, setJErr] = useState('')
  const [searched, setSearched] = useState('')
  // 两站对比
  const [staA, setStaA] = useState('')
  const [staB, setStaB] = useState('')
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const [threshold, setThreshold] = useState(2)
  const [cmpRows, setCmpRows] = useState<CompareRow[]>([])
  const [cmpLabels, setCmpLabels] = useState<string[]>([])
  const [cmpStd, setCmpStd] = useState<Record<string, SpecStd>>({})
  const [cmpSelected, setCmpSelected] = useState<string[]>([])
  const [cmpInfo, setCmpInfo] = useState('')
  const [cmpLoading, setCmpLoading] = useState(false)

  useEffect(() => {
    jget(STATIONS_URL).then(d => {
      if (Array.isArray(d)) {
        setStations(d)
        // 默认:出厂端(CORE_VENDOR)磁芯测试段 → 代工厂(ASSEMBLY_VENDOR)磁芯检
        const a = d.find((s: Station) => s.station?.includes('磁芯测试段'))
        const b = d.find((s: Station) => s.company === SITE.ASSEMBLY_VENDOR && s.station?.includes('磁芯检'))
        if (a) setStaA(stKey(a))
        if (b) setStaB(stKey(b))
      }
    }).catch(() => {})
  }, [])

  async function loadJourney() {
    const n = number.trim()
    if (!n) return
    setJLoading(true); setJErr(''); setSearched(n)
    try {
      const d = await jget(`${BASE}/journey?number=${encodeURIComponent(n)}`)
      if (d.error) { setJErr(d.error); setJourney([]) }
      else { setJourney(d.records || []); setJLabels(d.labels || []) }
    } catch (e: any) { setJErr(e.message) } finally { setJLoading(false) }
  }

  async function loadCompare() {
    if (!staA || !staB) return
    setCmpLoading(true); setCmpInfo('')
    try {
      const [ac, al, as_] = staA.split('|'); const [bc, bl, bs] = staB.split('|')
      const p = new URLSearchParams({ a_company: ac, a_line: al, a_station: as_, b_company: bc, b_line: bl, b_station: bs })
      if (from) p.append('from', `${from}T00:00:00Z`)
      if (to) p.append('to', `${to}T23:59:59Z`)
      const d = await jget(`${BASE}/compare?${p.toString()}`)
      if (d.error) { setCmpInfo(d.error); setCmpRows([]) }
      else {
        const labs: string[] = d.labels || []
        setCmpRows(d.rows || []); setCmpLabels(labs); setCmpStd(d.standards || {})
        // 默认对比:电感(Lx)/漏感(Lk)/等效n
        setCmpSelected(prev => prev.length ? prev.filter(l => labs.includes(l))
          : labs.filter(l => l.startsWith('Lx') || l.startsWith('Lk') || l === '等效n'))
        setCmpInfo(`A站 ${d.a_total} 颗 · B站 ${d.b_total} 颗 · 两边都测过 ${d.both} 颗`)
      }
    } catch (e: any) { setCmpInfo(e.message) } finally { setCmpLoading(false) }
  }

  const jCols = useMemo(() => jLabels.filter(l => !l.startsWith('Q_')), [jLabels])
  const cmpCols = useMemo(() => cmpLabels.filter(l => cmpSelected.includes(l)), [cmpLabels, cmpSelected])
  // 排序与标红只按勾选项的最大|Δ%|算
  const cmpSorted = useMemo(() => {
    const withMax = cmpRows.map(r => {
      let m = 0
      for (const l of cmpCols) {
        const d = r.delta_pct[l]
        if (d !== undefined) m = Math.max(m, Math.abs(d))
      }
      return { ...r, sel_max: Math.round(m * 1000) / 1000 }
    })
    withMax.sort((a, b) => b.sel_max - a.sel_max)
    return withMax
  }, [cmpRows, cmpCols])

  return (
    <div className={isSup ? '' : 'min-h-screen bg-slate-50'}>
      <div className={isSup ? 'space-y-4' : 'container mx-auto p-6 space-y-4'}>
        <div className="flex items-center gap-3">
          <Route className="h-6 w-6 text-blue-600" />
          <div>
            <h1 className="text-2xl font-bold">磁芯追溯</h1>
            <p className="text-sm text-slate-500">同一编号跨工位的测量档案与感值漂移（{SITE.CORE_VENDOR} → {SITE.ASSEMBLY_VENDOR} → 后续工序）</p>
          </div>
        </div>

        {/* 单颗档案 */}
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-base flex items-center gap-2"><Search className="h-4 w-4 text-blue-600" />单颗档案</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="flex items-center gap-2">
              <Input className="w-56 bg-white" placeholder="磁芯编号 / 序号 / 序列码"
                value={number} onChange={e => setNumber(e.target.value)}
                onKeyDown={e => { if (e.key === 'Enter') loadJourney() }} />
              <Button onClick={loadJourney} disabled={jLoading || !number.trim()}>
                {jLoading ? <Loader2 className="h-4 w-4 animate-spin" /> : '查询'}
              </Button>
            </div>
            {jErr && <div className="bg-rose-50 border border-rose-200 rounded p-2 text-sm text-rose-700">{jErr}</div>}
            {searched && !jLoading && !jErr && journey.length === 0 && (
              <div className="text-sm text-slate-400">没有找到编号 {searched} 的测试记录</div>
            )}
            {journey.length > 0 && (
              <div className="rounded border overflow-auto">
                <Table>
                  <TableHeader><TableRow>
                    <TableHead>时间</TableHead><TableHead>工位</TableHead><TableHead>结果</TableHead>
                    {jCols.map(l => <TableHead key={l} className="text-right font-mono text-xs">{l}</TableHead>)}
                    <TableHead className="text-xs">超差项（vs 该工位规格）</TableHead>
                  </TableRow></TableHeader>
                  <TableBody>
                    {journey.map((r, i) => (
                      <TableRow key={i}>
                        <TableCell className="text-xs whitespace-nowrap">{fmtTs(r.timestamp)}</TableCell>
                        <TableCell className="text-xs whitespace-nowrap">{r.company}/{r.line}/{r.station}</TableCell>
                        <TableCell><Badge variant={r.overall === 'PASS' ? 'default' : 'destructive'}>{r.overall}</Badge></TableCell>
                        {jCols.map(l => {
                          const bad = r.evals?.[l]
                          const sp = r.spec?.[l]
                          const range = sp ? `规格 [${sp.lo ?? '—'}, ${sp.hi ?? '—'}]` : '无规格(仅展示)'
                          return (
                            <TableCell key={l}
                              title={`${l} ${range}${bad ? ` · 超差: ${bad}` : ''}`}
                              className={`text-right font-mono text-xs whitespace-nowrap ${bad ? 'bg-rose-50' : ''}`}>
                              {r.values[l] !== undefined ? (
                                <>
                                  <span className={bad ? 'text-rose-700 font-bold' : ''}>
                                    {Number(r.values[l]).toPrecision(6)}
                                  </span>
                                  {bad && <div className="text-[10px] text-rose-600">{bad.replace(/^[\d.eE+-]+\s*/, '')}</div>}
                                  {r.delta_pct[l] !== undefined && (
                                    <div className="text-[10px]"><DeltaCell v={r.delta_pct[l]} threshold={threshold} /></div>
                                  )}
                                </>
                              ) : <span className="text-slate-300">—</span>}
                            </TableCell>
                          )
                        })}
                        <TableCell className="text-xs">
                          {Object.keys(r.evals || {}).length === 0
                            ? (r.overall === 'PASS'
                                ? <span className="text-emerald-600">全部合格</span>
                                : <span className="text-amber-600">各项在规格内（判定见工位规则）</span>)
                            : Object.entries(r.evals || {}).map(([k, v]) => (
                                <div key={k} className="text-rose-600 font-mono whitespace-nowrap">{k}: {v}</div>
                              ))}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            )}
            {journey.length > 0 && (
              <p className="text-xs text-slate-400">红底=该值超出所在工位的下发规格(悬停看规格区间);数值下方的百分比 = 相对上一条记录的漂移；绿≤{threshold / 2}%，黄≤{threshold}%，红&gt;{threshold}%。</p>
            )}
          </CardContent>
        </Card>

        {/* 两站对比 */}
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-base flex items-center gap-2"><GitCompareArrows className="h-4 w-4 text-blue-600" />两站对比</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="flex flex-wrap items-end gap-3">
              <div>
                <Label className="text-xs text-slate-500">A 站（先测）</Label>
                <Select value={staA} onValueChange={setStaA}>
                  <SelectTrigger className="w-72 h-9 bg-white"><SelectValue placeholder="选择工位" /></SelectTrigger>
                  <SelectContent>{stations.map(s => <SelectItem key={stKey(s)} value={stKey(s)}>{s.company}/{s.line}/{s.station}（{s.count}）</SelectItem>)}</SelectContent>
                </Select>
              </div>
              <div>
                <Label className="text-xs text-slate-500">B 站（后测）</Label>
                <Select value={staB} onValueChange={setStaB}>
                  <SelectTrigger className="w-72 h-9 bg-white"><SelectValue placeholder="选择工位" /></SelectTrigger>
                  <SelectContent>{stations.map(s => <SelectItem key={stKey(s)} value={stKey(s)}>{s.company}/{s.line}/{s.station}（{s.count}）</SelectItem>)}</SelectContent>
                </Select>
              </div>
              <div>
                <Label className="text-xs text-slate-500">起始日期</Label>
                <Input type="date" className="h-9 bg-white" value={from} onChange={e => setFrom(e.target.value)} />
              </div>
              <div>
                <Label className="text-xs text-slate-500">结束日期</Label>
                <Input type="date" className="h-9 bg-white" value={to} onChange={e => setTo(e.target.value)} />
              </div>
              <div>
                <Label className="text-xs text-slate-500">漂移阈值%</Label>
                <Input type="number" className="h-9 w-20 bg-white" value={threshold}
                  onChange={e => setThreshold(Number(e.target.value) || 2)} />
              </div>
              <Button onClick={loadCompare} disabled={cmpLoading || !staA || !staB}>
                {cmpLoading ? <Loader2 className="h-4 w-4 animate-spin" /> : '对比'}
              </Button>
            </div>
            {cmpInfo && <div className="text-sm text-slate-500">{cmpInfo}</div>}
            {cmpLabels.length > 0 && (
              <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
                <span className="text-xs text-slate-500">对比项：</span>
                {cmpLabels.filter(l => !l.startsWith('Q_') && !l.startsWith('Turn')).map(l => (
                  <label key={l} className="flex items-center gap-1.5 text-xs cursor-pointer select-none">
                    <input type="checkbox" checked={cmpSelected.includes(l)}
                      onChange={e => setCmpSelected(prev => e.target.checked ? [...prev, l] : prev.filter(x => x !== l))} />
                    <span className="font-mono">{l}</span>
                  </label>
                ))}
              </div>
            )}
            {cmpRows.length > 0 && <DriftParallelChart rows={cmpRows} cols={cmpCols} />}
            {cmpRows.length > 0 && <CenterDriftSlopes rows={cmpRows} cols={cmpCols} standards={cmpStd} />}
            {cmpRows.length > 0 && (
              <div className="rounded border overflow-auto">
                <Table>
                  <TableHeader><TableRow>
                    <TableHead>编号</TableHead><TableHead>A时间</TableHead><TableHead>B时间</TableHead>
                    {cmpCols.map(l => (
                      <TableHead key={l} className="text-right font-mono text-xs">
                        {l}<br />A → B（Δ%）
                        {cmpStd[l] ? <><br /><span className="text-[10px] text-blue-600">中心 {cmpStd[l].standard}</span></> : null}
                      </TableHead>
                    ))}
                    <TableHead className="text-right">最大|Δ|</TableHead>
                  </TableRow></TableHeader>
                  <TableBody>
                    {cmpSorted.map(r => (
                      <TableRow key={r.identifier} className={r.sel_max > threshold ? 'bg-rose-50/50' : ''}>
                        <TableCell className="font-mono text-xs font-bold">{r.identifier}</TableCell>
                        <TableCell className="text-xs whitespace-nowrap">{fmtTs(r.a_time)}</TableCell>
                        <TableCell className="text-xs whitespace-nowrap">{fmtTs(r.b_time)}</TableCell>
                        {cmpCols.map(l => {
                          const bVal = r.b_values[l]
                          const std = cmpStd[l]
                          const bOut = std && bVal !== undefined &&
                            ((std.lo !== null && bVal < std.lo) || (std.hi !== null && bVal > std.hi))
                          return (
                            <TableCell key={l} className="text-right font-mono text-xs whitespace-nowrap">
                              {r.a_values[l] !== undefined && bVal !== undefined ? (
                                <>
                                  {Number(r.a_values[l]).toPrecision(5)} → {Number(bVal).toPrecision(5)}
                                  <div className="text-[10px]"><DeltaCell v={r.delta_pct[l]} threshold={threshold} /></div>
                                  {r.dev_a_pct?.[l] !== undefined && r.dev_b_pct?.[l] !== undefined && (() => {
                                    const dAbs = Math.abs(r.dev_b_pct![l]) - Math.abs(r.dev_a_pct![l])
                                    const tag = dAbs > 0.1 ? <span className="text-amber-600 font-bold"> ↗恶化</span>
                                      : dAbs < -0.1 ? <span className="text-emerald-600"> ↘好转</span> : null
                                    return (
                                      <div className={`text-[10px] ${bOut ? 'text-rose-600 font-bold' : 'text-slate-400'}`}>
                                        偏中心 {r.dev_a_pct![l] > 0 ? '+' : ''}{r.dev_a_pct![l]}% → {r.dev_b_pct![l] > 0 ? '+' : ''}{r.dev_b_pct![l]}%{bOut ? ' 超限' : ''}{tag}
                                      </div>
                                    )
                                  })()}
                                </>
                              ) : <span className="text-slate-300">—</span>}
                            </TableCell>
                          )
                        })}
                        <TableCell className="text-right"><DeltaCell v={r.sel_max} threshold={threshold} /></TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            )}
            <p className="text-xs text-slate-400">
              取每颗磁芯在各站的最后一次测试做对照；排序与标红只看勾选的对比项（最多显示500颗），超阈值整行淡红。
              每格三行：实测 A → B、Δ%（B相对A的漂移）、偏中心（各站相对产品规格中心值的偏差，基准取产品参数库；B站超出上下限时红字标"超限"）。
            </p>
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
