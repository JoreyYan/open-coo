'use client'

import { useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from '@/components/ui/dialog'
import { ArrowLeft, Loader2, Search, Boxes, Plus, Trash2, Link2 } from 'lucide-react'

interface Product { record_id: string; name: string; form: string; status: string; customer: string; part_no: string; position_count: number | null }
interface SubItem { code: string; name: string; type: string; product: string; maker_part_no: string }
interface PosSub { id: number; subitem_code: string; subitem_name: string; approval_status?: string; is_active?: boolean }
interface Position { id: number; product_name: string; position_name: string; position_code: string; category: string; unit_qty: number; loss_rate?: number; self_procured?: boolean; subitems: PosSub[] }
interface Approval { rev?: string; status?: string; doc_url?: string; created_at?: string }

const APPR_CLS: Record<string, string> = {
  '已承认': 'bg-emerald-100 text-emerald-700',
  '未承认': 'bg-red-100 text-red-600',
  '送审中': 'bg-amber-100 text-amber-700',
  '未送审': 'bg-slate-200 text-slate-500',
}

export default function BomBindingPage() {
  const [products, setProducts] = useState<Product[]>([])
  const [loading, setLoading] = useState(true)
  const [pq, setPq] = useState('')
  const [sel, setSel] = useState<Product | null>(null)
  const [positions, setPositions] = useState<Position[]>([])
  const [posLoading, setPosLoading] = useState(false)

  // 新建位置
  const [posOpen, setPosOpen] = useState(false)
  const [pName, setPName] = useState(''); const [pCode, setPCode] = useState(''); const [pCat, setPCat] = useState('鐵芯Core')
  const [savingPos, setSavingPos] = useState(false)
  // 分类与技术文档中心同一套(客户式10分类);拉不到就退回老两项
  const [cats, setCats] = useState<string[]>(['鐵芯Core', 'PCB'])
  useEffect(() => {
    fetch('/api/erp/techdocs/meta').then(r => r.json())
      .then(d => { if (d.success && (d.categories || []).length) setCats(d.categories) })
      .catch(() => {})
  }, [])

  // 子件选择器
  const [pickOpen, setPickOpen] = useState(false)
  const [pickPos, setPickPos] = useState<Position | null>(null)
  const [subQuery, setSubQuery] = useState('')
  const [subs, setSubs] = useState<SubItem[]>([])
  const [subLoading, setSubLoading] = useState(false)

  async function loadProducts() {
    setLoading(true)
    try {
      // 浏览已有 BOM:ERP 里停用的产品也要能看到
      const d = await fetch('/api/erp/products?include_disabled=1').then(r => r.json())
      if (d.success) setProducts(d.products || [])
    } catch {} finally { setLoading(false) }
  }
  useEffect(() => { loadProducts() }, [])

  // 产品承认书
  const [appr, setAppr] = useState<Approval | null>(null)
  const [apRev, setApRev] = useState(''); const [apStatus, setApStatus] = useState('已承认'); const [apUrl, setApUrl] = useState('')
  const [savingAp, setSavingAp] = useState(false)

  async function loadPositions(p: Product) {
    setSel(p); setPosLoading(true); setPositions([]); setAppr(null)
    try {
      const [d, a] = await Promise.all([
        fetch(`/api/erp/bom/positions?product=${encodeURIComponent(p.name)}`).then(r => r.json()),
        fetch(`/api/erp/bom/product-approval?product=${encodeURIComponent(p.name)}`).then(r => r.json()),
      ])
      if (d.success) setPositions(d.positions || [])
      const latest = a.success ? (a.rows || [])[0] : null
      setAppr(latest || null)
      setApRev(latest?.rev || ''); setApStatus(latest?.status || '已承认'); setApUrl(latest?.doc_url || '')
    } catch {} finally { setPosLoading(false) }
  }

  async function saveApproval() {
    if (!sel) return
    setSavingAp(true)
    try {
      const d = await fetch('/api/erp/bom/product-approval', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ product_name: sel.name, rev: apRev, status: apStatus, doc_url: apUrl }),
      }).then(r => r.json())
      if (d.success) setAppr(d.row)
      else alert(d.error || '保存失败(product_approval表建了吗?)')
    } finally { setSavingAp(false) }
  }

  async function patchPosition(pos: Position, patch: Record<string, unknown>) {
    setPositions(prev => prev.map(x => x.id === pos.id ? { ...x, ...patch } : x))
    await fetch(`/api/erp/bom/position/${pos.id}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    })
  }

  async function setSubApproval(subId: number, status: string) {
    setPositions(prev => prev.map(p => ({ ...p, subitems: p.subitems.map(s => s.id === subId ? { ...s, approval_status: status, is_active: status === '已承认' ? true : s.is_active } : s) })))
    await fetch(`/api/erp/bom/subitem/${subId}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ approval_status: status, ...(status === '已承认' ? { is_active: true } : {}) }),
    })
  }

  const filteredProducts = useMemo(() => {
    const q = pq.trim().toLowerCase()
    return products.filter(p => !q || p.name.toLowerCase().includes(q) || (p.part_no || '').toLowerCase().includes(q) || (p.customer || '').toLowerCase().includes(q))
  }, [products, pq])

  async function savePosition() {
    if (!sel || !pName.trim()) return
    setSavingPos(true)
    try {
      await fetch('/api/erp/bom/position', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ product_name: sel.name, product_feishu_id: sel.record_id, position_name: pName, position_code: pCode, category: pCat, sort_order: positions.length }),
      })
      setPosOpen(false); setPName(''); setPCode('')
      await loadPositions(sel); await loadProducts()
    } finally { setSavingPos(false) }
  }
  async function delPosition(p: Position) {
    if (!confirm(`删除位置「${p.position_name}」及其子件？`)) return
    await fetch(`/api/erp/bom/position/${p.id}`, { method: 'DELETE' })
    if (sel) { await loadPositions(sel); await loadProducts() }
  }

  const [pickAll, setPickAll] = useState(false)  // false=只看本产品子件
  async function openPick(pos: Position) {
    setPickPos(pos); setSubQuery(''); setPickOpen(true); setPickAll(false)
    await searchSubs('', false)
  }
  async function searchSubs(q: string, all: boolean) {
    setSubLoading(true)
    try {
      // 默认按当前产品过滤；勾选「全部」或输入搜索词时跨产品搜
      const params = q ? `q=${encodeURIComponent(q)}` : (all || !sel ? '' : `product=${encodeURIComponent(sel.name)}`)
      const d = await fetch(`/api/erp/subitems?${params}`).then(r => r.json())
      if (d.success) setSubs(d.items || [])
    } catch {} finally { setSubLoading(false) }
  }
  async function addSub(s: SubItem) {
    if (!pickPos) return
    await fetch(`/api/erp/bom/position/${pickPos.id}/subitem`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ subitem_code: s.code, subitem_name: s.name }),
    })
    if (sel) await loadPositions(sel)
    setPickOpen(false)
  }
  async function delSub(subId: number) {
    await fetch(`/api/erp/bom/subitem/${subId}`, { method: 'DELETE' })
    if (sel) await loadPositions(sel)
  }

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-6xl mx-auto space-y-4">
        <div className="flex items-center gap-3">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" /> 返回 ERP</Button></Link>
          <div>
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2"><Boxes className="h-6 w-6 text-violet-600" /> 产品 BOM 绑定</h1>
            <p className="text-sm text-slate-500">给产品定义核心料位置（铁芯/PCB），每个位置挂子件（编码）——一个位置可挂多个子件=替代/多源</p>
          </div>
        </div>

        <div className="grid md:grid-cols-[320px_1fr] gap-4">
          {/* 左：产品列表 */}
          <div className="bg-white rounded-lg shadow-sm p-3 space-y-2 h-fit">
            <div className="relative">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
              <Input placeholder="搜产品 / 料号 / 客户" value={pq} onChange={e => setPq(e.target.value)} className="pl-9 h-9" />
            </div>
            <div className="max-h-[70vh] overflow-y-auto divide-y">
              {loading ? <div className="text-center py-8 text-slate-400"><Loader2 className="h-5 w-5 animate-spin mx-auto" /></div>
                : filteredProducts.map(p => (
                  <button key={p.record_id} onClick={() => loadPositions(p)}
                    className={`w-full text-left px-2 py-2 hover:bg-violet-50 ${sel?.record_id === p.record_id ? 'bg-violet-50' : ''}`}>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-sm text-slate-800 truncate">{p.name}</span>
                      {p.position_count ? <Badge className="bg-emerald-100 text-emerald-700 text-[10px] shrink-0">{p.position_count} 位</Badge>
                        : <span className="text-[10px] text-slate-300 shrink-0">未绑定</span>}
                    </div>
                    <div className="text-[11px] text-slate-400 truncate">{p.form} · {p.customer || '—'}</div>
                  </button>
                ))}
            </div>
          </div>

          {/* 右：BOM 位置 */}
          <div className="bg-white rounded-lg shadow-sm p-4 min-h-[400px]">
            {!sel ? (
              <div className="text-center py-24 text-slate-400 text-sm">← 从左边选一个产品，开始绑定核心料</div>
            ) : (
              <>
                <div className="flex items-center justify-between mb-2">
                  <div>
                    <div className="text-lg font-semibold text-slate-900">{sel.name}</div>
                    <div className="text-xs text-slate-400">{sel.form} · {sel.customer} · {sel.part_no}</div>
                  </div>
                  <Button onClick={() => { setPName(''); setPCode(`${sel.part_no || sel.name}-${String(positions.length + 1).padStart(2, '0')}`); setPCat('鐵芯'); setPosOpen(true) }} size="sm" className="bg-violet-600 hover:bg-violet-700 gap-1"><Plus className="h-4 w-4" />加 BOM 位置</Button>
                </div>

                {/* 产品级承认书:BOM版本与承认书REV对齐,最新一条=当前版本 */}
                <div className="mb-3 rounded-md border border-slate-200 bg-slate-50/60 px-3 py-2 flex items-center gap-2 flex-wrap text-xs">
                  <span className="font-medium text-slate-600">产品承认书</span>
                  {appr?.rev && <Badge className={`text-[10px] ${APPR_CLS[appr.status || ''] || 'bg-slate-200'}`}>{appr.rev} · {appr.status}</Badge>}
                  <Input value={apRev} onChange={e => setApRev(e.target.value)} placeholder="REV(如REV.0037)" className="h-7 w-32 text-xs bg-white" />
                  <select value={apStatus} onChange={e => setApStatus(e.target.value)} className="h-7 border rounded px-1 text-xs bg-white">
                    <option>已承认</option><option>送审中</option><option>未承认</option>
                  </select>
                  <Input value={apUrl} onChange={e => setApUrl(e.target.value)} placeholder="承认书链接(飞书文档)" className="h-7 flex-1 min-w-[180px] text-xs bg-white" />
                  <Button size="sm" className="h-7 text-xs" variant="outline" disabled={savingAp} onClick={saveApproval}>
                    {savingAp ? '…' : '存新版'}
                  </Button>
                  {appr?.doc_url && <a href={appr.doc_url} target="_blank" rel="noopener noreferrer" className="text-indigo-600 underline">打开承认书</a>}
                </div>
                {posLoading ? <div className="text-center py-12 text-slate-400"><Loader2 className="h-5 w-5 animate-spin mx-auto" /></div>
                  : positions.length === 0 ? <div className="text-center py-16 text-slate-400 text-sm">还没绑定位置。点右上「加 BOM 位置」开始（如：磁芯位、绕组PCB位）</div>
                  : (
                    <div className="space-y-3">
                      {positions.map(pos => (
                        <div key={pos.id} className="border rounded-lg p-3">
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex items-center gap-2 flex-wrap">
                              <Badge className={`text-[10px] ${pos.category?.includes('PCB') ? 'bg-blue-100 text-blue-700' : 'bg-amber-100 text-amber-700'}`}>{(pos.category || '').split(/\s/)[0] || '料'}</Badge>
                              <span className="font-medium text-slate-800">{pos.position_name}</span>
                              {pos.position_code
                                ? <span className="text-xs font-mono bg-violet-50 text-violet-700 rounded px-1.5 py-0.5">{pos.position_code}</span>
                                : <span className="text-[10px] text-amber-500">无BOM编码</span>}
                              <span className="text-[11px] text-slate-400 inline-flex items-center gap-0.5">
                                用量
                                <input type="number" step="0.5" min="0" defaultValue={pos.unit_qty}
                                  onBlur={e => { const v = parseFloat(e.target.value); if (!isNaN(v) && v !== pos.unit_qty) patchPosition(pos, { unit_qty: v }) }}
                                  className="w-12 h-5 text-[11px] border rounded px-1 text-right" />
                              </span>
                              <span className="text-[11px] text-slate-400 inline-flex items-center gap-0.5" title="损耗率:有效单耗=单耗×(1+损耗)">
                                损耗%
                                <input type="number" step="0.5" min="0" defaultValue={((pos.loss_rate || 0) * 100)}
                                  onBlur={e => { const v = parseFloat(e.target.value); if (!isNaN(v)) patchPosition(pos, { loss_rate: v / 100 }) }}
                                  className="w-12 h-5 text-[11px] border rounded px-1 text-right" />
                              </span>
                              <label className="text-[11px] inline-flex items-center gap-1 cursor-pointer select-none"
                                title="取消勾选=供应商包料(如代工厂代采磁芯),不进我方瓶颈/催料">
                                <input type="checkbox" checked={pos.self_procured !== false}
                                  onChange={e => patchPosition(pos, { self_procured: e.target.checked })} />
                                <span className={pos.self_procured === false ? 'text-orange-600 font-medium' : 'text-slate-400'}>
                                  {pos.self_procured === false ? '厂供(不催料)' : '自采'}
                                </span>
                              </label>
                            </div>
                            <div className="flex items-center gap-1">
                              <Button size="sm" variant="outline" className="h-7 text-xs gap-1" onClick={() => openPick(pos)}><Link2 className="h-3 w-3" />挂子件</Button>
                              <Button size="sm" variant="ghost" className="h-7 w-7 p-0 text-slate-300 hover:text-red-600" onClick={() => delPosition(pos)}><Trash2 className="h-3.5 w-3.5" /></Button>
                            </div>
                          </div>
                          <div className="mt-2 flex flex-wrap gap-1.5">
                            {pos.subitems.length === 0 ? <span className="text-xs text-amber-500">未挂子件 —— 点「挂子件」选编码</span>
                              : pos.subitems.map(s => (
                                <span key={s.id} className="inline-flex items-center gap-1 bg-slate-100 rounded px-2 py-0.5 text-xs">
                                  <span className="font-mono text-slate-500">{s.subitem_code}</span>
                                  <span className="text-slate-700">{s.subitem_name}</span>
                                  <select value={s.approval_status || '未送审'}
                                    onChange={e => setSubApproval(s.id, e.target.value)}
                                    title="子件承认状态:只有「已承认」计入可用供给;特采走采购单备注"
                                    className={`text-[10px] rounded px-1 py-0.5 border-0 cursor-pointer ${APPR_CLS[s.approval_status || '未送审'] || 'bg-slate-200'}`}>
                                    <option>已承认</option><option>送审中</option><option>未承认</option><option>未送审</option>
                                  </select>
                                  <button onClick={() => delSub(s.id)} className="text-slate-400 hover:text-red-600 ml-0.5">×</button>
                                </span>
                              ))}
                            {pos.subitems.length > 1 && <span className="text-[10px] text-emerald-600 self-center">↑ 替代/多源，库存取合计</span>}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
              </>
            )}
          </div>
        </div>
      </div>

      {/* 新建位置 */}
      <Dialog open={posOpen} onOpenChange={setPosOpen}>
        <DialogContent className="max-w-md">
          <DialogHeader><DialogTitle>加 BOM 位置 · {sel?.name}</DialogTitle></DialogHeader>
          <div className="space-y-1"><Label className="text-xs">位置名（如 磁芯位 / 绕组PCB位）</Label><Input value={pName} onChange={e => setPName(e.target.value)} autoFocus /></div>
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1"><Label className="text-xs">类型</Label>
              <select value={pCat} onChange={e => setPCat(e.target.value)} className="h-9 w-full rounded-md border border-slate-200 px-2 text-sm">
                {cats.map(c => <option key={c} value={c}>{c}</option>)}
              </select>
            </div>
            <div className="space-y-1"><Label className="text-xs">BOM层编码（自动=产品料号-序号，可改）</Label><Input value={pCode} onChange={e => setPCode(e.target.value)} className="font-mono" /></div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setPosOpen(false)}>取消</Button>
            <Button onClick={savePosition} disabled={savingPos || !pName.trim()} className="bg-violet-600 hover:bg-violet-700">{savingPos ? '保存中' : '保存'}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 子件选择器 */}
      <Dialog open={pickOpen} onOpenChange={setPickOpen}>
        <DialogContent className="max-w-lg">
          <DialogHeader><DialogTitle>选子件挂到「{pickPos?.position_name}」</DialogTitle></DialogHeader>
          <div className="flex items-center justify-between gap-3">
            <div className="relative flex-1">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
              <Input placeholder="搜 子件编码 ZB / 名称 / 关联产品" value={subQuery}
                onChange={e => { setSubQuery(e.target.value); searchSubs(e.target.value, pickAll) }} className="pl-9" autoFocus />
            </div>
            <label className="flex items-center gap-1.5 text-xs text-slate-500 shrink-0 cursor-pointer">
              <input type="checkbox" checked={pickAll} onChange={e => { setPickAll(e.target.checked); if (!subQuery) searchSubs('', e.target.checked) }} />
              跨产品搜全部
            </label>
          </div>
          {!subQuery && !pickAll && <div className="text-[11px] text-slate-400">默认只显示「{sel?.name}」的子件，找不到就勾上「跨产品搜全部」</div>}
          <div className="border rounded-md max-h-80 overflow-y-auto divide-y">
            {subLoading ? <div className="text-center py-8 text-slate-400"><Loader2 className="h-5 w-5 animate-spin mx-auto" /></div>
              : subs.length === 0 ? <div className="text-center py-8 text-slate-400 text-sm">无匹配子件</div>
              : subs.map(s => (
                <button key={s.code} onClick={() => addSub(s)} className="w-full text-left px-3 py-2 hover:bg-violet-50 text-xs">
                  <div className="flex items-center gap-2">
                    <span className="font-mono font-semibold text-violet-700">{s.code}</span>
                    <span className="text-slate-700">{s.name}</span>
                    {s.type && <span className="text-[10px] text-slate-400">{s.type.split(/\s/)[0]}</span>}
                  </div>
                  {s.product && <div className="text-[10px] text-slate-400 mt-0.5">关联产品：{s.product}</div>}
                </button>
              ))}
          </div>
          <DialogFooter><Button variant="outline" onClick={() => setPickOpen(false)}>关闭</Button></DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
