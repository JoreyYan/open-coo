'use client'

// 子件资料(主数据维护 · W1)。数据在 Supabase 正式表 md_subitem,写入走 /api/erp/master/*。
// 这里只改资料:新建子件走「原材料子件承认申请」审批(ZB 号由飞书自动编号);
// 改名也在申请页走改名(子件管理角色、要写原因、留改名记录),这里名称只读。
import { useCallback, useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Layers, Loader2, Search } from 'lucide-react'
import { ChangeLog, MasterMeta, MasterRow, MasterValue, useMasterApi, writeNote } from '@/lib/master-api'
import { FieldDef, MasterDialog } from '@/components/erp/master/MasterDialog'

type Values = Record<string, MasterValue>

const distinct = (rows: MasterRow[], key: string) =>
  Array.from(new Set(rows.flatMap(r => {
    const v = r[key]
    return Array.isArray(v) ? v : v ? [String(v)] : []
  }))).sort()

function subitemFields(meta: MasterMeta | null, self: MasterRow | null, rows: MasterRow[],
  suppliers: MasterRow[], products: MasterRow[]): FieldDef[] {
  return [
    { section: '基本', key: 'name', label: '子件名称', type: 'readonly', wide: true,
      hint: '改名请到「原材料子件承认申请」走改名(要写原因,留改名记录)' },
    { section: '基本', key: 'category', label: '类型', type: 'combo', suggestions: distinct(rows, 'category'),
      hint: '飞书单选;填新的会在飞书里多出一个选项' },
    { section: '基本', key: 'self_procured', label: '是否自采', type: 'select', placeholder: '— 未填 —',
      options: (meta?.choices?.self_procured || []).map(v => ({ value: v, label: v })) },
    { section: '基本', key: 'product_supplier', label: '产品供应商', wide: true },
    { section: '基本', key: 'maker_part_no', label: '生产厂家料号' },
    { section: '基本', key: 'foundry_part_no', label: '代工厂流转料号' },
    { section: '关联', key: 'maker_ids', label: '生产厂商', type: 'multi', placeholder: '输入供应商名称或代码查找',
      options: suppliers.map(s => ({ value: s.id, label: `${s.name || s.full_name || '(无名称)'}${s.code ? `(${s.code})` : ''}`, disabled: Boolean(s.disabled) })) },
    { section: '关联', key: 'product_ids', label: '关联产品', type: 'multi', placeholder: '输入料号或产品名称查找',
      options: products.map(p => ({ value: p.id, label: `${p.part_no || ''} ${p.name || ''}`.trim() || p.id, disabled: Boolean(p.disabled) })) },
    { section: '关联', key: 'product_tags', label: '从属产品标签', type: 'tags', suggestions: distinct(rows, 'product_tags') },
    { section: '关联', key: 'parent_id', label: '父记录', type: 'select', wide: true, placeholder: '— 无 —',
      options: rows.filter(r => r.id !== self?.id).map(r => ({ value: r.id, label: `${r.zb_code || ''} ${r.name || ''}`.trim(), disabled: Boolean(r.disabled) })) },
    { section: '规格与资料', key: 'temp_flame_grade', label: '温度 | 阻燃等级', type: 'combo', suggestions: distinct(rows, 'temp_flame_grade') },
    { section: '规格与资料', key: 'ul_file_no', label: 'UL FILE NO' },
    { section: '规格与资料', key: 'approval_doc', label: '承认书' },
    { section: '规格与资料', key: 'lead_weeks', label: '备料周期(周)', type: 'number' },
    { section: '规格与资料', key: 'process_note', label: '工艺说明', type: 'textarea' },
    { section: '旧字段', key: 'legacy_stock_qty', label: '在库数量(飞书旧字段)', type: 'readonly',
      hint: '库存以仓库表为准,这里只显示' },
  ]
}

const pick = (row: MasterRow | null, fields: FieldDef[]): Values =>
  Object.fromEntries(fields.map(f => [f.key, (row?.[f.key] ?? (f.type === 'multi' || f.type === 'tags' ? [] : null)) as MasterValue]))

export default function SubitemsPage() {
  const api = useMasterApi()
  const [meta, setMeta] = useState<MasterMeta | null>(null)
  const [items, setItems] = useState<MasterRow[]>([])
  const [suppliers, setSuppliers] = useState<MasterRow[]>([])
  const [products, setProducts] = useState<MasterRow[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [q, setQ] = useState('')
  const [product, setProduct] = useState('')
  const [showDisabled, setShowDisabled] = useState(false)
  const [limit, setLimit] = useState(100)
  const [editing, setEditing] = useState<MasterRow | null>(null)
  const [log, setLog] = useState<ChangeLog[] | null>(null)
  const [toast, setToast] = useState('')
  const say = (m: string) => { setToast(m); setTimeout(() => setToast(''), 6000) }

  const load = useCallback(async () => {
    setLoading(true); setLoadError('')
    try {
      const [m, z, s, p] = await Promise.all([api.meta(), api.list('subitem'), api.list('supplier'), api.list('product')])
      setMeta(m); setItems(z.items); setSuppliers(s.items); setProducts(p.items)
    } catch (e) { setLoadError(e instanceof Error ? e.message : String(e)) }
    finally { setLoading(false) }
  }, [api])
  useEffect(() => { load() }, [load])

  const canEdit = Boolean(meta?.can_edit)
  const supplierName = useMemo(() => new Map(suppliers.map(s => [s.id, String(s.name || s.full_name || s.id)])), [suppliers])
  const productName = useMemo(() => new Map(products.map(p => [p.id, String(p.name || p.part_no || p.id)])), [products])
  const subitemName = useMemo(() => new Map(items.map(z => [z.id, `${z.zb_code || ''} ${z.name || ''}`.trim()])), [items])

  const view = useMemo(() => {
    const s = q.trim().toLowerCase()
    return items.filter(z => (showDisabled || !z.disabled)
      && (!product || ((z.product_ids as string[]) || []).includes(product))
      && (!s || [z.zb_code, z.name, z.category, z.product_supplier, z.maker_part_no, z.foundry_part_no, z.ul_file_no,
        ...((z.product_tags as string[]) || []),
        ...((z.maker_ids as string[]) || []).map(i => supplierName.get(i)),
        ...((z.product_ids as string[]) || []).map(i => productName.get(i))]
        .some(v => String(v || '').toLowerCase().includes(s))))
  }, [items, q, product, showDisabled, supplierName, productName])
  useEffect(() => { setLimit(100) }, [q, product, showDisabled])

  const fields = useMemo(() => subitemFields(meta, editing, items, suppliers, products), [meta, editing, items, suppliers, products])

  async function openEdit(row: MasterRow) {
    setEditing(row); setLog(null)
    try { setLog((await api.get('subitem', row.id)).log) } catch { setLog([]) }
  }

  async function submit(changed: Values) {
    if (!editing) return
    const res = await api.update('subitem', editing.id, changed, editing.updated_at)
    setEditing(null)
    say(`✅ ${writeNote(res)}`)
    await load()
  }

  async function toggleDisabled(row: MasterRow) {
    let reason: string | undefined
    if (!row.disabled) {
      const r = window.prompt(`停用「${row.zb_code} ${row.name || ''}」?停用后下单、绑 BOM 时选不到,历史单据和库存照常显示。\n可以写一句原因(可不填):`, '')
      if (r === null) return
      reason = r.trim() || undefined
    } else if (!window.confirm(`启用「${row.zb_code} ${row.name || ''}」?`)) return
    try {
      await api.setDisabled('subitem', row.id, !row.disabled, reason)
      say(row.disabled ? '✅ 已启用' : '✅ 已停用')
      await load()
    } catch (e) { say(`❌ ${e instanceof Error ? e.message : String(e)}`) }
  }

  const labels = useMemo(() => Object.fromEntries(fields.map(f => [f.key, f.label])), [fields])
  const names = (k: string, v: MasterValue): MasterValue => {
    const m = k === 'maker_ids' ? supplierName : k === 'product_ids' ? productName : k === 'parent_id' ? subitemName : null
    if (!m) return v
    return Array.isArray(v) ? v.map(i => m.get(i) || i) : typeof v === 'string' ? (m.get(v) || v) : v
  }
  const productOptions = useMemo(() => products.filter(p => !p.disabled)
    .map(p => ({ value: p.id, label: `${p.part_no || ''} ${p.name || ''}`.trim() })), [products])

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-6xl mx-auto space-y-4">
        <div className="flex items-center gap-3 flex-wrap">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
          <div className="flex-1 min-w-[240px]">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
              <Layers className="h-6 w-6 text-indigo-600" />子件资料
            </h1>
            <p className="text-sm text-slate-500">
              {meta?.authority === 'md'
                ? 'ERP 为准:保存后立刻生效,飞书副本自动跟上'
                : '飞书仍为准:保存会先写飞书、再同步到 ERP'}
              {' · '}新建和改名走<Link href="/erp/subitem-apply" className="text-indigo-600 hover:underline">原材料子件承认申请</Link>
            </p>
          </div>
        </div>

        {toast && <div className="p-3 bg-slate-800 text-white rounded-md text-sm">{toast}</div>}
        {meta && !canEdit && (
          <div className="p-3 rounded-md bg-amber-50 text-amber-800 text-sm">
            只读:要修改,请找管理员在「设置 → 权限管理」把你加进「主数据维护」。
          </div>
        )}

        <div className="flex items-center gap-3 flex-wrap">
          <div className="relative w-full max-w-md">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
            <Input placeholder="搜 ZB 号 / 名称 / 类型 / 厂商 / 料号 / 标签" value={q} onChange={e => setQ(e.target.value)} className="pl-9 h-9 bg-white" />
          </div>
          <select value={product} onChange={e => setProduct(e.target.value)} className="h-9 border rounded-md px-2 text-sm bg-white max-w-[260px]">
            <option value="">全部产品</option>
            {productOptions.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
          <label className="flex items-center gap-1.5 text-sm text-slate-600">
            <input type="checkbox" checked={showDisabled} onChange={e => setShowDisabled(e.target.checked)} />显示已停用
          </label>
          {!loading && <span className="text-xs text-slate-400">{view.length} / {items.length}</span>}
        </div>

        {loading ? <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
          : loadError ? <div className="p-4 rounded-md bg-red-50 text-red-700 text-sm">读取失败:{loadError}</div>
            : (
              <div className="bg-white rounded-xl shadow-sm overflow-hidden">
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[900px] text-sm">
                    <thead className="bg-slate-100 text-slate-600">
                      <tr>
                        <th className="text-left px-3 py-2.5 font-medium w-28">ZB 编号</th>
                        <th className="text-left px-3 py-2.5 font-medium">子件名称</th>
                        <th className="text-left px-3 py-2.5 font-medium w-28">类型</th>
                        <th className="text-left px-3 py-2.5 font-medium w-48">关联产品</th>
                        <th className="text-left px-3 py-2.5 font-medium w-40">生产厂商</th>
                        <th className="text-left px-3 py-2.5 font-medium w-24">是否自采</th>
                        <th className="text-left px-3 py-2.5 font-medium w-16">备料(周)</th>
                        <th className="text-left px-3 py-2.5 font-medium w-24">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {view.length === 0 && <tr><td colSpan={8} className="text-center py-10 text-slate-400">没有匹配的子件</td></tr>}
                      {view.slice(0, limit).map(z => {
                        const prods = ((z.product_ids as string[]) || []).map(i => productName.get(i) || i)
                        return (
                          <tr key={z.id} className={`border-t border-slate-100 hover:bg-slate-50/60 ${z.disabled ? 'text-slate-400' : ''}`}>
                            <td className="px-3 py-2 font-mono text-xs text-slate-500">{z.zb_code || '—'}</td>
                            <td className="px-3 py-2">
                              <span className="font-medium">{z.name || <span className="text-slate-400">(无名称)</span>}</span>
                              {z.disabled && <Badge className="ml-2 text-[10px] bg-slate-200 text-slate-600">已停用</Badge>}
                              {((z.product_tags as string[]) || []).length > 0 && (
                                <div className="text-[10px] text-teal-700">{((z.product_tags as string[]) || []).join('、')}</div>
                              )}
                            </td>
                            <td className="px-3 py-2 text-xs text-slate-600 whitespace-pre-line">{z.category || '—'}</td>
                            <td className="px-3 py-2 text-xs text-slate-600" title={prods.join('、')}>
                              {prods.slice(0, 2).join('、') || '—'}{prods.length > 2 && ` 等 ${prods.length} 个`}
                            </td>
                            <td className="px-3 py-2 text-xs text-slate-600">
                              {((z.maker_ids as string[]) || []).map(i => supplierName.get(i) || i).join('、') || '—'}
                            </td>
                            <td className="px-3 py-2 text-xs text-slate-600">{z.self_procured || '—'}</td>
                            <td className="px-3 py-2 text-xs text-slate-600">{z.lead_weeks ?? '—'}</td>
                            <td className="px-3 py-2 space-x-2 whitespace-nowrap">
                              <button onClick={() => openEdit(z)} className="text-xs text-indigo-600 hover:underline">{canEdit ? '编辑' : '查看'}</button>
                              {canEdit && <button onClick={() => toggleDisabled(z)} className="text-xs text-slate-500 hover:underline">{z.disabled ? '启用' : '停用'}</button>}
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
                {view.length > limit && (
                  <div className="text-center py-3 border-t">
                    <button onClick={() => setLimit(l => l + 200)} className="text-sm text-indigo-600 hover:underline">
                      再显示 {Math.min(200, view.length - limit)} 条(共 {view.length})
                    </button>
                  </div>
                )}
              </div>
            )}
      </div>

      {editing && (
        <MasterDialog
          wideDialog
          title={`编辑子件 ${editing.zb_code || ''}`}
          subtitle="ZB 编号由飞书自动编号,不能改"
          fields={fields} initial={pick(editing, fields)} readOnly={!canEdit}
          log={log} labels={labels} logNames={names}
          onSubmit={submit} onClose={() => setEditing(null)} />
      )}
    </div>
  )
}
