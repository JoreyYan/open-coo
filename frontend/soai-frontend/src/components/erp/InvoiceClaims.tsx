'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { useWwApi } from '@/lib/ww-kitting'

type Source = { master_record_id: string; invoice_no: string }
type Line = { group_id: string; order_no: string; part_no: string; product: string; qty: string; unit_price: string; po_line?: string }
type Claim = { id: string; claim_no: string; source_id: string; source_invoice_no: string; issue_date: string; amount: string; original_amount: string; adjustment: string; status: string; reason: string }
const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date())
const money = (value: string | number) => Number(value).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const statusLabels: Record<string, string> = { active: '有效', superseded: '已替代', cancelled: '已撤销' }

export default function InvoiceClaims({ source, onClose }: { source: Source | null; onClose: () => void }) {
  const { wwRequest, authenticatedFetch } = useWwApi()
  const [claims, setClaims] = useState<Claim[]>([])
  const [listError, setListError] = useState('')
  const [listLoading, setListLoading] = useState(true)
  const [error, setError] = useState('')
  const [prepared, setPrepared] = useState<{ source_signature: string; source: { ship_date: string; customer: string; groups: Line[] } } | null>(null)
  const [lines, setLines] = useState<Line[]>([])
  const [issueDate, setIssueDate] = useState(today)
  const [reason, setReason] = useState('')
  const [operation, setOperation] = useState('')
  const [busy, setBusy] = useState(false)
  const [previewUrl, setPreviewUrl] = useState('')
  const [previewKey, setPreviewKey] = useState('')
  const [issued, setIssued] = useState<Claim | null>(null)
  const [uncertain, setUncertain] = useState(false)
  const [actionError, setActionError] = useState('')
  const [downloadBusy, setDownloadBusy] = useState('')
  const previewRef = useRef('')
  const load = useCallback(async () => {
    setListLoading(true)
    try { const d = await wwRequest('/api/erp/invoice-claims'); setClaims(d.items || []); setListError('') }
    catch (e) { setListError(e instanceof Error ? e.message : '请款单读取失败') }
    finally { setListLoading(false) }
  }, [wwRequest])
  useEffect(() => { void load() }, [load])
  useEffect(() => () => { if (previewRef.current) URL.revokeObjectURL(previewRef.current) }, [])
  useEffect(() => {
    let active = true
    setPrepared(null); setLines([]); setReason(''); setError(''); setIssued(null); setUncertain(false)
    setIssueDate(today()); setOperation(crypto.randomUUID()); setPreviewKey(''); setPreviewUrl('')
    if (previewRef.current) { URL.revokeObjectURL(previewRef.current); previewRef.current = '' }
    if (source) {
      setBusy(true)
      wwRequest('/api/erp/invoice-claims/prepare', { source_id: source.master_record_id })
        .then(d => { if (active) { setPrepared(d); setLines(d.source.groups.map((g: Line) => ({ ...g, po_line: '' }))) } })
        .catch(e => { if (active) setError(e.message) })
        .finally(() => { if (active) setBusy(false) })
    }
    return () => { active = false }
  }, [source, wwRequest])
  const payload = { source_id: source?.master_record_id, source_signature: prepared?.source_signature,
    operation_id: operation, issue_date: issueDate, reason, lines: lines.map(({ group_id, qty, unit_price, po_line }) => ({ group_id, qty, unit_price, po_line })) }
  const key = JSON.stringify(payload)
  const total = lines.reduce((sum, row) => sum + Number(row.qty || 0) * Number(row.unit_price || 0), 0)
  const original = prepared?.source.groups.reduce((sum, row) => sum + Number(row.qty) * Number(row.unit_price), 0) || 0
  const frozen = busy || uncertain || !!issued
  function update(index: number, field: 'qty' | 'unit_price' | 'po_line', value: string) { setLines(rows => rows.map((r, i) => i === index ? { ...r, [field]: value } : r)) }
  function split(index: number) {
    const value = window.prompt('从本行拆出多少件？两行合计须保持原数量。')
    if (value === null) return
    const qty = Number(value), row = lines[index]
    if (!Number.isFinite(qty) || qty <= 0 || qty >= Number(row.qty)) { setError('拆出数量须大于0且小于本行数量'); return }
    setLines(rows => rows.flatMap((r, i) => i === index ? [{ ...r, qty: String(Number((Number(r.qty) - qty).toFixed(6))) }, { ...r, qty: String(qty) }] : [r]))
  }
  async function preview() {
    setBusy(true); setError('')
    try {
      const response = await authenticatedFetch('/api/erp/invoice-claims/preview', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: key })
      if (!response.ok || !response.headers.get('content-type')?.includes('application/pdf')) { const d = await response.json(); throw new Error(d.error || '预览失败') }
      const url = URL.createObjectURL(await response.blob())
      if (previewRef.current) URL.revokeObjectURL(previewRef.current)
      previewRef.current = url; setPreviewUrl(url); setPreviewKey(key)
    } catch (e) { setError(e instanceof Error ? e.message : '预览失败') }
    finally { setBusy(false) }
  }
  async function issue() {
    if (!uncertain && !window.confirm(`确认重开请款 INV？金额约 RMB ${money(total)}，不增加出货；价差将替代原单应收金额。`)) return
    setBusy(true); setError('')
    try {
      const d = await wwRequest('/api/erp/invoice-claims/issue', payload)
      setIssued(d.claim); setUncertain(false); void load()
    } catch (e) { setUncertain(true); setError((e instanceof Error ? e.message : '开具结果未确认') + '。内容已锁定，可用同一请求重试；也可关闭并刷新请款记录核对。') }
    finally { setBusy(false) }
  }
  async function download(row: Claim) {
    setDownloadBusy(row.id); setActionError('')
    try {
      const response = await authenticatedFetch(`/api/erp/invoice-claims/${row.id}/pdf`, { method: 'GET' })
      if (!response.ok || !response.headers.get('content-type')?.includes('application/pdf')) { const d = await response.json(); throw new Error(d.error || 'PDF下载失败') }
      const url = URL.createObjectURL(await response.blob()), a = document.createElement('a')
      a.href = url; a.download = row.claim_no + '.pdf'; a.click(); setTimeout(() => URL.revokeObjectURL(url), 30000)
    } catch (e) { setActionError(e instanceof Error ? e.message : 'PDF下载失败') }
    finally { setDownloadBusy('') }
  }
  async function cancel(row: Claim) {
    const value = window.prompt(`撤销 ${row.claim_no} 后恢复原INV的应收金额。请填写原因：`)
    if (!value?.trim()) return
    setDownloadBusy(row.id); setActionError('')
    try { await wwRequest(`/api/erp/invoice-claims/${row.id}/cancel`, { reason: value.trim() }); await load() }
    catch (e) { setActionError(e instanceof Error ? e.message : '撤销失败') }
    finally { setDownloadBusy('') }
  }
  return <>
    <section className="rounded-lg border bg-white p-4 space-y-3">
      <div className="flex items-center justify-between"><h2 className="font-semibold">重开请款 INV 记录</h2><Button size="sm" variant="outline" onClick={load} disabled={listLoading}>刷新请款记录</Button></div>
      <p className="text-xs text-slate-500">在原出货单的操作栏选择“重开请款 INV”。原出货日期、库存及出货数量保留；仅最新有效请款金额用于原单应收，账期仍按原条款计算。</p>
      {listError && <p role="alert" className="text-sm text-red-600">{listError}</p>}
      {actionError && <p role="alert" className="text-sm text-red-600">{actionError}</p>}
      {listLoading ? <p className="text-sm text-slate-500">读取请款记录…</p> : !listError && !claims.length ? <p className="text-sm text-slate-400">暂无重开请款单</p> : <div className="overflow-x-auto"><table className="w-full text-xs"><thead><tr className="text-left text-slate-500">{['请款INV / 原INV', '开具日', '原金额', '请款金额', '调整差额', '状态', '操作'].map(h => <th key={h} className="p-2 whitespace-nowrap">{h}</th>)}</tr></thead><tbody>
        {claims.map(row => <tr key={row.id} className="border-t"><td className="p-2 font-mono">{row.claim_no}<div className="text-slate-400">原 {row.source_invoice_no}</div></td><td className="p-2">{row.issue_date}</td><td className="p-2">{money(row.original_amount)}</td><td className="p-2">{money(row.amount)}</td><td className="p-2">{money(row.adjustment)}</td><td className="p-2">{statusLabels[row.status] || row.status}</td><td className="p-2 whitespace-nowrap"><Button size="sm" variant="outline" disabled={downloadBusy === row.id} onClick={() => download(row)}>下载PDF</Button>{row.status === 'active' && <Button size="sm" variant="ghost" disabled={downloadBusy === row.id} onClick={() => cancel(row)}>撤销请款</Button>}</td></tr>)}
      </tbody></table></div>}
    </section>
    <Dialog open={!!source} onOpenChange={open => { if (!open && !busy) onClose() }}><DialogContent className="max-w-5xl max-h-[90vh] overflow-y-auto"><DialogHeader><DialogTitle>重开请款 INV · 原单 {source?.invoice_no}</DialogTitle></DialogHeader>
      {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
      {busy && <p className="text-sm text-slate-500">处理中…</p>}
      {issued ? <div className="space-y-3"><p className="font-semibold text-emerald-700">已开具 {issued.claim_no}，RMB {money(issued.amount)}</p><Button disabled={!!downloadBusy} onClick={() => download(issued)}>下载请款INV</Button><Button variant="outline" onClick={onClose}>完成</Button></div> : prepared && <>
        <p className="text-sm">客户：{prepared.source.customer} · 原出货日：{prepared.source.ship_date}</p>
        <label className="text-sm">请款开具日期<Input type="date" value={issueDate} min={prepared.source.ship_date} disabled={frozen} onChange={e => setIssueDate(e.target.value)} /></label>
        <div className="overflow-x-auto"><table className="w-full text-sm"><thead><tr>{['采购单 / 料号', '客户项次', '数量', '单价（RMB）', '行金额约', '操作'].map(h => <th key={h} className="text-left p-2 whitespace-nowrap">{h}</th>)}</tr></thead><tbody>{lines.map((row, index) => <tr key={index} className="border-t"><td className="p-2 font-mono text-xs">{row.order_no}<div>{row.part_no}</div><div>{row.product}</div></td><td className="p-2"><Input aria-label={`第${index + 1}行采购项次`} value={row.po_line || ''} disabled={frozen} onChange={e => update(index, 'po_line', e.target.value)} /></td><td className="p-2"><Input aria-label={`第${index + 1}行数量`} value={row.qty} disabled={frozen} onChange={e => update(index, 'qty', e.target.value)} /></td><td className="p-2"><Input aria-label={`第${index + 1}行单价`} value={row.unit_price} disabled={frozen} onChange={e => update(index, 'unit_price', e.target.value)} /></td><td className="p-2">{money(Number(row.qty || 0) * Number(row.unit_price || 0))}</td><td className="p-2"><Button size="sm" variant="outline" disabled={frozen} onClick={() => split(index)}>拆行</Button></td></tr>)}</tbody></table></div>
        <p className="text-sm">原金额 RMB {money(original)} · 请款金额约 RMB {money(total)} · 差额约 RMB {money(total - original)}（以服务端校验结果为准）</p>
        <label className="text-sm">重开／改价原因（必填）<Input value={reason} maxLength={500} disabled={frozen} onChange={e => setReason(e.target.value)} /></label>
        <p className="text-xs text-slate-500">可拆分同一料号按不同项次及单价请款；每组数量合计必须与原单一致。开具后会替代同一原单的旧请款版本；有收款记录则不能重开或撤销。</p>
        <div className="flex gap-2"><Button variant="outline" disabled={frozen || !reason.trim()} onClick={preview}>校验并预览PDF</Button><Button disabled={busy || !reason.trim() || (!uncertain && previewKey !== key)} onClick={issue}>{uncertain ? '按原请求重试 / 核对结果' : '确认开具请款INV'}</Button><Button variant="ghost" disabled={busy} onClick={onClose}>关闭</Button></div>
        {previewUrl && previewKey === key && <iframe className="w-full h-[50vh] border rounded" title="请款Invoice预览" src={previewUrl} />}
      </>}
    </DialogContent></Dialog>
  </>
}
