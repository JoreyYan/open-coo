'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { Label } from '@/components/ui/label'
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { ArrowLeft, Loader2, AlertTriangle, FileText, ExternalLink, Plus } from 'lucide-react'
import { feishuDocExample } from '@/lib/site'

interface Issue {
  id: string; issue_no: string; source: string
  asn_no: string; po_no: string; supplier_name: string
  material: string; material_code: string
  product_code?: string | null   // 成品料号 = 项目标识(后端能从ZB经BOM反查)
  severity: string; description: string; qty_involved: number
  status: string; handler: string; resolution: string
  doc_url?: string | null
  files?: { title: string; file_url: string; uploaded_by?: string; at?: string }[]
  created_at: string; closed_at: string | null
  opened_by?: string | null; opened_by_name?: string | null
  closed_by?: string | null; closed_by_name?: string | null
}

// 邮箱只显示 @ 前面那段,一行放得下;鼠标悬停看全名
const who = (email?: string | null, name?: string | null) => {
  const s = (name || email || '').trim()
  return s.includes('@') ? s.split('@')[0] : s
}

function myEmail(): string {
  try { return JSON.parse(localStorage.getItem('auth_user') || '{}').email || '' } catch { return '' }
}

const SEV_CLS: Record<string, string> = {
  '允收但产品有瑕疵': 'bg-amber-100 text-amber-700',
  '部分不合格': 'bg-orange-100 text-orange-700',
  '不合格': 'bg-red-100 text-red-600',
  '过程异常': 'bg-violet-100 text-violet-700',
}
const ST_CLS: Record<string, string> = {
  '开启': 'bg-red-100 text-red-600', '处理中': 'bg-amber-100 text-amber-700', '关闭': 'bg-slate-100 text-slate-500',
}
// 异常环节(发现阶段)——与严重度是两个维度
const STAGE_CLS: Record<string, string> = {
  '原材料发现异常': 'bg-blue-100 text-blue-700',
  '制程过程发生异常': 'bg-violet-100 text-violet-700',
  '成品检验发现异常': 'bg-cyan-100 text-cyan-700',
  '客户端客诉异常': 'bg-rose-100 text-rose-700',
}
function fmtD(ts?: string | null) { return ts ? String(ts).slice(0, 16).replace('T', ' ') : '' }

export default function QualityIssuesPage() {
  const [rows, setRows] = useState<Issue[]>([])
  const [loading, setLoading] = useState(true)
  const [filter, setFilter] = useState('开启')
  const [toast, setToast] = useState('')
  const [busy, setBusy] = useState('')
  // 新增品质议题(过程问题,非IQC)
  const [creating, setCreating] = useState(false)
  const [cDesc, setCDesc] = useState('')
  const [cSev, setCSev] = useState('部分不合格')
  const [cStage, setCStage] = useState('制程过程发生异常')
  const [cOrder, setCOrder] = useState('')
  const [cZb, setCZb] = useState('')
  const [cMat, setCMat] = useState('')
  const [cProdCode, setCProdCode] = useState('')   // 关联产品(成品料号)
  const [cSup, setCSup] = useState('')
  const [cQty, setCQty] = useState('')
  const [cDoc, setCDoc] = useState('')
  const [cBusy, setCBusy] = useState(false)
  // 选择器数据(打开弹窗时拉一次):订单(客户单+采购单)/ZB子件/产品料号/供应商
  const [optsLoaded, setOptsLoaded] = useState(false)
  const [orderOpts, setOrderOpts] = useState<{ no: string; label: string }[]>([])
  const [zbOpts, setZbOpts] = useState<{ code: string; name: string; maker: string }[]>([])
  const [prodOpts, setProdOpts] = useState<{ part_no: string; name: string }[]>([])
  const [supOpts, setSupOpts] = useState<string[]>([])
  useEffect(() => {
    if (!creating || optsLoaded) return
    setOptsLoaded(true)
    fetch('/api/erp/orders/list').then(r => r.json()).then(d => {
      const cust = (d.orders || []).map((o: { order_no: string; customer: string; product: string }) =>
        ({ no: o.order_no, label: `${o.customer || ''} ${o.product || ''}`.trim() }))
      setOrderOpts(prev => [...cust, ...prev])
    }).catch(() => {})
    fetch('/api/erp/inbound/purchase-orders').then(r => r.json()).then(d => {
      // 入库采购单列表按物料分行了(一单多物料多行),这里只要单号,按单号去重
      const seen = new Set<string>()
      const pos = (d.orders || [])
        .filter((o: { order_no: string }) => !seen.has(o.order_no) && !!seen.add(o.order_no))
        .map((o: { order_no: string; supplier: string; material: string }) =>
          ({ no: o.order_no, label: `${o.supplier || ''} ${o.material || ''}`.trim() }))
      setOrderOpts(prev => [...prev, ...pos])
    }).catch(() => {})
    fetch('/api/erp/subitems').then(r => r.json())
      .then(d => { if (d.success) setZbOpts(d.items || []) }).catch(() => {})
    fetch('/api/erp/products').then(r => r.json())
      .then(d => { if (d.success) setProdOpts((d.products || []).map((p: { name: string; part_no?: string }) => ({ name: p.name, part_no: p.part_no || '' }))) }).catch(() => {})
    fetch('/api/erp/procurement/suppliers').then(r => r.json())
      .then(d => { if (d.success) setSupOpts((d.items || []).map((s: { name: string }) => s.name)) }).catch(() => {})
  }, [creating, optsLoaded])

  async function createIssue() {
    if (!cDesc.trim()) { say('❌ 请填问题简述'); return }
    setCBusy(true)
    try {
      let by = ''
      try { by = JSON.parse(localStorage.getItem('auth_user') || '{}').email || '' } catch {}
      const d = await fetch('/api/erp/quality-issues/create', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          description: cDesc, severity: cSev, source: cStage, order_no: cOrder, material_code: cZb,
          material: cMat, product_code: cProdCode, supplier_name: cSup, qty_involved: cQty, doc_url: cDoc, by,
        }),
      }).then(r => r.json())
      if (d.success) {
        say(`✅ 已开品质议题 ${d.issue_no}`)
        setCreating(false)
        setCDesc(''); setCOrder(''); setCZb(''); setCMat(''); setCSup(''); setCQty(''); setCDoc(''); setCProdCode('')
        await load()
      } else say(`❌ ${d.error}`)
    } finally { setCBusy(false) }
  }

  function say(m: string) { setToast(m); setTimeout(() => setToast(''), 5000) }
  async function load() {
    setLoading(true)
    try {
      const d = await fetch('/api/erp/quality-issues').then(r => r.json())
      if (d.success) setRows(d.items || [])
    } finally { setLoading(false) }
  }
  useEffect(() => { load() }, [])

  async function update(id: string, patch: Record<string, string>) {
    setBusy(id)
    try {
      const d = await fetch(`/api/erp/quality-issues/${id}/update`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      }).then(r => r.json())
      if (d.success) { await load() } else say(`❌ ${d.error}`)
    } finally { setBusy('') }
  }

  const shown = filter === '全部' ? rows : rows.filter(r => r.status === filter)

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-5xl mx-auto space-y-4">
        <div className="flex items-center gap-3">
          <Link href="/erp/iqc"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />IQC</Button></Link>
          <div className="flex-1">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2"><AlertTriangle className="h-6 w-6 text-red-600" />品质异常单</h1>
            <p className="text-sm text-slate-500">IQC非完全合格自动生成 + 过程问题手工新增 · 一条一个问题 · 具体处理沉淀飞书文档</p>
          </div>
          <Button size="sm" className="bg-red-600 hover:bg-red-700 gap-1" onClick={() => setCreating(true)}>
            <Plus className="h-4 w-4" />新增品质议题
          </Button>
        </div>

        <div className="flex gap-1.5">
          {['开启', '处理中', '关闭', '全部'].map(s => (
            <button key={s} onClick={() => setFilter(s)}
              className={`text-xs px-3 py-1.5 rounded-full border ${filter === s ? 'bg-red-600 text-white border-red-600' : 'bg-white text-slate-600 border-slate-200'}`}>
              {s}{s !== '全部' && ` ${rows.filter(r => r.status === s).length}`}
            </button>
          ))}
        </div>

        {toast && <div className="p-3 bg-slate-800 text-white rounded-md text-sm">{toast}</div>}

        {loading ? <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
          : shown.length === 0 ? <div className="text-center py-16 text-slate-400 text-sm">没有{filter}的品质异常</div>
          : (
            <div className="space-y-2">
              {shown.map(r => (
                <div key={r.id} className="bg-white rounded-lg shadow-sm p-3">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="font-mono text-sm font-bold text-red-700">{r.issue_no}</span>
                    {STAGE_CLS[r.source] && <Badge className={`text-[10px] ${STAGE_CLS[r.source]}`}>{r.source.replace('发现异常', '').replace('发生异常', '').replace('异常', '')}</Badge>}
                    <Badge className={`text-[10px] ${SEV_CLS[r.severity] || ''}`}>{r.severity}</Badge>
                    <Badge className={`text-[10px] ${ST_CLS[r.status] || ''}`}>{r.status}</Badge>
                    <span className="font-medium text-slate-800">{r.material}</span>
                    {r.material_code && <span className="font-mono text-xs text-slate-400">{r.material_code}</span>}
                    {r.product_code && (
                      <span className="font-mono text-[10px] px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-600"
                        title="关联产品(项目)">{r.product_code}</span>
                    )}
                    <span className="text-xs text-slate-500">涉及 {r.qty_involved ?? '-'} pcs</span>
                    <span className="text-[11px] text-slate-400 ml-auto">{[r.source !== 'IQC' ? r.source : '', r.supplier_name, r.po_no, r.asn_no, fmtD(r.created_at)].filter(Boolean).join(' · ')}</span>
                  </div>
                  <div className="text-xs text-slate-600 mt-1">{r.description}</div>
                  {/* 开单人 / 闭单人:议题从谁手上开出来、最后谁拍板关的,都要看得见 */}
                  <div className="flex items-center gap-3 mt-1.5 text-[11px]">
                    <span className="text-slate-400">开单</span>
                    {r.opened_by || r.opened_by_name ? (
                      <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-600"
                        title={r.opened_by || r.opened_by_name || ''}>{who(r.opened_by, r.opened_by_name)}</span>
                    ) : <span className="text-slate-300">未记录</span>}
                    <span className="text-slate-400">闭单</span>
                    {r.closed_by || r.closed_by_name ? (
                      <span className="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700"
                        title={r.closed_by || r.closed_by_name || ''}>{who(r.closed_by, r.closed_by_name)}</span>
                    ) : r.status === '关闭'
                      ? <span className="text-slate-300">未记录</span>
                      : <span className="text-slate-300">—</span>}
                    {r.closed_at && <span className="text-slate-400">{fmtD(r.closed_at)}</span>}
                  </div>
                  {/* 处理文档:具体分析/纠正措施沉淀在飞书文档,这里挂链接 */}
                  <div className="flex items-center gap-2 mt-2">
                    <span className="text-[11px] text-slate-500 shrink-0">处理文档</span>
                    {r.doc_url ? (
                      <>
                        <a href={r.doc_url} target="_blank" rel="noopener noreferrer"
                          className="text-xs text-indigo-600 hover:underline inline-flex items-center gap-1">
                          <FileText className="h-3.5 w-3.5" />打开处理文档<ExternalLink className="h-3 w-3" />
                        </a>
                        {r.status !== '关闭' && (
                          <button className="text-[11px] text-slate-400 hover:text-slate-600"
                            onClick={() => { const u = window.prompt('修改处理文档链接(飞书):', r.doc_url || ''); if (u !== null) update(r.id, { doc_url: u }) }}>改</button>
                        )}
                      </>
                    ) : r.status !== '关闭' ? (
                      <Input placeholder="贴飞书文档链接(问题分析/纠正措施写在文档里),失焦保存…"
                        onBlur={e => { const v = e.target.value.trim(); if (v) update(r.id, { doc_url: v, status: r.status === '开启' ? '处理中' : r.status }) }}
                        className="h-7 text-xs flex-1" />
                    ) : <span className="text-[11px] text-slate-300">无</span>}
                  </div>
                  {/* 附件:供应商8D报告/检测报告等文件直接上传 */}
                  <div className="flex items-center gap-2 mt-2 flex-wrap">
                    <span className="text-[11px] text-slate-500 shrink-0">附件</span>
                    {(r.files || []).map((f, fi) => (
                      <span key={fi} className="text-[11px] px-1.5 py-0.5 rounded bg-indigo-50 inline-flex items-center gap-1">
                        <a href={f.file_url} target="_blank" rel="noopener noreferrer"
                          className="text-indigo-700 hover:underline inline-flex items-center gap-0.5" title={f.title}>
                          <FileText className="h-3 w-3" />{(f.title || '').slice(0, 24)}
                        </a>
                        {r.status !== '关闭' && (
                          <button onClick={async () => {
                            if (!window.confirm(`删除「${f.title}」?`)) return
                            const d = await fetch(`/api/erp/quality-issues/${r.id}/remove-file`, {
                              method: 'POST', headers: { 'Content-Type': 'application/json' },
                              body: JSON.stringify({ file_url: f.file_url }),
                            }).then(x => x.json())
                            if (d.success) load()
                          }} className="text-slate-400 hover:text-red-500">×</button>
                        )}
                      </span>
                    ))}
                    {r.status !== '关闭' && (
                      <label className="text-[11px] text-indigo-600 hover:underline cursor-pointer">
                        + 传文件
                        <input type="file" multiple className="hidden"
                          onChange={async e => {
                            const picked = Array.from(e.target.files || [])
                            if (!picked.length) return
                            const fd = new FormData()
                            for (const f of picked) fd.append('file', f)
                            fd.append('by', myEmail())
                            const d = await fetch(`/api/erp/quality-issues/${r.id}/upload-file`, {
                              method: 'POST', body: fd,
                            }).then(x => x.json())
                            e.target.value = ''
                            if (d.success) load()
                            else alert(`上传失败: ${d.error}`)
                          }} />
                      </label>
                    )}
                  </div>
                  <div className="flex items-center gap-2 mt-2">
                    <Input defaultValue={r.resolution || ''} placeholder="处理结果简述(一句话,详情在处理文档)…"
                      onBlur={e => { if (e.target.value !== (r.resolution || '')) update(r.id, { resolution: e.target.value }) }}
                      className="h-7 text-xs flex-1" readOnly={r.status === '关闭'} />
                    {r.status !== '处理中' && r.status !== '关闭' && (
                      <Button size="sm" variant="outline" className="h-7 text-xs" disabled={busy === r.id}
                        onClick={() => update(r.id, { status: '处理中' })}>开始处理</Button>
                    )}
                    {r.status !== '关闭' && (
                      <Button size="sm" className="h-7 text-xs bg-slate-700 hover:bg-slate-600" disabled={busy === r.id}
                        onClick={() => update(r.id, { status: '关闭' })}>关闭</Button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
      </div>

      {/* 新增品质议题(过程问题) */}
      <Dialog open={creating} onOpenChange={o => !o && setCreating(false)}>
        <DialogContent className="max-w-lg">
          <DialogHeader><DialogTitle>新增品质议题</DialogTitle></DialogHeader>
          <div className="space-y-3 text-sm">
            <div className="space-y-1"><Label className="text-xs">问题简述 *（一句话,详情写飞书文档贴下面）</Label>
              <Input value={cDesc} onChange={e => setCDesc(e.target.value)} placeholder="如: 产线装配时发现磁芯粘接脱落" /></div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1"><Label className="text-xs">异常环节（在哪发现的）</Label>
                <select value={cStage} onChange={e => setCStage(e.target.value)} className="w-full h-9 border rounded-md px-2 text-sm bg-white">
                  {['原材料发现异常', '制程过程发生异常', '成品检验发现异常', '客户端客诉异常'].map(x => <option key={x}>{x}</option>)}
                </select></div>
              <div className="space-y-1"><Label className="text-xs">严重程度</Label>
                <select value={cSev} onChange={e => setCSev(e.target.value)} className="w-full h-9 border rounded-md px-2 text-sm bg-white">
                  {['允收但产品有瑕疵', '部分不合格', '不合格'].map(x => <option key={x}>{x}</option>)}
                </select></div>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1"><Label className="text-xs">涉及数量(选填)</Label>
                <Input type="number" value={cQty} onChange={e => setCQty(e.target.value)} className="h-9" /></div>
              <div />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1"><Label className="text-xs">挂订单号(选填,可输可选)</Label>
                <Input value={cOrder} onChange={e => setCOrder(e.target.value)} list="qi-orders" placeholder="输入搜索订单/采购单…" className="h-9" />
                <datalist id="qi-orders">
                  {orderOpts.map((o, i) => <option key={`${o.no}-${i}`} value={o.no}>{o.label}</option>)}
                </datalist></div>
              <div className="space-y-1"><Label className="text-xs">挂ZB物料编码(选填,可输可选)</Label>
                <Input value={cZb} onChange={e => {
                  const v = e.target.value; setCZb(v)
                  const hit = zbOpts.find(z => z.code === v)
                  if (hit && !cMat) setCMat(hit.name)
                }} list="qi-zbs" placeholder="输入ZB或名称搜索…" className="h-9" />
                <datalist id="qi-zbs">
                  {zbOpts.map(z => <option key={z.code} value={z.code}>{z.name}{z.maker ? ` · ${z.maker}` : ''}</option>)}
                </datalist></div>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1"><Label className="text-xs">挂料号/品名(选填,可输可选)</Label>
                <Input value={cMat} onChange={e => setCMat(e.target.value)} list="qi-prods" placeholder="输入料号或品名搜索…" className="h-9" />
                <datalist id="qi-prods">
                  {prodOpts.map((p, i) => <option key={`${p.part_no}-${i}`} value={p.part_no || p.name}>{p.name}</option>)}
                </datalist></div>
              <div className="space-y-1"><Label className="text-xs">供应商(选填,可输可选)</Label>
                <Input value={cSup} onChange={e => setCSup(e.target.value)} list="qi-sups" placeholder="输入搜索供应商…" className="h-9" />
                <datalist id="qi-sups">
                  {supOpts.map(s => <option key={s} value={s} />)}
                </datalist></div>
            </div>
            <div className="space-y-1"><Label className="text-xs">关联产品/项目(选填,可输可选 · 成品料号)</Label>
              <Input value={cProdCode} onChange={e => setCProdCode(e.target.value)} list="qi-projects"
                placeholder="如 ZZ-H2500011;留空则由系统按ZB经BOM反查" className="h-9" />
              <datalist id="qi-projects">
                {prodOpts.filter(p => p.part_no).map((p, i) => <option key={`${p.part_no}-pj-${i}`} value={p.part_no}>{p.name}</option>)}
              </datalist></div>
            <div className="space-y-1"><Label className="text-xs">处理文档链接(飞书,可后补)</Label>
              <Input value={cDoc} onChange={e => setCDoc(e.target.value)} placeholder={feishuDocExample('docx')} className="h-9" /></div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setCreating(false)}>取消</Button>
            <Button onClick={createIssue} disabled={cBusy} className="bg-red-600 hover:bg-red-700">
              {cBusy ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : null}开单
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
