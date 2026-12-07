'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { ArrowLeft, Loader2, Send, ClipboardCheck, FileText, ExternalLink } from 'lucide-react'
import { TaxPriceInputs } from '@/components/erp/TaxPriceInputs'

interface AppFile { doc_type: string; title: string; file_url: string; report_date?: string }
interface AppRow {
  id: string; name: string; category: string; maker: string; maker_part_no: string
  industry_name: string; ul_cert_no: string; other_cert_no: string
  applicant: string; note: string; status: string
  reviewer: string; review_note: string; reviewed_at: string; zb_code: string
  apply_type?: string
  files: AppFile[]; created_at: string
}

const ST_CLS: Record<string, string> = {
  '待审': 'bg-amber-100 text-amber-700',
  '已批准': 'bg-emerald-100 text-emerald-700',
  '已驳回': 'bg-red-100 text-red-600',
  '已删除': 'bg-slate-200 text-slate-500',
}
const FILE_SLOTS: { key: string; label: string; docType: string }[] = [
  { key: 'f_datasheet', label: '原材 DataSheet', docType: 'DataSheet' },
  { key: 'f_drawing', label: '图纸', docType: '图纸' },
  { key: 'f_layout', label: 'PCB-Layout(板类)', docType: 'PCB-Layout' },
  { key: 'f_ul', label: 'UL/安规档案', docType: 'UL安规档案' },
  { key: 'f_green_ds', label: '綠料 DataSheet', docType: '綠料DataSheet' },
  { key: 'f_green_report', label: '綠料报告', docType: '綠料报告' },
  { key: 'f_sop', label: 'SOP(组合加工)', docType: 'SOP' },
]
// 组合加工是代工厂的加工服务,资料只认 SOP;原材类不显示 SOP 槽
const slotsFor = (c: string) => c === '组合加工'
  ? FILE_SLOTS.filter(s => s.docType === 'SOP')
  : FILE_SLOTS.filter(s => s.docType !== 'SOP')

function myEmail(): string {
  try { return JSON.parse(localStorage.getItem('auth_user') || '{}').email || '' } catch { return '' }
}
function fmtD(ts?: string | null) { return ts ? String(ts).slice(0, 10) : '' }

export default function SubitemApplyPage() {
  const [tab, setTab] = useState<'apply' | 'review'>('apply')
  const [email, setEmail] = useState('')
  const [cats, setCats] = useState<string[]>([])
  const [toast, setToast] = useState('')

  // 申请表单
  const [applyType, setApplyType] = useState<'量产' | '研发'>('量产')
  const [name, setName] = useState('')
  const [cat, setCat] = useState('')
  const [maker, setMaker] = useState('')
  const [makerPn, setMakerPn] = useState('')
  const [indName, setIndName] = useState('')
  const [ulNo, setUlNo] = useState('')
  const [note, setNote] = useState('')
  const [greenDate, setGreenDate] = useState('')
  const [files, setFiles] = useState<Record<string, File[]>>({})
  const [submitting, setSubmitting] = useState(false)

  // 审批
  const [rows, setRows] = useState<AppRow[]>([])
  const [listLoading, setListLoading] = useState(false)
  const [statusFilter, setStatusFilter] = useState<string>('待审')
  const [reviewers, setReviewers] = useState<string[]>([])
  const [rndReviewers, setRndReviewers] = useState<string[]>([])
  const [subAdmins, setSubAdmins] = useState<string[]>([])   // 子件管理:删待审 / 补已批资料
  const [reviewTarget, setReviewTarget] = useState<AppRow | null>(null)
  const [reviewNote, setReviewNote] = useState('')
  const [reviewing, setReviewing] = useState(false)
  const [detail, setDetail] = useState<{
    feishu: Record<string, string>
    profile: Record<string, string> | null
    docs: { doc_type: string; title: string; file_url: string; rev: string; status: string; report_date: string }[]
    where_used: { product: string; position: string; approval_status: string; is_active: boolean }[]
  } | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)

  // 审批弹窗内可编辑字段(审批人补全用)
  const [editFields, setEditFields] = useState<Record<string, string>>({})
  const [fieldSaving, setFieldSaving] = useState(false)

  function openReview(r: AppRow) {
    setReviewTarget(r); setReviewNote(''); setDetail(null); setDetailLoading(true)
    setEditFields({
      category: r.category || '', maker: r.maker || '', maker_part_no: r.maker_part_no || '',
      industry_name: r.industry_name || '', ul_cert_no: r.ul_cert_no || '', note: r.note || '',
    })
    fetch(`/api/erp/subitem-apply/${r.id}/detail`).then(x => x.json()).then(d => {
      if (d.success) setDetail({ feishu: d.feishu || {}, profile: d.profile, docs: d.docs || [], where_used: d.where_used || [] })
    }).finally(() => setDetailLoading(false))
  }

  async function saveReviewFields() {
    if (!reviewTarget) return
    setFieldSaving(true)
    try {
      const d = await fetch(`/api/erp/subitem-apply/${reviewTarget.id}/update-fields`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ by: email, fields: editFields }),
      }).then(x => x.json())
      if (d.success) {
        say('✅ 字段已保存')
        setReviewTarget({ ...reviewTarget, ...editFields } as AppRow)
        setRows(rs => rs.map(r => r.id === reviewTarget.id ? { ...r, ...editFields } as AppRow : r))
      } else say(`❌ ${d.error}`)
    } finally { setFieldSaving(false) }
  }
  const [importing, setImporting] = useState(false)
  // 驳回后补资料:重新提交模式(指向被驳回的申请)
  const [resubmit, setResubmit] = useState<AppRow | null>(null)

  async function importExisting() {
    setImporting(true)
    try {
      const d = await fetch('/api/erp/subitem-apply/import-existing', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ by: email || '存量导入' }),
      }).then(r => r.json())
      if (d.success) { say(`✅ 导入 ${d.created_count} 条存量建档进审批列表(已存在跳过 ${d.skipped_count})`); await loadList() }
      else say(`❌ ${d.error}`)
    } finally { setImporting(false) }
  }

  function startResubmit(r: AppRow) {
    setResubmit(r)
    setName(r.name || ''); setCat(r.category || ''); setMaker(r.maker || '')
    setMakerPn(r.maker_part_no || ''); setIndName(r.industry_name || '')
    setUlNo(r.ul_cert_no || ''); setNote(r.note || ''); setFiles({})
    setTab('apply')
  }

  async function removeExistingFile(f: AppFile) {
    if (!resubmit) return
    if (!window.confirm(`删除文件「${f.title}」?`)) return
    const d = await fetch(`/api/erp/subitem-apply/${resubmit.id}/remove-file`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ file_url: f.file_url, by: email }),
    }).then(x => x.json())
    if (d.success) setResubmit({ ...resubmit, files: (resubmit.files || []).filter(x => x.file_url !== f.file_url) })
    else say(`❌ ${d.error}`)
  }

  useEffect(() => {
    setEmail(myEmail())
    fetch('/api/erp/techdocs/meta').then(r => r.json()).then(d => { if (d.success) setCats(d.categories || []) })
  }, [])
  useEffect(() => { if (tab === 'review') loadList() }, [tab])   // eslint-disable-line react-hooks/exhaustive-deps

  function say(m: string) { setToast(m); setTimeout(() => setToast(''), 6000) }

  async function loadList() {
    setListLoading(true)
    try {
      const d = await fetch('/api/erp/subitem-apply/list').then(r => r.json())
      if (d.success) {
        setRows(d.items || []); setReviewers(d.quality_reviewers || [])
        setRndReviewers(d.rnd_reviewers || [])
        setSubAdmins(d.subitem_admins || [])
      }
    } finally { setListLoading(false) }
  }

  const isQuality = reviewers.length === 0 || reviewers.includes(email.toLowerCase())
  const isRnd = rndReviewers.length === 0 || rndReviewers.includes(email.toLowerCase())
  // 研发子件由研发审批人审;量产子件由品质审
  const canReview = (r: AppRow) => (r.apply_type === '研发' ? isRnd : isQuality)
  const canManage = subAdmins.includes(email.toLowerCase())
  // 待审二级筛选:类型(量产/研发) × 资料(有/无)
  const [kw, setKw] = useState('')
  const [catFilter, setCatFilter] = useState('')   // '' 全部分类;'__none__' 未分类
  const [typeFilter, setTypeFilter] = useState<'全部' | '量产' | '研发'>('全部')
  const [docFilter, setDocFilter] = useState<'全部' | '有资料' | '无资料'>('全部')
  const typeOf = (r: AppRow) => (r.apply_type === '研发' ? '研发' : '量产')
  const hasDocs = (r: AppRow) => (r.files || []).length > 0
  // 先按分类筛,状态计数和关键字搜索都在这个分类里做
  const catRows = catFilter === '' ? rows
    : rows.filter(r => (catFilter === '__none__' ? !r.category : r.category === catFilter))
  const statusRows = statusFilter === '全部'
    ? catRows.filter(r => r.status !== '已删除')
    : catRows.filter(r => r.status === statusFilter)
  const preKwRows = statusFilter === '待审'
    ? statusRows.filter(r =>
        (typeFilter === '全部' || typeOf(r) === typeFilter) &&
        (docFilter === '全部' || (docFilter === '有资料') === hasDocs(r)))
    : statusRows
  const shownRows = kw.trim()
    ? preKwRows.filter(r => {
        const k = kw.trim().toLowerCase()
        return [r.zb_code, r.name, r.maker, r.maker_part_no, r.industry_name, r.category, r.applicant]
          .some(x => (x || '').toLowerCase().includes(k))
      })
    : preKwRows
  const stCount = (s: string) => catRows.filter(r => r.status === s).length
  const pend = catRows.filter(r => r.status === '待审')
  const subCount = (t: string, d: string) => pend.filter(r =>
    (t === '全部' || typeOf(r) === t) && (d === '全部' || (d === '有资料') === hasDocs(r))).length

  const [converting, setConverting] = useState('')
  async function convertToMp(r: AppRow) {
    if (!email) { say('❌ 未登录'); return }
    setConverting(r.id)
    try {
      const d = await fetch(`/api/erp/subitem-apply/${r.id}/convert-to-mp`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ by: email }),
      }).then(x => x.json())
      if (d.success) { say(`✅ ${r.name} 已发起转量产申请,等待品质审批`); await loadList() }
      else say(`❌ ${d.error}`)
    } finally { setConverting('') }
  }

  // 子件管理角色:删除待审子件(软删) / 给已批准子件补资料(同时归档技术文档中心)
  async function deleteApp(r: AppRow) {
    const reason = window.prompt(`删除待审子件「${r.name}」${r.zb_code ? `(${r.zb_code})` : ''}?\n\n只从审批列表删掉(状态记为已删除),飞书子件建档记录不动。\n请输入删除原因:`)
    if (reason === null) return
    const d = await fetch(`/api/erp/subitem-apply/${r.id}/delete`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ by: email, reason }),
    }).then(x => x.json())
    if (d.success) { say(`✅ 已删除 ${r.name}`); await loadList() }
    else say(`❌ ${d.error}`)
  }

  // 已批准子件改名:ZB 编码不动,只改显示名;必须填原因,后端会记一行变更记录
  async function renameApp(r: AppRow) {
    const input = window.prompt(
      `给已批准子件改名\n\nZB 编码 ${r.zb_code} 不变(采购单、BOM、库存都挂它),只改名称。\n现名:${r.name}\n\n新名称:`,
      r.name)
    if (input === null) return
    const newName = input.trim()
    if (!newName || newName === r.name) return
    const reason = window.prompt(`改名原因(必填,会记进变更记录)\n\n${r.name}\n→ ${newName}`)
    if (reason === null) return
    if (!reason.trim()) { say('❌ 必须填改名原因'); return }
    const d = await fetch(`/api/erp/subitem-apply/${r.id}/rename`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ by: email, new_name: newName, reason: reason.trim() }),
    }).then(x => x.json())
    if (d.success) { say(`✅ ${d.zb_code}:${d.old_name} → ${d.new_name}`); await loadList() }
    else say(`❌ ${d.error}`)
  }
  const [supTarget, setSupTarget] = useState<AppRow | null>(null)
  const [supFiles, setSupFiles] = useState<Record<string, File[]>>({})
  const [supDate, setSupDate] = useState('')
  const [supSaving, setSupSaving] = useState(false)
  async function submitSupplement() {
    if (!supTarget) return
    setSupSaving(true)
    try {
      const fd = new FormData()
      fd.append('by', email)
      if (supDate) fd.append('green_report_date', supDate)
      for (const s of slotsFor(supTarget.category || '')) { for (const f of (supFiles[s.key] || [])) fd.append(s.key, f) }
      const d = await fetch(`/api/erp/subitem-apply/${supTarget.id}/add-files`, { method: 'POST', body: fd }).then(x => x.json())
      if (d.success) {
        say(`✅ 已补充 ${d.added} 个文件${d.archived ? `,已归档技术文档中心 ${d.archived} 个` : ''}`)
        setSupTarget(null); setSupFiles({}); setSupDate('')
        await loadList()
      } else say(`❌ ${d.error}`)
    } catch { say('❌ 上传失败') } finally { setSupSaving(false) }
  }

  // 一键请购(已批准子件):行内填数量 → 建请购草稿并直接提交审批;
  // 供应商/单价/服务项目等按这个子件上次采购单带出,带不出的弹窗补
  const [buyQty, setBuyQty] = useState<Record<string, string>>({})
  const [buying, setBuying] = useState('')
  const [buyNeed, setBuyNeed] = useState<{ r: AppRow; need: string[]; defaults: Record<string, any>; fromPo: string } | null>(null)
  const [buyForm, setBuyForm] = useState({ supplier_rid: '', supplier_name: '', service_project: '', required_date: '', price: '' })
  const [supList, setSupList] = useState<{ record_id: string; name: string; category: string }[]>([])
  const [prodList, setProdList] = useState<string[]>([])
  async function quickBuy(r: AppRow, extra: Record<string, string> = {}) {
    const q = parseFloat(buyQty[r.id] || '')
    if (!(q > 0)) { say('❌ 先填请购数量'); return }
    if (!email) { say('❌ 未登录,请先登录(请购人取登录账号)'); return }
    setBuying(r.id)
    try {
      const d = await fetch('/api/erp/podraft/quick', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ zb_code: r.zb_code, qty: q, by: email, ...extra }),
      }).then(x => x.json())
      if (d.success) {
        const u = d.used || {}
        say(`✅ 已提交请购审批:${u.item_desc} ×${q}${u.unit ? ' ' + u.unit : ''} · ${u.supplier_name}`
          + `${u.price != null ? ` · 单价 ${u.price}` : ''} · ${u.service_project}${d.from_po ? `(按上次 ${d.from_po} 带出)` : ''}`)
        setBuyQty(p => ({ ...p, [r.id]: '' }))
        setBuyNeed(null)
      } else if (d.need?.length) {
        const dft = d.defaults || {}
        setBuyForm({ supplier_rid: '', supplier_name: '', service_project: dft.service_project || '',
          required_date: '', price: dft.price != null ? String(dft.price) : '' })
        setBuyNeed({ r, need: d.need, defaults: dft, fromPo: d.from_po || '' })
        if (d.need.includes('supplier') && supList.length === 0)
          fetch('/api/erp/procurement/suppliers').then(x => x.json())
            .then(v => { if (v.success) setSupList(v.items || []) }).catch(() => {})
        if (d.need.includes('service_project') && prodList.length === 0)
          fetch('/api/erp/products').then(x => x.json())
            .then(v => { if (v.success) setProdList((v.products || []).map((o: { name: string }) => o.name)) }).catch(() => {})
      } else say(`❌ ${d.error}`)
    } catch { say('❌ 请购失败(网络)') } finally { setBuying('') }
  }

  async function submitApply() {
    if (!name.trim()) { say('❌ 子件名称必填'); return }
    if (!cat) { say('❌ 请选分类'); return }
    if (!email) { say('❌ 未登录,请先登录(提交人取登录邮箱)'); return }
    setSubmitting(true)
    try {
      const fd = new FormData()
      fd.append('apply_type', applyType)
      fd.append('name', name.trim()); fd.append('category', cat)
      fd.append('maker', maker); fd.append('maker_part_no', makerPn)
      fd.append('industry_name', indName); fd.append('ul_cert_no', ulNo)
      fd.append('note', note); fd.append('applicant', email)
      if (greenDate) fd.append('green_report_date', greenDate)
      for (const s of slotsFor(cat)) { for (const f of (files[s.key] || [])) fd.append(s.key, f) }
      const url = resubmit ? `/api/erp/subitem-apply/${resubmit.id}/resubmit` : '/api/erp/subitem-apply'
      const d = await fetch(url, { method: 'POST', body: fd }).then(r => r.json())
      if (d.success) {
        say(resubmit ? '✅ 已补资料重新提交,回到待审' : '✅ 申请已提交,等待品质审批')
        setResubmit(null)
        setName(''); setMaker(''); setMakerPn(''); setIndName(''); setUlNo(''); setNote(''); setGreenDate(''); setFiles({})
        setTab('review'); await loadList()
      } else say(`❌ ${d.error}`)
    } catch { say('❌ 提交失败') } finally { setSubmitting(false) }
  }

  async function doReview(action: 'approve' | 'reject') {
    if (!reviewTarget) return
    if (!email) { say('❌ 未登录'); return }
    setReviewing(true)
    try {
      const d = await fetch(`/api/erp/subitem-apply/${reviewTarget.id}/review`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action, reviewer: email, review_note: reviewNote }),
      }).then(r => r.json())
      if (d.success) {
        say(action === 'approve' ? `✅ ${d.msg || `已批准 ${d.zb_code}`}` : '已驳回,等待申请人补资料重新提交')
        setReviewTarget(null); setReviewNote('')
        await loadList()
      } else say(`❌ ${d.error}`)
    } finally { setReviewing(false) }
  }

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-4xl mx-auto space-y-4">
        <div className="flex items-center gap-3">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
          <div className="flex-1">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2"><ClipboardCheck className="h-6 w-6 text-cyan-600" />原材料子件承认申请</h1>
            <p className="text-sm text-slate-500">员工申请(带资料) → 品质批准 → 自动飞书建档(ZB编码) → 才能被BOM绑定</p>
          </div>
          <div className="text-xs text-slate-400">{email ? `当前用户: ${email}` : '未登录'}</div>
        </div>

        <div className="flex gap-1 bg-slate-100 rounded-md p-0.5 w-fit">
          {([['apply', '提交申请'], ['review', '审批列表']] as const).map(([k, lab]) => (
            <button key={k} onClick={() => setTab(k)}
              className={`text-sm px-4 py-1.5 rounded ${tab === k ? 'bg-white shadow text-cyan-700 font-medium' : 'text-slate-500'}`}>{lab}</button>
          ))}
        </div>

        {toast && <div className="p-3 bg-slate-800 text-white rounded-md text-sm">{toast}</div>}

        {tab === 'apply' ? (
          <div className="bg-white rounded-lg shadow-sm p-5 space-y-4">
            {resubmit && (
              <div className="p-2.5 rounded-md bg-red-50 border border-red-200 text-xs text-red-700 flex items-center gap-2 flex-wrap">
                <span>补资料重新提交:<b>{resubmit.name}</b>{resubmit.zb_code && <span className="font-mono ml-1">({resubmit.zb_code})</span>}</span>
                {resubmit.review_note && <span>· 驳回原因: {resubmit.review_note}</span>}
                <button onClick={() => { setResubmit(null); setName(''); setCat(''); setMaker(''); setMakerPn(''); setIndName(''); setUlNo(''); setNote(''); setFiles({}) }}
                  className="ml-auto underline">取消,改为新建申请</button>
                {(resubmit.files || []).length > 0 && (
                  <p className="w-full text-[11px] text-red-500/80 mt-0.5">
                    已有 {(resubmit.files || []).length} 件资料随申请保留(显示在下方对应槽位下,可逐个删),<b>不用重传</b>;某类型选了新文件会整组替换该类型旧文件。
                  </p>
                )}
              </div>
            )}
            <div className="flex items-center gap-2 p-2.5 rounded-md bg-slate-50 border border-slate-200">
              <Label className="text-xs font-semibold shrink-0">申请类型 *</Label>
              {(['量产', '研发'] as const).map(t => (
                <button key={t} onClick={() => setApplyType(t)}
                  className={`text-xs px-3 py-1.5 rounded-full border transition-colors ${applyType === t
                    ? (t === '研发' ? 'bg-violet-600 text-white border-violet-600' : 'bg-cyan-600 text-white border-cyan-600')
                    : 'bg-white text-slate-600 border-slate-200'}`}>
                  {t}子件
                </button>
              ))}
              <span className="text-[11px] text-slate-400">
                {applyType === '研发' ? '研发物料,由研发审批人审批;批准后可采购,后续可转量产' : '量产物料,由品质审批;批准后才能下采购单/绑BOM'}
              </span>
            </div>
            <div className="grid md:grid-cols-2 gap-4">
              <div className="space-y-1"><Label className="text-xs">子件/原材名称 *</Label>
                <Input value={name} onChange={e => setName(e.target.value)} placeholder="如 22kw绕组PCB-V10" /></div>
              <div className="space-y-1"><Label className="text-xs">原材分类 *</Label>
                <select value={cat} onChange={e => setCat(e.target.value)} className="w-full h-9 border rounded-md px-2 text-sm bg-white">
                  <option value="">請選擇</option>
                  {cats.map(c => <option key={c}>{c}</option>)}
                </select></div>
              <div className="space-y-1"><Label className="text-xs">原材厂牌</Label>
                <Input value={maker} onChange={e => setMaker(e.target.value)} /></div>
              <div className="space-y-1"><Label className="text-xs">原材型号</Label>
                <Input value={makerPn} onChange={e => setMakerPn(e.target.value)} /></div>
              <div className="space-y-1"><Label className="text-xs">業界通稱</Label>
                <Input value={indName} onChange={e => setIndName(e.target.value)} /></div>
              <div className="space-y-1"><Label className="text-xs">UL證書號碼</Label>
                <Input value={ulNo} onChange={e => setUlNo(e.target.value)} /></div>
            </div>
            <div className="grid md:grid-cols-2 gap-3">
              {slotsFor(cat).map(s => (
                <div key={s.key} className="space-y-1">
                  <Label className="text-xs">{s.label}</Label>
                  <input type="file" multiple
                    onChange={e => {
                      const picked = Array.from(e.target.files || [])
                      if (!picked.length) return
                      setFiles(p => {
                        const cur = p[s.key] || []
                        const merged = [...cur]
                        for (const f of picked)
                          if (!merged.some(x => x.name === f.name && x.size === f.size)) merged.push(f)
                        return { ...p, [s.key]: merged }
                      })
                      e.target.value = ''   // 允许再次选择同名文件
                    }}
                    className="w-full text-xs border rounded-md p-1.5 bg-slate-50" />
                  {(files[s.key] || []).length > 0 && (
                    <div className="flex flex-wrap gap-1 mt-1">
                      {(files[s.key] || []).map((f, fi) => (
                        <span key={fi} className="text-[10px] px-1.5 py-0.5 rounded bg-cyan-50 text-cyan-700 inline-flex items-center gap-1">
                          {f.name}
                          <button onClick={() => setFiles(p => ({ ...p, [s.key]: (p[s.key] || []).filter((_, j) => j !== fi) }))}
                            className="text-cyan-400 hover:text-red-500">×</button>
                        </span>
                      ))}
                    </div>
                  )}
                  {/* 补资料模式:该槽位已有的旧文件挂在槽位下,可逐个删 */}
                  {resubmit && (resubmit.files || []).filter(f => f.doc_type === s.docType).length > 0 && (
                    <div className="flex flex-col gap-0.5 mt-1">
                      {(resubmit.files || []).filter(f => f.doc_type === s.docType).map((f, fi) => (
                        <span key={fi} className="text-[10px] px-1.5 py-0.5 rounded bg-slate-100 inline-flex items-center gap-1 w-fit max-w-full">
                          <span className="text-slate-400 shrink-0">已有</span>
                          <a href={f.file_url} target="_blank" rel="noopener noreferrer"
                            className="text-indigo-600 hover:underline truncate" title={f.title}>{f.title}</a>
                          {(files[s.key] || []).length > 0 && <span className="text-amber-500 shrink-0" title="该类型选了新文件,提交后此旧文件将被整组替换">将替换</span>}
                          <button onClick={() => removeExistingFile(f)} className="text-slate-400 hover:text-red-500 shrink-0">×</button>
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              ))}
              {cat === '组合加工'
                ? <div className="text-[11px] text-slate-400 self-end">组合加工是代工厂的加工服务，资料以 SOP 为准，不要 DataSheet/UL/綠料</div>
                : <div className="space-y-1"><Label className="text-xs">綠料报告日期(传绿料报告时填)</Label>
                  <Input type="date" value={greenDate} onChange={e => setGreenDate(e.target.value)} className="h-9" /></div>}
            </div>
            <div className="space-y-1"><Label className="text-xs">备注</Label>
              <Input value={note} onChange={e => setNote(e.target.value)} placeholder="用途/替代谁/紧急程度…" /></div>
            <div className="flex items-center justify-between">
              <span className="text-xs text-slate-400">提交人: {email || '(请先登录)'}（自动取登录邮箱）</span>
              <Button onClick={submitApply} disabled={submitting} className="bg-cyan-600 hover:bg-cyan-700 gap-1">
                {submitting ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}提交申请
              </Button>
            </div>
          </div>
        ) : (
          <div className="space-y-2">
            <div className="flex items-center gap-1.5 flex-wrap">
              {['待审', '已驳回', '已批准', ...(stCount('已删除') ? ['已删除'] : []), '全部'].map(s => (
                <button key={s} onClick={() => setStatusFilter(s)}
                  className={`text-xs px-3 py-1.5 rounded-full border transition-colors ${statusFilter === s
                    ? 'bg-cyan-600 text-white border-cyan-600'
                    : 'bg-white text-slate-600 border-slate-200 hover:border-cyan-300'}`}>
                  {s}{s !== '全部' && ` ${stCount(s)}`}
                </button>
              ))}
              <select value={catFilter} onChange={e => setCatFilter(e.target.value)}
                className={`text-xs px-2.5 py-1.5 rounded-full border bg-white focus:outline-none focus:ring-2 focus:ring-cyan-400 ${catFilter ? 'border-cyan-400 text-cyan-700' : 'border-slate-200 text-slate-600'}`}>
                <option value="">全部分类</option>
                {cats.map(c => <option key={c} value={c}>{c}</option>)}
                <option value="__none__">未分类</option>
              </select>
              <input
                value={kw} onChange={e => setKw(e.target.value)}
                placeholder={catFilter ? `🔍 在「${catFilter === '__none__' ? '未分类' : catFilter}」里搜 ZB码/名称/厂牌/型号…` : '🔍 搜 ZB码/名称/厂牌/型号/申请人…'}
                className="text-xs px-3 py-1.5 rounded-full border border-slate-200 bg-white w-56 focus:outline-none focus:ring-2 focus:ring-cyan-400"
              />
              {!isQuality && !isRnd && <span className="text-[11px] text-amber-600 ml-1">🔒 你不在审批白名单,只能查看</span>}
              {!isQuality && isRnd && <span className="text-[11px] text-violet-600 ml-1">你是研发审批人:可审研发子件</span>}
              <Button size="sm" variant="outline" onClick={importExisting} disabled={importing} className="gap-1 text-xs ml-auto">
                {importing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}导入存量建档
              </Button>
            </div>
            {statusFilter === '待审' && (
              <div className="flex items-center gap-2 flex-wrap text-xs bg-slate-100/60 rounded-md px-2.5 py-1.5">
                <span className="text-slate-400">类型:</span>
                {(['全部', '量产', '研发'] as const).map(t => (
                  <button key={t} onClick={() => setTypeFilter(t)}
                    className={`px-2 py-0.5 rounded-full ${typeFilter === t
                      ? (t === '研发' ? 'bg-violet-600 text-white' : 'bg-slate-700 text-white')
                      : 'bg-white text-slate-600 border border-slate-200'}`}>
                    {t}{t !== '全部' && ` ${subCount(t, docFilter)}`}
                  </button>
                ))}
                <span className="text-slate-300 mx-1">|</span>
                <span className="text-slate-400">资料:</span>
                {(['全部', '有资料', '无资料'] as const).map(dv => (
                  <button key={dv} onClick={() => setDocFilter(dv)}
                    className={`px-2 py-0.5 rounded-full ${docFilter === dv
                      ? (dv === '无资料' ? 'bg-amber-500 text-white' : 'bg-emerald-600 text-white')
                      : 'bg-white text-slate-600 border border-slate-200'}`}>
                    {dv}{dv !== '全部' && ` ${subCount(typeFilter, dv)}`}
                  </button>
                ))}
                <span className="ml-auto text-slate-400">当前 {shownRows.length} 条</span>
              </div>
            )}
            {listLoading ? <div className="text-center py-12 text-slate-400"><Loader2 className="h-5 w-5 animate-spin mx-auto" /></div>
              : shownRows.length === 0 ? <div className="text-center py-12 text-slate-400 text-sm">{statusFilter === '全部' ? '还没有申请。点右上「导入存量建档」把飞书子件建档现有记录灌进来审。' : `没有「${statusFilter}」状态的申请`}</div>
              : shownRows.map(r => (
                <div key={r.id} className="bg-white rounded-lg shadow-sm p-3">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="font-medium text-slate-800">{r.name}</span>
                    {r.apply_type === '研发' && <Badge className="text-[10px] bg-violet-600 text-white">研发</Badge>}
                    {r.category && <Badge variant="outline" className="text-[10px]">{r.category}</Badge>}
                    <Badge className={`text-[10px] ${ST_CLS[r.status] || ''}`}>{r.status}</Badge>
                    {r.zb_code && <span className="font-mono text-xs text-emerald-700">{r.zb_code}</span>}
                    {r.zb_code && r.status !== '已批准' && <Badge className="text-[10px] bg-violet-100 text-violet-700">存量建档</Badge>}
                    <span className="text-[11px] text-slate-400 ml-auto">{fmtD(r.created_at)} · {r.applicant}</span>
                    {r.status === '待审' && canReview(r) && (
                      <Button size="sm" className="h-7 text-xs bg-cyan-600 hover:bg-cyan-700"
                        onClick={() => openReview(r)}>审批</Button>
                    )}
                    {r.status === '待审' && !canReview(r) && (
                      <Button size="sm" variant="outline" className="h-7 text-xs text-slate-500"
                        onClick={() => openReview(r)}>查看</Button>
                    )}
                    {r.status === '已驳回' && (
                      <Button size="sm" variant="outline" className="h-7 text-xs text-red-600 border-red-200"
                        onClick={() => startResubmit(r)}>补资料重新提交</Button>
                    )}
                    {r.status === '已批准' && r.apply_type === '研发' && (
                      <Button size="sm" variant="outline" className="h-7 text-xs text-violet-600 border-violet-200"
                        disabled={converting === r.id}
                        onClick={() => convertToMp(r)}>{converting === r.id ? '转换中…' : '转量产'}</Button>
                    )}
                    {r.status === '已批准' && canManage && r.zb_code && (
                      <Button size="sm" variant="outline" className="h-7 text-xs text-cyan-700 border-cyan-200"
                        onClick={() => { setSupTarget(r); setSupFiles({}); setSupDate('') }}>补充资料</Button>
                    )}
                    {r.status === '已批准' && canManage && r.zb_code && (
                      <Button size="sm" variant="outline" className="h-7 text-xs text-amber-700 border-amber-200"
                        title="只改名称，ZB 编码不变"
                        onClick={() => renameApp(r)}>改名</Button>
                    )}
                    {r.status === '已批准' && r.zb_code && (
                      <span className="inline-flex items-center gap-1">
                        <input type="number" min="0" inputMode="decimal" placeholder="请购数量"
                          value={buyQty[r.id] || ''}
                          onChange={e => setBuyQty(p => ({ ...p, [r.id]: e.target.value }))}
                          onKeyDown={e => { if (e.key === 'Enter') quickBuy(r) }}
                          className="h-7 w-24 text-xs px-2 rounded border border-emerald-200 focus:outline-none focus:ring-1 focus:ring-emerald-400" />
                        <Button size="sm" className="h-7 text-xs bg-emerald-600 hover:bg-emerald-700"
                          disabled={buying === r.id || !(parseFloat(buyQty[r.id] || '') > 0)}
                          onClick={() => quickBuy(r)}>{buying === r.id ? '提交中…' : '一键请购'}</Button>
                      </span>
                    )}
                    {r.status === '待审' && canManage && (
                      <Button size="sm" variant="outline" className="h-7 text-xs text-red-500 border-red-200"
                        onClick={() => deleteApp(r)}>删除</Button>
                    )}
                  </div>
                  <div className="text-[11px] text-slate-500 mt-1">
                    {[r.maker && `厂牌:${r.maker}`, r.maker_part_no && `型号:${r.maker_part_no}`,
                      r.ul_cert_no && `UL:${r.ul_cert_no}`, r.note && `备注:${r.note}`].filter(Boolean).join(' · ')}
                  </div>
                  <div className="flex flex-wrap gap-1.5 mt-1">
                    {(r.files || []).map((f, i) => {
                      const canDel = (r.status === '待审' || r.status === '已驳回') &&
                        (email.toLowerCase() === (r.applicant || '').toLowerCase() || canReview(r))
                      return (
                        <span key={i} className="text-[10px] px-1.5 py-0.5 rounded bg-slate-100 inline-flex items-center gap-0.5 max-w-[340px]">
                          <a href={f.file_url} target="_blank" rel="noopener noreferrer"
                            className="text-indigo-600 hover:underline inline-flex items-center gap-0.5 min-w-0"
                            title={f.title}>
                            <FileText className="h-3 w-3 shrink-0" />
                            <span className="text-slate-400 shrink-0">{f.doc_type}·</span>
                            <span className="truncate">{f.title}</span>
                            {f.report_date && <span className="text-slate-400 shrink-0">({f.report_date})</span>}
                            <ExternalLink className="h-2.5 w-2.5 shrink-0" />
                          </a>
                          {canDel && (
                            <button title={`删除 ${f.title}`}
                              onClick={async () => {
                                if (!window.confirm(`删除文件「${f.title}」?`)) return
                                const d = await fetch(`/api/erp/subitem-apply/${r.id}/remove-file`, {
                                  method: 'POST', headers: { 'Content-Type': 'application/json' },
                                  body: JSON.stringify({ file_url: f.file_url, by: email }),
                                }).then(x => x.json())
                                if (d.success) { say('✅ 已删除'); await loadList() }
                                else say(`❌ ${d.error}`)
                              }}
                              className="text-slate-400 hover:text-red-500 ml-0.5">×</button>
                          )}
                        </span>
                      )
                    })}
                    {(r.files || []).length === 0 && <span className="text-[10px] text-amber-500">无附件</span>}
                  </div>
                  {r.status !== '待审' && (
                    <div className="text-[11px] text-slate-400 mt-1">{r.status === '已删除' ? '删除' : '审批'}: {r.reviewer} {fmtD(r.reviewed_at)}{r.review_note && ` · ${r.review_note}`}</div>
                  )}
                </div>
              ))}
          </div>
        )}
      </div>

      <Dialog open={!!reviewTarget} onOpenChange={o => !o && setReviewTarget(null)}>
        <DialogContent className="max-w-2xl max-h-[85vh] overflow-y-auto">
          <DialogHeader><DialogTitle>
            审批 · {reviewTarget?.name}
            {reviewTarget?.zb_code && <span className="font-mono text-sm text-emerald-700 ml-2">{reviewTarget.zb_code}</span>}
          </DialogTitle></DialogHeader>
          <div className="space-y-3 text-sm">
            {/* 基本信息:审批人在待审/已驳回状态下可直接编辑补全(如照UL文件填证书号) */}
            <div>
              <div className="text-xs font-semibold text-slate-600 mb-1 flex items-center gap-2">
                基本信息
                {reviewTarget && canReview(reviewTarget) && ['待审', '已驳回'].includes(reviewTarget.status) && (
                  <Button size="sm" variant="outline" disabled={fieldSaving}
                    onClick={saveReviewFields} className="h-6 text-[11px] px-2 ml-auto">
                    {fieldSaving ? <Loader2 className="h-3 w-3 animate-spin mr-1" /> : null}保存字段修改
                  </Button>
                )}
              </div>
              {reviewTarget && canReview(reviewTarget) && ['待审', '已驳回'].includes(reviewTarget.status) ? (
                <div className="grid grid-cols-2 gap-x-4 gap-y-1.5 text-xs bg-slate-50 rounded-md p-2.5">
                  <div className="flex items-center gap-1.5"><span className="text-slate-400 shrink-0 w-14">子件名称:</span>
                    <span className="text-slate-800">{reviewTarget.name}</span></div>
                  <div className="flex items-center gap-1.5"><span className="text-slate-400 shrink-0 w-14">分类:</span>
                    <select value={editFields.category || ''} onChange={e => setEditFields(p => ({ ...p, category: e.target.value }))}
                      className="h-6 flex-1 border rounded px-1 text-xs bg-white">
                      <option value="">缺</option>
                      {cats.map(c => <option key={c}>{c}</option>)}
                    </select></div>
                  {([['maker', '原材厂牌'], ['maker_part_no', '原材型号'], ['industry_name', '業界通稱'], ['ul_cert_no', 'UL證書']] as const).map(([k, lab]) => (
                    <div key={k} className="flex items-center gap-1.5"><span className="text-slate-400 shrink-0 w-14">{lab}:</span>
                      <input value={editFields[k] || ''} placeholder="缺"
                        onChange={e => setEditFields(p => ({ ...p, [k]: e.target.value }))}
                        className={`h-6 flex-1 border rounded px-1.5 text-xs bg-white ${!(editFields[k] || '') ? 'border-red-200 placeholder-red-300' : ''}`} /></div>
                  ))}
                  <div className="flex items-center gap-1.5"><span className="text-slate-400 shrink-0 w-14">申请人:</span>
                    <span className="text-slate-800">{reviewTarget.applicant}</span></div>
                  <div className="flex items-center gap-1.5"><span className="text-slate-400 shrink-0 w-14">备注:</span>
                    <input value={editFields.note || ''} onChange={e => setEditFields(p => ({ ...p, note: e.target.value }))}
                      className="h-6 flex-1 border rounded px-1.5 text-xs bg-white" /></div>
                </div>
              ) : (
                <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs bg-slate-50 rounded-md p-2.5">
                  {([
                    ['子件名称', reviewTarget?.name],
                    ['分类', reviewTarget?.category || detail?.feishu?.['类型']],
                    ['原材厂牌', reviewTarget?.maker || detail?.profile?.maker],
                    ['原材型号', reviewTarget?.maker_part_no || detail?.profile?.maker_part_no],
                    ['業界通稱', reviewTarget?.industry_name || detail?.profile?.industry_name],
                    ['UL證書', reviewTarget?.ul_cert_no || detail?.feishu?.['UL FILE NO']],
                    ['申请人', reviewTarget?.applicant],
                    ['备注', reviewTarget?.note],
                  ] as [string, string | undefined | null][]).map(([k, v]) => (
                    <div key={k} className="flex gap-1.5">
                      <span className="text-slate-400 shrink-0">{k}:</span>
                      <span className={v ? 'text-slate-800' : 'text-red-400'}>{v || '缺'}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* 飞书档案字段 */}
            <div>
              <div className="text-xs font-semibold text-slate-600 mb-1">建档档案(飞书实时)</div>
              {detailLoading ? <div className="text-xs text-slate-400 py-2"><Loader2 className="h-4 w-4 animate-spin inline mr-1" />读取中…</div>
                : Object.keys(detail?.feishu || {}).length === 0
                ? <div className="text-xs text-slate-400">飞书档案无补充字段</div>
                : <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs bg-amber-50/50 rounded-md p-2.5">
                    {Object.entries(detail!.feishu).map(([k, v]) => (
                      <div key={k} className="flex gap-1.5">
                        <span className="text-slate-400 shrink-0">{k}:</span><span className="text-slate-800">{v}</span>
                      </div>
                    ))}
                  </div>}
            </div>

            {/* BOM使用位置 */}
            {(detail?.where_used?.length ?? 0) > 0 && (
              <div>
                <div className="text-xs font-semibold text-slate-600 mb-1">BOM使用位置({detail!.where_used.length})</div>
                <div className="flex flex-wrap gap-1.5">
                  {detail!.where_used.map((w, i) => (
                    <span key={i} className={`text-[11px] px-2 py-0.5 rounded border ${w.approval_status === '已承认' ? 'border-emerald-200 bg-emerald-50 text-emerald-700' : 'border-amber-200 bg-amber-50 text-amber-700'}`}>
                      {w.product} · {w.position} · {w.approval_status || '未承认'}{w.is_active === false && ' · 停用'}
                    </span>
                  ))}
                </div>
              </div>
            )}

            {/* 已有技术文档 */}
            <div>
              <div className="text-xs font-semibold text-slate-600 mb-1">技术文档中心归档({detail?.docs?.length ?? 0})</div>
              {(detail?.docs?.length ?? 0) === 0
                ? ((reviewTarget?.files?.length ?? 0) > 0
                  ? <div className="text-xs text-slate-400">暂无归档——批准后本次申请的 {reviewTarget!.files.length} 件资料自动转入技术文档中心</div>
                  : <div className="text-xs text-red-500">无归档且本次申请也没带资料——通常应驳回补资料</div>)
                : <div className="flex flex-wrap gap-1.5">
                    {detail!.docs.map((f, i) => (
                      <a key={i} href={f.file_url} target="_blank" rel="noopener noreferrer"
                        className={`text-[11px] px-2 py-0.5 rounded inline-flex items-center gap-1 ${f.status === '有效' ? 'bg-indigo-50 text-indigo-700 hover:underline' : 'bg-slate-100 text-slate-400 line-through'}`}>
                        <FileText className="h-3 w-3" />{f.doc_type}{f.rev && ` ${f.rev}`}{f.report_date && ` (${f.report_date})`}
                      </a>
                    ))}
                  </div>}
            </div>

            {/* 本次申请附件:按类型分组,组内显示原始文件名 */}
            <div>
              <div className="text-xs font-semibold text-slate-600 mb-1">本次申请附件({reviewTarget?.files?.length ?? 0})</div>
              {(reviewTarget?.files?.length ?? 0) === 0
                ? <div className="text-xs text-amber-500">无附件</div>
                : (() => {
                    const ORDER = ['图纸', 'DataSheet', 'PCB-Layout', 'UL安规档案', '綠料DataSheet', '綠料报告', '成份調查表', '子件承认书', '其他']
                    const groups = new Map<string, AppFile[]>()
                    for (const f of reviewTarget!.files) {
                      const k = f.doc_type || '其他'
                      if (!groups.has(k)) groups.set(k, [])
                      groups.get(k)!.push(f)
                    }
                    const keys = Array.from(groups.keys()).sort((a, b) =>
                      (ORDER.indexOf(a) + 100 * +(ORDER.indexOf(a) < 0)) - (ORDER.indexOf(b) + 100 * +(ORDER.indexOf(b) < 0)))
                    return (
                      <div className="space-y-1.5">
                        {keys.map(k => (
                          <div key={k}>
                            <div className="text-[11px] font-medium text-slate-500">{k}（{groups.get(k)!.length}）</div>
                            <div className="flex flex-col gap-0.5 ml-3 mt-0.5">
                              {groups.get(k)!.map((f, i) => (
                                <a key={i} href={f.file_url} target="_blank" rel="noopener noreferrer"
                                  className="text-[11px] text-cyan-700 hover:underline inline-flex items-center gap-1 w-fit">
                                  <FileText className="h-3 w-3 shrink-0" />
                                  <span className="truncate max-w-[480px]">{f.title || k}</span>
                                  {f.report_date && <span className="text-slate-400">({f.report_date})</span>}
                                </a>
                              ))}
                            </div>
                          </div>
                        ))}
                      </div>
                    )
                  })()}
            </div>

            <p className="text-xs text-slate-500 border-t pt-2">
              {reviewTarget?.zb_code
                ? <>存量建档:批准=资料合格转入技术文档中心(不重复建档);资料不全请<b>驳回</b>,打回补资料。</>
                : <>批准后自动在飞书「子件建档」建记录并分配ZB编码,之后可在BOM绑定挂用。</>}
              审批人 <b>{email || '(未登录)'}</b>
            </p>
            <div className="space-y-1"><Label className="text-xs">审批意见</Label>
              <Input value={reviewNote} onChange={e => setReviewNote(e.target.value)} placeholder="驳回时写清缺什么,申请人照单补" /></div>
          </div>
          <DialogFooter>
            {reviewTarget && canReview(reviewTarget) ? (
              <>
                <Button variant="outline" disabled={reviewing} onClick={() => doReview('reject')} className="text-red-600 border-red-200">驳回</Button>
                <Button disabled={reviewing} onClick={() => doReview('approve')} className="bg-emerald-600 hover:bg-emerald-700">
                  {reviewing ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : null}批准
                </Button>
              </>
            ) : (
              <span className="text-xs text-amber-600">
                🔒 {reviewTarget?.apply_type === '研发' ? '研发子件仅研发审批人可审(RND_REVIEWERS)' : '量产子件仅品质白名单可审(QUALITY_REVIEWERS)'}
              </span>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 已批准子件补充资料(子件管理角色) */}
      <Dialog open={!!supTarget} onOpenChange={o => !o && setSupTarget(null)}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>补充资料 · {supTarget?.name} <span className="font-mono text-sm text-emerald-700 ml-1">{supTarget?.zb_code}</span></DialogTitle>
          </DialogHeader>
          <div className="space-y-3">
            <p className="text-xs text-slate-500">已批准的子件：上传的文件追加到申请附件，同时归档进技术文档中心（有效）。现有附件 {supTarget?.files?.length ?? 0} 个。</p>
            {slotsFor(supTarget?.category || '').map(s => (
              <div key={s.key} className="space-y-1">
                <Label className="text-xs">{s.label}</Label>
                <input type="file" multiple
                  onChange={e => {
                    const picked = Array.from(e.target.files || [])
                    if (picked.length) setSupFiles(p => ({ ...p, [s.key]: [...(p[s.key] || []), ...picked] }))
                    e.target.value = ''
                  }}
                  className="w-full text-xs border rounded-md p-1.5 bg-slate-50" />
                {(supFiles[s.key] || []).length > 0 && (
                  <div className="flex flex-wrap gap-1">
                    {(supFiles[s.key] || []).map((f, fi) => (
                      <span key={fi} className="text-[10px] px-1.5 py-0.5 rounded bg-cyan-50 text-cyan-700 inline-flex items-center gap-1">
                        {f.name}
                        <button onClick={() => setSupFiles(p => ({ ...p, [s.key]: (p[s.key] || []).filter((_, j) => j !== fi) }))}
                          className="text-cyan-400 hover:text-red-500">×</button>
                      </span>
                    ))}
                  </div>
                )}
              </div>
            ))}
            {supTarget?.category !== '组合加工' && (
              <div className="space-y-1">
                <Label className="text-xs">綠料报告日期（传绿料报告时填；几份报告日期不同就分次传）</Label>
                <Input type="date" value={supDate} onChange={e => setSupDate(e.target.value)} className="h-9" />
              </div>
            )}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setSupTarget(null)}>取消</Button>
            <Button disabled={supSaving || !Object.values(supFiles).some(a => a.length > 0)}
              onClick={submitSupplement} className="bg-cyan-600 hover:bg-cyan-700">
              {supSaving ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : null}上传并归档
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 一键请购缺信息:补齐后直接提交 */}
      <Dialog open={!!buyNeed} onOpenChange={o => !o && setBuyNeed(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>一键请购 · {buyNeed?.defaults?.item_desc || buyNeed?.r.name}</DialogTitle>
          </DialogHeader>
          <div className="space-y-3 text-sm">
            <p className="text-xs text-slate-500">
              请购数量 <b>{buyNeed ? buyQty[buyNeed.r.id] : ''}</b>
              {buyNeed?.fromPo ? `,其余已按上次采购单 ${buyNeed.fromPo} 带出` : ',这个子件还没有采购记录'},还差下面几项。
            </p>
            {buyNeed?.need.includes('supplier') && (
              <div className="space-y-1">
                <Label className="text-xs">供应商 *</Label>
                <select value={buyForm.supplier_rid}
                  onChange={e => {
                    const v = supList.find(x => x.record_id === e.target.value)
                    setBuyForm(f => ({ ...f, supplier_rid: e.target.value, supplier_name: v?.name || '' }))
                  }}
                  className="w-full h-9 border rounded-md px-2 text-sm bg-white">
                  <option value="">{supList.length ? '请选择供应商' : '加载中…'}</option>
                  {supList.map(v => <option key={v.record_id} value={v.record_id}>{v.name}{v.category ? `(${v.category})` : ''}</option>)}
                </select>
              </div>
            )}
            {buyNeed?.need.includes('service_project') && (
              <div className="space-y-1">
                <Label className="text-xs">服务项目(用在哪个产品) *</Label>
                <Input list="quick-buy-products" value={buyForm.service_project} placeholder="如 HVCMC"
                  onChange={e => setBuyForm(f => ({ ...f, service_project: e.target.value }))} />
                <datalist id="quick-buy-products">{prodList.map(v => <option key={v} value={v} />)}</datalist>
              </div>
            )}
            {buyNeed?.need.includes('required_date') && (
              <div className="space-y-1">
                <Label className="text-xs">需求到料时间 *(研发子件必填,采购按此跟交期)</Label>
                <Input type="date" value={buyForm.required_date}
                  onChange={e => setBuyForm(f => ({ ...f, required_date: e.target.value }))} />
              </div>
            )}
            <div className="grid grid-cols-2 gap-3">
              <TaxPriceInputs key={buyNeed?.r.id || ''} price={buyForm.price}
                taxRate={buyNeed?.defaults?.tax_rate ?? '0.13'}
                onPriceChange={v => setBuyForm(f => ({ ...f, price: v }))}
                labelClassName="block text-xs font-medium mb-1"
                inputClassName="w-full h-9 border rounded-md px-2 text-sm" />
            </div>
            <p className="text-[11px] text-slate-400 -mt-1">
              单价可不填,审批时再补 · 按税率 {Math.round((parseFloat(String(buyNeed?.defaults?.tax_rate ?? '0.13')) || 0) * 100)}% 换算
            </p>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setBuyNeed(null)}>取消</Button>
            <Button className="bg-emerald-600 hover:bg-emerald-700"
              disabled={!!buying
                || (!!buyNeed?.need.includes('supplier') && !buyForm.supplier_name)
                || (!!buyNeed?.need.includes('service_project') && !buyForm.service_project.trim())
                || (!!buyNeed?.need.includes('required_date') && !buyForm.required_date)}
              onClick={() => buyNeed && quickBuy(buyNeed.r, {
                ...(buyForm.supplier_name ? { supplier_rid: buyForm.supplier_rid, supplier_name: buyForm.supplier_name } : {}),
                ...(buyForm.service_project.trim() ? { service_project: buyForm.service_project.trim() } : {}),
                ...(buyForm.required_date ? { required_date: buyForm.required_date } : {}),
                ...(buyForm.price ? { price: buyForm.price } : {}),
              })}>
              {buying ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : <Send className="h-4 w-4 mr-1" />}提交请购
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
