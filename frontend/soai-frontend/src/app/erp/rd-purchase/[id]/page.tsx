'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { useParams } from 'next/navigation'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { ArrowLeft, Loader2, FlaskConical, Send, Plus } from 'lucide-react'

interface Sub {
  id: string; code: string; name: string; spec?: string; maker?: string; maker_part_no?: string
  first_buy_qty?: number; created_by?: string; created_at?: string; note?: string
}
interface Req {
  id: string; created_at?: string; requester?: string; created_by?: string
  item_desc?: string; rd_code?: string; qty?: number; unit?: string; price?: number | null
  supplier_name?: string; status: string; approved_at?: string; approved_by?: string
  approval_comment?: string; order_no?: string; due_ms?: number | null
  delivery_progress?: string; arrival_status?: string; received_qty?: number; po_id?: string
}
interface Proj { id: string; product_name: string; part_no: string; customer_part_no?: string; stage: string }

const ST_CLS: Record<string, string> = {
  '草稿': 'bg-slate-100 text-slate-600',
  '待审批': 'bg-amber-100 text-amber-700',
  '已批准': 'bg-emerald-100 text-emerald-700',
  '已驳回': 'bg-red-100 text-red-600',
  '已撤销': 'bg-slate-200 text-slate-500',
}

function myEmail(): string {
  try { return JSON.parse(localStorage.getItem('auth_user') || '{}').email || '' } catch { return '' }
}
const fmtD = (v?: string | null) => (v ? String(v).slice(0, 10) : '')
const fmtMs = (ms?: number | null) => {
  if (!ms) return ''
  const d = new Date(ms)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

export default function RdProjectPage() {
  const { id } = useParams<{ id: string }>()
  const [proj, setProj] = useState<Proj | null>(null)
  const [subs, setSubs] = useState<Sub[]>([])
  const [reqs, setReqs] = useState<Req[]>([])
  const [loading, setLoading] = useState(true)
  const [needSql, setNeedSql] = useState(false)
  const [err, setErr] = useState('')
  const [toast, setToast] = useState('')
  const [deletingId, setDeletingId] = useState<string | null>(null)
  const email = typeof window === 'undefined' ? '' : myEmail()

  function say(m: string) { setToast(m); setTimeout(() => setToast(''), 8000) }

  async function deleteDraft(r: Req) {
    if (deletingId || !['草稿', '已驳回'].includes(r.status)) return
    if (!window.confirm(`确定删除“${r.item_desc || '未命名'}”的请购草稿吗？删除后无法恢复。`)) return
    setDeletingId(r.id)
    try {
      const response = await fetch('/api/erp/podraft/delete', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: r.id }),
      })
      const data = await response.json()
      if (!response.ok || !data.success) throw new Error(data.error || '删除失败')
      setReqs(prev => prev.filter(item => item.id !== r.id))
      say('草稿已删除')
    } catch (e) {
      say(e instanceof Error ? e.message : '网络异常，请刷新核对是否已删除后再重试')
    } finally { setDeletingId(null) }
  }

  async function load() {
    setLoading(true)
    try {
      const d = await fetch(`/api/erp/rd/project/${id}`).then(r => r.json())
      if (d.success) {
        setProj(d.project); setSubs(d.subitems || []); setReqs(d.requisitions || []); setErr('')
      } else {
        setErr(d.error || '读取失败'); setNeedSql(!!d.need_sql)
      }
    } catch { setErr('网络错误') } finally { setLoading(false) }
  }
  useEffect(() => { if (id) load() }, [id])   // eslint-disable-line react-hooks/exhaustive-deps

  // 新建研发子件(提交即批准 + 首次购买数量直接开请购)
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  // 槽位与「子件承认申请」页一致(key 要和后端 APPLY_FILE_SLOTS 对上)
  const FILE_SLOTS: { key: string; label: string; docType: string }[] = [
    { key: 'f_datasheet', label: '原材 DataSheet', docType: 'DataSheet' },
    { key: 'f_drawing', label: '图纸', docType: '图纸' },
    { key: 'f_layout', label: 'PCB-Layout(板类)', docType: 'PCB-Layout' },
    { key: 'f_ul', label: 'UL/安规档案', docType: 'UL安规档案' },
    { key: 'f_green_ds', label: '綠料 DataSheet', docType: '綠料DataSheet' },
    { key: 'f_green_report', label: '綠料报告', docType: '綠料报告' },
    { key: 'f_sop', label: 'SOP(组合加工)', docType: 'SOP' },
  ]
  // 组合加工是代工厂的加工服务,资料只认 SOP;原材类反过来不显示 SOP 槽
  const slotsFor = (c: string) => c === '组合加工'
    ? FILE_SLOTS.filter(x => x.docType === 'SOP')
    : FILE_SLOTS.filter(x => x.docType !== 'SOP')
  const [cats, setCats] = useState<string[]>([])
  const [reqByCat, setReqByCat] = useState<Record<string, string[]>>({})
  const [files, setFiles] = useState<Record<string, File[]>>({})
  const emptyForm = {
    name: '', category: '', spec: '', maker: '', maker_part_no: '',
    industry_name: '', ul_cert_no: '', other_cert_no: '',
    qty: '', required_date: '', green_report_date: '', note: '',
  }
  const [form, setForm] = useState(emptyForm)
  useEffect(() => {
    fetch('/api/erp/techdocs/meta').then(r => r.json()).then(d => {
      if (d.success) { setCats(d.categories || []); setReqByCat(d.req_by_category || {}) }
    }).catch(() => {})
  }, [])
  async function createSubitem() {
    if (!form.name.trim()) { say('❌ 填子件名称'); return }
    if (!form.category) { say('❌ 选原材分类(决定要哪些资料)'); return }
    if (!(parseFloat(form.qty) > 0)) { say('❌ 填首次购买数量'); return }
    if (!email) { say('❌ 未登录'); return }
    setBusy(true)
    try {
      const fd = new FormData()
      fd.append('project_id', String(id))
      fd.append('by', email)
      Object.entries(form).forEach(([k, v]) => fd.append(k, String(v ?? '')))
      for (const sl of slotsFor(form.category))
        for (const f of (files[sl.key] || [])) fd.append(sl.key, f)
      const d = await fetch('/api/erp/rd/subitem', { method: 'POST', body: fd }).then(r => r.json())
      if (d.success) {
        say(d.submitted
          ? `✅ ${d.rd_code} 已建档并批准，请购 ${form.qty} 已提交审批（审批中心处理）`
          : `⚠️ ${d.rd_code} 已建档，但请购没提交成功：${d.submit_error || ''}（请购页可继续）`)
        setOpen(false)
        setForm(emptyForm); setFiles({})
        await load()
      } else say(`❌ ${d.error}`)
    } catch { say('❌ 提交失败(网络)') } finally { setBusy(false) }
  }

  // 已有研发子件再次请购
  const [buyTarget, setBuyTarget] = useState<Sub | null>(null)
  const [buyForm, setBuyForm] = useState({ qty: '', required_date: '', supplier_name: '', price: '' })
  async function reRequisition() {
    if (!buyTarget) return
    if (!(parseFloat(buyForm.qty) > 0)) { say('❌ 填请购数量'); return }
    setBusy(true)
    try {
      const d = await fetch('/api/erp/rd/requisition', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ subitem_id: buyTarget.id, by: email, ...buyForm, qty: parseFloat(buyForm.qty) }),
      }).then(r => r.json())
      if (d.success) {
        say(d.submitted ? `✅ ${buyTarget.code} 请购 ${buyForm.qty} 已提交审批` : `⚠️ 已建草稿但没提交:${d.submit_error || ''}`)
        setBuyTarget(null); setBuyForm({ qty: '', required_date: '', supplier_name: '', price: '' })
        await load()
      } else say(`❌ ${d.error}`)
    } catch { say('❌ 提交失败(网络)') } finally { setBusy(false) }
  }

  if (loading) return <div className="min-h-screen bg-slate-50 flex items-center justify-center"><Loader2 className="h-6 w-6 animate-spin text-slate-400" /></div>

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-5xl mx-auto space-y-4">
        <div className="flex items-center gap-3 flex-wrap">
          <Link href="/erp/rd-purchase"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />研发物料采购</Button></Link>
          <div className="flex-1">
            <h1 className="text-xl font-bold text-slate-900 flex items-center gap-2">
              <FlaskConical className="h-5 w-5 text-teal-600" />
              <span className="font-mono text-teal-700">{proj?.part_no || ''}</span>
              <span>{proj?.product_name || ''}</span>
              {proj?.stage && <Badge className="text-[10px] bg-blue-100 text-blue-700">{proj.stage}</Badge>}
            </h1>
          </div>
          <Button className="bg-teal-600 hover:bg-teal-700 gap-1" onClick={() => setOpen(true)}>
            <Plus className="h-4 w-4" />研发采购
          </Button>
        </div>

        {toast && <div className="p-3 bg-slate-800 text-white rounded-md text-sm">{toast}</div>}
        {err && (
          <div className="p-3 rounded-md bg-amber-50 border border-amber-200 text-sm text-amber-800">
            {err}
            {needSql && <div className="mt-1 text-xs">在 Supabase SQL Editor 里执行一次 <code className="font-mono">backend/sql/rd_purchase.sql</code> 就好了。</div>}
          </div>
        )}

        {/* 研发子件 */}
        <div className="bg-white rounded-lg shadow-sm p-4">
          <div className="text-sm font-semibold text-slate-700 mb-2">研发子件 {subs.length}</div>
          {subs.length === 0 ? <div className="text-sm text-slate-400 py-6 text-center">还没有研发子件，点右上「研发采购」建一个</div> : (
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead className="text-slate-400">
                  <tr className="border-b">
                    <th className="text-left py-1.5 font-medium">编号</th>
                    <th className="text-left py-1.5 font-medium">名称</th>
                    <th className="text-left py-1.5 font-medium">规格/厂牌</th>
                    <th className="text-right py-1.5 font-medium">首次购买</th>
                    <th className="text-left py-1.5 font-medium pl-3">建档</th>
                    <th className="text-right py-1.5 font-medium">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {subs.map(s => (
                    <tr key={s.id} className="border-b border-slate-50">
                      <td className="py-1.5 font-mono text-teal-700">{s.code}</td>
                      <td className="py-1.5 text-slate-800">{s.name}</td>
                      <td className="py-1.5 text-slate-500">{[s.spec, s.maker, s.maker_part_no].filter(Boolean).join(' · ') || '—'}</td>
                      <td className="py-1.5 text-right font-mono">{s.first_buy_qty ?? '—'}</td>
                      <td className="py-1.5 pl-3 text-slate-400">{fmtD(s.created_at)} {s.created_by}</td>
                      <td className="py-1.5 text-right">
                        <Button size="sm" variant="outline" className="h-6 text-[11px] text-teal-700 border-teal-200"
                          onClick={() => { setBuyTarget(s); setBuyForm({ qty: '', required_date: '', supplier_name: '', price: '' }) }}>
                          再请购
                        </Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {/* 请购记录 */}
        <div className="bg-white rounded-lg shadow-sm p-4">
          <div className="text-sm font-semibold text-slate-700 mb-2">请购记录 {reqs.length}</div>
          {reqs.length === 0 ? <div className="text-sm text-slate-400 py-6 text-center">这个料号下还没有请购</div> : (
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead className="text-slate-400">
                  <tr className="border-b">
                    <th className="text-left py-1.5 font-medium">时间</th>
                    <th className="text-left py-1.5 font-medium">请购人</th>
                    <th className="text-left py-1.5 font-medium">请购内容</th>
                    <th className="text-right py-1.5 font-medium">数量</th>
                    <th className="text-left py-1.5 font-medium pl-3">状态</th>
                    <th className="text-left py-1.5 font-medium">采购单</th>
                    <th className="text-left py-1.5 font-medium">交期</th>
                    <th className="text-left py-1.5 font-medium">到货</th>
                  </tr>
                </thead>
                <tbody>
                  {reqs.map(r => (
                    <tr key={r.id} className="border-b border-slate-50">
                      <td className="py-1.5 text-slate-500 whitespace-nowrap">{fmtD(r.created_at)}</td>
                      <td className="py-1.5 text-slate-700">{r.requester || r.created_by}</td>
                      <td className="py-1.5 text-slate-800">
                        {r.item_desc}
                        {r.rd_code && <span className="ml-1 font-mono text-[10px] text-teal-600">{r.rd_code}</span>}
                        {r.supplier_name && <span className="ml-1 text-[10px] text-slate-400">{r.supplier_name}</span>}
                      </td>
                      <td className="py-1.5 text-right font-mono">{r.qty}{r.unit ? ` ${r.unit}` : ''}</td>
                      <td className="py-1.5 pl-3">
                        <Badge className={`text-[10px] ${ST_CLS[r.status] || ''}`}>{r.status}</Badge>
                        {['草稿', '已驳回'].includes(r.status) && (
                          <Link href={`/erp/procurement/requisition?draft_id=${encodeURIComponent(r.id)}`}
                            className="ml-2 text-blue-600 hover:underline whitespace-nowrap">继续编辑</Link>
                        )}
                        {['草稿', '已驳回'].includes(r.status) && (
                          <button type="button" disabled={!!deletingId} onClick={() => deleteDraft(r)}
                            className="ml-2 text-red-600 hover:underline whitespace-nowrap disabled:opacity-50">
                            {deletingId === r.id ? '删除中…' : '删除草稿'}
                          </button>
                        )}
                        {r.status === '已驳回' && r.approval_comment && (
                          <span className="ml-1 text-[10px] text-red-500">{r.approval_comment}</span>
                        )}
                      </td>
                      <td className="py-1.5 font-mono text-violet-700 whitespace-nowrap">
                        {r.order_no || '—'}
                        {r.po_id && (
                          <a href={`/api/erp/rd/po/${r.po_id}/pdf`} target="_blank" rel="noopener noreferrer"
                            className="ml-1 text-[10px] text-blue-600 hover:underline">PDF</a>
                        )}
                      </td>
                      <td className="py-1.5 text-slate-600">{fmtMs(r.due_ms) || (r.order_no ? '待采购填' : '—')}</td>
                      <td className="py-1.5 text-slate-600">
                        {r.arrival_status || (r.order_no ? '未到货' : '—')}
                        {r.delivery_progress ? <span className="ml-1 text-[10px] text-slate-400">{r.delivery_progress}</span> : null}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <p className="text-[11px] text-slate-400 mt-2">
            批准后生成的是 ERP 自建采购单（单号自己发，不写飞书）。交期和进展由采购在采购看板上填，这里同步显示。
          </p>
        </div>
      </div>

      {/* 新建研发子件 */}
      <Dialog open={open} onOpenChange={o => !o && setOpen(false)}>
        <DialogContent className="max-w-2xl max-h-[85vh] overflow-y-auto">
          <DialogHeader><DialogTitle>研发采购 · {proj?.part_no} {proj?.product_name}</DialogTitle></DialogHeader>
          <div className="space-y-3">
            <p className="text-xs text-slate-500">
              研发子件提交即批准（拿 ZBR 编号），首次购买数量会直接开成请购单进审批中心。供应商这里不用填，采购在审批时定。
            </p>
            <div className="space-y-1"><Label className="text-xs">子件名称 *</Label>
              <Input value={form.name} onChange={e => setForm(f => ({ ...f, name: e.target.value }))} placeholder="如 4kvPD 骨架(3D打印)" /></div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1"><Label className="text-xs">原材分类 *</Label>
                <select value={form.category}
                  onChange={e => setForm(f => ({ ...f, category: e.target.value }))}
                  className="w-full h-9 border rounded-md px-2 text-sm bg-white">
                  <option value="">請選擇</option>
                  {cats.map(c => <option key={c}>{c}</option>)}
                </select></div>
              <div className="space-y-1"><Label className="text-xs">规格/型号</Label>
                <Input value={form.spec} onChange={e => setForm(f => ({ ...f, spec: e.target.value }))} /></div>
              <div className="space-y-1"><Label className="text-xs">厂牌</Label>
                <Input value={form.maker} onChange={e => setForm(f => ({ ...f, maker: e.target.value }))} /></div>
              <div className="space-y-1"><Label className="text-xs">原厂料号</Label>
                <Input value={form.maker_part_no} onChange={e => setForm(f => ({ ...f, maker_part_no: e.target.value }))} /></div>
              <div className="space-y-1"><Label className="text-xs">首次购买数量 *</Label>
                <Input type="number" value={form.qty} onChange={e => setForm(f => ({ ...f, qty: e.target.value }))} /></div>
              <div className="space-y-1"><Label className="text-xs">需求到料时间</Label>
                <Input type="date" value={form.required_date} onChange={e => setForm(f => ({ ...f, required_date: e.target.value }))} /></div>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1"><Label className="text-xs">業界通稱</Label>
                <Input value={form.industry_name} onChange={e => setForm(f => ({ ...f, industry_name: e.target.value }))} /></div>
              <div className="space-y-1"><Label className="text-xs">UL證書號碼</Label>
                <Input value={form.ul_cert_no} onChange={e => setForm(f => ({ ...f, ul_cert_no: e.target.value }))} /></div>
              <div className="space-y-1"><Label className="text-xs">其他證書號</Label>
                <Input value={form.other_cert_no} onChange={e => setForm(f => ({ ...f, other_cert_no: e.target.value }))} /></div>
            </div>

            <div className="space-y-2 border-t pt-3">
              <div className="flex items-center gap-2 flex-wrap">
                <Label className="text-xs font-semibold">资料(可后补)</Label>
                {form.category && (reqByCat[form.category] || []).length > 0 && (
                  <span className="text-[11px] text-slate-400">
                    该分类必备：{(reqByCat[form.category] || []).join('、')}
                  </span>
                )}
              </div>
              {!form.category
                ? <p className="text-[11px] text-slate-400">先选原材分类,再决定要传哪些资料</p>
                : (
                  <div className="grid md:grid-cols-2 gap-3">
                    {slotsFor(form.category).map(sl => (
                      <div key={sl.key} className="space-y-1">
                        <Label className="text-xs">{sl.label}</Label>
                        <input type="file" multiple
                          onChange={e => {
                            const picked = Array.from(e.target.files || [])
                            if (!picked.length) return
                            setFiles(p => {
                              const merged = [...(p[sl.key] || [])]
                              for (const f of picked)
                                if (!merged.some(x => x.name === f.name && x.size === f.size)) merged.push(f)
                              return { ...p, [sl.key]: merged }
                            })
                            e.target.value = ''
                          }}
                          className="w-full text-xs border rounded-md p-1.5 bg-slate-50" />
                        {(files[sl.key] || []).length > 0 && (
                          <div className="flex flex-wrap gap-1 mt-1">
                            {(files[sl.key] || []).map((f, fi) => (
                              <span key={fi} className="text-[10px] px-1.5 py-0.5 rounded bg-teal-50 text-teal-700 inline-flex items-center gap-1">
                                {f.name}
                                <button onClick={() => setFiles(p => ({ ...p, [sl.key]: (p[sl.key] || []).filter((_, j) => j !== fi) }))}
                                  className="text-teal-400 hover:text-red-500">×</button>
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    ))}
                    {form.category === '组合加工'
                      ? <div className="text-[11px] text-slate-400 self-end">组合加工是代工厂的加工服务,资料以 SOP 为准,不要 DataSheet/UL/綠料</div>
                      : <div className="space-y-1"><Label className="text-xs">綠料报告日期(传绿料报告时填)</Label>
                        <Input type="date" value={form.green_report_date}
                          onChange={e => setForm(f => ({ ...f, green_report_date: e.target.value }))} className="h-9" /></div>}
                  </div>
                )}
            </div>

            <div className="space-y-1"><Label className="text-xs">备注</Label>
              <Input value={form.note} onChange={e => setForm(f => ({ ...f, note: e.target.value }))} placeholder="用途/对比方案…" /></div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>取消</Button>
            <Button className="bg-teal-600 hover:bg-teal-700" disabled={busy} onClick={createSubitem}>
              {busy ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : <Send className="h-4 w-4 mr-1" />}建档并请购
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 再请购 */}
      <Dialog open={!!buyTarget} onOpenChange={o => !o && setBuyTarget(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader><DialogTitle>再请购 · {buyTarget?.code} {buyTarget?.name}</DialogTitle></DialogHeader>
          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1"><Label className="text-xs">请购数量 *</Label>
                <Input type="number" value={buyForm.qty} onChange={e => setBuyForm(f => ({ ...f, qty: e.target.value }))} /></div>
              <div className="space-y-1"><Label className="text-xs">需求到料时间</Label>
                <Input type="date" value={buyForm.required_date} onChange={e => setBuyForm(f => ({ ...f, required_date: e.target.value }))} /></div>
              <div className="space-y-1"><Label className="text-xs">供应商(可不填)</Label>
                <Input value={buyForm.supplier_name} onChange={e => setBuyForm(f => ({ ...f, supplier_name: e.target.value }))} /></div>
              <div className="space-y-1"><Label className="text-xs">单价(可不填)</Label>
                <Input type="number" value={buyForm.price} onChange={e => setBuyForm(f => ({ ...f, price: e.target.value }))} /></div>
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setBuyTarget(null)}>取消</Button>
            <Button className="bg-teal-600 hover:bg-teal-700" disabled={busy} onClick={reRequisition}>
              {busy ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : <Send className="h-4 w-4 mr-1" />}提交请购
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
