'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { ExternalLink, Loader2, Search } from 'lucide-react'
import { useAuth } from '@/contexts/AuthContext'
import { wwAuthFetch } from '@/lib/ww-auth-fetch'
import { fmtCNFull } from '@/lib/time'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'

export interface PdImportCheck {
  item: string
  standard?: string
  category?: string
  unit?: string
  condition?: string
  pin?: string
  nominal?: string
  tol_type?: string
  tol_val?: string
  lower?: number | null
  upper?: number | null
  vl?: string
  judge?: string
  note?: string
  samples?: string[]
  sample_serials?: string[]
  pass?: boolean | null
  evidence_status?: string
  source_records?: unknown[]
  source_manifest?: {
    schema_version: number
    kind: string
    bucket: string
    path: string
    sha256: string
    records: number
  }
}

export interface PdImportResult {
  success: boolean
  checks: PdImportCheck[]
  standard_fingerprint?: string
  summary: {
    item_index: number
    item: string
    judge: string
    imported: number
    samples: number
    mode: 'replace' | 'append'
    pass: number
    fail: number
  }
}

interface PdCandidate {
  run_id: string
  serial: string
  product_code: string | null
  company: string | null
  line: string | null
  station: string | null
  started_at: string | null
  ended_at: string | null
  status: string
  judgment: string
  pd_max_pc: number | null
  digest: string
  report_url: string
  retested: boolean
  run_count: number
  importable: boolean
  blocked_reason: string | null
  product_match: 'match' | 'unknown' | 'mismatch'
  actual_conditions?: Record<string, unknown>
}

interface CandidatesResponse {
  success: boolean
  error?: string
  inspection: { id: string; iqc_no?: string; material_code?: string; standard_fingerprint?: string }
  pd_item: {
    index: number
    item: string
    pin?: string
    judge: string
    unit?: string
    configured_conditions?: Record<string, unknown>
  }
  association: { status: string; expected_products: { code: string; name: string }[]; message: string }
  items: PdCandidate[]
  total: number
  page: number
  limit: number
  has_more: boolean
}

interface Props {
  open: boolean
  onOpenChange: (open: boolean) => void
  inspection: { id: string; material: string; standard_fingerprint?: string }
  onImported: (data: PdImportResult) => void
  onStandardChanged?: (message: string) => void
  readOnly?: boolean
}

interface ImportedEvidence {
  success: boolean
  error?: string
  source_manifest: NonNullable<PdImportCheck['source_manifest']>
  manifest: {
    pd_item: { index: number; item: string; pin?: string }
    actor: string
    imported_at: string
    mode: 'replace' | 'append'
    configured_conditions?: Record<string, unknown>
    source_records: {
      run_id: string
      serial: string
      sample: string
      judgment: string
      pd_max_pc: number | null
      started_at?: string | null
      ended_at?: string | null
      company?: string | null
      line?: string | null
      station?: string | null
      recipe?: Record<string, unknown>
    }[]
  }
  samples_aligned: boolean
  alignment_message: string | null
}

type Filters = { q: string; days: string; page: number }
const LIMIT = 100

function text(value: unknown): string {
  return typeof value === 'string' || typeof value === 'number' ? String(value) : ''
}

function measurement(value: unknown, unit: string): string {
  return typeof value === 'number' && Number.isFinite(value) ? `${value} ${unit}` : '未记录'
}

function stageSummary(value: unknown, index: number): string {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return `阶段${index + 1}：参数未记录`
  const stage = value as Record<string, unknown>
  const limit = stage.pd_max_pc ?? stage.pd_max_limit_pc
  const pdLimit = limit === 0 ? '关闭' : measurement(limit, 'pC')
  return `阶段${text(stage.stage) || index + 1}：电压${measurement(stage.voltage_v, 'V')}，频率${measurement(stage.frequency_hz, 'Hz')}，测试${measurement(stage.test_s, 's')}，局放上限${pdLimit}`
}

function configuredLimit(conditions: Record<string, unknown>, unit: string): string {
  const lower = typeof conditions.lower === 'number' ? conditions.lower : null
  const upper = typeof conditions.upper === 'number' ? conditions.upper : null
  if (lower != null && upper != null) return `${lower}～${upper} ${unit}`
  if (lower != null) return `≥${lower} ${unit}`
  if (upper != null) return `≤${upper} ${unit}`
  return conditions.nominal != null && text(conditions.nominal) ? `标称${text(conditions.nominal)} ${unit}，未配置数值限值` : '未配置数值限值'
}

/** Import latest PD tests, or inspect verified imported evidence without offering edits. */
export function PdImportDialog({ open, onOpenChange, inspection, onImported, onStandardChanged, readOnly = false }: Props) {
  const { refreshToken } = useAuth()
  const [data, setData] = useState<CandidatesResponse | null>(null)
  const [query, setQuery] = useState('')
  const [days, setDays] = useState('all')
  const [mode, setMode] = useState<'replace' | 'append'>('replace')
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [confirmed, setConfirmed] = useState(false)
  const [conditionsConfirmed, setConditionsConfirmed] = useState(false)
  const [loading, setLoading] = useState(false)
  const [importing, setImporting] = useState(false)
  const [error, setError] = useState('')
  const [standardStale, setStandardStale] = useState(false)
  const [evidence, setEvidence] = useState<ImportedEvidence | null>(null)
  const [evidenceLoading, setEvidenceLoading] = useState(false)
  const [evidenceError, setEvidenceError] = useState('')
  const [evidenceQuery, setEvidenceQuery] = useState('')
  const [evidencePage, setEvidencePage] = useState(0)
  const activeRead = useRef<AbortController | null>(null)
  const activeEvidenceRead = useRef<AbortController | null>(null)

  const loadEvidence = useCallback(async () => {
    activeEvidenceRead.current?.abort()
    const controller = new AbortController()
    activeEvidenceRead.current = controller
    setEvidenceLoading(true)
    setEvidenceError('')
    setEvidence(null)
    setEvidenceQuery('')
    setEvidencePage(0)
    try {
      const response = await wwAuthFetch(`/api/erp/iqc/${encodeURIComponent(inspection.id)}/pd-evidence`, {
        method: 'GET', signal: controller.signal,
      }, refreshToken)
      const result: ImportedEvidence = await response.json()
      if (controller.signal.aborted) return
      if (!response.ok || !result.success) throw new Error(result.error || `无法读取PD导入依据（${response.status}）`)
      if (!Array.isArray(result.manifest?.source_records) || typeof result.samples_aligned !== 'boolean') {
        throw new Error('PD导入依据响应不完整，请重新读取。')
      }
      setEvidence(result)
    } catch (e: unknown) {
      if (!controller.signal.aborted) setEvidenceError(e instanceof Error ? e.message : '无法读取PD导入依据，请重试')
    } finally {
      if (activeEvidenceRead.current === controller) setEvidenceLoading(false)
    }
  }, [inspection.id, refreshToken])

  const load = useCallback(async (filters: Filters) => {
    activeRead.current?.abort()
    const controller = new AbortController()
    activeRead.current = controller
    setLoading(true)
    setError('')
    setSelected(new Set())
    setConfirmed(false)
    setConditionsConfirmed(false)
    try {
      const params = new URLSearchParams({ q: filters.q.trim(), days: filters.days, page: String(filters.page), limit: String(LIMIT) })
      const response = await wwAuthFetch(`/api/erp/iqc/${encodeURIComponent(inspection.id)}/pd-candidates?${params}`, {
        method: 'GET', signal: controller.signal,
      }, refreshToken)
      const result: CandidatesResponse = await response.json()
      if (controller.signal.aborted) return
      if (!response.ok || !result.success) throw new Error(result.error || `无法读取PD记录（${response.status}）`)
      setData(result)
      if (inspection.standard_fingerprint && result.inspection.standard_fingerprint
        && inspection.standard_fingerprint !== result.inspection.standard_fingerprint) {
        setStandardStale(true)
        onStandardChanged?.('服务器检验标准与当前页面不同')
      }
    } catch (e: unknown) {
      if (!controller.signal.aborted) {
        setData(null)
        setError(e instanceof Error ? e.message : '无法读取PD记录，请重试')
      }
    } finally {
      if (activeRead.current === controller) setLoading(false)
    }
  }, [inspection.id, inspection.standard_fingerprint, onStandardChanged, refreshToken])

  useEffect(() => {
    if (!open) return
    setQuery('')
    setDays('all')
    setMode('replace')
    setData(null)
    setEvidence(null)
    setEvidenceLoading(false)
    setLoading(false)
    setEvidenceError('')
    setSelected(new Set())
    setConfirmed(false)
    setConditionsConfirmed(false)
    setError('')
    setStandardStale(false)
    if (readOnly) void loadEvidence()
    else void load({ q: '', days: 'all', page: 0 })
    return () => {
      activeRead.current?.abort()
      activeRead.current = null
      activeEvidenceRead.current?.abort()
      activeEvidenceRead.current = null
    }
  }, [open, readOnly, load, loadEvidence])

  const rows = data?.items || []
  const chosen = rows.filter(row => selected.has(row.run_id))
  const needsConfirmation = chosen.some(row => row.product_match !== 'match')
  const fingerprintChanged = !!inspection.standard_fingerprint && !!data?.inspection.standard_fingerprint
    && inspection.standard_fingerprint !== data.inspection.standard_fingerprint
  const requestFingerprint = inspection.standard_fingerprint || data?.inspection.standard_fingerprint
  const importDisabled = readOnly || standardStale || loading || importing || !chosen.length || !requestFingerprint
    || fingerprintChanged || !conditionsConfirmed || (needsConfirmation && !confirmed)
  const selectedConditions = new Map<string, { serials: string[]; conditions: Record<string, unknown> | undefined }>()
  for (const row of chosen) {
    const key = JSON.stringify(row.actual_conditions || null)
    const group = selectedConditions.get(key)
    if (group) group.serials.push(row.serial)
    else selectedConditions.set(key, { serials: [row.serial], conditions: row.actual_conditions })
  }
  const evidenceRows = (evidence?.manifest.source_records || []).filter(row => row.serial.toLowerCase().includes(evidenceQuery.trim().toLowerCase()))
  const evidencePageRows = evidenceRows.slice(evidencePage * LIMIT, (evidencePage + 1) * LIMIT)

  function choose(next: Set<string>) {
    setSelected(next)
    setConfirmed(false)
    setConditionsConfirmed(false)
  }

  function toggle(row: PdCandidate) {
    if (readOnly || loading || importing || !row.importable || row.product_match === 'mismatch') return
    const next = new Set(selected)
    if (next.has(row.run_id)) next.delete(row.run_id)
    else next.add(row.run_id)
    choose(next)
  }

  async function importSelected() {
    if (importDisabled) return
    setImporting(true)
    setError('')
    let response: Response
    try {
      response = await wwAuthFetch(`/api/erp/iqc/${encodeURIComponent(inspection.id)}/import-pd-tests`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          run_ids: chosen.map(row => row.run_id), standard_fingerprint: requestFingerprint, mode,
          confirm_test_conditions: conditionsConfirmed,
          ...(needsConfirmation && confirmed ? { confirm_unmapped_product: true } : {}),
        }),
      }, refreshToken)
    } catch {
      setError('连接中断，导入结果尚未确认。请刷新检验单核对后再操作。')
      setImporting(false)
      return
    }
    try {
      const result: PdImportResult & { error?: string } = await response.json()
      if (response.status === 409) {
        const message = result.error || '检验单或标准已变化'
        setStandardStale(true)
        onStandardChanged?.(message)
        setError(`${message}。请关闭窗口后重新载入检验单；当前输入仍保留。`)
        return
      }
      if (!response.ok || !result.success) { setError(result.error || `PD导入失败（${response.status}）`); return }
      if (!Array.isArray(result.checks) || !Number.isInteger(result.summary?.item_index)) {
        setError('导入响应不完整，请刷新检验单核对结果后再操作。')
        return
      }
      try { onImported(result) }
      catch (error: unknown) {
        setStandardStale(true)
        const message = error instanceof Error ? error.message : '导入项目与当前页面不同，请重新载入检验单核对'
        onStandardChanged?.(message)
        setError(message)
        return
      }
      onOpenChange(false)
    } catch {
      setError('导入结果尚未确认，请刷新检验单核对后再操作。')
    } finally { setImporting(false) }
  }

  return <Dialog open={open} onOpenChange={next => { if (!importing) onOpenChange(next) }}>
    <DialogContent className="flex max-h-[88vh] max-w-5xl flex-col overflow-y-auto">
      <DialogHeader>
        <DialogTitle>{readOnly ? '查看PD导入依据' : '导入PD测试数据'} · {inspection.material}</DialogTitle>
        <DialogDescription className="mt-2 text-xs leading-relaxed">
          {readOnly ? '查看本单已关联的PD序号、判定、局放原值及原始报告。' : <>
            每个序号只列最近一次正式测试。最新一次FAIL按FAIL导入，未完成或未形成判定的记录不能导入。
            请先核对序号和原报告中的测试条件。导入仅更新PD项目，保留局放原值、测试条件及来源记录。
          </>}
        </DialogDescription>
      </DialogHeader>

      <section className="space-y-3 rounded border bg-slate-50 p-3 text-xs text-slate-700">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="font-medium">已导入的PD依据</h3>
          <Button type="button" size="sm" variant="outline" disabled={evidenceLoading || importing} onClick={() => void loadEvidence()} className="h-8 text-xs">
            {evidenceLoading && <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" />}{evidence ? '重新读取依据' : '查看已导入依据'}
          </Button>
        </div>
        {!readOnly && <p>PD导入样本与原报告关联，后续调整请追加或替换导入。样本不足本项要求的抽样数量时，不能直接完成检验。</p>}
        {evidenceError && <p role="alert" className="rounded bg-red-50 p-2 text-red-700">{evidenceError}</p>}
        {evidence && <>
          <p>本次依据已通过服务器完整性核对，共{evidence.source_manifest.records}个序号。导入时间：{fmtCNFull(evidence.manifest.imported_at)}（北京时间）{evidence.manifest.actor ? `，导入人：${evidence.manifest.actor}` : ''}</p>
          {!evidence.samples_aligned && <p role="alert" className="rounded border border-amber-300 bg-amber-50 p-2 text-amber-900">{evidence.alignment_message || '当前PD样本与导入依据不一致，请核对后重新导入。'}</p>}
          {evidence.manifest.configured_conditions && <div className="space-y-1 rounded border bg-white p-2">
            <p className="font-medium">导入时核对的检验配置 · {evidence.manifest.pd_item.item}</p>
            <p>测试端：{text(evidence.manifest.configured_conditions.pin) || '未填写'}；测试条件：{text(evidence.manifest.configured_conditions.condition) || '未填写'}</p>
            <p>数值参考：{configuredLimit(evidence.manifest.configured_conditions, text(evidence.manifest.configured_conditions.unit))}</p>
            {text(evidence.manifest.configured_conditions.note) && <p>备注：{text(evidence.manifest.configured_conditions.note)}</p>}
          </div>}
          <div className="flex flex-wrap items-center gap-2">
            <Label htmlFor="pd-evidence-query" className="text-xs">查找已导入序号</Label>
            <Input id="pd-evidence-query" value={evidenceQuery} onChange={e => { setEvidenceQuery(e.target.value); setEvidencePage(0) }} placeholder="序号或序号片段" className="h-8 max-w-xs bg-white text-xs" />
            <span>当前筛选{evidenceRows.length}条</span>
          </div>
          <div className="max-h-72 overflow-auto rounded border bg-white">
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 bg-slate-100"><tr>
                <th className="px-2 py-2">序号</th><th className="px-2 py-2">导入样本</th><th className="px-2 py-2">原始判定</th>
                <th className="px-2 py-2 text-right">实测最大局放 / pC</th><th className="px-2 py-2">测试时间（北京时间）</th><th className="px-2 py-2">工位 / 原始条件</th><th className="px-2 py-2">原报告</th>
              </tr></thead>
              <tbody>{evidencePageRows.map(row => <tr key={row.run_id} className="border-t align-top">
                <td className="px-2 py-2 font-mono">{row.serial}</td>
                <td className={`px-2 py-2 font-medium ${row.sample === 'PASS' ? 'text-emerald-700' : row.sample === 'FAIL' ? 'text-red-700' : ''}`}>{row.sample}</td>
                <td className={`px-2 py-2 ${row.judgment === 'PASS' ? 'text-emerald-700' : row.judgment === 'FAIL' ? 'text-red-700' : ''}`}>{row.judgment}</td>
                <td className="px-2 py-2 text-right font-mono">{row.pd_max_pc == null ? '—' : String(row.pd_max_pc)}</td>
                <td className="whitespace-nowrap px-2 py-2">{fmtCNFull(row.started_at)}</td>
                <td className="min-w-[200px] px-2 py-2">
                  <p>{[row.company, row.line, row.station].filter(Boolean).join(' / ') || '—'}</p>
                  {row.recipe && <details className="mt-1 text-slate-600"><summary className="cursor-pointer">查看测试条件</summary>
                    <p className="mt-1">方法{text(row.recipe.method) || '未记录'}</p>
                    {Array.isArray(row.recipe.stages) && row.recipe.stages.map((stage, index) => <p key={index} className="mt-1">{stageSummary(stage, index)}</p>)}
                  </details>}
                </td>
                <td className="px-2 py-2"><a href={`/erp/pdtest?run=${encodeURIComponent(row.run_id)}`} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 whitespace-nowrap text-indigo-700 hover:underline">查看<ExternalLink className="h-3 w-3" /></a></td>
              </tr>)}
              {!evidencePageRows.length && <tr><td colSpan={7} className="p-4 text-center text-slate-500">当前筛选没有已导入记录。</td></tr>}</tbody>
            </table>
          </div>
          {evidenceRows.length > LIMIT && <div className="flex items-center justify-between gap-2">
            <span>第{evidencePage + 1}页，每页{LIMIT}条</span>
            <div className="flex gap-2">
              <Button type="button" size="sm" variant="outline" disabled={evidencePage === 0} onClick={() => setEvidencePage(page => Math.max(0, page - 1))}>上一页</Button>
              <Button type="button" size="sm" variant="outline" disabled={(evidencePage + 1) * LIMIT >= evidenceRows.length} onClick={() => setEvidencePage(page => page + 1)}>下一页</Button>
            </div>
          </div>}
        </>}
      </section>

      {readOnly ? <DialogFooter><Button type="button" variant="outline" onClick={() => onOpenChange(false)}>关闭</Button></DialogFooter> : <>

      {data?.pd_item && <p className="text-xs text-slate-600">
        对应第{data.pd_item.index + 1}项：{data.pd_item.item}，{data.pd_item.judge === '计数' ? '按PASS / FAIL导入' : `按实测值导入（${data.pd_item.unit || '未填单位'}）`}
      </p>}
      {data?.association && <p className="text-xs text-slate-600">
        {data.association.expected_products.length > 0 && <>本批产品：{data.association.expected_products.map(p => [p.code, p.name].filter(Boolean).join(' ')).join('、')}。 </>}
        {data.association.message}
      </p>}
      {data?.pd_item.configured_conditions && <div className="space-y-1 rounded border bg-slate-50 p-3 text-xs text-slate-700">
        <h3 className="font-medium">本项配置的测试条件</h3>
        <p>测试端：{text(data.pd_item.configured_conditions.pin) || '未填写'}</p>
        <p>测试条件：{text(data.pd_item.configured_conditions.condition) || '未填写'}</p>
        <p>数值参考：{configuredLimit(data.pd_item.configured_conditions, text(data.pd_item.configured_conditions.unit) || data.pd_item.unit || '')}</p>
        {text(data.pd_item.configured_conditions.note) && <p>备注：{text(data.pd_item.configured_conditions.note)}</p>}
      </div>}

      <form className="flex flex-wrap items-end gap-3" onSubmit={e => { e.preventDefault(); void load({ q: query, days, page: 0 }) }}>
        <div className="min-w-[180px] flex-1 space-y-1">
          <Label htmlFor="pd-import-query" className="text-xs">产品序号</Label>
          <Input id="pd-import-query" value={query} onChange={e => setQuery(e.target.value)} placeholder="序号或序号片段" disabled={importing} className="h-8 text-xs" />
        </div>
        <div className="space-y-1">
          <Label htmlFor="pd-import-days" className="text-xs">测试时间</Label>
          <select id="pd-import-days" value={days} onChange={e => setDays(e.target.value)} disabled={importing} className="h-8 rounded border bg-white px-2 text-xs">
            <option value="all">全部历史</option><option value="7">最近7天</option><option value="30">最近30天</option>
          </select>
        </div>
        <Button type="submit" size="sm" variant="outline" disabled={importing} className="h-8 text-xs">
          {loading ? <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" /> : <Search className="mr-1 h-3.5 w-3.5" />}查询
        </Button>
      </form>

      {fingerprintChanged && <p role="alert" className="rounded border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900">本单标准已变化，请关闭窗口并刷新检验单后重新导入。</p>}
      {error && <p role="alert" className="rounded bg-red-50 p-3 text-xs text-red-700">{error}</p>}

      <div className="flex flex-wrap items-center gap-3 text-xs text-slate-600">
        <span>共{data?.total || 0}个序号，当前页已选{chosen.length}个</span>
        <button type="button" disabled={loading || importing} className="text-indigo-700 hover:underline disabled:opacity-50"
          onClick={() => choose(new Set(rows.filter(row => row.importable && row.product_match !== 'mismatch').map(row => row.run_id)))}>全选当前页可导入</button>
        <button type="button" disabled={loading || importing} className="hover:underline disabled:opacity-50" onClick={() => choose(new Set())}>清空选择</button>
      </div>

      <div className="min-h-[150px] flex-1 overflow-auto rounded border">
        <table className="w-full text-left text-xs">
          <thead className="sticky top-0 bg-slate-50 text-slate-600"><tr>
            <th className="w-9 px-2 py-2"><span className="sr-only">选择</span></th><th className="px-2 py-2">序号</th>
            <th className="px-2 py-2">最近判定</th><th className="px-2 py-2 text-right">实测最大局放 / pC</th>
            <th className="px-2 py-2">测试时间（北京时间）</th><th className="px-2 py-2">工位</th><th className="px-2 py-2">原报告</th>
          </tr></thead>
          <tbody>
            {rows.map(row => {
              const selectable = row.importable && row.product_match !== 'mismatch'
              return <tr key={row.run_id} className={`border-t align-top ${selected.has(row.run_id) ? 'bg-rose-50' : ''}`}>
                <td className="px-2 py-2"><input type="checkbox" aria-label={`选择PD序号${row.serial}`} checked={selected.has(row.run_id)}
                  disabled={!selectable || loading || importing} onChange={() => toggle(row)} /></td>
                <td className="px-2 py-2"><p className="font-mono">{row.serial}</p>
                  <p className="mt-1 text-[11px] text-slate-500">{row.product_code || '未登记产品型号'}</p>
                  {row.product_match === 'unknown' && <p className="mt-1 text-[11px] text-amber-700">待核对本批归属</p>}
                  {row.retested && <p className="mt-1 text-[11px] text-slate-500">共{row.run_count}次，采用最近一次</p>}
                </td>
                <td className="max-w-[220px] px-2 py-2"><p className={row.judgment === 'PASS' ? 'font-medium text-emerald-700' : row.judgment === 'FAIL' ? 'font-medium text-red-700' : 'text-slate-500'}>
                  {row.judgment === 'PASS' || row.judgment === 'FAIL' ? row.judgment : '未形成判定'}</p>
                  {!selectable && <p className="mt-1 text-[11px] text-red-700">{row.blocked_reason || '该记录不能导入'}</p>}
                </td>
                <td className="px-2 py-2 text-right font-mono">{row.pd_max_pc == null ? '—' : String(row.pd_max_pc)}</td>
                <td className="whitespace-nowrap px-2 py-2">{fmtCNFull(row.started_at)}</td>
                <td className="px-2 py-2">{[row.company, row.line, row.station].filter(Boolean).join(' / ') || '—'}</td>
                <td className="px-2 py-2"><a href={`/erp/pdtest?run=${encodeURIComponent(row.run_id)}`} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 whitespace-nowrap text-indigo-700 hover:underline">查看<ExternalLink className="h-3 w-3" /></a></td>
              </tr>
            })}
            {!rows.length && <tr><td colSpan={7} className="p-8 text-center text-slate-500">{loading ? '正在读取PD测试记录…' : '当前筛选没有PD测试记录，请核对序号或时间范围。'}</td></tr>}
          </tbody>
        </table>
      </div>

      {data && (data.page > 0 || data.has_more) && <div className="flex items-center justify-between text-xs text-slate-600">
        <span>第{data.page + 1}页，每页{data.limit}条。翻页会清空本页选择。</span>
        <div className="flex gap-2">
          <Button type="button" size="sm" variant="outline" disabled={loading || importing || data.page === 0} onClick={() => void load({ q: query, days, page: data.page - 1 })}>上一页</Button>
          <Button type="button" size="sm" variant="outline" disabled={loading || importing || !data.has_more} onClick={() => void load({ q: query, days, page: data.page + 1 })}>下一页</Button>
        </div>
      </div>}

      {needsConfirmation && <label className="flex items-start gap-2 rounded border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900">
        <input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)} disabled={importing || loading} />
        <span>已核对所选序号属于本批来料。部分PD记录没有可确认的产品归属，需按实际序号核实。</span>
      </label>}

      {chosen.length > 0 && <div className="space-y-2 rounded border border-amber-300 bg-amber-50 p-3 text-xs text-amber-950">
        <h3 className="font-medium">所选记录的原始PD测试条件（{selectedConditions.size}组）</h3>
        <div className="max-h-48 space-y-3 overflow-auto">
          {[...selectedConditions.entries()].map(([key, group]) => {
            const stages = Array.isArray(group.conditions?.stages) ? group.conditions.stages : []
            return <div key={key} className="space-y-1">
              <p>{group.serials.slice(0, 3).join('、')}{group.serials.length > 3 ? `等${group.serials.length}个序号` : ''}，方法{text(group.conditions?.method) || '未记录'}</p>
              {stages.length ? stages.map((stage, index) => <p key={index}>{stageSummary(stage, index)}</p>) : <p>阶段参数未返回，请查看原报告核对。</p>}
              {group.conditions && <details className="text-[11px] text-amber-800">
                <summary className="cursor-pointer">完整参数</summary>
                <pre className="mt-1 whitespace-pre-wrap break-words font-mono">{JSON.stringify(group.conditions, null, 2)}</pre>
              </details>}
            </div>
          })}
        </div>
        <p>原记录工况可能与本项配置不同。请比较电压、测试时长、局放限值及测试端，导入不会自动认定工况等效。</p>
        <label className="flex items-start gap-2">
          <input type="checkbox" checked={conditionsConfirmed} onChange={e => setConditionsConfirmed(e.target.checked)} disabled={importing || loading} />
          <span>已核对原PD测试条件，确认可用于本项检验</span>
        </label>
      </div>}

      <DialogFooter className="items-center gap-3">
        <div className="mr-auto flex flex-wrap items-center gap-2 text-xs">
          <Label htmlFor="pd-import-mode" className="text-xs">导入方式</Label>
          <select id="pd-import-mode" value={mode} onChange={e => setMode(e.target.value as 'replace' | 'append')} disabled={importing} className="h-8 rounded border bg-white px-2">
            <option value="replace">替换本项PD样本</option><option value="append">追加 / 按序号更新</option>
          </select>
        </div>
        <Button type="button" variant="outline" disabled={importing} onClick={() => onOpenChange(false)}>取消</Button>
        <Button type="button" disabled={importDisabled} onClick={importSelected} className="bg-rose-600 hover:bg-rose-700">
          {importing && <Loader2 className="mr-1 h-4 w-4 animate-spin" />}导入{chosen.length}个序号到PD项
        </Button>
      </DialogFooter>
      </>}
    </DialogContent>
  </Dialog>
}
