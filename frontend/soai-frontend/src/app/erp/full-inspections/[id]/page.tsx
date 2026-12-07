'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { useParams } from 'next/navigation'
import Link from 'next/link'
import { useAuth } from '@/contexts/AuthContext'
import { wwAuthFetch } from '@/lib/ww-auth-fetch'
import { type FullInspection } from '@/lib/full-inspection'
import { fmtCNFull } from '@/lib/time'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { ArrowLeft, Database, Download, FileUp, Save } from 'lucide-react'

interface Candidate {
  id?: string; run_id?: string; serial: string; product_code?: string; company?: string; station?: string
  timestamp?: string; started_at?: string; overall?: string; judgment?: string
  importable?: boolean; blocked_reason?: string; actual_conditions?: unknown; report_url?: string
}

export default function FullInspectionWork() {
  const id = String(useParams()?.id || '')
  const { refreshToken } = useAuth()
  const [row, setRow] = useState<FullInspection | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [claimQty, setClaimQty] = useState('')
  const [serialText, setSerialText] = useState('')
  const [draft, setDraft] = useState<Record<string, string>>({})
  const [source, setSource] = useState<'electrical' | 'pd' | null>(null)
  const [candidates, setCandidates] = useState<Candidate[]>([])
  const [search, setSearch] = useState('')
  const [chosen, setChosen] = useState<Set<string>>(new Set())
  const [confirmed, setConfirmed] = useState(false)
  const [conditions, setConditions] = useState(false)
  const [page, setPage] = useState(0)
  const operation = useRef<{ signature: string; id: string } | null>(null)
  const base = `/api/erp/full-inspections/${id}`
  const load = useCallback(async () => {
    try {
      const response = await wwAuthFetch(`/api/erp/full-inspections/${id}`, {}, refreshToken)
      const data = await response.json()
      if (!response.ok || !data.success) throw new Error(data.error || '作业读取失败')
      setRow(data.inspection); setClaimQty(String(data.inspection.qty)); setError('')
      return true
    } catch (e) { setError(e instanceof Error ? e.message : '读取失败'); return false }
  }, [id, refreshToken])
  useEffect(() => { void load() }, [load])

  async function mutate(action: string, values: Record<string, unknown>) {
    if (!row) return false
    setBusy(true); setError(''); setNotice('')
    const body = { ...values, revision: row.full_revision }
    const signature = JSON.stringify({ action, body })
    if (!operation.current || operation.current.signature !== signature) operation.current = { signature, id: crypto.randomUUID() }
    try {
      const response = await wwAuthFetch(`${base}/${action}`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...body, operation_id: operation.current.id }) }, refreshToken)
      const data = await response.json()
      if (!response.ok || !data.success) throw new Error(data.error || '未取得保存回执，请保持当前内容重试或重新载入核对')
      operation.current = null
      const reloaded = await load(); setNotice(reloaded ? '已保存，统计已更新' : '已收到保存回执，页面重载失败，请重新载入核对'); return true
    } catch (e) { setError(e instanceof Error ? e.message : '保存未确认，请使用原内容重试或重新载入核对'); return false }
    finally { setBusy(false) }
  }

  async function download(kind: 'report' | 'template', original?: { id: string; name: string }) {
    setError('')
    try {
      const response = await wwAuthFetch(original ? `${base}/offline-evidence/${original.id}` : `${base}/${kind}`, {}, refreshToken)
      if (!response.ok) { const d = await response.json(); throw new Error(d.error || '下载失败') }
      const url = URL.createObjectURL(await response.blob()), anchor = document.createElement('a')
      anchor.href = url; anchor.download = original?.name || (kind === 'report' ? `${row?.iqc_no}-全检报告.xlsx` : '全检数据导入模板.xlsx')
      anchor.click(); URL.revokeObjectURL(url)
    } catch (e) { setError(e instanceof Error ? e.message : '下载失败') }
  }

  async function upload(file: File) {
    if (!row) return
    setBusy(true); setError('')
    try {
      // Keep the same operation for an identical retry of this local file.
      const bytes = await file.arrayBuffer(), hash = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))).map(v => v.toString(16).padStart(2, '0')).join('')
      const signature = `file:${file.name}:${hash}:${row.full_revision}`
      if (!operation.current || operation.current.signature !== signature) operation.current = { signature, id: crypto.randomUUID() }
      const form = new FormData(); form.set('file', file); form.set('revision', String(row.full_revision)); form.set('operation_id', operation.current.id)
      const response = await wwAuthFetch(`${base}/import-file`, { method: 'POST', body: form }, refreshToken)
      const data = await response.json()
      if (!response.ok || !data.success) throw new Error(data.error || '导入未确认')
      operation.current = null
      const reloaded = await load()
      setNotice(reloaded ? '文件已按序列号和检验项合并；空白单元格未覆盖已有结果' : '文件已保存，页面重载失败，请重新载入核对')
    } catch (e) { setError(e instanceof Error ? e.message : '导入未确认，请用原文件重试或刷新核对') }
    finally { setBusy(false) }
  }

  async function queryCandidates(kind = source) {
    if (!kind) return
    setBusy(true); setError('')
    try {
      const response = await wwAuthFetch(`${base}/${kind === 'pd' ? 'pd' : 'electrical'}-candidates?q=${encodeURIComponent(search)}`, {}, refreshToken)
      const data = await response.json()
      if (!response.ok || !data.success) throw new Error(data.error || '测试记录读取失败')
      setCandidates(data.items || []); setChosen(new Set())
    } catch (e) { setError(e instanceof Error ? e.message : '查询失败') }
    finally { setBusy(false) }
  }

  async function importChosen() {
    const ok = await mutate(source === 'pd' ? 'import-pd' : 'import-electrical', {
      [source === 'pd' ? 'run_ids' : 'record_ids']: Array.from(chosen), confirm_batch: confirmed, confirm_test_conditions: conditions })
    if (ok) setSource(null)
  }

  if (!row) return <main className="p-8"><Link href="/erp/full-inspections">返回全检列表</Link><p role="alert" className="mt-4">{error || '正在读取…'}</p></main>
  const editable = row.status === '全检中' && !row.standard_changed
  const counter = row.progress
  return <main className="min-h-screen bg-slate-50 p-5 pb-24"><div className="mx-auto max-w-[1600px] space-y-4">
    <div className="flex flex-wrap items-center gap-3"><Link href="/erp/full-inspections"><Button variant="ghost"><ArrowLeft className="mr-1 h-4 w-4" />全检列表</Button></Link>
      <div className="flex-1"><h1 className="text-xl font-bold">全检作业 · {row.material}</h1><p className="mt-1 text-xs text-slate-500">{row.iqc_no} · {row.asn_no} · {row.po_no} · {row.material_code} · {row.supplier_name}</p></div>
      <Button variant="outline" disabled={busy} onClick={load}>重新载入</Button><Button variant="outline" onClick={() => download('report')}><Download className="mr-2 h-4 w-4" />{row.status === '全检中' || row.status === '全检待领取' ? '下载报告草稿' : '下载全检报告'}</Button></div>
    <p className="text-xs text-slate-500">状态：{row.status} · 依据：检验标准 {row.standard_version || '—'} · {(row.spec_refs || []).join('；')}<br />以下进度以已导入、已保存的数据为准。本地测试结果同步后，再选择导入。最近登记：{row.last_result_at ? fmtCNFull(row.last_result_at) : '暂无'}</p>
    {error && <p role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-700">{error}</p>}
    {notice && <p role="status" className="rounded bg-emerald-50 p-3 text-sm text-emerald-800">{notice}</p>}
    {row.standard_changed && <div className="rounded border border-amber-300 bg-amber-50 p-4 text-sm">现行标准已更新为 {row.latest_version}，请更新本单后继续。原值和旧标准留审计；改变条件的项目须重新核对。<Button className="ml-4" disabled={busy} onClick={() => mutate('standard', {})}>更新本单标准</Button></div>}
    <div className="grid grid-cols-3 gap-3 md:grid-cols-6">{[['本批数量', row.qty], ['已登记序列号', counter.registered], ['合格', counter.accepted], ['不合格', counter.rejected], ['项目未完成', counter.pending], ['未登记', counter.unregistered]].map(([name, n]) => <div key={name} className="rounded-lg border bg-white p-4"><p className="text-xs text-slate-500">{name}</p><p className="mt-1 text-2xl font-semibold">{n}</p></div>)}</div>
    {row.status === '全检待领取' && <section className="rounded-lg border bg-white p-5"><h2 className="font-semibold">领取并开始作业</h2><p className="my-2 text-sm text-slate-500">核对实物数量。本批整批领取；数量不一致请先核对到货单，领取不会入库。</p><div className="flex items-center gap-3"><Input aria-label="实际领取数量" type="number" className="w-40" value={claimQty} onChange={e => setClaimQty(e.target.value)} /><Button disabled={busy || row.standard_changed} onClick={() => mutate('claim', { quantity: Number(claimQty) })}>确认领取 · 开始作业</Button></div></section>}
    {row.claim_info && <p className="text-xs text-slate-500">领取人：{row.claim_info.actor} · 领取 {row.claim_info.quantity} 颗 · {fmtCNFull(row.claim_info.claimed_at)}</p>}
    {editable && <section className="rounded-lg border bg-white p-4"><div className="flex flex-wrap gap-2">
      <Button variant="outline" disabled={busy || !!Object.keys(draft).length} onClick={() => { setSource('electrical'); setCandidates([]); setConfirmed(false); setConditions(false); void queryCandidates('electrical') }}><Database className="mr-2 h-4 w-4" />导入电性数据</Button>
      <Button variant="outline" disabled={busy || !!Object.keys(draft).length} onClick={() => { setSource('pd'); setCandidates([]); setConfirmed(false); setConditions(false); void queryCandidates('pd') }}>导入PD数据</Button>
      <Button variant="outline" onClick={() => download('template')}>下载离线导入模板</Button>
      <label className="inline-flex cursor-pointer items-center rounded-md border px-4 text-sm"><FileUp className="mr-2 h-4 w-4" />导入CSV / XLSX<input aria-label="导入离线测试文件" type="file" accept=".csv,.xlsx" disabled={busy || !!Object.keys(draft).length} className="hidden" onChange={e => { const file = e.target.files?.[0]; if (file) void upload(file); e.target.value = '' }} /></label>
    </div><div className="mt-4 flex flex-wrap items-end gap-3"><label className="flex-1 text-xs text-slate-500">新增产品序列号（每行一个，或逗号分隔）<textarea aria-label="新增产品序列号" className="mt-1 block h-16 w-full rounded border p-2 font-mono text-sm" value={serialText} onChange={e => setSerialText(e.target.value)} /></label><Button variant="outline" disabled={busy || !serialText.trim()} onClick={async () => {
      const codes = Array.from(new Set(serialText.split(/[\s,，;；]+/).filter(Boolean))).filter(code => !row.serial_numbers.includes(code))
      if (!codes.length) { setNotice('这些序列号已在本单，不重复增加颗数'); return }
      if (await mutate('cells', { cells: codes.map(code => ({ serial: code, item_index: 0, value: '' })) })) setSerialText('')
    }}>登记序列号</Button></div><p className="mt-2 text-xs text-slate-500">电性、PD按产品序列号合并。耐压、绝缘、外观可按本单模板导入或逐颗补录；缺项不会自动判合格。存在未保存补录时，请先保存再导入。</p></section>}
    <div className="overflow-x-auto rounded-lg border bg-white"><table className="w-full border-collapse text-xs"><thead className="bg-slate-100"><tr><th className="sticky left-0 z-10 border-b bg-slate-100 px-3 py-3 text-left">行号</th><th className="sticky left-12 z-10 min-w-40 border-b bg-slate-100 px-3 text-left">产品序列号</th>{row.checks.map((c, i) => <th key={i} className="min-w-40 border-b border-l px-3 py-3 font-medium">{c.item}<div className="mt-1 text-[10px] font-normal text-slate-500">{c.pin || c.condition}<br />{c.unit} · {c.judge === '计数' || c.tol_type === '目视' ? 'PASS / FAIL' : `${c.lower ?? '—'} ～ ${c.upper ?? '—'}`}</div></th>)}<th className="min-w-24 px-3">综合结果</th></tr></thead>
      <tbody>{counter.rows.slice(page * 100, (page + 1) * 100).map((r, pageIndex) => { const ri = page * 100 + pageIndex; return <tr key={r.serial} className="border-b"><td className="sticky left-0 bg-white px-3 py-2 text-slate-400">{ri + 1}</td><td className="sticky left-12 bg-white px-3 font-mono">{r.serial}</td>{row.checks.map((c, ci) => {
        const key = `${r.serial}|${ci}`, value = draft[key] ?? r.values[ci] ?? '', origin = c.sample_sources?.[ri]
        const imported = origin?.kind === 'electrical' || origin?.kind === 'pd'
        const cls = r.states[ci] === 'FAIL' ? 'bg-red-50' : r.states[ci] === 'PASS' ? 'bg-emerald-50' : 'bg-amber-50/30'
        return <td key={ci} className={`border-l px-2 py-1 ${cls}`}>
          {c.judge === '计数' || c.tol_type === '目视' ? <select aria-label={`${r.serial} ${c.item}`} className="w-full rounded border bg-white p-1" value={value} disabled={!editable || imported || busy} onChange={e => setDraft(d => ({ ...d, [key]: e.target.value }))}><option value="">待补录</option><option value="PASS">PASS</option><option value="FAIL">FAIL</option></select>
            : <input aria-label={`${r.serial} ${c.item}`} className="w-full min-w-28 rounded border bg-transparent p-1 text-center" value={value} readOnly={!editable || imported} disabled={busy} onChange={e => setDraft(d => ({ ...d, [key]: e.target.value }))} />}
          {origin && <p className="mt-0.5 text-[9px] text-slate-400">{origin.kind === 'electrical' ? '电性原记录' : origin.kind === 'pd' ? 'PD原报告' : origin.kind === 'file' && origin.file_operation_id ? <button className="underline" onClick={() => download('report', { id: origin.file_operation_id!, name: origin.file_name || '测试原文件' })}>下载离线原文件</button> : '人工补录'}{origin.standard_review_required && ' · 需重新核对'}</p>}
          {origin?.standard_review_required && !imported && editable && <button className="mt-1 text-[10px] text-indigo-700 underline" onClick={() => setDraft(d => ({ ...d, [key]: value }))}>确认按现行标准复核</button>}</td>
      })}<td className={`px-3 font-medium ${r.state === 'PASS' ? 'text-emerald-700' : r.state === 'FAIL' ? 'text-red-600' : 'text-amber-700'}`}>{r.state}</td></tr> })}</tbody></table>
      {!counter.rows.length && <p className="p-12 text-center text-sm text-slate-400">领取后导入测试记录，或先登记本批产品序列号。</p>}
    </div>
    {counter.rows.length > 100 && <div className="flex items-center justify-end gap-3 text-sm"><Button variant="outline" disabled={page === 0} onClick={() => setPage(p => p - 1)}>上一页</Button><span>第 {page + 1} / {Math.ceil(counter.rows.length / 100)} 页 · 每页100颗</span><Button variant="outline" disabled={(page + 1) * 100 >= counter.rows.length} onClick={() => setPage(p => p + 1)}>下一页</Button></div>}
    {editable && <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border bg-white p-4"><Button variant="outline" disabled={busy || !Object.keys(draft).length} onClick={async () => {
      const cells = Object.entries(draft).map(([key, value]) => { const [code, index] = key.split('|'); return { serial: code, item_index: Number(index), value } })
      if (await mutate('cells', { cells })) setDraft({})
    }}><Save className="mr-2 h-4 w-4" />保存补录（{Object.keys(draft).length}）</Button><Button disabled={busy || !!Object.keys(draft).length || counter.pending > 0 || counter.unregistered > 0} onClick={() => {
      if (window.confirm(`完成本批全检：合格${counter.accepted}、不合格${counter.rejected}。完成后锁定数据，合格品待入库，不合格品转品质处置。`)) void mutate('complete', {})
    }}>完成全检 · 交接入库</Button></div>}
    {(row.status === '已完成' || row.status === '已入库') && <section className="rounded border border-emerald-200 bg-emerald-50 p-4 text-sm">报告已完成，合格品沿用检验后入库流程。{row.issue_no && <>不合格品已登记品质议题 <Link className="underline" href={`/erp/quality-issues?q=${encodeURIComponent(row.issue_no)}`}>{row.issue_no}</Link>。</>}<Link className="ml-4 underline" href="/erp/inbound/from-iqc">办理入库交接</Link></section>}
    <Dialog open={!!source} onOpenChange={open => { if (!busy && !open) setSource(null) }}><DialogContent className="max-w-5xl"><DialogHeader><DialogTitle>{source === 'pd' ? '导入PD原始报告' : '导入电性测试记录'}</DialogTitle></DialogHeader>
      <div className="flex gap-2"><Input aria-label="查询产品序列号" value={search} onChange={e => setSearch(e.target.value)} placeholder="按产品序列号或片段查询" /><Button variant="outline" disabled={busy} onClick={() => queryCandidates()}>查询</Button></div>
      <p className="text-xs text-slate-500">请核对本批物料、序列号及工位。电性只列最近200条，导入时重新核对最新记录；PD最新一次测试必须完整且条件明确。</p>
      <div className="max-h-80 overflow-auto rounded border"><table className="w-full text-xs"><thead><tr><th className="p-2">选择</th><th>产品序列号</th><th>型号 / 工位</th><th>时间 / 结果</th><th>依据</th></tr></thead><tbody>{candidates.map(c => { const key = String(c.id || c.run_id), blocked = c.importable === false; return <tr key={key} className="border-t"><td className="p-2"><input type="checkbox" aria-label={`选择 ${c.serial}`} disabled={blocked || busy} checked={chosen.has(key)} onChange={e => setChosen(old => { const next = new Set(old); if (e.target.checked) next.add(key); else next.delete(key); return next })} /></td><td className="p-2 font-mono">{c.serial}</td><td className="p-2">{c.product_code}<br />{c.company} / {c.station}</td><td className="p-2">{fmtCNFull(c.timestamp || c.started_at || '')}<br />{c.overall || c.judgment}</td><td className="p-2">{c.blocked_reason || (c.report_url ? <a href={c.report_url} target="_blank" rel="noreferrer" className="underline">查看原PD报告</a> : '导入时核对来源')} {source === 'pd' && <details><summary>测试条件</summary><pre className="max-w-80 overflow-auto whitespace-pre-wrap">{JSON.stringify(c.actual_conditions, null, 2)}</pre></details>}</td></tr> })}</tbody></table></div>
      {error && <p className="text-sm text-red-600">{error}</p>}
      <label className="flex gap-2 text-sm"><input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />已核对所选产品属于本批领取物料</label>
      {source === 'pd' && <label className="flex gap-2 text-sm"><input type="checkbox" checked={conditions} onChange={e => setConditions(e.target.checked)} />已查看原PD报告并确认测试条件适用于本单标准</label>}
      <Button disabled={busy || !chosen.size || !confirmed || (source === 'pd' && !conditions)} onClick={importChosen}>按序列号合并导入（{chosen.size}）</Button>
    </DialogContent></Dialog>
  </div></main>
}
