'use client'

import { useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { API_BASE_URL } from '@/lib/api-config'
import { fmtCN } from '@/lib/time'
import { appendHotMode, appendProductionDates, exposeProductionFilters, type HotMode } from '@/lib/production-context'
import { Card, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import CpkTrendChart from '@/components/erp/CpkTrendChart'
import {
  ArrowLeft, RefreshCw, CheckCircle2, AlertTriangle, XCircle, FileX2, Loader2, BarChart3, ChevronDown, ChevronRight,
} from 'lucide-react'

interface BaseRow {
  identifier: string
  product_code: string
  is_core_inspection: boolean
  serial_code: string | null
  record_number: string | null
  core_number: string | null
  items: Record<string, number> | null
  item_evals?: Record<string, string>  // 超差项: label -> "3.02% > ±2.5%"
  hot?: boolean              // 显示的这条记录是热机测试(NTC 7-8 在 1–50 kΩ)
  station_overall?: string   // 仅在后端按热机规则改判时出现(工位原判 FAIL)
}
interface QualifiedRow extends BaseRow { qualified_at: string }
interface WarningRow extends BaseRow {
  last_pass_ts: string
  last_test_ts: string
  last_pass_items: Record<string, number> | null
  last_test_items: Record<string, number> | null
  last_pass_hot?: boolean
  last_test_hot?: boolean
}
interface UnqualifiedRow extends BaseRow { last_test_at: string }

const HOT_TIP = '热机测试：NTC（7-8 脚）在 1–50 kΩ，说明刚拉载完还热；DCR 按 ≤70 mΩ 判定'

/** 热机测试标记：刚拉载完还热时复测的记录 */
function HotBadge({ hot, stationOverall }: { hot?: boolean; stationOverall?: string }) {
  if (!hot) return null
  return (
    <span className="inline-block shrink-0 text-[11px] leading-none px-1.5 py-0.5 rounded bg-orange-50 text-orange-700 border border-orange-200 cursor-help"
      title={HOT_TIP + (stationOverall ? '（工位原判 FAIL，按热机规则合格）' : '')}>
      热机
    </span>
  )
}
interface ProductOpt { product_code: string; count: number }

interface QualityStat {
  label: string
  unit: string
  spec_standard: number | null
  spec_tol_pct: number | null
  spec_lo: number | null
  spec_hi: number | null
  tolerance_mode: string | null
  n: number
  mean: number | null
  min: number | null
  max: number | null
  max_dev: number | null
  max_dev_pct: number | null
  over_spec: boolean | null
  worst: number | null
  limit_value: number | null
  margin_pct: number | null
  std: number | null
  cpk: number | null
  dev_min_pct: number | null
  dev_max_pct: number | null
  allowed_neg_pct: number | null
  allowed_pos_pct: number | null
}

/** 带符号百分数："-3.52%" / "+2.10%" */
function sgnPct(v: number | null | undefined, digits = 2) {
  if (v === null || v === undefined || Number.isNaN(v)) return '—'
  return `${v > 0 ? '+' : ''}${v.toFixed(digits)}%`
}

// 后端存UTC(有的裸串),统一按北京时间显示,不受浏览器时区影响
const fmtTime = (s: string) => fmtCN(s)

function pickId(r: BaseRow) {
  return r.record_number || (r.serial_code ? r.serial_code.slice(0, 14) + '…' : null) || r.core_number || '—'
}

// 产线扫码有时把「序号」当序列码扫进来(如 260XN0040,9位)，
// 正常序列码是27位分享链接token。这种直接当序号用。
function looksLikeNumber(s?: string | null) {
  return !!s && /^\d{3,4}[A-Z0-9]N\d{3,5}$/i.test(s.trim())
}

/** 序号 + 序列码 都显示：序号为主(人能认)，序列码为辅(机器/追溯用) */
function IdCell({ r }: { r: BaseRow }) {
  const serial = (r.serial_code || '').trim()
  // 序列码本身就是序号格式时，就把它当序号，别再重复显示一遍
  const num = (r.record_number || '').trim() || (looksLikeNumber(serial) ? serial : '')
  const showSerial = serial && serial !== num
  return (
    <div className="leading-tight">
      {num
        ? <div className="font-mono text-xs font-semibold text-slate-800">{num}</div>
        : <div className="font-mono text-xs text-amber-600" title="该记录序号为空，可点右上角「补全序号」">序号未补全</div>}
      {showSerial && (
        <div className="font-mono text-[10px] text-slate-400" title={serial}>{serial.slice(0, 14)}…</div>
      )}
      {r.core_number && <div className="font-mono text-[10px] text-slate-400">磁芯 {r.core_number}</div>}
    </div>
  )
}

function fmtNum(v: number | null | undefined, digits = 3) {
  if (v === null || v === undefined || Number.isNaN(v)) return '—'
  return Number(v).toFixed(digits)
}

function StatCard({ icon, label, value, bg }: any) {
  return (
    <Card className={bg}>
      <CardContent className="p-4 flex items-center gap-3">
        <div className="text-3xl">{icon}</div>
        <div>
          <div className="text-2xl font-bold">{value}</div>
          <div className="text-xs text-slate-600">{label}</div>
        </div>
      </CardContent>
    </Card>
  )
}

/** 展示所有 items，可展开折叠；超差项(evals 命中)标红并排最前 */
function ItemsBlock({ items, evals }: { items: Record<string, number> | null; evals?: Record<string, string> }) {
  const [open, setOpen] = useState(false)
  if (!items || Object.keys(items).length === 0) {
    return <span className="text-slate-400 text-xs">—</span>
  }
  const failKeys = evals ? new Set(Object.keys(evals)) : new Set<string>()
  const entries = Object.entries(items).sort((a, b) => Number(failKeys.has(b[0])) - Number(failKeys.has(a[0])))
  const preview = entries.slice(0, Math.max(3, failKeys.size))
  return (
    <div className="text-[11px] font-mono">
      {(open ? entries : preview).map(([k, v]) => {
        const bad = failKeys.has(k)
        return (
          <div key={k} className={`leading-tight ${bad ? 'text-rose-600 font-bold' : 'text-slate-700'}`}>
            {k}: <b>{fmtNum(v as number, 3)}</b>
          </div>
        )
      })}
      {entries.length > preview.length && (
        <button onClick={() => setOpen(o => !o)} className="text-blue-600 text-[10px] hover:underline mt-0.5 flex items-center gap-0.5">
          {open ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
          {open ? '收起' : `还有 ${entries.length - preview.length} 项`}
        </button>
      )}
    </div>
  )
}

/** 超差/缺项列：逐条列出 "测试项: 实测 vs ERP标准"，规格有、记录没有的写「缺项」；都没有显示绿色符合。
 *  缺项排最前，并提示「按不合格处理」：工位 1.7.7 起缺项会直接判不合格，老版本工位可能还报合格 */
function EvalBlock({ evals }: { evals?: Record<string, string> }) {
  const entries = Object.entries(evals || {}).sort((a, b) => Number(b[1] === '缺项') - Number(a[1] === '缺项'))
  if (entries.length === 0) return <span className="text-emerald-600 text-[11px]">符合 ERP 标准</span>
  const missing = entries.filter(([, note]) => note === '缺项').length
  return (
    <div className="text-[11px] font-mono space-y-0.5">
      {missing > 0 && (
        <div className="inline-block rounded bg-rose-600 text-white px-1.5 py-0.5 font-sans font-semibold">缺 {missing} 项，按不合格处理</div>
      )}
      {entries.map(([k, note]) => (
        <div key={k} className="leading-tight text-rose-600 font-semibold">{k}: {note}</div>
      ))}
    </div>
  )
}

interface Col<R> { header: string; cell: (r: R) => React.ReactNode; w?: string }
function DataTable<R extends { identifier: string }>({
  rows, columns, highlight,
}: { rows: R[]; columns: Col<R>[]; highlight?: boolean }) {
  if (rows.length === 0) {
    return <div className="text-center text-sm text-slate-400 py-10 border rounded-lg">暂无数据</div>
  }
  return (
    <div className="rounded-lg border overflow-auto max-h-[65vh]">
      <Table>
        <TableHeader className="sticky top-0 bg-white z-10">
          <TableRow>
            {columns.map(c => <TableHead key={c.header} className={c.w}>{c.header}</TableHead>)}
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map(r => (
            <TableRow key={r.identifier} className={highlight ? 'bg-amber-50/40 hover:bg-amber-50' : ''}>
              {columns.map(c => <TableCell key={c.header} className="align-top">{c.cell(r)}</TableCell>)}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  )
}

/** 把规格列渲染成人类可读的判定方式（非对称区间显示 -x% ~ +y%） */
function specRule(s: QualityStat): string {
  if (s.tolerance_mode === 'max') return `≤ ${fmtNum(s.limit_value ?? s.spec_hi, 3)}`
  if (s.tolerance_mode === 'min') return `≥ ${fmtNum(s.limit_value ?? s.spec_lo, 3)}`
  if (s.allowed_neg_pct != null && s.allowed_pos_pct != null) {
    const sym = Math.abs(s.allowed_neg_pct + s.allowed_pos_pct) < 1e-9
    if (sym && s.spec_tol_pct != null) return `${fmtNum(s.spec_standard, 3)} ±${s.spec_tol_pct}%`
    return `${fmtNum(s.spec_standard, 3)}  ${sgnPct(s.allowed_neg_pct)} ~ ${sgnPct(s.allowed_pos_pct)}`
  }
  if (s.spec_tol_pct != null) return `${fmtNum(s.spec_standard, 3)} ±${s.spec_tol_pct}%`
  return fmtNum(s.spec_standard, 3)
}

/** 质量分析表：每个测试项的规格 vs 实测（双边±% / 上限 / 下限 三种判定统一处理） */
function QualityStatsTable({ stats }: { stats: QualityStat[] }) {
  if (!stats.length) return <div className="text-center text-sm text-slate-400 py-10 border rounded-lg">暂无统计数据</div>
  return (
    <div className="rounded-lg border overflow-auto">
      <Table>
        <TableHeader className="sticky top-0 bg-white z-10">
          <TableRow>
            <TableHead className="font-medium">测试项</TableHead>
            <TableHead className="text-center">规格判定</TableHead>
            <TableHead className="text-right">下限</TableHead>
            <TableHead className="text-right">上限</TableHead>
            <TableHead className="text-right">样本数</TableHead>
            <TableHead className="text-right">实测均值</TableHead>
            <TableHead className="text-right">实测最小</TableHead>
            <TableHead className="text-right">实测最大</TableHead>
            <TableHead className="text-right">σ</TableHead>
            <TableHead className="text-right">Cpk</TableHead>
            <TableHead className="text-right">实际偏差</TableHead>
            <TableHead className="text-center">余量</TableHead>
            <TableHead className="text-center">结论</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody className="font-mono text-xs">
          {stats.map(s => {
            const overSpec = s.over_spec === true
            // 实际偏差列：双边显示 正负分开的实际偏差区间；单边显示最差值
            let devText: string
            if (s.n === 0) devText = '—'
            else if (s.tolerance_mode === 'max') devText = `max ${fmtNum(s.worst, 3)}`
            else if (s.tolerance_mode === 'min') devText = `min ${fmtNum(s.worst, 3)}`
            else if (s.dev_min_pct != null && s.dev_max_pct != null)
              devText = `${sgnPct(s.dev_min_pct)} ~ ${sgnPct(s.dev_max_pct)}`
            else devText = s.max_dev_pct == null ? '—' : `±${s.max_dev_pct.toFixed(2)}%`
            // 余量列：统一用 margin_pct（正=安全余量，负=超规）
            const margin = s.margin_pct
            return (
              <TableRow key={s.label} className={overSpec ? 'bg-rose-50' : ''}>
                <TableCell className="font-semibold">{s.label}{s.unit ? <span className="text-slate-400"> ({s.unit})</span> : null}</TableCell>
                <TableCell className="text-center text-slate-600">{specRule(s)}</TableCell>
                <TableCell className="text-right text-slate-600">{fmtNum(s.spec_lo, 3)}</TableCell>
                <TableCell className="text-right text-slate-600">{fmtNum(s.spec_hi, 3)}</TableCell>
                <TableCell className="text-right">{s.n}</TableCell>
                <TableCell className="text-right">{fmtNum(s.mean, 3)}</TableCell>
                <TableCell className="text-right">{fmtNum(s.min, 3)}</TableCell>
                <TableCell className="text-right">{fmtNum(s.max, 3)}</TableCell>
                <TableCell className="text-right text-slate-600">{fmtNum(s.std, 4)}</TableCell>
                <TableCell className={`text-right font-bold ${s.cpk == null ? 'text-slate-400' : s.cpk >= 1.33 ? 'text-emerald-700' : s.cpk >= 1 ? 'text-amber-600' : 'text-rose-700'}`}>
                  {fmtNum(s.cpk, 2)}
                </TableCell>
                <TableCell className={`text-right ${overSpec ? 'text-rose-700 font-bold' : 'text-emerald-700'}`}>{devText}</TableCell>
                <TableCell className={`text-center ${overSpec ? 'text-rose-700' : margin != null && margin < 2 ? 'text-amber-600' : 'text-emerald-700'}`}>
                  {margin == null ? '—' : `${margin > 0 ? '+' : ''}${margin.toFixed(2)}%`}
                </TableCell>
                <TableCell className="text-center">
                  {s.over_spec == null ? <span className="text-slate-400">—</span>
                    : overSpec ? <span className="text-rose-700 font-bold">超规</span>
                    : <span className="text-emerald-700">合格</span>}
                </TableCell>
              </TableRow>
            )
          })}
        </TableBody>
      </Table>
    </div>
  )
}

interface BatchSummary {
  product_code: string
  id_field: string
  id_field_label: string
  raw: { total: number; pass: number; fail: number }
  no_id_records: number
  units: { total: number; qualified: number; never_pass: number; warning: number; first_pass: number; retest_pass: number }
  yield: { fpy_pct: number | null; final_pct: number | null }
  retest: { units: number; extra_records: number }
}

/** 批次体检报告：四层口径 */
function BatchSummaryCard({ s }: { s: BatchSummary }) {
  const Cell = ({ label, value, sub, color = 'text-slate-800' }: any) => (
    <div className="flex flex-col">
      <span className="text-[11px] text-slate-500">{label}</span>
      <span className={`text-lg font-bold font-mono ${color}`}>{value}</span>
      {sub && <span className="text-[10px] text-slate-400">{sub}</span>}
    </div>
  )
  return (
    <Card className="border-slate-200">
      <CardContent className="p-4 space-y-3">
        <div className="text-sm font-semibold text-slate-700">
          📋 批次体检报告
          <span className="text-xs font-normal text-slate-400 ml-2">识别口径：{s.id_field_label}（按此去重）</span>
        </div>
        {/* ① 原始记录 */}
        <div className="grid grid-cols-3 md:grid-cols-6 gap-4 pb-2 border-b">
          <Cell label="① 总测试记录" value={s.raw.total} sub={`PASS ${s.raw.pass} / FAIL ${s.raw.fail}`} />
          <Cell label="② 唯一物件" value={s.units.total} sub={`按${s.id_field_label}去重`} color="text-blue-700" />
          <Cell label="合格物件" value={s.units.qualified} color="text-emerald-700" sub="最近一次PASS" />
          <Cell label="不合格物件" value={s.units.never_pass} color={s.units.never_pass > 0 ? 'text-rose-700' : 'text-slate-400'} sub="始终FAIL" />
          <Cell label="异常待复测" value={s.units.warning} color={s.units.warning > 0 ? 'text-amber-600' : 'text-slate-400'} sub="曾PASS最近FAIL" />
          <Cell label="无效数据" value={s.no_id_records} color={s.no_id_records > 0 ? 'text-slate-500' : 'text-slate-400'} sub="无识别号" />
        </div>
        {/* ④ 良率重测 */}
        <div className="grid grid-cols-3 md:grid-cols-6 gap-4">
          <Cell label="一次良率 FPY" value={s.yield.fpy_pct == null ? '—' : `${s.yield.fpy_pct}%`}
                color={s.yield.fpy_pct != null && s.yield.fpy_pct < 80 ? 'text-amber-600' : 'text-emerald-700'} sub={`首测即过 ${s.units.first_pass}`} />
          <Cell label="最终良率" value={s.yield.final_pct == null ? '—' : `${s.yield.final_pct}%`} color="text-emerald-700" sub={`合格 ${s.units.qualified}`} />
          <Cell label="重测后合格" value={s.units.retest_pass} sub="先FAIL后过" />
          <Cell label="重测物件数" value={s.retest.units} sub={`${s.retest.extra_records} 条重测`} />
        </div>
        {s.no_id_records > 0 && (
          <div className="text-[11px] text-amber-600 bg-amber-50 rounded px-2 py-1">
            ⚠️ {s.no_id_records} 条记录缺{s.id_field_label}，无法归属到具体物件（不计入良率）。用日期筛选可避开。
          </div>
        )}
      </CardContent>
    </Card>
  )
}

export default function ProductionDataView({ mode = 'erp', token = '' }: { mode?: 'erp' | 'supplier'; token?: string } = {}) {
  const isSup = mode === 'supplier'
  // 供应商模式:换 base path + 带登录态;公司范围由后端从 token 推导,前端传 company 无效
  const BASE = isSup ? `${API_BASE_URL}/api/supplier/production` : `${API_BASE_URL}/api/erp/production`
  const AUTH: HeadersInit = isSup && token ? { Authorization: `Bearer ${token}` } : {}
  const jget = (url: string) => fetch(url, { headers: AUTH }).then(r => r.json())
  const [stats, setStats] = useState({ qualified: 0, warning: 0, unqualified: 0, invalid: 0 })
  const [qualified, setQualified] = useState<QualifiedRow[]>([])
  const [warning, setWarning] = useState<WarningRow[]>([])
  const [unqualified, setUnqualified] = useState<UnqualifiedRow[]>([])
  const [products, setProducts] = useState<ProductOpt[]>([])
  const [batchSummary, setBatchSummary] = useState<BatchSummary | null>(null)
  const [qualityStats, setQualityStats] = useState<QualityStat[]>([])
  const [qualitySampleN, setQualitySampleN] = useState(0)
  const [qualityErr, setQualityErr] = useState('')
  const [qualitySpecSource, setQualitySpecSource] = useState('')

  const [loading, setLoading] = useState(true)
  const [syncing, setSyncing] = useState(false)
  const [backfilling, setBackfilling] = useState(false)
  const [backfillMsg, setBackfillMsg] = useState('')
  const [loadingStats, setLoadingStats] = useState(false)
  const [lastSync, setLastSync] = useState<string>('')

  // 过滤条件
  const [productFilter, setProductFilter] = useState<string>('all')
  const [from, setFrom] = useState<string>('')  // YYYY-MM-DD
  const [to, setTo] = useState<string>('')
  const [companyFilter, setCompanyFilter] = useState<string>('all')  // "公司|产线|工段" 组合
  const [stations, setStations] = useState<{ company: string; line: string; station: string; count: number }[]>([])
  // 热机数据三档：全部(默认) / 不含热机(hot=0) / 只看热机(hot=only)；列表、统计、质量分析、导出都按这个筛
  const [hotMode, setHotMode] = useState<HotMode>('all')

  useEffect(() => {
    const [company, line, station] = companyFilter === 'all' ? [] : companyFilter.split('|')
    return exposeProductionFilters({
      ...(productFilter !== 'all' ? { product_code: productFilter } : {}),
      ...(company ? { company } : {}), ...(line ? { line } : {}), ...(station ? { station } : {}),
      ...(from ? { since: from } : {}), ...(to ? { until: to } : {}),
    })
  }, [productFilter, companyFilter, from, to])

  const queryString = useMemo(() => {
    const p = new URLSearchParams()
    if (productFilter && productFilter !== 'all') p.append('product', productFilter)
    if (companyFilter && companyFilter !== 'all') {
      const [c, l, st] = companyFilter.split('|')
      if (c) p.append('company', c)
      if (l) p.append('line', l)
      if (st) p.append('station', st)
    }
    appendProductionDates(p, from, to)
    appendHotMode(p, hotMode)
    const s = p.toString()
    return s ? `?${s}` : ''
  }, [productFilter, companyFilter, from, to, hotMode])

  async function loadProducts() {
    try {
      const r = await fetch(`${BASE}/products`, { headers: AUTH })
      const d = await r.json()
      if (Array.isArray(d)) setProducts(d)
    } catch (e) { console.error(e) }
    try {
      const r2 = await fetch(`${BASE}/stations`, { headers: AUTH })
      const d2 = await r2.json()
      if (Array.isArray(d2)) setStations(d2)
    } catch (e) { console.error(e) }
  }

  async function loadAll() {
    setLoading(true)
    try {
      const [statsR, qR, wR, uR] = await Promise.all([
        jget(`${BASE}/stats${queryString}`),
        jget(`${BASE}/qualified${queryString}`),
        jget(`${BASE}/warning${queryString}`),
        jget(`${BASE}/unqualified${queryString}`),
      ])
      // stats 是全局的（没按 filter），下面 4 个数量需要从过滤后的结果计数
      const _q = Array.isArray(qR) ? qR.length : 0
      const _w = Array.isArray(wR) ? wR.length : 0
      const _u = Array.isArray(uR) ? uR.length : 0
      // 当无过滤时，用 stats API；有过滤时，按结果计数
      if (!queryString && statsR && !statsR.error) {
        setStats(statsR)
      } else {
        setStats({
          qualified: _q, warning: _w, unqualified: _u,
          invalid: statsR?.invalid || 0,
        })
      }
      setQualified(Array.isArray(qR) ? qR : [])
      setWarning(Array.isArray(wR) ? wR : [])
      setUnqualified(Array.isArray(uR) ? uR : [])

      // 体检报告：仅在选中具体产品时拉
      if (productFilter && productFilter !== 'all') {
        const bp = new URLSearchParams({ product: productFilter })
        if (companyFilter && companyFilter !== 'all') {
          const [c, l, st] = companyFilter.split('|')
          if (c) bp.append('company', c)
          if (l) bp.append('line', l)
          if (st) bp.append('station', st)
        }
        appendProductionDates(bp, from, to)
        appendHotMode(bp, hotMode)
        try {
          const bs = await jget(`${BASE}/batch-summary?${bp.toString()}`)
          if (bs.error) {
            setBatchSummary(null)
          } else {
            setBatchSummary(bs)
            // 选中产品时，上方 4 个统计卡直接用体检报告的口径，保证和报告卡一致
            // （旧视图 qualified_products 等对新同步的产品识别不准，不再依赖）
            setStats({
              qualified: bs.units.qualified,
              warning: bs.units.warning,
              unqualified: bs.units.never_pass,
              invalid: bs.no_id_records,
            })
          }
        } catch { setBatchSummary(null) }
      } else {
        setBatchSummary(null)
      }
    } catch (e) {
      console.error('[production] load failed', e)
    } finally {
      setLoading(false)
    }
  }

  async function loadQualityStats() {
    if (!productFilter || productFilter === 'all') {
      setQualityErr('请先选择一个产品（顶部筛选器）才能做质量分析')
      setQualityStats([])
      return
    }
    setLoadingStats(true)
    setQualityErr('')
    try {
      const p = new URLSearchParams()
      p.append('product', productFilter)
      if (companyFilter && companyFilter !== 'all') {
        const [c, l] = companyFilter.split('|')
        if (c) p.append('company', c)
        if (l) p.append('line', l)
      }
      appendProductionDates(p, from, to)
      appendHotMode(p, hotMode)
      const r = await fetch(`${BASE}/quality-stats?${p.toString()}`, { headers: AUTH })
      const d = await r.json()
      if (d.error) {
        setQualityErr(d.error)
        setQualityStats([])
      } else {
        setQualityStats(d.stats || [])
        setQualitySampleN(d.sample_count || 0)
        setQualitySpecSource(d.spec_source || '')
      }
    } catch (e: any) {
      setQualityErr(e.message)
    } finally {
      setLoadingStats(false)
    }
  }

  async function triggerSync() {
    setSyncing(true)
    try {
      const r = await fetch(`${BASE}/sync`, { method: 'POST' })
      const d = await r.json()
      setLastSync(d.synced_at || new Date().toISOString())
      await loadProducts()
      await loadAll()
    } catch (e) {
      console.error('[production] sync failed', e)
    } finally {
      setSyncing(false)
    }
  }

  // 补全序号：按 offset 分页循环，补 Supabase 的同时回写飞书
  async function backfillNumbers() {
    setBackfilling(true)
    setBackfillMsg('开始补全序号（只处理序号为空的记录）...')
    // 后端只捞「序号为空」的记录并按序列码分组；补好的自然离开结果集，
    // 反查不到序号的序列码累积进 skip 排除，保证收敛。
    const skip: string[] = []
    let serialsDone = 0
    let sbTotal = 0
    let fsTotal = 0
    let failTotal = 0
    try {
      for (let round = 0; round < 300; round++) {
        let d: any = null
        for (let attempt = 0; attempt < 2; attempt++) {
          try {
            const u = `${BASE}/backfill-numbers?limit=200`
              + (skip.length ? `&skip=${encodeURIComponent(skip.join(','))}` : '')
            const r = await fetch(u, { method: 'POST' })
            d = await r.json()
            break
          } catch {
            d = null  // 超时/非JSON，重试
          }
        }
        if (!d) {
          setBackfillMsg(`网络超时中断 · 已补 ${sbTotal} 条 · 回写飞书 ${fsTotal}。可再点一次继续。`)
          break
        }
        if (!d.ok) {
          setBackfillMsg(`补全失败：${d.error || '未知错误'}`)
          break
        }
        if (d.login_required) {
          setBackfillMsg(`⚠ 还有 ${d.pending} 个序列码待补，但${d.hint || '飞书分享页现在要求登录，无法自动反查序号'}`
            + `（本次已补 Supabase ${sbTotal} 条、回写飞书 ${fsTotal} 条）`)
          await loadAll()
          return
        }
        serialsDone += d.serials_done || 0
        sbTotal += d.sb_filled || 0
        fsTotal += d.feishu_updated || 0
        failTotal += d.failed || 0
        if (Array.isArray(d.failed_serials) && d.failed_serials.length) skip.push(...d.failed_serials)
        if (d.done) break
        if (!d.serials_done) break   // 本轮没推进,防死循环
        setBackfillMsg(`已处理 ${serialsDone} 个序列码 · 补Supabase ${sbTotal} · 回写飞书 ${fsTotal}${failTotal ? ` · 失败 ${failTotal}` : ''}...`)
      }
      setBackfillMsg(serialsDone === 0
        ? '无需补全：所有记录都已有序号 ✓'
        : `完成：处理 ${serialsDone} 个序列码，补Supabase ${sbTotal} 条，回写飞书 ${fsTotal} 条${failTotal ? `，${failTotal} 条查不到序号（多为无效/异常记录）` : ''}`)
      await loadAll()
    } catch (e: any) {
      setBackfillMsg(`补全异常：${e?.message || e}`)
    } finally {
      setBackfilling(false)
    }
  }

  useEffect(() => { loadProducts() }, [])
  useEffect(() => { loadAll() }, [queryString])

  return (
    <div className="container mx-auto p-6 space-y-4">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          {!isSup && (
            <Link href="/erp">
              <Button variant="ghost" size="sm"><ArrowLeft className="h-4 w-4 mr-1"/>返回 ERP</Button>
            </Link>
          )}
          <div>
            <h1 className="text-2xl font-bold">产线数据</h1>
            <p className="text-sm text-slate-500">按识别号去重：最近一次 PASS 为合格；曾 PASS 但最近 FAIL 单列为待复测。历史达标测值取最后一次 PASS。</p>
          </div>
        </div>
        {!isSup && (
          <div className="flex items-center gap-2">
            <Button variant="outline" onClick={backfillNumbers} disabled={backfilling || syncing}>
              {backfilling ? <Loader2 className="mr-2 h-4 w-4 animate-spin"/> : <RefreshCw className="mr-2 h-4 w-4"/>}
              {backfilling ? '补全中...' : '补全序号'}
            </Button>
            <Button onClick={triggerSync} disabled={syncing || backfilling}>
              {syncing ? <Loader2 className="mr-2 h-4 w-4 animate-spin"/> : <RefreshCw className="mr-2 h-4 w-4"/>}
              {syncing ? '同步中...' : '从飞书同步'}
            </Button>
          </div>
        )}
      </div>
      {backfillMsg && (
        <div className="text-sm px-3 py-2 rounded bg-blue-50 text-blue-700 border border-blue-200">{backfillMsg}</div>
      )}

      {/* 过滤栏 */}
      <Card>
        <CardContent className="p-4 grid grid-cols-1 md:grid-cols-5 gap-3 items-end">
          <div>
            <Label className="text-xs text-slate-500">产品/项目</Label>
            <Select value={productFilter} onValueChange={setProductFilter}>
              <SelectTrigger><SelectValue placeholder="选择产品"/></SelectTrigger>
              <SelectContent>
                <SelectItem value="all">全部</SelectItem>
                {products.map(p => (
                  <SelectItem key={p.product_code} value={p.product_code}>{p.product_code} ({p.count})</SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div>
            <Label className="text-xs text-slate-500">工位（公司/产线/工段）</Label>
            <Select value={companyFilter} onValueChange={setCompanyFilter}>
              <SelectTrigger><SelectValue placeholder="全部工位"/></SelectTrigger>
              <SelectContent className="z-[70]">
                <SelectItem value="all">全部</SelectItem>
                {stations.map(s => (
                  <SelectItem key={`${s.company}|${s.line}|${s.station}`} value={`${s.company}|${s.line}|${s.station}`}>
                    {s.company} / {s.line} / {s.station} ({s.count})
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div>
            <Label className="text-xs text-slate-500">起始日期</Label>
            <Input type="date" value={from} onChange={e => setFrom(e.target.value)} />
          </div>
          <div>
            <Label className="text-xs text-slate-500">结束日期</Label>
            <Input type="date" value={to} onChange={e => setTo(e.target.value)} />
          </div>
          <div>
            <Label className="text-xs text-slate-500">热机数据</Label>
            <Select value={hotMode} onValueChange={v => setHotMode(v as HotMode)}>
              <SelectTrigger title={`${HOT_TIP}。列表、统计、质量分析、导出都按这里筛`}><SelectValue/></SelectTrigger>
              <SelectContent className="z-[70]">
                <SelectItem value="all">全部（含热机）</SelectItem>
                <SelectItem value="cold">不含热机</SelectItem>
                <SelectItem value="only">只看热机</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <Button variant="outline" onClick={() => { setProductFilter('all'); setCompanyFilter('all'); setFrom(''); setTo(''); setHotMode('all') }}>清空筛选</Button>
          <Button variant="outline" className="text-emerald-700 border-emerald-300 hover:bg-emerald-50"
            disabled={productFilter === 'all'}
            title={productFilter === 'all' ? '先选一个产品' : '导出批次体检/质量分析/Cpk走势/合格/异常/未合格 六个sheet'}
            onClick={() => {
              const p = new URLSearchParams()
              p.append('product', productFilter)
              if (companyFilter && companyFilter !== 'all') {
                const [cc, ll] = companyFilter.split('|')
                if (cc) p.append('company', cc)
                if (ll) p.append('line', ll)
              }
              appendProductionDates(p, from, to)
              appendHotMode(p, hotMode)
              window.open(`${BASE}/export-xlsx?${p.toString()}${isSup && token ? `&token=${encodeURIComponent(token)}` : ''}`, '_blank')
            }}>
            导出 xlsx
          </Button>
        </CardContent>
      </Card>

      {/* 批次体检报告（选中产品时显示） */}
      {batchSummary && <BatchSummaryCard s={batchSummary} />}

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <StatCard icon={<CheckCircle2 className="text-emerald-600"/>} label="合格" value={stats.qualified} bg="bg-emerald-50"/>
        <StatCard icon={<AlertTriangle className="text-amber-600"/>} label="异常待复测" value={stats.warning} bg="bg-amber-50"/>
        <StatCard icon={<XCircle className="text-rose-600"/>} label="未合格" value={stats.unqualified} bg="bg-rose-50"/>
        <StatCard icon={<FileX2 className="text-slate-500"/>} label="无效数据" value={stats.invalid} bg="bg-slate-50"/>
      </div>

      {loading ? (
        <div className="flex items-center justify-center py-20"><Loader2 className="h-6 w-6 animate-spin text-slate-400"/></div>
      ) : (
        <Tabs defaultValue="qualified" className="w-full">
          <TabsList>
            <TabsTrigger value="qualified">合格 ({qualified.length})</TabsTrigger>
            <TabsTrigger value="warning">异常待复测 ({warning.length})</TabsTrigger>
            <TabsTrigger value="unqualified">未合格 ({unqualified.length})</TabsTrigger>
            <TabsTrigger value="quality" onClick={loadQualityStats}><BarChart3 className="h-3 w-3 mr-1"/>质量分析</TabsTrigger>
          </TabsList>

          <TabsContent value="qualified">
            <DataTable<QualifiedRow>
              rows={qualified}
              columns={[
                { header: '识别号 / 序列码', cell: r => <div className="flex items-start gap-1.5"><IdCell r={r} /><HotBadge hot={r.hot} stationOverall={r.station_overall} /></div> },
                { header: '产品', cell: r => <span className="text-xs">{r.product_code}</span> },
                { header: '合格时间', cell: r => <span className="text-xs">{fmtTime(r.qualified_at)}</span> },
                { header: '测试值', cell: r => <ItemsBlock items={r.items} evals={r.item_evals}/> },
                { header: '超差 / 缺项 (vs ERP标准)', cell: r => <EvalBlock evals={r.item_evals}/> },
              ]}
            />
          </TabsContent>

          <TabsContent value="warning">
            <DataTable<WarningRow>
              rows={warning}
              highlight
              columns={[
                { header: '识别号 / 序列码', cell: r => <IdCell r={r} /> },
                { header: '产品', cell: r => <span className="text-xs">{r.product_code}</span> },
                { header: '最后 PASS', cell: r => <div className="flex items-start gap-1.5"><span className="text-xs">{fmtTime(r.last_pass_ts)}</span><HotBadge hot={r.last_pass_hot} /></div> },
                { header: '最近 (FAIL)', cell: r => <div className="flex items-start gap-1.5"><span className="text-xs text-rose-600">{fmtTime(r.last_test_ts)}</span><HotBadge hot={r.last_test_hot} /></div> },
                { header: '最近测试值', cell: r => <ItemsBlock items={r.last_test_items} evals={r.item_evals}/> },
                { header: '超差 / 缺项 (vs ERP标准)', cell: r => <EvalBlock evals={r.item_evals}/> },
              ]}
            />
          </TabsContent>

          <TabsContent value="unqualified">
            <DataTable<UnqualifiedRow>
              rows={unqualified}
              columns={[
                { header: '识别号 / 序列码', cell: r => <div className="flex items-start gap-1.5"><IdCell r={r} /><HotBadge hot={r.hot} stationOverall={r.station_overall} /></div> },
                { header: '产品', cell: r => <span className="text-xs">{r.product_code}</span> },
                { header: '最近测试', cell: r => <span className="text-xs">{fmtTime(r.last_test_at)}</span> },
                { header: '测试值', cell: r => <ItemsBlock items={r.items} evals={r.item_evals}/> },
                { header: '超差 / 缺项 (vs ERP标准)', cell: r => <EvalBlock evals={r.item_evals}/> },
              ]}
            />
          </TabsContent>

          <TabsContent value="quality">
            <div className="space-y-3">
              <div className="text-sm text-slate-600">
                {productFilter === 'all'
                  ? <span className="text-amber-700">请在顶部筛选器选一个产品。</span>
                  : (
                    <>对 <b>{productFilter}</b> 的合格物件做统计（按识别号去重，每颗取最后一次合格记录{from || to ? '，按日期筛选' : ''}{hotMode === 'cold' ? '，不含热机数据' : hotMode === 'only' ? '，只看热机数据' : ''}）。样本数：<b>{qualitySampleN}</b>。
                    {qualitySpecSource && <span className="text-blue-600">规格来源：{qualitySpecSource}</span>}。<span className="text-slate-400 ml-2">双边项看"实际偏差±% vs 规格±%"；单边项(Dcr上限/Q下限)看最差值是否越限。"余量"正=安全(越大越好)。Cpk：≥1.33 绿(工艺稳定)，1~1.33 黄(偏紧)，&lt;1 红(能力不足)。</span></>
                  )
                }
              </div>
              {qualityErr && (
                <div className="bg-rose-50 border border-rose-200 rounded-lg p-3 text-sm text-rose-700">{qualityErr}</div>
              )}
              {loadingStats ? (
                <div className="flex items-center justify-center py-10"><Loader2 className="h-5 w-5 animate-spin text-slate-400"/></div>
              ) : (
                <QualityStatsTable stats={qualityStats}/>
              )}
              <Button size="sm" variant="outline" onClick={loadQualityStats} disabled={loadingStats}>
                <RefreshCw className="h-3 w-3 mr-1"/>重新计算
              </Button>
              {productFilter !== 'all' && (
                <CpkTrendChart
                  base={BASE} token={isSup ? token : ''}
                  product={productFilter}
                  company={companyFilter !== 'all' ? (companyFilter.split('|')[0] || '') : ''}
                  line={companyFilter !== 'all' ? (companyFilter.split('|')[1] || '') : ''}
                  from={from} to={to}
                  hotMode={hotMode}
                />
              )}
            </div>
          </TabsContent>
        </Tabs>
      )}

      {lastSync && <p className="text-xs text-slate-400">上次同步: {fmtTime(lastSync)}</p>}
    </div>
  )
}
