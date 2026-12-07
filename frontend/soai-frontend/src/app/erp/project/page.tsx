'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { ArrowLeft, Loader2, Plus, Rocket, ChevronDown, ChevronRight, FileText } from 'lucide-react'
import { feishuDocExample } from '@/lib/site'

interface DocRef { title?: string; rev?: string; doc_type?: string; url?: string }
interface GateItem { name: string; ok: boolean; hint: string; doc?: DocRef | null }
interface Gate { ok: boolean; items: GateItem[] }
interface Proj {
  id: string; product_name: string; part_no: string; stage: string; owner: string
  customer_part_no?: string
  stage_history: { from: string | null; to: string; by: string; at: string; note: string }[]
  gates: { dvt: Gate; mp: Gate }
  next: { to: string; gate: Gate } | null
  created_at: string
}
interface Product { record_id: string; name: string; part_no: string }
interface Req {
  id: string; req_no: string; product_name: string; part_no?: string
  part_prefix?: string; part_type?: string; customer_part_no?: string
  applicant: string; applicant_name?: string; owner?: string; reason?: string
  req_doc_mode?: string; req_doc_url?: string; req_files?: { name: string; url: string }[]
  status: string; reviewer?: string; review_note?: string; reviewed_at?: string
  project_id?: string; created_at: string
}
interface PartType { code: string; label: string }

const STAGE_CLS: Record<string, string> = {
  '立项研发': 'bg-blue-100 text-blue-700',
  'DVT': 'bg-amber-100 text-amber-700',
  '量产': 'bg-emerald-100 text-emerald-700',
  '停产': 'bg-slate-200 text-slate-500',
}
const REQ_CLS: Record<string, string> = {
  '待审': 'bg-amber-100 text-amber-700',
  '已批准': 'bg-emerald-100 text-emerald-700',
  '已驳回': 'bg-red-100 text-red-700',
  '已撤销': 'bg-slate-200 text-slate-500',
}
function myEmail(): string {
  try { return JSON.parse(localStorage.getItem('auth_user') || '{}').email || '' } catch { return '' }
}
function myName(): string {
  try {
    const u = JSON.parse(localStorage.getItem('auth_user') || '{}')
    return u.name || u.user_name || u.username || ''
  } catch { return '' }
}
function fmtT(ts?: string) { return ts ? String(ts).slice(0, 16).replace('T', ' ') : '' }

/** 门禁那一小格:有文件就点得开,没有就是个普通的勾/叉。 */
function GateChip({ g }: { g: GateItem }) {
  const cls = g.ok ? 'bg-emerald-100 text-emerald-700' : 'bg-red-50 text-red-600 border border-red-200'
  const label = `${g.name} ${g.ok ? '✓' : '✗'}`
  if (g.doc?.url) {
    return (
      <a href={g.doc.url} target="_blank" rel="noreferrer" title={`${g.hint}\n点开：${g.doc.title || g.name}${g.doc.rev ? ` (${g.doc.rev})` : ''}`}
        onClick={e => e.stopPropagation()}
        className={`text-[11px] px-1.5 py-0.5 rounded underline decoration-dotted hover:brightness-95 ${cls}`}>
        {label}
      </a>
    )
  }
  return <span title={g.hint} className={`text-[11px] px-1.5 py-0.5 rounded ${cls}`}>{label}</span>
}

export default function ProjectPage() {
  const router = useRouter()
  const [tab, setTab] = useState<'projects' | 'requests'>('projects')
  const [items, setItems] = useState<Proj[]>([])
  const [limit, setLimit] = useState(100000)
  const [loading, setLoading] = useState(true)
  const [email, setEmail] = useState('')
  const [toast, setToast] = useState('')
  const [openHist, setOpenHist] = useState<Set<string>>(new Set())

  const [newOpen, setNewOpen] = useState(false)
  const [products, setProducts] = useState<Product[]>([])
  const [pick, setPick] = useState('')
  const [creating, setCreating] = useState(false)
  const [advTarget, setAdvTarget] = useState<Proj | null>(null)
  const [advNote, setAdvNote] = useState('')
  const [advBusy, setAdvBusy] = useState(false)
  const [importing, setImporting] = useState(false)

  // ---- 立项申请 ----
  const [reqs, setReqs] = useState<Req[]>([])
  const [canReview, setCanReview] = useState(false)
  const [approvalNames, setApprovalNames] = useState<string[]>([])
  const [prefixes, setPrefixes] = useState<string[]>(['ZZ', 'ZL', 'ZF', 'ZY'])
  const [types, setTypes] = useState<PartType[]>([{ code: 'T', label: '变压器' }])
  const [reqLoading, setReqLoading] = useState(false)
  const [fName, setFName] = useState('')
  const [fPrefix, setFPrefix] = useState('ZZ')
  const [fType, setFType] = useState('T')
  const [fCustomer, setFCustomer] = useState('')
  const [fOwner, setFOwner] = useState('')
  const [fReason, setFReason] = useState('')
  const [docMode, setDocMode] = useState<'auto' | 'link' | 'file'>('auto')
  const [fDocUrl, setFDocUrl] = useState('')
  const [fFiles, setFFiles] = useState<File[]>([])
  const [submitting, setSubmitting] = useState(false)
  const [rvTarget, setRvTarget] = useState<Req | null>(null)
  const [rvPartNo, setRvPartNo] = useState('')
  const [rvNote, setRvNote] = useState('')
  const [rvBusy, setRvBusy] = useState(false)

  async function importMaterials() {
    setImporting(true)
    try {
      const d = await fetch('/api/erp/project/import-materials', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ by: myEmail() }),
      }).then(r => r.json())
      if (d.success) { say(`✅ 导入 ${d.created_count} 个料号(已存在跳过 ${d.skipped_count})`); await load() }
      else say(`❌ ${d.error}`)
    } finally { setImporting(false) }
  }

  useEffect(() => { setEmail(myEmail()); load(); loadReqs() }, [])
  useEffect(() => { if (tab === 'requests') loadReqs() }, [tab])

  function say(m: string) { setToast(m); setTimeout(() => setToast(''), 6000) }

  async function load() {
    setLoading(true)
    try {
      const d = await fetch('/api/erp/project/list').then(r => r.json())
      if (d.success) { setItems(d.items || []); setLimit(d.mp_order_limit || 100000) }
      else say(`❌ ${d.error}(product_project表建了吗?)`)
    } finally { setLoading(false) }
  }

  async function loadReqs() {
    setReqLoading(true)
    try {
      const d = await fetch(`/api/erp/project/requests?me=${encodeURIComponent(myEmail())}`).then(r => r.json())
      if (d.success) {
        setReqs(d.items || []); setCanReview(!!d.can_review)
        setApprovalNames(Array.from(new Set<string>((d.reviewers || []).map((reviewer: string) => d.reviewer_names?.[reviewer] || reviewer))))
        if (d.part_prefixes?.length) setPrefixes(d.part_prefixes)
        if (d.part_types?.length) setTypes(d.part_types)
      } else say(`❌ ${d.error}`)
    } finally { setReqLoading(false) }
  }

  async function openNew() {
    setNewOpen(true); setPick('')
    if (products.length === 0) {
      const d = await fetch('/api/erp/products').then(r => r.json())
      if (d.success) setProducts(d.products || [])
    }
  }

  async function createProject() {
    const p = products.find(x => x.record_id === pick)
    if (!p) { say('❌ 请选产品'); return }
    setCreating(true)
    try {
      const d = await fetch('/api/erp/project/create', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ product_name: p.name, part_no: p.part_no || '', owner: email }),
      }).then(r => r.json())
      if (d.success) { say(`✅ ${p.name} 已立项(立项研发)`); setNewOpen(false); await load() }
      else say(`❌ ${d.error}`)
    } finally { setCreating(false) }
  }

  async function advance() {
    if (!advTarget) return
    setAdvBusy(true)
    try {
      const d = await fetch(`/api/erp/project/${advTarget.id}/advance`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ by: email, note: advNote }),
      }).then(r => r.json())
      if (d.success) { say(`✅ ${advTarget.product_name} → ${d.stage}`); setAdvTarget(null); await load() }
      else say(`❌ ${d.error}`)
    } finally { setAdvBusy(false) }
  }

  function resetForm() {
    setFName(''); setFCustomer(''); setFOwner(''); setFReason('')
    setDocMode('auto'); setFDocUrl(''); setFFiles([])
  }

  async function submitReq() {
    if (!fName.trim()) { say('❌ 填一下拟用产品名'); return }
    if (!myEmail()) { say('❌ 请先登录'); return }
    setSubmitting(true)
    try {
      const fd = new FormData()
      fd.append('product_name', fName.trim())
      fd.append('part_prefix', fPrefix)
      fd.append('part_type', fType)
      fd.append('customer_part_no', fCustomer.trim())
      fd.append('owner', fOwner.trim())
      fd.append('reason', fReason.trim())
      fd.append('applicant', myEmail())
      fd.append('applicant_name', myName())
      fd.append('doc_mode', docMode)
      if (docMode === 'link') fd.append('doc_url', fDocUrl.trim())
      if (docMode === 'file') fFiles.forEach(f => fd.append('files', f))
      const d = await fetch('/api/erp/project/request', { method: 'POST', body: fd }).then(r => r.json())
      if (d.success) {
        say(approvalNames.length
          ? `✅ 立项申请 ${d.request?.req_no} 已提交,等${approvalNames.join('、')}审批`
          : `✅ 立项申请 ${d.request?.req_no} 已提交,请权限管理员配置立项审批人`)
        resetForm(); await loadReqs()
      } else say(`❌ ${d.error}`)
    } finally { setSubmitting(false) }
  }

  async function review(action: 'approve' | 'reject') {
    if (!rvTarget) return
    if (action === 'reject' && !rvNote.trim()) { say('❌ 驳回要写原因'); return }
    setRvBusy(true)
    try {
      const d = await fetch(`/api/erp/project/request/${rvTarget.id}/review`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          by: email, action, note: rvNote.trim(),
          part_no: action === 'approve' ? rvPartNo.trim() : '',
        }),
      }).then(r => r.json())
      if (d.success) {
        say(action === 'approve'
          ? `✅ 已批准,料号 ${d.part_no}${d.archive_error ? `（需求文档归档失败:${d.archive_error}）` : ''}`
          : '✅ 已驳回')
        setRvTarget(null); setRvPartNo(''); setRvNote(''); await loadReqs(); await load()
      } else say(`❌ ${d.error}`)
    } finally { setRvBusy(false) }
  }

  async function withdraw(r: Req) {
    if (!window.confirm(`撤回立项申请 ${r.req_no}?`)) return
    const d = await fetch(`/api/erp/project/request/${r.id}/withdraw`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ by: email }),
    }).then(x => x.json())
    if (d.success) { say('✅ 已撤回'); await loadReqs() } else say(`❌ ${d.error}`)
  }

  async function syncFeishu(r: Req) {
    const v = window.prompt(
      `料号 ${r.part_no} 在飞书料号管理里建的「产品名称」是什么？\n填了就按它对齐项目名(留空只做检查)。`,
      '')
    if (v === null) return
    const d = await fetch(`/api/erp/project/request/${r.id}/sync-feishu`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ by: email, feishu_product_name: v.trim() }),
    }).then(x => x.json())
    if (d.success) {
      say(d.product_name
        ? `✅ 已对齐到「${d.product_name}」`
        : (d.in_feishu ? '✅ 飞书已有该料号,名字一致' : `⚠️ ${d.hint}`))
      await loadReqs(); await load()
    } else say(`❌ ${d.error}`)
  }

  const pendingCount = reqs.filter(r => r.status === '待审').length

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-5xl mx-auto space-y-4">
        <div className="flex items-center gap-3">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
          <div className="flex-1">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2"><Rocket className="h-6 w-6 text-purple-600" />项目管理</h1>
            <p className="text-sm text-slate-500">
              料号生命周期:立项研发 →(DFMEA+承认书+PCB信赖+客户测试+整体信赖性+BOM)→ DVT →(试产报告+子件全承认+文档无缺)→ 量产 ·
              未量产料号单笔订单上限 ¥{limit.toLocaleString()}
            </p>
          </div>
          <Button onClick={importMaterials} size="sm" variant="outline" disabled={importing}
            className={`gap-1 ${canReview ? '' : 'hidden'}`}>
            {importing ? <Loader2 className="h-4 w-4 animate-spin" /> : null}从料号管理导入
          </Button>
          <Button onClick={openNew} size="sm" className={`bg-purple-600 hover:bg-purple-700 gap-1 ${canReview ? '' : 'hidden'}`}>
            <Plus className="h-4 w-4" />直接立项(已有料号)
          </Button>
        </div>

        {toast && <div className="p-3 bg-slate-800 text-white rounded-md text-sm">{toast}</div>}

        <div className="flex items-center gap-2 border-b border-slate-200">
          {([['projects', `项目(${items.length})`], ['requests', `立项申请${pendingCount ? `(${pendingCount} 待审)` : ''}`]] as const).map(([k, label]) => (
            <button key={k} onClick={() => setTab(k)}
              className={`px-3 py-1.5 text-sm -mb-px border-b-2 ${tab === k ? 'border-purple-600 text-purple-700 font-medium' : 'border-transparent text-slate-500 hover:text-slate-700'}`}>
              {label}
            </button>
          ))}
        </div>

        {tab === 'projects' && (loading ? <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
          : items.length === 0 ? <div className="text-center py-16 text-slate-400 text-sm">还没有项目。新料号请到「立项申请」提交需求,立项审批人批准后自动建档。<br />未立项的存量料号(如22kw)默认视为量产,不受订单闸门限制。</div>
          : (
            <div className="space-y-3">
              {items.map(p => {
                const hist = openHist.has(p.id)
                return (
                  <div key={p.id}
                    onClick={() => router.push(`/erp/project/${p.id}`)}
                    className="bg-white rounded-xl shadow-sm p-4 cursor-pointer hover:shadow-md hover:ring-1 hover:ring-teal-200 transition">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-lg font-semibold text-slate-900">{p.product_name}</span>
                      {p.part_no && <span className="font-mono text-xs text-slate-400">{p.part_no}</span>}
                      <button title="客户料号(点击修改)"
                        onClick={async (e) => {
                          e.stopPropagation()
                          const v = window.prompt(`${p.product_name} 的客户料号:`, p.customer_part_no || '')
                          if (v === null) return
                          const d = await fetch(`/api/erp/project/${p.id}/update`, {
                            method: 'POST', headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ by: email, customer_part_no: v.trim() }),
                          }).then(x => x.json())
                          if (d.success) { say('✅ 客户料号已保存'); await load() } else say(`❌ ${d.error}`)
                        }}
                        className={`font-mono text-xs px-1.5 py-0.5 rounded ${p.customer_part_no ? 'bg-sky-50 text-sky-700' : 'text-slate-300 hover:text-sky-600'}`}>
                        {p.customer_part_no ? `客户料号 ${p.customer_part_no}` : '+客户料号'}
                      </button>
                      <Badge className={`text-[11px] ${STAGE_CLS[p.stage] || ''}`}>{p.stage}</Badge>
                      <span className="text-[11px] text-slate-400">负责人 {p.owner || '—'}</span>
                      <div className="ml-auto flex gap-1.5 text-[11px]">
                        <Link href={`/erp/project/${p.id}`} onClick={e => e.stopPropagation()}
                          className="px-2 py-1 rounded bg-teal-600 text-white hover:bg-teal-700 font-medium">项目枢纽</Link>
                        <Link href="/erp/tech-docs" onClick={e => e.stopPropagation()}
                          className="px-2 py-1 rounded border border-teal-200 text-teal-700 hover:bg-teal-50">技术文档</Link>
                        <Link href="/erp/bom-binding" onClick={e => e.stopPropagation()}
                          className="px-2 py-1 rounded border border-violet-200 text-violet-700 hover:bg-violet-50">BOM绑定</Link>
                        <Link href="/erp/product-overview" onClick={e => e.stopPropagation()}
                          className="px-2 py-1 rounded border border-indigo-200 text-indigo-700 hover:bg-indigo-50">产品统筹</Link>
                      </div>
                    </div>

                    {p.next && (
                      <div className="mt-3 border rounded-lg p-2.5 bg-slate-50/60">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="text-xs font-medium text-slate-600">转 {p.next.to} 门禁:</span>
                          {p.next.gate.items.map(g => <GateChip key={g.name} g={g} />)}
                          <Button size="sm" disabled={!p.next.gate.ok}
                            onClick={(e) => { e.stopPropagation(); setAdvTarget(p); setAdvNote('') }}
                            className={`ml-auto h-7 text-xs ${p.next.gate.ok ? 'bg-purple-600 hover:bg-purple-700' : ''}`}>
                            转{p.next.to}
                          </Button>
                        </div>
                        {p.next.gate.items.filter(g => !g.ok && g.hint).map(g => (
                          <div key={g.name} className="text-[11px] text-red-500 mt-1">✗ {g.name}: {g.hint}</div>
                        ))}
                      </div>
                    )}

                    <button onClick={(e) => { e.stopPropagation(); setOpenHist(prev => { const n = new Set(prev); n.has(p.id) ? n.delete(p.id) : n.add(p.id); return n }) }}
                      className="mt-2 text-[11px] text-slate-400 inline-flex items-center gap-0.5">
                      {hist ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
                      阶段历史({(p.stage_history || []).length})
                    </button>
                    {hist && (
                      <div className="ml-4 mt-1 space-y-0.5">
                        {(p.stage_history || []).map((h, i) => (
                          <div key={i} className="text-[11px] text-slate-500">
                            {fmtT(h.at)} · {h.from ? `${h.from} → ` : ''}<b>{h.to}</b> · {h.by}{h.note && ` · ${h.note}`}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          ))}

        {tab === 'requests' && (
          <div className="grid gap-4 lg:grid-cols-[minmax(0,380px)_minmax(0,1fr)] items-start">
            <div className="bg-white rounded-xl shadow-sm p-4 space-y-2.5">
              <div className="font-medium text-slate-800 flex items-center gap-1.5">
                <Plus className="h-4 w-4 text-purple-600" />提交立项申请
              </div>
              <div>
                <Label className="text-xs">拟用产品名 *</Label>
                <Input list="erp-product-names" value={fName} onChange={e => setFName(e.target.value)}
                  placeholder="例如 某客户67kw变压器" className="h-9 text-sm" />
                <datalist id="erp-product-names">
                  {products.map(p => <option key={p.record_id} value={p.name} />)}
                </datalist>
                <p className="text-[11px] text-slate-400 mt-1">
                  名字要和以后飞书料号管理里建档的一字不差 —— 订单闸门按产品名和料号两头认,
                  差一个字就只能靠料号兜底了。
                </p>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <Label className="text-xs">料号前缀 *</Label>
                  <select value={fPrefix} onChange={e => setFPrefix(e.target.value)}
                    className="w-full h-9 border rounded-md px-2 text-sm bg-white">
                    {prefixes.map(x => <option key={x} value={x}>{x}</option>)}
                  </select>
                </div>
                <div>
                  <Label className="text-xs">类型 *</Label>
                  <select value={fType} onChange={e => setFType(e.target.value)}
                    className="w-full h-9 border rounded-md px-2 text-sm bg-white">
                    {types.map(t => <option key={t.code} value={t.code}>{t.code}（{t.label}）</option>)}
                  </select>
                </div>
              </div>
              <p className="text-[11px] text-slate-400 -mt-1">
                系统补年份+当年流水,版本 A,例如 {fPrefix}-{fType}26XXXXA;批准时审批人可改。
              </p>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <Label className="text-xs">客户料号</Label>
                  <Input value={fCustomer} onChange={e => setFCustomer(e.target.value)} className="h-9 text-sm" />
                </div>
                <div>
                  <Label className="text-xs">拟定负责人</Label>
                  <Input value={fOwner} onChange={e => setFOwner(e.target.value)} className="h-9 text-sm" />
                </div>
              </div>
              <div>
                <Label className="text-xs">需求说明</Label>
                <textarea value={fReason} onChange={e => setFReason(e.target.value)} rows={3}
                  placeholder="客户/场景、功率与规格目标、期望节点"
                  className="w-full border rounded-md px-2 py-1.5 text-sm" />
              </div>
              <div>
                <Label className="text-xs">需求文档 *</Label>
                <div className="flex gap-1.5 mt-1">
                  {([['auto', '系统建飞书文档'], ['link', '贴飞书链接'], ['file', '传文件']] as const).map(([k, label]) => (
                    <button key={k} onClick={() => setDocMode(k)}
                      className={`px-2 py-1 rounded text-[11px] border ${docMode === k ? 'bg-purple-600 text-white border-purple-600' : 'bg-white text-slate-600 border-slate-200'}`}>
                      {label}
                    </button>
                  ))}
                </div>
                {docMode === 'auto' && (
                  <p className="text-[11px] text-slate-400 mt-1">
                    按模板生成一份飞书文档(全公司可编辑),里面留了电气规格/结构约束等空位给研发补。
                  </p>
                )}
                {docMode === 'link' && (
                  <Input value={fDocUrl} onChange={e => setFDocUrl(e.target.value)}
                    placeholder={feishuDocExample('docx')} className="h-9 text-sm mt-1" />
                )}
                {docMode === 'file' && (
                  <input type="file" multiple onChange={e => setFFiles(Array.from(e.target.files || []))}
                    className="mt-1 block w-full text-xs text-slate-600" />
                )}
              </div>
              <Button onClick={submitReq} disabled={submitting}
                className="w-full bg-purple-600 hover:bg-purple-700">
                {submitting ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : null}提交申请
              </Button>
              <p className="text-[11px] text-slate-400">提交后飞书通知立项审批人;批准/驳回后通知你。</p>
            </div>

            <div className="space-y-2.5">
              <div className="text-xs text-slate-600 bg-white border border-slate-200 rounded-lg px-3 py-2">
                <div>审批人：{reqLoading ? '读取中' : approvalNames.join('、') || '未配置（仅权限管理员可审批）'}</div>
                {!reqLoading && <div className="mt-1 text-slate-400">{canReview ? '显示全部立项申请，可审批待审申请。' : '显示我提交的立项申请。'}</div>}
              </div>
              {canReview && pendingCount > 0 && (
                <div className="text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
                  有 {pendingCount} 张待审申请等你决定。
                </div>
              )}
              {reqLoading ? <div className="text-center py-10 text-slate-400"><Loader2 className="h-5 w-5 animate-spin mx-auto" /></div>
                : reqs.length === 0 ? <div className="text-center py-10 text-slate-400 text-sm">还没有立项申请。</div>
                : reqs.map(r => (
                  <div key={r.id} className="bg-white rounded-xl shadow-sm p-3.5">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="font-semibold text-slate-900">{r.product_name}</span>
                      <span className="font-mono text-[11px] text-slate-400">{r.req_no}</span>
                      {r.part_no && <span className="font-mono text-xs text-slate-500">{r.part_no}</span>}
                      <Badge className={`text-[11px] ${REQ_CLS[r.status] || ''}`}>{r.status}</Badge>
                      <span className="text-[11px] text-slate-400 ml-auto">{fmtT(r.created_at)}</span>
                    </div>
                    <div className="mt-1.5 text-xs text-slate-600 space-y-0.5">
                      <div>
                        申请人 {r.applicant_name || r.applicant}
                        {r.customer_part_no && ` · 客户料号 ${r.customer_part_no}`}
                        {r.owner && ` · 负责人 ${r.owner}`}
                        {` · 拟用 ${r.part_prefix}-${r.part_type}`}
                      </div>
                      {r.reason && <div className="text-slate-500">{r.reason}</div>}
                      {(r.req_doc_url || (r.req_files || []).length > 0) && (
                        <div className="flex items-center gap-1 flex-wrap">
                          <FileText className="h-3 w-3 text-slate-400" />
                          {r.req_doc_url && (
                            <a href={r.req_doc_url} target="_blank" rel="noreferrer"
                              className="text-teal-700 underline decoration-dotted">需求文档</a>
                          )}
                          {(r.req_files || []).map((f, i) => (
                            <a key={i} href={f.url} target="_blank" rel="noreferrer"
                              className="text-teal-700 underline decoration-dotted">{f.name}</a>
                          ))}
                        </div>
                      )}
                      {r.reviewer && <div className="text-slate-400">审批 {r.reviewer} · {fmtT(r.reviewed_at)}</div>}
                      {r.review_note && <div className="text-slate-500">备注:{r.review_note}</div>}
                    </div>
                    <div className="mt-2 flex gap-1.5 text-[11px]">
                      {canReview && r.status === '待审' && (
                        <>
                          <button onClick={() => { setRvTarget(r); setRvPartNo(''); setRvNote('') }}
                            className="px-2 py-1 rounded bg-emerald-600 text-white hover:bg-emerald-700">批准</button>
                          <button onClick={() => { setRvTarget(r); setRvPartNo(''); setRvNote('') }}
                            className="px-2 py-1 rounded border border-red-200 text-red-600 hover:bg-red-50">驳回</button>
                        </>
                      )}
                      {r.status === '待审' && r.applicant?.toLowerCase() === email.toLowerCase() && !canReview && (
                        <button onClick={() => withdraw(r)}
                          className="px-2 py-1 rounded border border-slate-200 text-slate-500 hover:bg-slate-50">撤回</button>
                      )}
                      {r.status === '已批准' && r.project_id && (
                        <>
                          <Link href={`/erp/project/${r.project_id}`}
                            className="px-2 py-1 rounded bg-teal-600 text-white hover:bg-teal-700">项目枢纽</Link>
                          {canReview && (
                            <button onClick={() => syncFeishu(r)} title="料号只进了 ERP,飞书建好产品记录后点这里对齐名字"
                              className="px-2 py-1 rounded border border-sky-200 text-sky-700 hover:bg-sky-50">同步到料号管理</button>
                          )}
                        </>
                      )}
                    </div>
                    {r.status === '已批准' && r.review_note?.includes('归档失败') && (
                      <div className="text-[11px] text-red-500 mt-1">⚠️ 需求文档归档失败,请到技术文档中心手工补一份。</div>
                    )}
                  </div>
                ))}
            </div>
          </div>
        )}
      </div>

      <Dialog open={newOpen} onOpenChange={setNewOpen}>
        <DialogContent className="max-w-md">
          <DialogHeader><DialogTitle>直接立项(已有料号)</DialogTitle></DialogHeader>
          <div className="space-y-2 text-sm">
            <Label className="text-xs">选择产品(来自飞书产品建档)</Label>
            <select value={pick} onChange={e => setPick(e.target.value)} className="w-full h-9 border rounded-md px-2 text-sm bg-white">
              <option value="">— 选择 —</option>
              {products.map(p => <option key={p.record_id} value={p.record_id}>{p.name}{p.part_no ? `（${p.part_no}）` : ''}</option>)}
            </select>
            <p className="text-xs text-slate-400">
              这是给已有料号补建项目用的。新料号请走「立项申请」由立项审批人审批。
              立项后进入「立项研发」;负责人={email || '(请先登录)'}。
            </p>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setNewOpen(false)}>取消</Button>
            <Button onClick={createProject} disabled={creating} className="bg-purple-600 hover:bg-purple-700">
              {creating ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : null}立项
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={!!rvTarget} onOpenChange={o => !o && setRvTarget(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader><DialogTitle>审批 {rvTarget?.product_name}</DialogTitle></DialogHeader>
          <div className="space-y-2 text-sm">
            <div className="text-xs text-slate-500">
              {rvTarget?.req_no} · 申请人 {rvTarget?.applicant_name || rvTarget?.applicant}
              {rvTarget?.req_doc_url && (
                <> · <a href={rvTarget.req_doc_url} target="_blank" rel="noreferrer"
                  className="text-teal-700 underline decoration-dotted">看需求文档</a></>
              )}
            </div>
            <div className="space-y-1">
              <Label className="text-xs">料号(留空 = 系统按前缀类型自动发号)</Label>
              <Input value={rvPartNo} onChange={e => setRvPartNo(e.target.value)}
                placeholder={`例如 ${rvTarget?.part_prefix}-${rvTarget?.part_type}26XXXXA`} className="h-9 text-sm font-mono" />
            </div>
            <div className="space-y-1">
              <Label className="text-xs">备注(驳回必填)</Label>
              <Input value={rvNote} onChange={e => setRvNote(e.target.value)} className="h-9 text-sm" />
            </div>
            <p className="text-[11px] text-slate-400">
              批准会:发料号 → 建项目(立项研发)→ 把需求文档归档进技术文档中心 → 飞书通知申请人。
              料号只进 ERP,还要去飞书料号管理建产品记录才能下单。
            </p>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRvTarget(null)}>取消</Button>
            <Button onClick={() => review('reject')} disabled={rvBusy} variant="outline"
              className="border-red-200 text-red-600 hover:bg-red-50">驳回</Button>
            <Button onClick={() => review('approve')} disabled={rvBusy} className="bg-emerald-600 hover:bg-emerald-700">
              {rvBusy ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : null}批准并建档
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={!!advTarget} onOpenChange={o => !o && setAdvTarget(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader><DialogTitle>转 {advTarget?.next?.to} · {advTarget?.product_name}</DialogTitle></DialogHeader>
          <div className="space-y-2 text-sm">
            <p className="text-xs text-slate-500">门禁已全部达成。操作人 <b>{email}</b> 将记入阶段历史(不可删)。</p>
            <div className="space-y-1"><Label className="text-xs">备注(选填)</Label>
              <Input value={advNote} onChange={e => setAdvNote(e.target.value)} placeholder="如: DVT样机3台已交客户" /></div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setAdvTarget(null)}>取消</Button>
            <Button onClick={advance} disabled={advBusy} className="bg-purple-600 hover:bg-purple-700">
              {advBusy ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : null}确认转阶段
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
