'use client'

import { useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { ArrowLeft, Loader2, Search, FileText, Upload, ChevronDown, ChevronRight, ExternalLink } from 'lucide-react'

interface Product { record_id: string; name: string; form: string; customer: string; part_no: string }
interface Doc { id: string; owner_type: string; owner_key: string; doc_type: string; title: string; rev: string; file_url: string; link_url: string; status: string; report_date: string | null; uploaded_by: string; note?: string; created_at: string }
interface Req { type: string; state: 'ok' | 'expiring' | 'expired' | 'missing'; doc: Doc | null }
interface SubRow { zb_code: string; name: string; category: string; requirements: Req[]; docs: Doc[]; missing: number }
interface Overview { product_requirements: Req[]; product_docs: Doc[]; subitems: SubRow[] }
interface CompanyGroup { owner_key: string; doc_type: string; current: Doc | null; history: number }

const ST = {
  ok: { cls: 'bg-emerald-100 text-emerald-700', mark: '✓' },
  expiring: { cls: 'bg-amber-100 text-amber-700', mark: '将过期' },
  expired: { cls: 'bg-red-100 text-red-700', mark: '已过期' },
  missing: { cls: 'bg-red-50 text-red-500 border border-red-200', mark: '缺' },
}
function fmtD(ts?: string | null) {
  if (!ts) return ''
  return String(ts).slice(0, 10)
}

export default function TechDocsPage() {
  const [products, setProducts] = useState<Product[]>([])
  const [loading, setLoading] = useState(true)
  const [pq, setPq] = useState('')
  const [sel, setSel] = useState<Product | null>(null)
  const [ov, setOv] = useState<Overview | null>(null)
  const [ovLoading, setOvLoading] = useState(false)
  const [meta, setMeta] = useState<{ categories: string[]; doc_types_sub: string[]; doc_types_prod: string[]; doc_types_company?: string[] }>({ categories: [], doc_types_sub: [], doc_types_prod: [] })
  const [openZb, setOpenZb] = useState<Set<string>>(new Set())
  const [toast, setToast] = useState('')

  // 上传弹窗
  const [upOpen, setUpOpen] = useState(false)
  const [upOwnerType, setUpOwnerType] = useState<'product' | 'subitem' | 'company'>('product')
  const [companyDocs, setCompanyDocs] = useState<CompanyGroup[]>([])
  const [showCompany, setShowCompany] = useState(false)
  const [upOwnerKey, setUpOwnerKey] = useState('')
  const [upOwnerName, setUpOwnerName] = useState('')
  const [upType, setUpType] = useState('')
  const [upRev, setUpRev] = useState('')
  const [upBy, setUpBy] = useState('')
  const [upDate, setUpDate] = useState('')
  const [upLink, setUpLink] = useState('')
  const [upFile, setUpFile] = useState<File | null>(null)
  const [upSync, setUpSync] = useState(true)
  const [upNote, setUpNote] = useState('')
  const [upPrevRev, setUpPrevRev] = useState<string | null>(null)   // 现行有效版本(有=升级,变更内容必填)
  const [uploading, setUploading] = useState(false)

  useEffect(() => {
    try { setUpBy(JSON.parse(localStorage.getItem('auth_user') || '{}').email || '') } catch {}
    Promise.all([
      fetch('/api/erp/products?include_disabled=1').then(r => r.json()),   // 停用的产品资料照样能查
      fetch('/api/erp/techdocs/meta').then(r => r.json()),
      fetch('/api/erp/techdocs/company').then(r => r.json()).then(d => { if (d.success) setCompanyDocs(d.items || []) }).catch(() => {}),
    ]).then(([p, m]) => {
      if (p.success) setProducts(p.products || [])
      if (m.success) setMeta(m)
    }).finally(() => setLoading(false))
  }, [])

  async function loadOverview(p: Product) {
    setSel(p); setOvLoading(true); setOv(null)
    try {
      const d = await fetch(`/api/erp/techdocs/overview?product=${encodeURIComponent(p.name)}`).then(r => r.json())
      if (d.success) setOv(d)
      else setToast(`❌ ${d.error}(表建了吗?)`)
    } finally { setOvLoading(false) }
  }

  const filtered = useMemo(() => {
    const q = pq.trim().toLowerCase()
    return products.filter(p => !q || p.name.toLowerCase().includes(q) || (p.part_no || '').toLowerCase().includes(q))
  }, [products, pq])

  function note(m: string) { setToast(m); setTimeout(() => setToast(''), 6000) }

  function findPrevRev(ownerType: string, ownerKey: string, docType: string): string | null {
    const pool = ownerType === 'product' ? (ov?.product_docs || [])
      : (ov?.subitems.find(s => s.zb_code === ownerKey)?.docs || [])
    const hit = pool.find(d => d.doc_type === docType && d.status === '有效')
    return hit ? (hit.rev || '(无版本号)') : null
  }

  function openUpload(ownerType: 'product' | 'subitem' | 'company', ownerKey: string, ownerName: string, presetType?: string) {
    setUpOwnerType(ownerType); setUpOwnerKey(ownerKey); setUpOwnerName(ownerName)
    const t = presetType || (ownerType === 'product' ? '整体承认书' : '图纸')
    setUpType(t)
    setUpPrevRev(findPrevRev(ownerType, ownerKey, t))
    // 提交人取登录邮箱,不手输
    setUpRev(''); setUpDate(''); setUpLink(''); setUpFile(null); setUpSync(true); setUpNote('')
    setUpOpen(true)
  }

  async function submitUpload() {
    if (upOwnerType === 'company' && !upOwnerKey.trim()) { note('❌ 公司级文件必须填文件编号'); return }
    if (!upFile && !upLink.trim()) { note('❌ 请选择文件(承认书/图纸必须传文件)'); return }
    if (upPrevRev && !upNote.trim()) { note('❌ 升级版本必须填写「变更内容」'); return }
    if (upPrevRev && !upRev.trim()) { note('❌ 升级必须填写新版本号(REV)'); return }
    setUploading(true)
    try {
      const fd = new FormData()
      fd.append('owner_type', upOwnerType)
      fd.append('owner_key', upOwnerKey)
      fd.append('doc_type', upType)
      fd.append('rev', upRev)
      fd.append('uploaded_by', upBy)
      if (upNote.trim()) fd.append('note', upNote.trim())
      if (upDate) fd.append('report_date', upDate)
      if (upLink.trim()) fd.append('link_url', upLink.trim())
      if (upFile) fd.append('file', upFile)
      if (upSync && (upType === '整体承认书' || upType === '子件承认书')) fd.append('sync_approval', '1')
      const d = await fetch('/api/erp/techdocs/upload', { method: 'POST', body: fd }).then(r => r.json())
      if (d.success) {
        note(`✅ ${upOwnerName} · ${upType} 已提交${d.synced ? '(已同步承认管理)' : ''}`)
        setUpOpen(false)
        if (sel) await loadOverview(sel)
        if (upOwnerType === 'company') {
          const cd = await fetch('/api/erp/techdocs/company').then(r => r.json())
          if (cd.success) setCompanyDocs(cd.items || [])
        }
      } else note(`❌ ${d.error}`)
    } catch { note('❌ 上传失败') } finally { setUploading(false) }
  }

  async function setCategory(zb: string, cat: string) {
    await fetch('/api/erp/techdocs/profile', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ zb_code: zb, category: cat }),
    })
    if (sel) await loadOverview(sel)
  }

  const ReqChips = ({ reqs, onFix }: { reqs: Req[]; onFix: (t: string) => void }) => (
    <div className="flex flex-wrap gap-1">
      {reqs.map(r => {
        const s = ST[r.state]
        const label = r.type.replace('|', '/')
        return (
          <button key={r.type} onClick={() => r.state !== 'ok' && onFix(r.type.split('|')[0])}
            title={r.doc ? `${r.doc.title} ${r.doc.rev || ''} ${fmtD(r.doc.report_date || r.doc.created_at)}` : '点击补交'}
            className={`text-[10px] px-1.5 py-0.5 rounded ${s.cls} ${r.state !== 'ok' ? 'cursor-pointer hover:opacity-80' : 'cursor-default'}`}>
            {label} {s.mark}
          </button>
        )
      })}
    </div>
  )

  const DocList = ({ docs }: { docs: Doc[] }) => (
    <div className="space-y-0.5 mt-1">
      {docs.map(d => (
        <div key={d.id} className={`text-[11px] flex items-center gap-2 ${d.status === '作废' ? 'text-slate-300 line-through' : 'text-slate-600'}`}>
          <span className="w-24 shrink-0">{d.doc_type}</span>
          <span className="truncate max-w-[200px]">{d.title}</span>
          {d.rev && <span className="font-mono text-slate-400">{d.rev}</span>}
          {d.report_date && <span className="text-slate-400">报告日{fmtD(d.report_date)}</span>}
          <span className="text-slate-300">{fmtD(d.created_at)} {d.uploaded_by}</span>
          {d.note && <span className="text-amber-700 max-w-[240px] truncate" title={d.note}>变更: {d.note}</span>}
          {d.file_url && <a href={d.file_url} target="_blank" rel="noopener noreferrer" className="text-indigo-600 hover:underline">下载</a>}
          {d.link_url && <a href={d.link_url} target="_blank" rel="noopener noreferrer" className="text-indigo-500 hover:underline inline-flex items-center gap-0.5">链接<ExternalLink className="h-3 w-3" /></a>}
        </div>
      ))}
    </div>
  )

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-6xl mx-auto space-y-4">
        <div className="flex items-center gap-3">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
          <div className="flex-1">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2"><FileText className="h-6 w-6 text-teal-600" />技术文档中心</h1>
            <p className="text-sm text-slate-500">承认书/图纸/DataSheet/UL/绿料 按产品+子件归档 · 必备项按分类自动检查 · 绿料报告有效期365天</p>
          </div>
          <Link href="/erp/bom-binding"><Button variant="outline" size="sm">BOM绑定</Button></Link>
        </div>

        {toast && <div className="p-3 bg-slate-800 text-white rounded-md text-sm">{toast}</div>}

        <div className="grid md:grid-cols-[300px_1fr] gap-4">
          <div className="bg-white rounded-lg shadow-sm p-3 space-y-2 h-fit">
            <div className="relative">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
              <Input placeholder="搜产品/料号" value={pq} onChange={e => setPq(e.target.value)} className="pl-9 h-9" />
            </div>
            <div className="max-h-[72vh] overflow-y-auto divide-y">
              {loading ? <div className="text-center py-8 text-slate-400"><Loader2 className="h-5 w-5 animate-spin mx-auto" /></div>
                : filtered.map(p => (
                  <button key={p.record_id} onClick={() => loadOverview(p)}
                    className={`w-full text-left px-2 py-2 hover:bg-teal-50 ${sel?.record_id === p.record_id ? 'bg-teal-50' : ''}`}>
                    <div className="text-sm text-slate-800 truncate">{p.name}</div>
                    <div className="text-[11px] text-slate-400">{p.part_no || p.form}</div>
                  </button>
                ))}
            </div>
          </div>

          <div className="bg-white rounded-lg shadow-sm p-4 min-h-[400px]">
            {!sel ? (
              <div>
                <div className="flex items-center gap-2 mb-3">
                  <h2 className="text-sm font-semibold text-slate-800">公司规范与制度（不跟随产品）</h2>
                  <span className="text-xs text-slate-400">{companyDocs.length} 份</span>
                  <button onClick={() => openUpload('company', '', '公司级文件', '技术规范')}
                    className="ml-auto text-xs px-2 py-1 rounded bg-teal-600 text-white hover:bg-teal-700">+ 新增/升版</button>
                </div>
                {companyDocs.length === 0 && <p className="text-sm text-slate-400 py-8 text-center">还没有公司级文件</p>}
                <div className="space-y-1.5">
                  {companyDocs.map(g => (
                    <div key={g.owner_key} className="flex items-center gap-2 bg-slate-50 rounded px-3 py-2 text-sm">
                      <span className="font-mono text-xs text-slate-500 whitespace-nowrap">{g.owner_key}</span>
                      <span className="text-[10px] px-1.5 py-0.5 rounded bg-slate-200 text-slate-600 whitespace-nowrap">{g.doc_type}</span>
                      {g.current ? (
                        <>
                          <a href={g.current.link_url || g.current.file_url || '#'} target="_blank" rel="noreferrer"
                            className="text-teal-700 hover:underline truncate flex-1" title={g.current.title}>{g.current.title}</a>
                          <span className="font-mono text-xs text-slate-400">{g.current.rev}</span>
                          <button onClick={() => { openUpload('company', g.owner_key, g.owner_key, g.doc_type); setUpPrevRev(g.current!.rev || '无版本号') }}
                            className="text-[10px] px-1.5 py-0.5 rounded border border-teal-200 text-teal-700 hover:bg-teal-50 whitespace-nowrap">升版</button>
                        </>
                      ) : <span className="text-xs text-red-500 flex-1">无有效版本</span>}
                      {g.history > 0 && <span className="text-[10px] text-slate-300 whitespace-nowrap">历史{g.history}版</span>}
                    </div>
                  ))}
                </div>
                <p className="text-xs text-slate-400 mt-4 text-center">← 选一个产品查看该产品的文档完整度</p>
              </div>
            )
              : ovLoading ? <div className="text-center py-16 text-slate-400"><Loader2 className="h-5 w-5 animate-spin mx-auto" /></div>
              : !ov ? <div className="text-center py-16 text-slate-400 text-sm">加载失败</div>
              : (
                <div className="space-y-4">
                  {/* 产品级 */}
                  <div className="border rounded-lg p-3">
                    <div className="flex items-center justify-between flex-wrap gap-2">
                      <div className="font-semibold text-slate-900">
                        {sel.name} <span className="text-xs font-mono text-slate-400 ml-1">{sel.part_no}</span>
                        {(() => {
                          const cur = ov.product_requirements.find(r => r.type === '整体承认书')?.doc
                          return cur?.rev
                            ? <Badge className="ml-2 bg-teal-100 text-teal-700 text-[10px]">当前版本 {cur.rev}</Badge>
                            : <Badge className="ml-2 bg-slate-200 text-slate-500 text-[10px]">版本未定(提交承认书时填REV)</Badge>
                        })()}
                      </div>
                      <Button size="sm" className="h-7 text-xs bg-teal-600 hover:bg-teal-700 gap-1"
                        onClick={() => openUpload('product', sel.name, sel.name)}>
                        <Upload className="h-3 w-3" />提交产品文档
                      </Button>
                    </div>
                    <div className="mt-2"><ReqChips reqs={ov.product_requirements} onFix={t => openUpload('product', sel.name, sel.name, t)} /></div>
                    {ov.product_docs.length > 0 && <DocList docs={ov.product_docs} />}
                  </div>

                  {/* 子件级 */}
                  <div>
                    <div className="text-xs font-medium text-slate-500 mb-1.5">BOM 子件（{ov.subitems.length}个,来自BOM绑定;分类决定必备资料）</div>
                    <div className="space-y-2">
                      {ov.subitems.map(s => {
                        const open = openZb.has(s.zb_code)
                        return (
                          <div key={s.zb_code} className="border rounded-lg p-2.5">
                            <div className="flex items-center gap-2 flex-wrap">
                              <button onClick={() => setOpenZb(prev => { const n = new Set(prev); n.has(s.zb_code) ? n.delete(s.zb_code) : n.add(s.zb_code); return n })}
                                className="inline-flex items-center gap-1">
                                {open ? <ChevronDown className="h-3.5 w-3.5 text-slate-400" /> : <ChevronRight className="h-3.5 w-3.5 text-slate-400" />}
                                <span className="font-mono text-xs text-slate-500">{s.zb_code}</span>
                                <span className="text-sm text-slate-800">{s.name}</span>
                              </button>
                              <select value={s.category || ''} onChange={e => setCategory(s.zb_code, e.target.value)}
                                className={`text-[11px] border rounded px-1 py-0.5 ${s.category ? 'bg-white' : 'bg-amber-50 border-amber-300 text-amber-700'}`}>
                                <option value="">选分类…</option>
                                {meta.categories.map(c => <option key={c}>{c}</option>)}
                              </select>
                              {s.missing > 0 && <Badge className="bg-red-100 text-red-600 text-[10px]">缺{s.missing}项</Badge>}
                              <div className="ml-auto">
                                <Button size="sm" variant="outline" className="h-6 text-[11px] gap-1"
                                  onClick={() => openUpload('subitem', s.zb_code, `${s.zb_code} ${s.name}`)}>
                                  <Upload className="h-3 w-3" />提交
                                </Button>
                              </div>
                            </div>
                            <div className="mt-1.5 ml-5"><ReqChips reqs={s.requirements} onFix={t => openUpload('subitem', s.zb_code, `${s.zb_code} ${s.name}`, t)} /></div>
                            {open && <div className="ml-5">{s.docs.length ? <DocList docs={s.docs} /> : <div className="text-[11px] text-slate-300 mt-1">还没有文档</div>}</div>}
                          </div>
                        )
                      })}
                    </div>
                  </div>
                </div>
              )}
          </div>
        </div>
      </div>

      {/* 上传弹窗 */}
      <Dialog open={upOpen} onOpenChange={setUpOpen}>
        <DialogContent className="max-w-md">
          <DialogHeader><DialogTitle>提交文档 · {upOwnerName}</DialogTitle></DialogHeader>
          {upOwnerType === 'company' && (
            <div>
              <Label className="text-xs">文件编号（如 SOAI-QS-009；同编号升版，新编号即新文件）</Label>
              <Input value={upOwnerKey} onChange={e => setUpOwnerKey(e.target.value.trim())}
                placeholder="SOAI-QS-009" className="font-mono" />
            </div>
          )}
          <div className="space-y-3 text-sm">
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1">
                <Label className="text-xs">文档类型</Label>
                <select value={upType}
                  onChange={e => { setUpType(e.target.value); setUpPrevRev(findPrevRev(upOwnerType, upOwnerKey, e.target.value)) }}
                  className="w-full h-9 border rounded-md px-2 text-sm bg-white">
                  {(upOwnerType === 'company' ? (meta.doc_types_company || ['技术规范', '管理制度', '标准模板', '其他'])
                    : upOwnerType === 'product' ? meta.doc_types_prod : meta.doc_types_sub).map(t => <option key={t}>{t}</option>)}
                </select>
              </div>
              <div className="space-y-1">
                <Label className="text-xs">版本 REV{upPrevRev && <span className="text-red-500"> *</span>}</Label>
                <Input value={upRev} onChange={e => setUpRev(e.target.value)} placeholder="如 REV.0037 / V8" className="h-9" />
              </div>
            </div>
            {upPrevRev && (
              <div className="space-y-1">
                <div className="text-xs bg-amber-50 border border-amber-200 rounded px-2 py-1.5 text-amber-800">
                  ⚠ 升级操作：现行有效版本 <b className="font-mono">{upPrevRev}</b> 将被自动作废（历史保留、不可删除）
                </div>
                <Label className="text-xs">变更内容 <span className="text-red-500">*</span></Label>
                <textarea value={upNote} onChange={e => setUpNote(e.target.value)}
                  placeholder="本次改了什么？为什么改？(如: 绕组间距由0.5改0.8mm,解决PD超标)"
                  className="w-full border rounded-md p-2 text-sm h-16 resize-none" />
              </div>
            )}
            <div className="space-y-1">
              <Label className="text-xs">文件（承认书/图纸必须上传文件）</Label>
              <input type="file" onChange={e => setUpFile(e.target.files?.[0] || null)}
                className="w-full text-xs border rounded-md p-2 bg-slate-50" />
            </div>
            <div className="space-y-1"><Label className="text-xs">链接（备选,如飞书文档）</Label>
              <Input value={upLink} onChange={e => setUpLink(e.target.value)} placeholder="https://…" className="h-9" /></div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1"><Label className="text-xs">提交人（自动=登录邮箱）</Label>
                <div className="h-9 flex items-center px-2 border rounded-md bg-slate-50 text-xs text-slate-600 truncate">
                  {upBy || '未登录——请先登录再提交'}
                </div></div>
              {upType === '綠料报告' && (
                <div className="space-y-1"><Label className="text-xs">绿料报告日期 *</Label>
                  <Input type="date" value={upDate} onChange={e => setUpDate(e.target.value)} className="h-9" /></div>
              )}
            </div>
            {(upType === '整体承认书' || upType === '子件承认书') && (
              <label className="flex items-center gap-2 text-xs text-slate-600 cursor-pointer">
                <input type="checkbox" checked={upSync} onChange={e => setUpSync(e.target.checked)} />
                同步到承认管理（{upType === '整体承认书' ? '产品承认书存新版' : '更新子件承认链接'}）
              </label>
            )}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setUpOpen(false)}>取消</Button>
            <Button onClick={submitUpload} disabled={uploading} className="bg-teal-600 hover:bg-teal-700">
              {uploading ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : <Upload className="h-4 w-4 mr-1" />}提交
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
