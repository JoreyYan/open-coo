'use client'

import { useCallback, useEffect, useState } from 'react'
import { useWwApi } from '@/lib/ww-kitting'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { ArrowLeft, RefreshCw, Plus, Search } from 'lucide-react'

type Material = {
  id: string; code: string; name: string; maker?: string; model?: string; unit?: string
  state: string; origin: string; note?: string; added_by?: string; added_at?: string
  source_approval?: string; source_version?: string; record_id?: string
}
type Position = {
  id: string; name?: string; code?: string; category?: string; qty?: number; unit?: string
  loss_rate?: number; self_procured?: boolean; primary_id?: string; materials: Material[]
}
type Audit = { at: string; by: string; action: string; position_name: string; code: string; note: string; after: { state: string } }
type Bom = {
  id: string; product_name: string; part_no?: string; source_revision?: string
  revision: number; positions: Position[]; warnings: string[]; imported_at: string; updated_at: string
  imported_by?: string; audit?: Audit[]
}
type Preview = { fingerprint: string; counts: { products: number; positions: number; materials: number; warnings: number }; new_products: number; existing_products: number }
type Option = { code: string; name: string; maker: string; model: string; record_id: string }
const text = (v: unknown) => v === null || v === undefined || v === '' ? '未填写' : String(v)
const date = (v?: string) => v ? new Date(v).toLocaleString('zh-CN') : '—'
const stateClass = (s: string) => s === '可替代' ? 'bg-emerald-50 text-emerald-700' : s === '停用' ? 'bg-slate-100 text-slate-500' : 'bg-amber-50 text-amber-700'

export default function BomListPage() {
  const { wwRequest: api } = useWwApi()
  const [items, setItems] = useState<Bom[]>([])
  const [selected, setSelected] = useState<Bom | null>(null)
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('all')
  const [page, setPage] = useState(1)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [preview, setPreview] = useState<Preview | null>(null)
  const [addPosition, setAddPosition] = useState<Position | null>(null)
  const [materialQuery, setMaterialQuery] = useState('')
  const [options, setOptions] = useState<Option[]>([])
  const [optionTotal, setOptionTotal] = useState(0)
  const [option, setOption] = useState<Option | null>(null)
  const [note, setNote] = useState('')

  const load = useCallback(async () => {
    setBusy(true); setError('')
    try { const data = await api('/api/erp/bom-library/list'); setItems(data.items); setPage(1) }
    catch (e) { setError(e instanceof Error ? e.message : '读取失败') }
    finally { setBusy(false) }
  }, [api])
  useEffect(() => { void load() }, [load])
  const open = async (id: string) => {
    setBusy(true); setError('')
    try { const data = await api('/api/erp/bom-library/' + id); setSelected(data.item) }
    catch (e) { setError(e instanceof Error ? e.message : '读取失败') }
    finally { setBusy(false) }
  }
  const previewImport = async () => {
    setBusy(true); setError(''); setMessage(''); setPreview(null)
    try { setPreview(await api('/api/erp/bom-library/preview')) }
    catch (e) { setError(e instanceof Error ? e.message : '来源读取失败') }
    finally { setBusy(false) }
  }
  const importData = async () => {
    if (!preview) return
    setBusy(true); setError('')
    try {
      const data = await api('/api/erp/bom-library/import', { fingerprint: preview.fingerprint })
      setMessage(`复制完成：新增 ${data.inserted} 个产品，跳过 ${data.skipped} 个已有产品。`)
      setPreview(null); await load()
    } catch (e) { setError(e instanceof Error ? e.message : '复制未完成，请刷新核对后重试'); setPreview(null) }
    finally { setBusy(false) }
  }
  const change = async (body: Record<string, unknown>) => {
    if (!selected) return
    setBusy(true); setError('')
    try {
      const data = await api(`/api/erp/bom-library/${selected.id}/change`, { ...body, revision: selected.revision })
      setSelected(data.item); setItems(prev => prev.map(r => r.id === data.item.id ? data.item : r))
      setAddPosition(null); setMessage('独立 BOM 已保存')
    } catch (e) { setError(e instanceof Error ? e.message : '保存失败，请刷新核对') }
    finally { setBusy(false) }
  }
  const searchMaterials = async () => {
    if (!materialQuery.trim()) return
    setBusy(true); setError(''); setOption(null); setOptions([])
    try {
      const data = await api('/api/erp/bom-library/materials?q=' + encodeURIComponent(materialQuery.trim()))
      setOptions(data.items); setOptionTotal(data.total)
    } catch (e) { setError(e instanceof Error ? e.message : '搜索失败') }
    finally { setBusy(false) }
  }
  const updateState = (pos: Position, mat: Material, state: string) => {
    const explanation = state === '可替代' ? '确认该物料适用于本产品的此位置？物料档案已承认不代表替代关系已验证。' : `确认将该物料设为“${state}”？`
    if (!window.confirm(explanation)) return
    const value = window.prompt('填写本次操作备注（可选）', mat.note || '')
    if (value === null) return
    void change({ action: 'state', position_id: pos.id, material_id: mat.id, state, note: value })
  }
  const key = query.trim().toLowerCase()
  const filtered = items.filter(b => {
    if (filter === 'warnings' && !b.warnings.length) return false
    if (filter === 'empty' && b.positions.length) return false
    return !key || [b.product_name, b.part_no, ...b.positions.flatMap(p => [p.name, ...p.materials.flatMap(m => [m.code, m.name, m.maker, m.model])])]
      .some(v => (v || '').toLowerCase().includes(key))
  })
  const pages = Math.max(1, Math.ceil(filtered.length / 20))

  return <div className="mx-auto max-w-7xl p-4 md:p-6 space-y-5">
    <header className="flex flex-wrap items-center justify-between gap-3">
      <div><h1 className="text-2xl font-bold">BOM 列表</h1>
        <p className="text-sm text-slate-500 mt-1">ERP 数据独立副本 · 替代料在此维护 · 暂不联动工单发料</p></div>
      <div className="flex gap-2">
        <Button variant="outline" disabled={busy} onClick={() => selected ? open(selected.id) : load()}><RefreshCw className="h-4 w-4 mr-2" />刷新</Button>
        {!selected && <Button disabled={busy} onClick={previewImport}>从 ERP 复制</Button>}
      </div>
    </header>
    {busy && <p role="status" className="text-sm text-blue-700">正在处理，请稍候…</p>}
    {error && <div role="alert" className="rounded-lg bg-red-50 text-red-700 p-3">{error}</div>}
    {message && <div role="status" className="rounded-lg bg-emerald-50 text-emerald-800 p-3">{message}</div>}
    {!selected && preview && <section className="rounded-xl border border-blue-200 bg-blue-50 p-4 space-y-3">
      <h2 className="font-semibold">复制预览</h2>
      <p>来源共 {preview.counts.products} 个产品、{preview.counts.positions} 个位置、{preview.counts.materials} 条物料绑定；{preview.counts.warnings} 个产品有待核对提示。</p>
      <p className="text-sm">本次新增 {preview.new_products} 个产品，跳过已有 {preview.existing_products} 个产品。已有副本和人工替代料不会被覆盖；原 ERP 数据不变。</p>
      <div className="flex gap-2"><Button disabled={busy || !preview.new_products} onClick={importData}>确认复制</Button><Button variant="outline" disabled={busy} onClick={() => setPreview(null)}>取消</Button></div>
    </section>}
    {!selected ? <>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {[['产品 BOM', items.length], ['物料位置', items.reduce((n, b) => n + b.positions.length, 0)],
          ['物料绑定（含替代）', items.reduce((n, b) => n + b.positions.reduce((v, p) => v + p.materials.length, 0), 0)],
          ['有待核对提示', items.filter(b => b.warnings.length).length]].map(([label, value]) =>
          <div key={label} className="rounded-xl border bg-white p-4"><p className="text-sm text-slate-500">{label}</p><p className="text-2xl font-semibold mt-1">{value}</p></div>)}
      </div>
      <div className="flex flex-wrap gap-3"><Input className="max-w-xl" placeholder="搜索产品名称、料号、ZB 编码、物料或厂牌" value={query} onChange={e => { setQuery(e.target.value); setPage(1) }} />
        <select className="border rounded-md px-3" value={filter} onChange={e => { setFilter(e.target.value); setPage(1) }}>
          <option value="all">全部产品</option><option value="warnings">有待核对提示</option><option value="empty">无 BOM 位置</option>
        </select></div>
      <p className="text-xs text-slate-500">提示仅反映已有数据缺项，不代表已完成 BOM 完整性或法规合规审查。</p>
      <div className="overflow-x-auto rounded-xl border bg-white"><table className="min-w-[800px] w-full text-sm text-left">
        <thead className="bg-slate-50 text-slate-600"><tr>{['产品 / 料号', '来源版本', '位置 / 物料绑定', '数据提示', '复制时间', '操作'].map(h => <th key={h} className="p-3 whitespace-nowrap">{h}</th>)}</tr></thead>
        <tbody>{filtered.slice((page - 1) * 20, page * 20).map(b => <tr key={b.id} className="border-t">
          <td className="p-3"><p className="font-medium">{b.product_name}</p><p className="text-xs text-slate-500">{text(b.part_no)}</p></td>
          <td className="p-3">{text(b.source_revision)}{b.source_revision && <p className="text-xs text-amber-700">版本关系待核对</p>}</td>
          <td className="p-3">{b.positions.length} / {b.positions.reduce((n, p) => n + p.materials.length, 0)}</td>
          <td className="p-3"><span className={b.warnings.length ? 'text-amber-700' : 'text-slate-500'}>{b.warnings.length ? `${b.warnings.length} 项待核对` : '已复制'}</span></td>
          <td className="p-3 whitespace-nowrap text-xs">{date(b.imported_at)}</td>
          <td className="p-3"><Button variant="outline" size="sm" disabled={busy} onClick={() => open(b.id)}>查看明细</Button></td>
        </tr>)}{!filtered.length && <tr><td colSpan={6} className="p-10 text-center text-slate-500">{items.length ? '没有匹配的 BOM' : '暂无独立 BOM，请点击“从 ERP 复制”预览数据。'}</td></tr>}</tbody>
      </table></div>
      <div className="flex items-center justify-end gap-3 text-sm"><span>共 {filtered.length} 个 · {page}/{pages} 页</span><Button variant="outline" disabled={page <= 1} onClick={() => setPage(p => p - 1)}>上一页</Button><Button variant="outline" disabled={page >= pages} onClick={() => setPage(p => p + 1)}>下一页</Button></div>
    </> : <>
      <Button variant="ghost" disabled={busy} onClick={() => { setSelected(null); setError(''); setMessage('') }}><ArrowLeft className="h-4 w-4 mr-2" />返回列表</Button>
      <section className="bg-white border rounded-xl p-5"><h2 className="text-xl font-semibold">{selected.product_name}</h2>
        <p className="text-sm text-slate-500 mt-2">料号：{text(selected.part_no)} · 来源版本：{text(selected.source_revision)} · 副本修订：{selected.revision}</p>
        <p className="text-xs text-slate-500 mt-2">复制于 {date(selected.imported_at)} · {selected.imported_by}；最后更新 {date(selected.updated_at)}</p>
        {!!selected.warnings.length && <ul className="mt-3 list-disc pl-5 text-sm text-amber-800">{selected.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul>}
      </section>
      {!selected.positions.length && <p className="p-6 text-slate-500 bg-white rounded-xl border">原 ERP 未配置位置，本阶段保留空 BOM，不推测所需物料。</p>}
      {selected.positions.map(pos => <section key={pos.id} className="rounded-xl border bg-white overflow-hidden">
        <div className="p-4 bg-slate-50 flex flex-wrap items-center justify-between gap-3">
          <div><h3 className="font-semibold">{text(pos.name)} <span className="text-sm font-normal text-slate-500">{pos.code || ''}</span></h3>
            <p className="text-sm mt-1">单台用量：{text(pos.qty)} {pos.unit || ''} · 损耗率：{pos.loss_rate == null ? '未填写' : `${Number((pos.loss_rate * 100).toFixed(4))}%`} · {pos.self_procured == null ? '供料方式未填写' : pos.self_procured ? '自采' : '厂供'}</p>
            <p className="text-xs text-slate-500 mt-1">同一位置共用用量，替代料不重复计量。{!pos.primary_id && '主料尚未指定。'}</p></div>
          <Button variant="outline" disabled={busy} onClick={() => { setAddPosition(pos); setMaterialQuery(''); setOptions([]); setOption(null); setNote(''); setOptionTotal(0) }}><Plus className="h-4 w-4 mr-1" />添加替代料</Button>
        </div>
        <div className="overflow-x-auto"><table className="min-w-[760px] w-full text-sm text-left"><thead><tr className="border-b text-slate-500">{['物料 / ZB 编码', '厂牌 / 型号', '关系 / 状态', '备注 / 来源', '操作'].map(h => <th key={h} className="p-3">{h}</th>)}</tr></thead>
          <tbody>{pos.materials.map(mat => <tr key={mat.id} className="border-b last:border-0">
            <td className="p-3"><p>{text(mat.name)}</p><p className="font-mono text-xs text-blue-700">{text(mat.code)}</p><p className="text-xs text-slate-500">单位：{text(mat.unit)}</p></td>
            <td className="p-3">{text(mat.maker)}<p className="text-xs text-slate-500">{text(mat.model)}</p></td>
            <td className="p-3"><p className="mb-1">{pos.primary_id === mat.id ? '主料' : pos.primary_id ? '替代料' : '候选物料'}</p><span className={`rounded px-2 py-1 text-xs ${stateClass(mat.state)}`}>{mat.state === '可替代' && pos.primary_id === mat.id ? '已确认' : mat.state}</span></td>
            <td className="p-3 max-w-xs"><p>{mat.note || '—'}</p><p className="text-xs text-slate-500">{mat.origin}{mat.source_approval ? ` · 原状态：${mat.source_approval}` : ''}</p><p className="text-xs text-slate-500">{mat.added_by} {mat.added_at ? date(mat.added_at) : ''}</p></td>
            <td className="p-3"><div className="flex flex-wrap gap-2">
              {mat.state !== '可替代' && <Button size="sm" variant="outline" disabled={busy} onClick={() => updateState(pos, mat, '可替代')}>确认可用</Button>}
              {mat.state === '可替代' && pos.primary_id !== mat.id && <Button size="sm" variant="outline" disabled={busy} onClick={() => { if (window.confirm('将此物料设为该位置的主料？')) void change({ action: 'primary', position_id: pos.id, material_id: mat.id }) }}>设为主料</Button>}
              {mat.state !== '停用' && <Button size="sm" variant="outline" disabled={busy} onClick={() => updateState(pos, mat, '停用')}>停用</Button>}
            </div></td>
          </tr>)}{!pos.materials.length && <tr><td colSpan={5} className="p-5 text-amber-700">未绑定物料，可从物料档案添加候选物料后确认。</td></tr>}</tbody>
        </table></div>
      </section>)}
      <details className="rounded-xl border bg-white p-4"><summary className="cursor-pointer font-medium">调整记录（{selected.audit?.length || 0}）</summary>
        {(selected.audit || []).slice().reverse().map((a, i) => <div key={i} className="text-sm border-t py-3 mt-2"><p>{date(a.at)} · {a.by}</p><p>{a.position_name} · {a.code} · {a.action === 'add' ? '添加替代料' : a.action === 'primary' ? '设为主料' : `状态改为${a.after.state}`} {a.note && `· ${a.note}`}</p></div>)}
      </details>
    </>}
    <Dialog open={!!addPosition} onOpenChange={v => { if (!v && !busy) setAddPosition(null) }}>
      <DialogContent className="max-w-3xl max-h-[85vh] overflow-y-auto"><DialogHeader><DialogTitle>添加替代料 · {addPosition?.name}</DialogTitle></DialogHeader>
        <p className="text-sm text-slate-500">从已有物料档案选择，新关系保存为“待确认”，不会修改原 BOM。</p>
        {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
        <div className="flex gap-2"><Input placeholder="ZB 编码、物料名称、厂牌或型号" value={materialQuery} onChange={e => setMaterialQuery(e.target.value)} onKeyDown={e => { if (e.key === 'Enter' && !busy) void searchMaterials() }} /><Button disabled={busy || !materialQuery.trim()} onClick={searchMaterials}><Search className="h-4 w-4 mr-1" />搜索</Button></div>
        <p className="text-xs text-slate-500">匹配 {optionTotal} 条，最多显示 80 条；过多时请缩小搜索范围。</p>
        <div className="max-h-64 overflow-y-auto border rounded-lg">{options.map(m => {
          const exists = addPosition?.materials.some(x => x.code === m.code)
          return <button key={m.record_id} disabled={busy || exists} onClick={() => setOption(m)} className={`w-full text-left p-3 border-b last:border-0 disabled:opacity-40 ${option?.record_id === m.record_id ? 'bg-blue-50 ring-1 ring-inset ring-blue-500' : 'hover:bg-slate-50'}`}>
            <p className="text-sm">{m.name} <span className="font-mono text-blue-700">{m.code}</span>{exists && '（已在本位置）'}</p><p className="text-xs text-slate-500">{text(m.maker)} · {text(m.model)}</p></button>
        })}</div>
        <Input maxLength={500} placeholder="替代用途或备注（可选）" value={note} onChange={e => setNote(e.target.value)} />
        <Button disabled={busy || !option} onClick={() => { if (option && addPosition) void change({ action: 'add', position_id: addPosition.id, code: option.code, record_id: option.record_id, note }) }}>{busy ? '处理中…' : '保存为待确认替代料'}</Button>
      </DialogContent>
    </Dialog>
  </div>
}
