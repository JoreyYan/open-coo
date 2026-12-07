'use client'

// 产品型号(主数据维护 · W1)。数据在 Supabase 正式表 md_product,写入走 /api/erp/master/*。
// 流水号是飞书「自动编号」、产品料号是飞书公式:新建时保存后由飞书发流水号,页面上先按同一公式预览料号。
import { useCallback, useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Boxes, Loader2, Search } from 'lucide-react'
import {
  ChangeLog, MasterMeta, MasterRow, MasterValue, PartNoPreview, useMasterApi, writeNote,
} from '@/lib/master-api'
import { FieldDef, MasterDialog } from '@/components/erp/master/MasterDialog'

type Api = ReturnType<typeof useMasterApi>
type Values = Record<string, MasterValue>

const STATUS_CLS: Record<string, string> = {
  '量产': 'bg-emerald-100 text-emerald-700', '小批量': 'bg-amber-100 text-amber-700', '结束': 'bg-slate-200 text-slate-500',
}

function productFields(meta: MasterMeta | null, customers: MasterRow[], tags: string[]): FieldDef[] {
  const opts = (k: string) => (meta?.choices?.[k] || []).map(v => ({ value: v, label: v }))
  return [
    { section: '基本', key: 'name', label: '产品名称', required: true, wide: true },
    { section: '基本', key: 'form', label: '产品形态', type: 'select', required: true, options: opts('form') },
    { section: '基本', key: 'winding', label: '绕线方式', type: 'select', required: true, options: opts('winding') },
    { section: '基本', key: 'status', label: '状态', type: 'select', options: opts('status'), placeholder: '— 未填 —' },
    { section: '基本', key: 'register_date', label: '创建时间', type: 'date', hint: '料号里的年份取这一天;新建不填就是今天' },
    { section: '基本', key: 'customer_ids', label: '客户', type: 'multi', placeholder: '输入客户简称查找',
      options: customers.map(c => ({ value: c.id, label: `${c.short_name || c.full_name || c.id}${c.code ? `(${c.code})` : ''}`, disabled: Boolean(c.disabled) })) },
    { section: '料号', key: 'manual_part_no', label: '手动料号', hint: '填了就用它当产品料号;不填用自动料号' },
    { section: '料号', key: 'parasitic_part_no', label: '寄生料号', hint: '沿用别的料号:取前 10 位 + 重大版本号' },
    { section: '料号', key: 'parasitic_use_count', label: '寄生料号使用次数', type: 'number', hint: '决定重大版本号:0 次 B、1 次 C…(只在有寄生料号时用)' },
    { section: '料号', key: 'exclude_parasitic_serial', label: '排除寄生流水号', type: 'number' },
    { section: '报关与出货', key: 'customs_name', label: '报关品名' },
    { section: '报关与出货', key: 'name_en', label: '英文品名' },
    { section: '报关与出货', key: 'hs_code', label: 'HS 编码' },
    { section: '报关与出货', key: 'material', label: '材质' },
    { section: '报关与出货', key: 'net_kg', label: '单件净重(kg)', type: 'number' },
    { section: '报关与出货', key: 'gross_kg', label: '单件毛重(kg)', type: 'number' },
    { section: '报关与出货', key: 'customer_part_no', label: '客户料号' },
    { section: '其他', key: 'approval_doc', label: '承认书' },
    { section: '其他', key: 'usage', label: '用途' },
    { section: '其他', key: 'component_tags', label: '组成物料标签', type: 'tags', suggestions: tags },
    { section: '其他', key: 'remark', label: '说明', type: 'textarea' },
  ]
}

const pick = (row: MasterRow | null, fields: FieldDef[]): Values =>
  Object.fromEntries(fields.map(f => [f.key, (row?.[f.key] ?? (f.type === 'multi' || f.type === 'tags' ? [] : null)) as MasterValue]))

export default function ProductsPage() {
  const api = useMasterApi()
  const [meta, setMeta] = useState<MasterMeta | null>(null)
  const [items, setItems] = useState<MasterRow[]>([])
  const [customers, setCustomers] = useState<MasterRow[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [q, setQ] = useState('')
  const [status, setStatus] = useState('')
  const [showDisabled, setShowDisabled] = useState(false)
  const [editing, setEditing] = useState<{ row: MasterRow | null } | null>(null)
  const [log, setLog] = useState<ChangeLog[] | null>(null)
  const [toast, setToast] = useState('')
  const say = (m: string) => { setToast(m); setTimeout(() => setToast(''), 8000) }

  const load = useCallback(async () => {
    setLoading(true); setLoadError('')
    try {
      const [m, p, c] = await Promise.all([api.meta(), api.list('product'), api.list('customer')])
      setMeta(m); setItems(p.items); setCustomers(c.items)
    } catch (e) { setLoadError(e instanceof Error ? e.message : String(e)) }
    finally { setLoading(false) }
  }, [api])
  useEffect(() => { load() }, [load])

  const canEdit = Boolean(meta?.can_edit)
  const customerName = useMemo(() => new Map(customers.map(c => [c.id, String(c.short_name || c.full_name || c.id)])), [customers])
  const tags = useMemo(() => Array.from(new Set(items.flatMap(p => (p.component_tags as string[]) || []))).sort(), [items])
  const fields = useMemo(() => productFields(meta, customers, tags), [meta, customers, tags])
  const dupPartNos = useMemo(() => {
    const n: Record<string, number> = {}
    for (const p of items) if (!p.disabled && p.part_no) n[String(p.part_no).toLowerCase()] = (n[String(p.part_no).toLowerCase()] || 0) + 1
    return new Set(Object.keys(n).filter(k => n[k] > 1))
  }, [items])

  const view = useMemo(() => {
    const s = q.trim().toLowerCase()
    return items.filter(p => (showDisabled || !p.disabled)
      && (!status || (status === '-' ? !p.status : p.status === status))
      && (!s || [p.part_no, p.auto_part_no, p.name, p.customer_part_no, p.customs_name, p.name_en,
        ...((p.customer_ids as string[]) || []).map(i => customerName.get(i))]
        .some(v => String(v || '').toLowerCase().includes(s))))
  }, [items, q, status, showDisabled, customerName])

  async function openEdit(row: MasterRow | null) {
    setEditing({ row }); setLog(null)
    if (row) { try { setLog((await api.get('product', row.id)).log) } catch { setLog([]) } }
  }

  async function submit(changed: Values) {
    if (!editing) return
    const res = editing.row
      ? await api.update('product', editing.row.id, changed, editing.row.updated_at)
      : await api.create('product', changed)
    setEditing(null)
    say(`✅ ${writeNote(res)}${res.row?.part_no ? `,产品料号 ${res.row.part_no}` : ''}${!editing.row && res.row?.serial_no ? `(流水号 ${String(res.row.serial_no).padStart(4, '0')})` : ''}`)
    await load()
  }

  async function toggleDisabled(row: MasterRow) {
    let reason: string | undefined
    if (!row.disabled) {
      const r = window.prompt(`停用「${row.name || row.part_no}」?停用后开新单、选物料时选不到,历史单据照常显示。\n可以写一句原因(可不填):`, '')
      if (r === null) return
      reason = r.trim() || undefined
    } else if (!window.confirm(`启用「${row.name || row.part_no}」?`)) return
    try {
      await api.setDisabled('product', row.id, !row.disabled, reason)
      say(row.disabled ? '✅ 已启用' : '✅ 已停用')
      await load()
    } catch (e) { say(`❌ ${e instanceof Error ? e.message : String(e)}`) }
  }

  const labels = useMemo(() => {
    const out: Record<string, string> = { part_no: '产品料号', auto_part_no: '自动料号', major_version: '重大版本号', serial_no: '流水号' }
    for (const f of fields) out[f.key] = f.label
    return out
  }, [fields])
  const names = (k: string, v: MasterValue) =>
    k === 'customer_ids' && Array.isArray(v) ? v.map(i => customerName.get(i) || i) : v

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-6xl mx-auto space-y-4">
        <div className="flex items-center gap-3 flex-wrap">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
          <div className="flex-1 min-w-[240px]">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
              <Boxes className="h-6 w-6 text-indigo-600" />产品型号
            </h1>
            <p className="text-sm text-slate-500">
              {meta?.authority === 'md'
                ? 'ERP 为准:保存后立刻生效,飞书副本自动跟上'
                : '飞书仍为准:保存会先写飞书、再同步到 ERP'}
              {' · '}流水号由飞书自动编号,产品料号按飞书公式生成 · 停用后选不到,历史单据照常显示
            </p>
          </div>
          {canEdit && (
            <Button size="sm" onClick={() => openEdit(null)} className="bg-indigo-600 hover:bg-indigo-700">+ 新增产品</Button>
          )}
        </div>

        {toast && <div className="p-3 bg-slate-800 text-white rounded-md text-sm">{toast}</div>}
        {meta && !canEdit && (
          <div className="p-3 rounded-md bg-amber-50 text-amber-800 text-sm">
            只读:要新建或修改,请找管理员在「设置 → 权限管理」把你加进「主数据维护」。
          </div>
        )}

        <div className="flex items-center gap-3 flex-wrap">
          <div className="relative w-full max-w-md">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
            <Input placeholder="搜料号 / 名称 / 客户 / 客户料号 / 报关品名" value={q} onChange={e => setQ(e.target.value)} className="pl-9 h-9 bg-white" />
          </div>
          <select value={status} onChange={e => setStatus(e.target.value)} className="h-9 border rounded-md px-2 text-sm bg-white">
            <option value="">全部状态</option>
            {(meta?.choices?.status || []).map(s => <option key={s} value={s}>{s}</option>)}
            <option value="-">未填状态</option>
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
                  <table className="w-full min-w-[860px] text-sm">
                    <thead className="bg-slate-100 text-slate-600">
                      <tr>
                        <th className="text-left px-3 py-2.5 font-medium w-40">产品料号</th>
                        <th className="text-left px-3 py-2.5 font-medium">产品名称</th>
                        <th className="text-left px-3 py-2.5 font-medium w-40">形态 · 绕线</th>
                        <th className="text-left px-3 py-2.5 font-medium w-20">状态</th>
                        <th className="text-left px-3 py-2.5 font-medium w-40">客户</th>
                        <th className="text-left px-3 py-2.5 font-medium w-24">创建时间</th>
                        <th className="text-left px-3 py-2.5 font-medium w-24">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {view.length === 0 && <tr><td colSpan={7} className="text-center py-10 text-slate-400">没有匹配的产品</td></tr>}
                      {view.map(p => (
                        <tr key={p.id} className={`border-t border-slate-100 hover:bg-slate-50/60 ${p.disabled ? 'text-slate-400' : ''}`}>
                          <td className="px-3 py-2 font-mono text-xs">
                            {p.part_no || '—'}
                            {p.part_no && dupPartNos.has(String(p.part_no).toLowerCase()) && (
                              <Badge className="ml-1 text-[10px] bg-red-100 text-red-700">料号重复</Badge>
                            )}
                            {p.manual_part_no ? <div className="text-[10px] text-slate-400">手动料号</div> : null}
                          </td>
                          <td className="px-3 py-2 font-medium">
                            {p.name || <span className="text-slate-400">(无名称)</span>}
                            {p.disabled && <Badge className="ml-2 text-[10px] bg-slate-200 text-slate-600">已停用</Badge>}
                          </td>
                          <td className="px-3 py-2 text-xs text-slate-600">{[p.form, p.winding].filter(Boolean).join(' · ') || '—'}</td>
                          <td className="px-3 py-2">
                            {p.status ? <Badge className={`text-[10px] ${STATUS_CLS[String(p.status)] || 'bg-slate-100'}`}>{p.status}</Badge> : <span className="text-xs text-slate-300">—</span>}
                          </td>
                          <td className="px-3 py-2 text-xs text-slate-600">
                            {((p.customer_ids as string[]) || []).map(i => customerName.get(i) || '(找不到)').join('、') || '—'}
                          </td>
                          <td className="px-3 py-2 text-xs text-slate-500">{p.register_date || '—'}</td>
                          <td className="px-3 py-2 space-x-2 whitespace-nowrap">
                            <button onClick={() => openEdit(p)} className="text-xs text-indigo-600 hover:underline">{canEdit ? '编辑' : '查看'}</button>
                            {canEdit && <button onClick={() => toggleDisabled(p)} className="text-xs text-slate-500 hover:underline">{p.disabled ? '启用' : '停用'}</button>}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
      </div>

      {editing && (
        <MasterDialog
          wideDialog
          title={editing.row ? `编辑产品 ${editing.row.part_no || ''}` : '新增产品'}
          subtitle={editing.row
            ? `流水号 ${editing.row.serial_no != null ? String(editing.row.serial_no).padStart(4, '0') : '—'}(飞书自动编号,不能改)`
            : '流水号保存后由飞书发;下面先按飞书公式预览料号'}
          fields={fields}
          initial={pick(editing.row, fields)} readOnly={!canEdit}
          log={editing.row ? log : undefined} labels={labels} logNames={names}
          extra={values => <PartNoPreviewBox api={api} values={values} id={editing.row?.id} />} extraOnTop
          onSubmit={submit} onClose={() => setEditing(null)} />
      )}
    </div>
  )
}

// 料号预览:边填边算(后端用和飞书公式一样的规则),并提示和别的产品料号重复
function PartNoPreviewBox({ api, values, id }: { api: Api; values: Values; id?: string }) {
  const keys = ['form', 'winding', 'register_date', 'manual_part_no', 'parasitic_part_no', 'parasitic_use_count']
  const sig = JSON.stringify(keys.map(k => values[k] ?? null))
  const [res, setRes] = useState<PartNoPreview | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let alive = true
    const t = setTimeout(async () => {
      setBusy(true)
      try {
        const v = Object.fromEntries(keys.map((k, i) => [k, JSON.parse(sig)[i]]))
        const r = await api.previewProduct(v, id)
        if (alive) { setRes(r); setErr('') }
      } catch (e) { if (alive) setErr(e instanceof Error ? e.message : String(e)) }
      finally { if (alive) setBusy(false) }
    }, 350)
    return () => { alive = false; clearTimeout(t) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sig, id, api])
  const incomplete = !id && (!values.form || !values.winding) && !values.manual_part_no && !values.parasitic_part_no
  return (
    <div className="rounded-lg border border-indigo-100 bg-indigo-50/50 px-3 py-2.5 text-sm">
      <div className="flex items-center gap-2 text-xs text-slate-500">
        料号预览{busy && <Loader2 className="h-3 w-3 animate-spin" />}
      </div>
      {err ? <div className="text-xs text-red-600 mt-1">{err}</div> : res && (
        <>
          <div className="font-mono text-lg text-slate-900 mt-0.5">{res.part_no || '—'}</div>
          <div className="text-xs text-slate-500 mt-0.5 space-x-3">
            <span>自动料号 <span className="font-mono">{res.auto_part_no || '—'}</span></span>
            <span>重大版本号 {res.major_version}</span>
            <span>流水号 {res.serial_no != null ? String(res.serial_no).padStart(4, '0') : '—'}{res.serial_estimated ? '(预计,以飞书实际发号为准)' : ''}</span>
          </div>
          {incomplete && <div className="text-xs text-amber-700 mt-1">选好产品形态和绕线方式后才是完整料号</div>}
          {res.duplicate && (
            <div className={`text-xs mt-1 ${res.duplicate.blocks ? 'text-red-600' : 'text-amber-700'}`}>
              和「{res.duplicate.name || '未命名'}」的料号 {res.duplicate.part_no} 重复
              {res.duplicate.blocks ? ',保存会被拦' : '(原来就重复;不改料号的话保存不受影响)'}
            </div>
          )}
          {Object.values(res.errors || {}).map(m => <div key={m} className="text-xs text-red-600 mt-1">{m}</div>)}
        </>
      )}
    </div>
  )
}
