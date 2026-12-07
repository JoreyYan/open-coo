'use client'

import { useCallback, useEffect, useState } from 'react'
import Link from 'next/link'
import { useParams, useRouter } from 'next/navigation'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Loader2, ShieldCheck, FileText, ExternalLink, Download, Camera, BookOpen, Database } from 'lucide-react'
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { standardChangeLabel, type IqcStandardUpdate } from '@/lib/iqc-standard-version'
import { countingSampleVerdict, inspectionItemState, inspectionMissingItems, mergeImportedCheckItems, prepareCheckSamples } from '@/lib/iqc-evidence'
import { PdImportDialog, type PdImportResult } from '@/components/erp/iqc/PdImportDialog'
import { iqcSampleRows } from '@/lib/iqc-sample-rows'

interface Check {
  item: string; standard?: string; value?: string; pass?: boolean | null
  category?: string; unit?: string; condition?: string; pin?: string
  nominal?: string; tol_type?: string; tol_val?: string
  lower?: number | null; upper?: number | null
  vl?: string; judge?: string; note?: string
  samples?: string[]
  sample_serials?: string[]
  evidence_status?: string
  src_key?: string
  source_manifest?: { path: string; sha256: string; records: number }
}
interface Sampling { cl?: string; n: number; k?: number | null; full?: boolean }
interface Insp {
  report_waiver_allowed?: boolean
  iqc_no?: string | null
  id: string; asn_id: string; asn_no: string; po_no: string
  supplier_name: string; material: string; material_code: string
  qty: number; accepted_qty: number | null; rejected_qty: number | null
  result: string | null; note: string | null; checks: Check[]
  files: { kind?: string; title: string; file_url: string }[]
  photos?: { title: string; url: string }[]
  sampling?: Record<string, Sampling>
  standard_version?: string | null
  standard_fingerprint?: string
  standard_update?: IqcStandardUpdate
  spec_refs?: string[] | null
  inspector: string | null; status: string; issue_no: string | null
  created_at: string; completed_at?: string | null
}

const RESULT_CLS: Record<string, string> = {
  '免报告放行': 'bg-blue-100 text-blue-700',
  '完全合格': 'bg-emerald-100 text-emerald-700',
  '允收但产品有瑕疵': 'bg-amber-100 text-amber-700',
  '部分不合格': 'bg-orange-100 text-orange-700',
  '不合格': 'bg-red-100 text-red-600',
}
function myEmail(): string {
  try { return JSON.parse(localStorage.getItem('auth_user') || '{}').email || '' } catch { return '' }
}
const HOT_TIP = '热机测试：NTC（7-8 脚）在 1–50 kΩ，说明刚拉载完还热；DCR 按 ≤70 mΩ 判定'
function isStructured(checks?: Check[]) { return !!checks?.length && checks.some(c => c.category) }
function judgeVariable(c: Check): boolean | null {
  if (!(c.samples || []).length || (c.samples || []).some(s => !s.trim() || !Number.isFinite(Number(s)))) return null
  if (c.lower == null && c.upper == null) return null
  const vals = (c.samples || []).map(s => parseFloat(s)).filter(v => !isNaN(v))
  const lo = c.lower ?? -Infinity, up = c.upper ?? Infinity
  return vals.every(v => v >= lo && v <= up)
}
function specText(c: Check): string {
  return c.tol_type === '±%' ? `${c.nominal}±${c.tol_val}%`
    : c.tol_type === '±值' ? `${c.nominal}±${c.tol_val}`
    : c.tol_type === 'MAX' ? `≤${c.nominal}` : c.tol_type === 'MIN' ? `≥${c.nominal}`
    : c.tol_type === '范围' ? `${c.nominal}~${c.tol_val}` : (c.standard || c.nominal || c.note || '')
}

export default function IqcInspectPage() {
  const params = useParams()
  const router = useRouter()
  const id = String(params?.id || '')

  const [insp, setInsp] = useState<Insp | null>(null)
  const [loading, setLoading] = useState(true)
  const [email, setEmail] = useState('')
  // 邮箱→姓名(全站统一映射,邮箱是关联键,姓名做显示)
  const [names, setNames] = useState<Record<string, string>>({})
  const [toast, setToast] = useState('')
  const [results, setResults] = useState<string[]>([])
  const [reqSrc, setReqSrc] = useState('')
  const [stdInfo, setStdInfo] = useState<{ doc_url?: string; sheet_url?: string; version?: string; spec_refs?: string[] } | null>(null)

  const [checks, setChecks] = useState<Check[]>([])
  const [structured, setStructured] = useState(false)
  const [result, setResult] = useState('完全合格')
  const [acc, setAcc] = useState('')
  const [rej, setRej] = useState('0')
  const [note, setNote] = useState('')
  const [files, setFiles] = useState<File[]>([])
  const [photos, setPhotos] = useState<{ title: string; url: string }[]>([])
  const [photoBusy, setPhotoBusy] = useState(false)
  const [busy, setBusy] = useState(false)
  const [standardBusy, setStandardBusy] = useState(false)
  const [staleStandard, setStaleStandard] = useState('')
  const markStandardStale = useCallback((message: string) => {
    setStaleStandard(message || '检验单或标准已变化')
  }, [])

  // 从产线数据导入:到货后在我方 FQC 工位测完,勾选记录 → 电气数据直接进检验项样本
  interface Unit { identifier: string; product_code: string; category: 'qualified' | 'warning' | 'unqualified'; category_label: string; tests: number; retested: boolean; first_pass: boolean; first_at: string | null; last_at: string | null; last_overall: string | null; final_id: string; final_at: string | null; final_overall: string | null; items: Record<string, number>; stations: string[]; final_hot?: boolean; hot_tests?: number }
  interface StationOpt { company: string; line: string; station: string; count: number }
  type Cat = 'all' | 'qualified' | 'warning' | 'unqualified'
  const CAT_CLS: Record<string, string> = { qualified: 'bg-emerald-100 text-emerald-700', warning: 'bg-amber-100 text-amber-700', unqualified: 'bg-red-100 text-red-600' }
  const [impOpen, setImpOpen] = useState(false)
  const [importSourceOpen, setImportSourceOpen] = useState(false)
  const [pdImportOpen, setPdImportOpen] = useState(false)
  const [pdEvidenceOnly, setPdEvidenceOnly] = useState(false)
  const [impStations, setImpStations] = useState<StationOpt[]>([])
  const [impProducts, setImpProducts] = useState<string[]>([])
  // hot: 使用热机数据(默认含);取消勾选则请求带 hot=0,热机记录整条排除
  const [impFilter, setImpFilter] = useState({ station: '', product: '', days: '7', q: '', hot: true })
  const [impCat, setImpCat] = useState<Cat>('all')
  const [impCounts, setImpCounts] = useState<{ qualified: number; warning: number; unqualified: number }>({ qualified: 0, warning: 0, unqualified: 0 })
  const [impNoId, setImpNoId] = useState(0)
  const [impRows, setImpRows] = useState<Unit[]>([])
  const [impSel, setImpSel] = useState<Set<string>>(new Set())
  const [impLoading, setImpLoading] = useState(false)
  const [impBusy, setImpBusy] = useState(false)
  const [impInfo, setImpInfo] = useState('')

  async function openImport() {
    if (staleStandard) { say('请先重新载入检验单，再导入测试数据'); return }
    setImpOpen(true); setImpInfo('')
    try {
      const [st, pr] = await Promise.all([
        fetch('/api/erp/production/stations').then(r => r.json()).catch(() => []),
        fetch('/api/erp/production/products').then(r => r.json()).catch(() => []),
      ])
      const sts: StationOpt[] = Array.isArray(st) ? st : []
      setImpStations(sts)
      setImpProducts(Array.isArray(pr) ? pr.map((x: { product_code: string }) => x.product_code) : [])
      // 默认选我方 FQC 工位(没有就全部)
      const mine = sts.find(x => /FQC/i.test(x.station || '') || /智子/.test(x.company || ''))
      const f = { ...impFilter, station: mine ? `${mine.company}|${mine.line}|${mine.station}` : '' }
      setImpFilter(f)
      await loadImportRows(f)
    } catch { /* ignore */ }
  }
  async function loadImportRows(f = impFilter) {
    setImpLoading(true)
    try {
      const p = new URLSearchParams()
      if (f.station) { const [c, l, st] = f.station.split('|'); if (c) p.set('company', c); if (l) p.set('line', l); if (st) p.set('station', st) }
      if (f.product) p.set('product_code', f.product)
      if (f.days) p.set('days', f.days)
      if (f.q) p.set('q', f.q)
      if (!f.hot) p.set('hot', '0')
      const d = await fetch(`/api/erp/production/units?${p.toString()}`).then(r => r.json())
      setImpRows(d.success ? (d.items || []) : [])
      setImpCounts(d.counts || { qualified: 0, warning: 0, unqualified: 0 })
      setImpNoId(d.no_id || 0)
      setImpSel(new Set())
    } finally { setImpLoading(false) }
  }
  async function doImport() {
    if (staleStandard) { setImpInfo('检验单已变化，请关闭窗口后重新载入；当前输入仍保留'); return }
    if (!impSel.size) { setImpInfo('先勾选要导入的产品'); return }
    setImpBusy(true); setImpInfo('')
    try {
      const chosen = impRows.filter(u => impSel.has(u.final_id))
      const categories: Record<string, string> = {}
      chosen.forEach(u => { categories[u.final_id] = u.category })
      const response = await fetch(`/api/erp/iqc/${id}/import-tests`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ record_ids: chosen.map(u => u.final_id), categories, mode: 'replace', standard_fingerprint: insp?.standard_fingerprint }),
      })
      const d = await response.json()
      if (response.status === 409) {
        markStandardStale(d.error || '检验单或标准已变化')
        setImpInfo(`${d.error || '检验单或标准已变化'}。请关闭窗口后重新载入；当前输入仍保留`)
        return
      }
      if (!d.success) { setImpInfo(`❌ ${d.error}`); return }
      const imported = prepareCheckSamples<Check>(d.checks || [], insp?.sampling)
      const matched: { item: string; key: string }[] = d.summary?.matched || []
      const indices = imported.flatMap((c, i) => matched.some(m => m.item === c.item && m.key === c.src_key) ? [i] : [])
      try {
        if (insp?.standard_fingerprint && d.standard_fingerprint !== insp.standard_fingerprint) {
          throw new Error('导入返回的标准与当前页面不同')
        }
        setChecks(mergeImportedCheckItems(checks, imported, indices))
      } catch (error: unknown) {
        const message = error instanceof Error ? error.message : '导入返回的标准与当前页面不同'
        markStandardStale(message)
        setImpInfo(`${message}。服务器可能已保存导入，请关闭窗口后重新载入核对，不要重复导入；当前输入仍保留`)
        return
      }
      if (d.standard_fingerprint) setInsp(current => current ? { ...current, standard_fingerprint: d.standard_fingerprint } : current)
      const sm = d.summary || {}
      if (!acc) setAcc(String(d.suggested?.accepted ?? ''))
      if (!rej || rej === '0') setRej(String(d.suggested?.rejected ?? 0))
      setNote(n => n ? n : (sm.tag || ''))
      setImpOpen(false)
      say(`✅ 已导入 ${sm.n} 颗（合格${sm.qualified ?? 0}·警告${sm.warning ?? 0}·不合格${sm.unqualified ?? 0}）→ ${(sm.matched || []).length} 个检验项${(sm.unmatched || []).length ? `；未对上: ${(sm.unmatched || []).join('、')}` : ''}`)
    } catch (e: unknown) { setImpInfo(`❌ ${e instanceof Error ? e.message : String(e)}`) } finally { setImpBusy(false) }
  }

  function receivePdImport(data: PdImportResult) {
    try {
      if (insp?.standard_fingerprint && data.standard_fingerprint !== insp.standard_fingerprint) {
        throw new Error('PD导入返回的标准与当前页面不同')
      }
      const imported = prepareCheckSamples<Check>(data.checks, insp?.sampling)
      setChecks(mergeImportedCheckItems(checks, imported, [data.summary.item_index]))
    } catch (error: unknown) {
      const message = error instanceof Error ? error.message : 'PD导入返回的标准与当前页面不同'
      markStandardStale(message)
      throw new Error(`${message}。服务器可能已保存导入，请重新载入检验单核对；当前输入仍保留`)
    }
    if (data.standard_fingerprint) setInsp(current => current ? { ...current, standard_fingerprint: data.standard_fingerprint } : current)
    say(`PD项目已导入${data.summary.imported}个序号，现有${data.summary.samples}个PD样本；其它项目的输入保留`)
  }

  function say(m: string) { setToast(m); setTimeout(() => setToast(''), 6000) }

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const d = await fetch(`/api/erp/iqc/${id}/detail`, { cache: 'no-store' }).then(r => r.json())
      if (!d.success) { say(`❌ ${d.error}`); return false }
      const r: Insp = d.inspection
      setInsp(r); setResults(d.results || []); setStdInfo(d.standard || null)
      setResult(r.result || '完全合格')
      setAcc(String(r.accepted_qty ?? r.qty ?? '')); setRej(String(r.rejected_qty ?? 0))
      setNote(r.note || ''); setPhotos(r.photos || [])
      if (isStructured(r.checks)) {
        setStructured(true)
        setReqSrc(`检验标准 v${r.standard_version || '?'}`)
        setChecks(prepareCheckSamples(r.checks, r.sampling))
      } else {
        setStructured(false)
        setReqSrc(d.requirement_source || '')
        const saved: Check[] = r.checks?.length ? r.checks : []
        setChecks((d.requirement_items || []).map((it: { item: string; standard: string }) => {
          const s = saved.find(c => c.item === it.item)
          return { item: it.item, standard: it.standard, value: s?.value || '', pass: s?.pass ?? null }
        }))
      }
      setStaleStandard('')
      return true
    } catch (error: unknown) {
      say(`❌ ${error instanceof Error ? error.message : '读取检验单失败，请重试'}`)
      return false
    } finally { setLoading(false) }
  }, [id])
  useEffect(() => {
    setEmail(myEmail())
    fetch('/api/erp/user-names').then(r => r.json())
      .then(d => { if (d.success) setNames(d.names || {}) }).catch(() => {})
    if (id) load()
  }, [id, load])
  const dispName = (em?: string | null) => em ? (names[em.toLowerCase()] || em) : ''

  const readonly = insp ? insp.status !== '待检' : false
  const missingItems = inspectionMissingItems(checks, insp?.sampling)

  function verdict(c: Check): string { return inspectionItemState(c, insp?.sampling) }
  function verdictClass(c: Check): string {
    const v = verdict(c)
    return v === 'PASS' ? 'bg-emerald-100 text-emerald-700' : v === 'FAIL' ? 'bg-red-100 text-red-600' : 'bg-amber-100 text-amber-700'
  }
  function locateCheck(index: number) {
    const target = document.getElementById(`iqc-check-${index}`)
    target?.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'center' })
    target?.focus({ preventScroll: true })
  }

  async function reapplyStandard() {
    if (!insp?.standard_update?.can_reapply || standardBusy) return
    if (!window.confirm(`对齐现行标准 v${insp.standard_update.latest || '?'}？服务器会归档旧快照，并保留条件相同项目的已保存测量。新增或条件变化的项目需补检。当前页面未保存的输入将清除。`)) return
    setStandardBusy(true)
    try {
      const response = await fetch(`/api/erp/iqc/${id}/reapply-standard`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ standard_fingerprint: insp.standard_fingerprint }),
      })
      const d = await response.json()
      if (response.status === 409) { markStandardStale(d.error || '检验单已变化'); return }
      if (!d.success) { say(`❌ ${d.error}`); return }
      markStandardStale('标准已对齐，需重新载入服务器保存的项目和测量')
      if (await load()) setFiles([])
      say(`已对齐检验标准 v${d.standard_version || '?'}，请核对保留的测量及待补项目`)
    } catch (e: unknown) {
      say(`❌ ${e instanceof Error ? e.message : String(e)}`)
    } finally { setStandardBusy(false) }
  }

  async function reloadLatest() {
    if (!window.confirm('重新载入服务器保存的检验单？当前页面未保存的样本、意见、数量和待上传附件将清除。请先保留需要的输入。')) return
    setImpOpen(false); setPdImportOpen(false); setImportSourceOpen(false)
    if (await load()) setFiles([])
  }

  function setSample(idx: number, si: number, val: string) {
    setChecks(cs => cs.map((c, i) => {
      if (i !== idx) return c
      const samples = [...(c.samples || [])]
      samples[si] = val
      const nc = { ...c, samples }
      if (c.judge !== '计数' && c.tol_type !== '目视') nc.pass = judgeVariable(nc)
      else if (c.judge === '计数' && c.tol_type !== '目视') nc.pass = samples.some(s => countingSampleVerdict(s) == null)
        ? null : samples.every(s => countingSampleVerdict(s) === 'PASS')
      return nc
    }))
  }

  async function uploadPhoto(f: File) {
    setPhotoBusy(true)
    try {
      const fd = new FormData(); fd.append('file', f)
      const d = await fetch(`/api/erp/iqc/${id}/photo`, { method: 'POST', body: fd }).then(x => x.json())
      if (d.success) setPhotos(d.photos || [])
      else say(`❌ 照片上传失败: ${d.error}`)
    } finally { setPhotoBusy(false) }
  }

  const failCount = checks.filter(c => verdict(c) === 'FAIL').length

  async function complete() {
    if (!email) { say('❌ 未登录'); return }
    if (staleStandard) { say('检验单已变化，请先重新载入核对；当前输入仍保留'); return }
    if (missingItems.length) {
      say(`还有${missingItems.length}项未完成，具体缺项已列在页面上方`)
      document.getElementById('iqc-missing-items')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
      return
    }
    const a = parseFloat(acc), j = parseFloat(rej) || 0
    if (isNaN(a)) { say('❌ 允收数量必填'); return }
    if (result === '完全合格' && j > 0) { say('❌ 完全合格不应有拒收数量'); return }
    if (result === '完全合格' && failCount > 0) { say(`❌ 有${failCount}个检验项FAIL,不能判完全合格`); return }
    setBusy(true)
    try {
      for (const f of files) {
        const fd = new FormData(); fd.append('file', f)
        const u = await fetch(`/api/erp/iqc/${id}/upload`, { method: 'POST', body: fd }).then(x => x.json())
        if (!u.success) throw new Error(`文件「${f.name}」上传失败: ${u.error}`)
      }
      const response = await fetch(`/api/erp/iqc/${id}/complete`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ inspector: email, result, accepted_qty: a, rejected_qty: j, note, checks, standard_fingerprint: insp?.standard_fingerprint }),
      })
      const d = await response.json()
      if (response.status === 409) { markStandardStale(d.error || '检验单已变化'); return }
      if (d.success) {
        say(d.issue_no ? `✅ 检验完成,已开品质异常单 ${d.issue_no}` : '✅ 检验完成')
        setTimeout(() => router.push('/erp/iqc'), 800)
      } else say(`❌ ${d.error}`)
    } catch (e: unknown) { say(`❌ ${e instanceof Error ? e.message : String(e)}`) } finally { setBusy(false) }
  }

  async function releaseWithoutReport() {
    if (!email || !insp || !insp.report_waiver_allowed || staleStandard) return
    const reason = window.prompt(`确认本批 ${insp.qty} pcs 全部允收，免填写IQC报告后进入入库？请填写放行原因：`)
    if (reason === null) return
    if (!reason.trim() || reason.trim().length > 200) { say('请填写1至200字的放行原因'); return }
    if (failCount > 0) { say('已有不合格检验数据，请走正常检验流程'); return }
    setBusy(true)
    try {
      const response = await fetch(`/api/erp/iqc/${id}/complete`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ inspector: email, result: '免报告放行', report_waiver: true, waiver_reason: reason.trim(),
          accepted_qty: insp.qty, rejected_qty: 0, standard_fingerprint: insp.standard_fingerprint }),
      })
      const d = await response.json()
      if (response.status === 409) { markStandardStale(d.error || '检验单已变化'); return }
      if (!d.success) throw new Error(d.error || '放行失败')
      router.push(`/erp/inbound/apply?from_iqc=${id}`)
    } catch (e) { say(e instanceof Error ? e.message : '放行失败，请重新载入核对') }
    finally { setBusy(false) }
  }

  const cats: string[] = []
  if (structured) for (const c of checks) { const k = c.category || '其他'; if (!cats.includes(k)) cats.push(k) }

  function samplingText(cat: string): string {
    if (!insp?.sampling) return ''
    const seen = new Set<string>()
    const parts: string[] = []
    for (const c of checks.filter(x => (x.category || '其他') === cat && x.tol_type !== '目视')) {
      const key = `${c.vl || 'II'}|${c.judge || '计量'}`
      if (seen.has(key)) continue
      seen.add(key)
      const s = insp.sampling[key]
      if (s) parts.push(`VL-${c.vl} ${c.judge}: 抽${s.n}${s.full ? '(全检)' : ''}${s.k ? ` k=${s.k}` : ' Ac=0'}`)
    }
    return parts.join(' · ')
  }

  if (loading) return <div className="min-h-screen bg-slate-50 flex items-center justify-center"><Loader2 className="h-8 w-8 animate-spin text-slate-300" /></div>
  if (!insp) return (
    <div className="min-h-screen bg-slate-50 flex flex-col items-center justify-center gap-3 text-slate-400">
      <div>检验单不存在</div>
      <Link href="/erp/iqc"><Button variant="outline" size="sm">返回 IQC 列表</Button></Link>
    </div>
  )
  // 规范依据:优先用检验单上的快照(这批货按哪版规范判的),老单没快照才回退到当前标准配置
  const specRefs: string[] = (insp.spec_refs && insp.spec_refs.length)
    ? insp.spec_refs : (stdInfo?.spec_refs || [])
  const standardHistory = (insp.files || []).filter(file => file.kind === 'iqc_standard_revision')

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4 pb-28">
      <div className="max-w-6xl mx-auto space-y-4">
        {/* 头部 */}
        <div className="flex items-center gap-3 flex-wrap">
          <Link href="/erp/iqc"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />IQC 列表</Button></Link>
          <div className="flex-1 min-w-[280px]">
            <h1 className="text-xl font-bold text-slate-900 flex items-center gap-2">
              <ShieldCheck className="h-5 w-5 text-rose-600" />IQC 检验 · {insp.material}
              <span className="font-mono text-sm text-slate-400 font-normal">{insp.material_code}</span>
            </h1>
            <div className="text-xs text-slate-500 mt-0.5 flex items-center gap-2 flex-wrap">
              {insp.iqc_no && <span className="font-mono font-bold text-slate-700 bg-slate-100 px-2 py-0.5 rounded mr-1">{insp.iqc_no}</span>}
              <span className="font-mono text-indigo-700">{insp.asn_no}</span>
              <span>{insp.po_no}</span><span>{insp.supplier_name}</span>
              <span>来货 <b>{insp.qty}</b> pcs</span>
              <span>依据: <b className="text-rose-600">{reqSrc}</b></span>
              <span>抽样 MIL-STD-1916</span>
              {specRefs.length > 0 && (
                <span className="flex items-center gap-1">规范:
                  {specRefs.map(r => (
                    <b key={r} className="font-mono text-indigo-700 bg-indigo-50 px-1.5 py-0.5 rounded">{r}</b>
                  ))}
                </span>
              )}
              {!readonly && email && <span>检验人 <b>{dispName(email)}</b>{names[email.toLowerCase()] ? ` (${email})` : ''}</span>}
              {insp.result && <Badge className={`text-[10px] ${RESULT_CLS[insp.result] || ''}`}>{insp.result}</Badge>}
              {failCount > 0 && <span className="text-red-600 font-medium">⚠ {failCount}项FAIL</span>}
            </div>
          </div>
          <div className="flex items-center gap-2">
            {stdInfo?.doc_url && (
              <a href={stdInfo.doc_url} target="_blank" rel="noopener noreferrer">
                <Button variant="outline" size="sm" className="gap-1 text-xs"><BookOpen className="h-3.5 w-3.5" />检验说明</Button>
              </a>
            )}
            {stdInfo?.sheet_url && (
              <a href={stdInfo.sheet_url} target="_blank" rel="noopener noreferrer">
                <Button variant="outline" size="sm" className="gap-1 text-xs"><FileText className="h-3.5 w-3.5" />标准模板</Button>
              </a>
            )}
            {!readonly && structured && (
              <Button size="sm" variant="outline" disabled={!!staleStandard} className="gap-1 text-xs border-rose-300 text-rose-700" onClick={() => setImportSourceOpen(true)}>
                <Database className="h-3.5 w-3.5" />导入测试数据
              </Button>
            )}
            {checks.some(c => c.source_manifest) && (
              <Button size="sm" variant="outline" className="gap-1 text-xs" onClick={() => { setPdEvidenceOnly(true); setPdImportOpen(true) }}>
                <FileText className="h-3.5 w-3.5" />查看PD导入依据
              </Button>
            )}
            {readonly && structured && (
              <a href={`/api/erp/iqc/${id}/export`} target="_blank" rel="noopener noreferrer">
                <Button size="sm" className="gap-1 text-xs bg-slate-800 hover:bg-slate-900"><Download className="h-3.5 w-3.5" />导出检验报告</Button>
              </a>
            )}
          </div>
        </div>

        {!readonly && insp.standard_update?.changed && (
          <div className="flex items-start justify-between gap-4 rounded-md border border-amber-300 bg-amber-50 p-4 text-sm text-amber-900">
            <div>
              <p className="font-semibold">本单标准 v{insp.standard_version || '?'}；{standardChangeLabel(insp.standard_update)}</p>
              <p className="mt-1">{insp.standard_update.can_reapply
                ? '可对齐现行标准：旧快照归档，条件相同项目的已保存测量保留；新增或条件变化的项目需补检。'
                : '标准内容已有更新，请重新载入检验单核对服务器保存的项目和测量。'}</p>
            </div>
            {insp.standard_update.can_reapply && (
              <Button size="sm" variant="outline" disabled={standardBusy || busy || !!staleStandard} onClick={reapplyStandard}>
                {standardBusy ? '对齐中…' : '对齐现行标准'}
              </Button>
            )}
          </div>
        )}

        {toast && <div className="p-3 bg-slate-800 text-white rounded-md text-sm sticky top-2 z-20">{toast}</div>}
        {!readonly && insp.report_waiver_allowed && <section className="rounded-md border border-blue-200 bg-blue-50 p-4 text-sm space-y-2">
          <p className="font-semibold">已批准免报告的物料 · 免填 IQC 报告放行</p>
          <p>确认本批 {insp.qty} pcs 全部允收并填写原因后，直接进入入库页面。系统保留操作人、时间及原因，结论标记为“免报告放行”。</p>
          <Button disabled={busy || standardBusy || impBusy || !!staleStandard || !email} onClick={releaseWithoutReport}>免填报告 · 确认允收并去入库</Button>
        </section>}
        {staleStandard && <section role="alert" className="flex flex-wrap items-start justify-between gap-3 rounded-md border border-amber-400 bg-amber-50 p-4 text-sm text-amber-950">
          <div className="min-w-0 flex-1"><p className="font-semibold">检验单已变化，请重新载入后继续</p>
            <p className="mt-1">{staleStandard}。当前页面输入仍保留，暂不合并其它版本的项目。重新载入前请先保留未保存的输入。</p></div>
          <Button size="sm" variant="outline" disabled={busy || standardBusy || impBusy} onClick={reloadLatest}>重新载入检验单</Button>
        </section>}
        {standardHistory.length > 0 && <section aria-label="标准更新记录" className="rounded-lg border border-slate-200 bg-white p-4 text-sm">
          <h2 className="font-medium text-slate-800">标准更新记录</h2>
          <p className="mt-1 text-xs text-slate-500">查看对齐前的完整标准、原始检验数据和各项目处理依据（JSON）。</p>
          <div className="mt-3 flex flex-wrap gap-3">{standardHistory.map((file, index) => (
            <a key={index} href={file.file_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-xs text-indigo-700 hover:underline">
              <FileText className="h-3.5 w-3.5" />{file.title}<ExternalLink className="h-3 w-3" />
            </a>
          ))}</div>
        </section>}
        {!readonly && missingItems.length > 0 && (
          <section id="iqc-missing-items" aria-label="未完成检验项目" className="scroll-mt-20 rounded-md border border-amber-300 bg-amber-50 p-4 text-sm text-amber-950">
            <h2 className="font-semibold">还有{missingItems.length}项未完成</h2>
            <p className="mt-1 text-xs text-amber-800">已有测量数据保留。请按以下清单补齐后再完成检验。</p>
            <ol className="mt-3 space-y-3">
              {missingItems.map(gap => (
                <li key={gap.index} className="flex items-start justify-between gap-4">
                  <div>
                    <p className="font-medium">第{gap.index + 1}项 · {gap.item.replace(/\s+/g, ' ')}{gap.pin && <span className="ml-2 font-normal text-xs">{gap.pin.replace(/\s+/g, ' ')}</span>}</p>
                    <p className="mt-0.5 text-xs leading-relaxed">{gap.reasons.join('；')}</p>
                    {gap.needs_limits && <Link href="/erp/iqc/standards" target="_blank" className="mt-1 inline-block text-xs underline">查看检验标准配置</Link>}
                  </div>
                  <Button type="button" size="sm" variant="outline" className="shrink-0" onClick={() => locateCheck(gap.index)}>定位</Button>
                </li>
              ))}
            </ol>
          </section>
        )}
        {!structured && insp.status === '待检' && (
          <div className="p-2.5 rounded-md bg-amber-50 border border-amber-200 text-xs text-amber-700">
            该物料还没有已同步的检验标准,当前按简易模板检验。到 <Link href="/erp/iqc/standards" className="underline font-medium">检验标准配置</Link> 绑定并同步后,重新打开本页即自动套用。
          </div>
        )}

        {/* 检验区 */}
        {structured ? cats.map(cat => {
          const catChecks = checks.map((c, i) => ({ c, i })).filter(x => (x.c.category || '其他') === cat)
          const visual = catChecks.every(x => x.c.tol_type === '目视')
          return (
            <div key={cat} className="bg-white rounded-lg shadow-sm overflow-hidden">
              <div className="bg-slate-100 px-3 py-2 flex items-center gap-2 text-sm">
                <b className="text-slate-700">{cat}</b>
                <span className="text-xs text-slate-400">{samplingText(cat)}</span>
              </div>
              {visual ? (
                <div className="p-3 space-y-2">
                  {catChecks.map(({ c, i }) => (
                    <div key={i} id={`iqc-check-${i}`} tabIndex={-1} className="flex items-center gap-2 flex-wrap focus:outline focus:outline-2 focus:outline-amber-500">
                      <span className="font-medium text-sm w-24">{c.item}</span>
                      <span className="text-xs text-slate-500 flex-1">{c.condition || c.note || '无划伤/破损/污渍/氧化/变形'}</span>
                      <button disabled={readonly} onClick={() => setChecks(cs => cs.map((x, j) => j === i ? { ...x, pass: x.pass !== true } : x))}
                        className={`text-sm px-4 py-1.5 rounded font-medium ${verdictClass(c)} ${readonly ? 'cursor-default' : ''}`}>
                        {verdict(c)}
                      </button>
                    </div>
                  ))}
                  <div className="flex items-center gap-2 flex-wrap pt-2 border-t">
                    {!readonly && (
                      <label className={`text-xs px-3 py-1.5 rounded border cursor-pointer inline-flex items-center gap-1 ${photoBusy ? 'opacity-50' : 'hover:bg-slate-50'}`}>
                        {photoBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Camera className="h-3.5 w-3.5" />}上传外观照片
                        <input type="file" accept="image/*" multiple className="hidden" disabled={photoBusy}
                          onChange={async e => { for (const f of Array.from(e.target.files || [])) await uploadPhoto(f); e.target.value = '' }} />
                      </label>
                    )}
                    {photos.map((p, i) => (
                      <a key={i} href={p.url} target="_blank" rel="noopener noreferrer">
                        {/* eslint-disable-next-line @next/next/no-img-element */}
                        <img src={p.url} alt={p.title} className="h-16 w-16 object-cover rounded border hover:ring-2 ring-rose-300" />
                      </a>
                    ))}
                    {photos.length === 0 && readonly && <span className="text-xs text-slate-400">无照片</span>}
                  </div>
                </div>
              ) : (() => {
                /* Excel式转置网格: 列=检验项, 行=样本1..n, 判定收底 */
                const sampleRows = iqcSampleRows(catChecks.map(({ c }) => c))
                return (
                  <div className="overflow-x-auto">
                    <table className="text-xs border-collapse" style={{ minWidth: '100%' }}>
                      <thead>
                        <tr className="bg-slate-50">
                          <th className="px-2 py-1.5 text-slate-500 text-left whitespace-nowrap sticky left-0 bg-slate-50 z-10 border-b w-12">#</th>
                          <th className="px-2 py-1.5 text-left whitespace-nowrap border-b min-w-36">产品序列号</th>
                          {catChecks.map(({ c, i }) => (
                            <th key={i} id={`iqc-check-${i}`} tabIndex={-1} className="px-1.5 py-1.5 text-slate-700 font-medium whitespace-nowrap border-b border-l text-center focus:outline focus:outline-2 focus:outline-amber-500" style={{ minWidth: 92 }}>
                              {c.item}{c.unit && <div className="text-[10px] text-slate-400 font-normal">({c.unit})</div>}
                              <div className="text-[10px] font-normal text-slate-500">{c.judge === '计数' ? '计数 · PASS / FAIL' : '计量 · 数值'}</div>
                              {c.source_manifest && <div className="text-[10px] font-normal text-indigo-600">PD报告关联 · 通过导入调整</div>}
                            </th>
                          ))}
                        </tr>
                        <tr className="bg-slate-50/60">
                          <td className="px-2 py-1 text-[10px] text-slate-400 sticky left-0 bg-slate-50 z-10 border-b whitespace-nowrap">条件</td>
                          <td className="border-b" />
                          {catChecks.map(({ c, i }) => (
                            <td key={i} className="px-1.5 py-1 text-[10px] text-slate-500 text-center border-b border-l whitespace-nowrap" title={c.condition}>{c.condition || '/'}</td>
                          ))}
                        </tr>
                        <tr className="bg-slate-50/60">
                          <td className="px-2 py-1 text-[10px] text-slate-400 sticky left-0 bg-slate-50 z-10 border-b whitespace-nowrap">SPEC</td>
                          <td className="border-b" />
                          {catChecks.map(({ c, i }) => (
                            <td key={i} className="px-1.5 py-1 text-[10px] text-slate-600 text-center border-b border-l whitespace-nowrap">
                              {specText(c)}
                              {(c.lower != null || c.upper != null) && <div className="text-[9px] text-slate-400">[{c.lower != null ? Number(c.lower.toFixed(4)) : '-∞'}, {c.upper != null ? Number(c.upper.toFixed(4)) : '+∞'}]</div>}
                            </td>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {sampleRows.map((sampleRow, displayIndex) => (
                          <tr key={sampleRow.key} className="border-b hover:bg-slate-50/50">
                            <td className="px-2 py-0.5 text-slate-400 font-mono sticky left-0 bg-white z-10 border-b">{displayIndex + 1}</td>
                            <td className="px-2 py-1 font-mono whitespace-nowrap text-slate-600">{sampleRow.serial || <span className="font-sans text-amber-600">未关联序列号</span>}</td>
                            {catChecks.map(({ c, i }, columnIndex) => {
                              const samples = c.samples || []
                              const si = sampleRow.indices[columnIndex]
                              if (si < 0 || si >= samples.length) return <td key={i} className="border-l bg-slate-50/70" />
                              const s = samples[si]
                              if (c.judge === '计数') {
                                return (
                                  <td key={i} className="border-l text-center p-0.5">
                                    <select disabled={readonly || !!c.source_manifest} value={countingSampleVerdict(s) || ''}
                                      aria-label={`${c.item} 样本${si + 1}判定`}
                                      onChange={e => setSample(i, si, e.target.value)}
                                      className={`w-full h-7 text-[10px] rounded font-medium ${countingSampleVerdict(s) === 'FAIL' ? 'bg-red-100 text-red-600' : countingSampleVerdict(s) === 'PASS' ? 'bg-emerald-50 text-emerald-700' : 'bg-white text-slate-500'}`}>
                                      <option value="">待选择</option><option value="PASS">PASS</option><option value="FAIL">FAIL</option>
                                    </select>
                                  </td>
                                )
                              }
                              const v = parseFloat(s)
                              const bad = !isNaN(v) && ((c.lower != null && v < c.lower) || (c.upper != null && v > c.upper))
                              return (
                                <td key={i} className="border-l p-0.5">
                                  <input value={s} readOnly={readonly || !!c.source_manifest} onChange={e => setSample(i, si, e.target.value)}
                                    className={`w-full h-7 text-[11px] px-1 border-0 rounded text-center focus:ring-1 focus:ring-rose-300 ${bad ? 'bg-red-50 text-red-600 font-medium' : s ? 'bg-emerald-50/40' : 'bg-slate-50'}`} />
                                </td>
                              )
                            })}
                          </tr>
                        ))}
                        {/* 实时统计(照客户报告口径): 均值/σ/Ppk */}
                        {(['均值', 'σ', 'Ppk'] as const).map(lab => (
                          <tr key={lab} className="bg-slate-50/60 border-t">
                            <td className="px-2 py-0.5 text-[10px] text-slate-400 sticky left-0 bg-slate-50 z-10 whitespace-nowrap">{lab}</td>
                            <td />
                            {catChecks.map(({ c, i }) => {
                              if (c.judge === '计数' || c.tol_type === '目视') return <td key={i} className="border-l" />
                              const vals = (c.samples || []).map(s => parseFloat(s)).filter(v => !isNaN(v))
                              if (!vals.length) return <td key={i} className="border-l" />
                              const mean = vals.reduce((a, b) => a + b, 0) / vals.length
                              let out: number | null = null
                              if (lab === '均值') out = mean
                              else {
                                const sd = vals.length >= 2 ? Math.sqrt(vals.reduce((a, b) => a + (b - mean) ** 2, 0) / (vals.length - 1)) : null
                                if (lab === 'σ') out = sd
                                else if (sd) {
                                  const qs: number[] = []
                                  if (c.upper != null) qs.push((c.upper - mean) / sd)
                                  if (c.lower != null) qs.push((mean - c.lower) / sd)
                                  out = qs.length ? Math.min(...qs) / 3 : null
                                }
                              }
                              const kv = insp?.sampling?.[`${c.vl || 'II'}|${c.judge || '计量'}`]?.k
                              const low = lab === 'Ppk' && out != null && kv != null && out < kv / 3
                              return <td key={i} className={`border-l text-center text-[10px] ${low ? 'text-red-600 font-medium' : 'text-slate-500'}`}>{out != null ? Number(out.toFixed(3)) : ''}</td>
                            })}
                          </tr>
                        ))}
                        <tr className="bg-slate-50">
                          <td className="px-2 py-1 text-[10px] text-slate-500 font-medium sticky left-0 bg-slate-50 z-10 whitespace-nowrap">判定</td>
                          <td />
                          {catChecks.map(({ c, i }) => (
                            <td key={i} className="border-l text-center p-1">
                              {c.judge === '计数' || c.source_manifest ? <span className={`px-2 py-0.5 text-[10px] rounded font-bold ${verdictClass(c)}`}>{verdict(c)}</span> : <button disabled={readonly} onClick={() => setChecks(cs => cs.map((x, j) => j === i ? { ...x, pass: x.pass !== true } : x))}
                                className={`px-2 py-0.5 text-[10px] rounded font-bold ${verdictClass(c)} ${readonly ? 'cursor-default' : ''}`}>
                                {verdict(c)}
                              </button>}
                            </td>
                          ))}
                        </tr>
                      </tbody>
                    </table>
                  </div>
                )
              })()}
            </div>
          )
        }) : (
          <div className="bg-white rounded-lg shadow-sm overflow-hidden">
            <table className="w-full text-xs">
              <thead className="bg-slate-50 text-slate-500">
                <tr><th className="text-left px-3 py-2 w-28">检验项</th><th className="text-left px-2 py-2">标准</th>
                  <th className="text-left px-2 py-2 w-48">实测/记录</th><th className="text-center px-2 py-2 w-20">判定</th></tr>
              </thead>
              <tbody>
                {checks.map((c, i) => (
                  <tr key={i} id={`iqc-check-${i}`} tabIndex={-1} className="border-t focus:outline focus:outline-2 focus:outline-amber-500">
                    <td className="px-3 py-2 font-medium">{c.item}</td>
                    <td className="px-2 py-2 text-slate-500">{c.standard}</td>
                    <td className="px-2 py-1.5"><Input value={c.value || ''} readOnly={readonly} onChange={e => setChecks(cs => cs.map((x, j) => j === i ? { ...x, value: e.target.value } : x))} className="h-8 text-xs" /></td>
                    <td className="px-2 py-1.5 text-center">
                      <button disabled={readonly} onClick={() => setChecks(cs => cs.map((x, j) => j === i ? { ...x, pass: x.pass !== true } : x))}
                        className={`text-xs px-2.5 py-1 rounded ${verdictClass(c)}`}>
                        {verdict(c)}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {/* 结论区 */}
        <div className="bg-white rounded-lg shadow-sm p-4 space-y-3">
          <div className="text-sm font-medium text-slate-700">检验结论</div>
          {readonly ? (
            <div className="text-sm text-slate-600 space-y-1">
              <div>结论 <Badge className={`${RESULT_CLS[insp.result || ''] || ''}`}>{insp.result}</Badge> · 允收 <b className="text-emerald-700">{insp.accepted_qty}</b> · 拒收 <b className="text-red-600">{insp.rejected_qty}</b>
                {insp.issue_no && <> · 品质异常单 <Link href="/erp/quality-issues" className="font-mono text-red-600 hover:underline">{insp.issue_no}</Link></>}
              </div>
              {insp.note && <div className="text-xs text-slate-500">意见: {insp.note}</div>}
              <div className="text-xs text-slate-400">检验人 {dispName(insp.inspector)}{insp.inspector && names[insp.inspector.toLowerCase()] ? ` (${insp.inspector})` : ''} · {String(insp.completed_at || '').slice(0, 16).replace('T', ' ')}</div>
              <div className="flex gap-2 flex-wrap pt-1">
                {(insp.files || []).filter(file => file.kind !== 'iqc_standard_revision').map((f, i) => (
                  <a key={i} href={f.file_url} target="_blank" rel="noopener noreferrer" className="text-xs text-indigo-600 hover:underline inline-flex items-center gap-0.5">
                    <FileText className="h-3 w-3" />{f.title}<ExternalLink className="h-2.5 w-2.5" />
                  </a>
                ))}
              </div>
              {insp.status === '已完成' && (
                <Link href={`/erp/inbound/apply?from_iqc=${id}`}>
                  <Button size="sm" className="mt-2 bg-emerald-600 hover:bg-emerald-700 text-xs">从IQC入库</Button>
                </Link>
              )}
            </div>
          ) : (
            <>
              <div className="grid md:grid-cols-3 gap-3">
                <div className="space-y-1">
                  <Label className="text-xs">IQC 结论 *</Label>
                  <select value={result} onChange={e => setResult(e.target.value)} className="w-full h-9 border rounded-md px-2 text-sm bg-white">
                    {(results.length ? results : Object.keys(RESULT_CLS)).map(x => <option key={x}>{x}</option>)}
                  </select>
                </div>
                <div className="space-y-1"><Label className="text-xs">允收数量 *</Label>
                  <Input type="number" value={acc} onChange={e => setAcc(e.target.value)} className="h-9" /></div>
                <div className="space-y-1"><Label className="text-xs">拒收数量</Label>
                  <Input type="number" value={rej} onChange={e => setRej(e.target.value)} className="h-9" /></div>
              </div>
              <div className="space-y-1"><Label className="text-xs">IQC 意见{result !== '完全合格' && <span className="text-red-500">(非完全合格必写,将进品质异常单)</span>}</Label>
                <Input value={note} onChange={e => setNote(e.target.value)} placeholder="不良描述/处理建议" /></div>
              <div className="space-y-1"><Label className="text-xs">我方IQC资料(测试记录等附件,可多选)</Label>
                <input type="file" multiple onChange={e => setFiles(Array.from(e.target.files || []))}
                  className="w-full text-xs border rounded-md p-1.5 bg-slate-50" />
                {files.length > 0 && <div className="text-[11px] text-emerald-700">已选 {files.length} 个文件</div>}</div>
              {result !== '完全合格' && (
                <div className="p-2 rounded bg-red-50 border border-red-200 text-xs text-red-600">
                  ⚠ 非完全合格将自动生成品质异常单,供应商门户可见允收/拒收与意见
                </div>
              )}
              <div className="flex justify-end gap-2 pt-1">
                <Link href="/erp/iqc"><Button variant="outline">返回</Button></Link>
                <Button onClick={complete} disabled={busy || !!staleStandard} className="bg-rose-600 hover:bg-rose-700">
                  {busy ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : null}提交检验结果
                </Button>
              </div>
            </>
          )}
        </div>
      </div>

      {/* 从产线数据导入 */}
      <Dialog open={importSourceOpen} onOpenChange={setImportSourceOpen}>
        <DialogContent className="max-w-md">
          <DialogHeader><DialogTitle>选择测试数据来源</DialogTitle></DialogHeader>
          <p className="text-sm text-slate-600">按所选来源更新对应项目，其它已填写的检验内容保留。</p>
          <div className="flex flex-col gap-3 py-2">
            <Button variant="outline" onClick={() => { setImportSourceOpen(false); void openImport() }}>产线电气测试</Button>
            <Button variant="outline" onClick={() => { setImportSourceOpen(false); setPdEvidenceOnly(false); setPdImportOpen(true) }}>PD局部放电测试</Button>
          </div>
        </DialogContent>
      </Dialog>
      <PdImportDialog open={pdImportOpen} onOpenChange={setPdImportOpen}
        inspection={{ id: insp.id, material: insp.material, standard_fingerprint: insp.standard_fingerprint }}
        readOnly={readonly || pdEvidenceOnly}
        onImported={receivePdImport} onStandardChanged={markStandardStale} />
      <Dialog open={impOpen} onOpenChange={o => !o && setImpOpen(false)}>
        <DialogContent className="max-w-4xl max-h-[85vh] flex flex-col">
          <DialogHeader><DialogTitle>从产线数据导入 · {insp.material}</DialogTitle></DialogHeader>
          <p className="text-xs text-slate-500">按产品（识别号）列出，和产线数据页同一套判定：<b>合格</b>=最后一次 PASS，<b>警告</b>=曾 PASS 但最后一次 FAIL（异常待复测），<b>不合格</b>=从没 PASS；没扫标签的无效记录只计数不列。导入取每颗的最终数据（合格/警告取最后一次 PASS，不合格取最后一次），一颗一个样本；允收预填 合格+警告，拒收预填 不合格，可改。</p>
          <div className="grid grid-cols-5 gap-2 text-xs">
            <div className="space-y-1"><Label className="text-xs">工位</Label>
              <select className="w-full h-8 border rounded px-1 bg-white" value={impFilter.station}
                onChange={e => { const f = { ...impFilter, station: e.target.value }; setImpFilter(f); loadImportRows(f) }}>
                <option value="">全部</option>
                {impStations.map(x => { const v = `${x.company}|${x.line}|${x.station}`; return <option key={v} value={v}>{x.company} / {x.line} / {x.station}（{x.count}）</option> })}
              </select></div>
            <div className="space-y-1"><Label className="text-xs">产品</Label>
              <select className="w-full h-8 border rounded px-1 bg-white" value={impFilter.product}
                onChange={e => { const f = { ...impFilter, product: e.target.value }; setImpFilter(f); loadImportRows(f) }}>
                <option value="">全部</option>
                {impProducts.map(x => <option key={x} value={x}>{x}</option>)}
              </select></div>
            <div className="space-y-1"><Label className="text-xs">最近几天</Label>
              <select className="w-full h-8 border rounded px-1 bg-white" value={impFilter.days}
                onChange={e => { const f = { ...impFilter, days: e.target.value }; setImpFilter(f); loadImportRows(f) }}>
                {['1', '3', '7', '14', '30', '90'].map(x => <option key={x} value={x}>{x} 天</option>)}
              </select></div>
            <div className="space-y-1"><Label className="text-xs">识别号</Label>
              <Input className="h-8 text-xs" value={impFilter.q} placeholder="回车筛选"
                onChange={e => setImpFilter({ ...impFilter, q: e.target.value })}
                onKeyDown={e => { if (e.key === 'Enter') loadImportRows() }} /></div>
            <div className="space-y-1"><Label className="text-xs">热机数据</Label>
              <label className="h-8 flex items-center gap-1.5 cursor-pointer select-none" title={`${HOT_TIP}。取消勾选则热机记录不参与判定和导入`}>
                <input type="checkbox" checked={impFilter.hot}
                  onChange={e => { const f = { ...impFilter, hot: e.target.checked }; setImpFilter(f); loadImportRows(f) }} />
                使用热机数据
              </label></div>
          </div>
          {(() => {
            const shown = impRows.filter(u => impCat === 'all' || u.category === impCat)
            const tab = (k: Cat, label: string, n: number, cls: string) => (
              <button key={k} onClick={() => setImpCat(k)}
                className={`px-2.5 py-1 rounded text-xs font-medium border ${impCat === k ? cls + ' border-transparent ring-2 ring-slate-300' : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-50'}`}>
                {label} {n}
              </button>
            )
            return (<>
              <div className="flex items-center gap-2 text-xs flex-wrap">
                {tab('all', '全部', impRows.length, 'bg-slate-200 text-slate-800')}
                {tab('qualified', '合格', impCounts.qualified, CAT_CLS.qualified)}
                {tab('warning', '警告', impCounts.warning, CAT_CLS.warning)}
                {tab('unqualified', '不合格', impCounts.unqualified, CAT_CLS.unqualified)}
                {impNoId > 0 && <span className="text-slate-400" title="没有序号/序列码/磁芯编号的记录，追不到是哪颗，不参与判定">无效记录 {impNoId} 条（未列）</span>}
                {impLoading && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
              </div>
              <div className="flex items-center gap-3 text-xs text-slate-500 flex-wrap">
                <span>当前 {shown.length} 颗 · 已选 <b className="text-rose-600">{impSel.size}</b></span>
                <button className="text-indigo-600 hover:underline" onClick={() => setImpSel(new Set(shown.map(u => u.final_id)))}>全选当前</button>
                <button className="text-emerald-700 hover:underline" onClick={() => setImpSel(new Set(impRows.filter(u => u.category === 'qualified').map(u => u.final_id)))}>只选合格</button>
                <button className="text-amber-700 hover:underline" onClick={() => setImpSel(new Set(impRows.filter(u => u.category !== 'unqualified').map(u => u.final_id)))}>合格+警告</button>
                <button className="text-slate-500 hover:underline" onClick={() => setImpSel(new Set())}>清空</button>
              </div>
              <div className="flex-1 overflow-auto border rounded">
                <table className="w-full text-xs">
                  <thead className="bg-slate-50 text-slate-500 sticky top-0">
                    <tr><th className="w-8 px-2 py-1.5" /><th className="text-left px-2 py-1.5">识别号</th><th className="text-center px-2 py-1.5">最终判定</th>
                      <th className="text-right px-2 py-1.5">测试次数</th><th className="text-left px-2 py-1.5">最后测试</th><th className="text-left px-2 py-1.5">工位</th><th className="text-left px-2 py-1.5">产品</th>
                      <th className="text-right px-2 py-1.5">L 2-3</th><th className="text-right px-2 py-1.5">L 6-5</th><th className="text-right px-2 py-1.5">等效n</th></tr>
                  </thead>
                  <tbody>
                    {shown.map(u => {
                      const on = impSel.has(u.final_id)
                      const it = u.items || {}
                      const g = (k: string) => { const v = it[k]; return v == null ? '' : Number(Number(v).toFixed(4)) }
                      return (
                        <tr key={u.final_id} className={`border-t cursor-pointer ${on ? 'bg-rose-50' : 'hover:bg-slate-50'}`}
                          onClick={() => setImpSel(s => { const n = new Set(s); if (n.has(u.final_id)) n.delete(u.final_id); else n.add(u.final_id); return n })}>
                          <td className="px-2 py-1 text-center"><input type="checkbox" readOnly checked={on} /></td>
                          <td className="px-2 py-1 font-mono">{u.identifier}
                            {u.final_hot && <span className="ml-1.5 font-sans text-[11px] px-1.5 py-0.5 rounded bg-orange-50 text-orange-700 border border-orange-200 cursor-help" title={HOT_TIP}>热机</span>}</td>
                          <td className="px-2 py-1 text-center"><span className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${CAT_CLS[u.category]}`}>{u.category_label}</span>
                            {u.category === 'warning' && <div className="text-[10px] text-amber-700">最后一次 FAIL，取最后 PASS 值</div>}</td>
                          <td className={`px-2 py-1 text-right font-mono ${u.tests > 1 ? 'text-amber-700' : 'text-slate-400'}`}>{u.tests}次
                            {(u.hot_tests ?? 0) > 0 && <div className="font-sans text-[10px] text-orange-700 whitespace-nowrap" title={HOT_TIP}>含热机 {u.hot_tests} 次</div>}</td>
                          <td className="px-2 py-1 text-slate-500 whitespace-nowrap">{String(u.last_at || '').slice(5, 16).replace('T', ' ')}</td>
                          <td className="px-2 py-1 text-slate-500">{u.stations.join('、')}</td>
                          <td className="px-2 py-1 text-slate-500">{u.product_code}</td>
                          <td className="px-2 py-1 text-right font-mono">{g('Lx_2-3(uH)')}</td>
                          <td className="px-2 py-1 text-right font-mono">{g('Lx_6-5(uH)')}</td>
                          <td className="px-2 py-1 text-right font-mono">{g('等效n')}</td>
                        </tr>
                      )
                    })}
                    {!impLoading && shown.length === 0 && <tr><td colSpan={10} className="py-8 text-center text-slate-400">这个筛选下没有产品。到货后先在我方 FQC 工位扫标签测完，记录同步后（每小时，或产线数据页手动同步）再来导。</td></tr>}
                  </tbody>
                </table>
              </div>
            </>)
          })()}
          {impInfo && <div className="text-xs text-red-600">{impInfo}</div>}
          <DialogFooter>
            <Button variant="outline" onClick={() => setImpOpen(false)}>取消</Button>
            <Button onClick={doImport} disabled={impBusy || !impSel.size || !!staleStandard} className="bg-rose-600 hover:bg-rose-700">
              {impBusy ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : null}导入 {impSel.size} 颗到检验项
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
