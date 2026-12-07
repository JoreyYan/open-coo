'use client'

// 供应商列表(主数据维护 · W1)。数据在 Supabase 正式表 md_supplier,写入走 /api/erp/master/*(登录 + 主数据维护角色)。
// 付款方式决定对账规则;保存后对账档案 supplier_profile 由后端一并更新。
// 联系人可以有多个(supplier_contact),⭐默认联系人同步到主数据的 联系人/电话/邮箱。
import { useCallback, useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Factory, Loader2, RefreshCw, Search } from 'lucide-react'
import { ChangeLog, MasterMeta, MasterRow, MasterValue, useMasterApi, writeNote } from '@/lib/master-api'
import { FieldDef, MasterDialog } from '@/components/erp/master/MasterDialog'

type Values = Record<string, MasterValue>

const PAY_CLS: Record<string, string> = {
  '月结': 'bg-emerald-100 text-emerald-700',
  '款到发货': 'bg-amber-100 text-amber-700',
  '货到付款': 'bg-blue-100 text-blue-700',
  '预付款': 'bg-violet-100 text-violet-700',
}

const distinct = (rows: MasterRow[], key: string, extra: string[] = []) =>
  Array.from(new Set([...extra, ...rows.flatMap(r => {
    const v = r[key]
    return Array.isArray(v) ? v : v ? [String(v)] : []
  })])).sort()

function supplierFields(meta: MasterMeta | null, rows: MasterRow[], creating: boolean): FieldDef[] {
  const fields: FieldDef[] = [
    { section: '基本', key: 'name', label: '供应商名称', required: true, wide: true, hint: '下单、对账显示的名字,不能和别的供应商重名' },
    { section: '基本', key: 'full_name', label: '供应商全称', wide: true, hint: '营业执照上的全称' },
    { section: '基本', key: 'code', label: '供应商代码', placeholder: '如 00020004', hint: '不能重复' },
    { section: '基本', key: 'category', label: '供应商类别', type: 'combo',
      suggestions: distinct(rows, 'category', meta?.choices?.supplier_category || []),
      hint: '类别代码按类别自动带出(飞书公式)' },
    { section: '基本', key: 'business_scope', label: '主营业务范围', type: 'combo', suggestions: distinct(rows, 'business_scope') },
    { section: '基本', key: 'supply_tags', label: '供应标签', type: 'tags', suggestions: distinct(rows, 'supply_tags'),
      hint: '供应哪些物料(飞书「关联」多选)' },
    { section: '付款', key: 'payment_method', label: '付款方式', type: 'select', placeholder: '— 未设置 —',
      options: (meta?.choices?.payment_method || []).map(v => ({ value: v, label: v })) },
    { section: '付款', key: 'monthly_days', label: '月结天数', type: 'number', placeholder: '30',
      show: v => v.payment_method === '月结' },
  ]
  if (creating) {
    fields.push(
      { section: '默认联系人', key: 'contact', label: '联系人' },
      { section: '默认联系人', key: 'phone', label: '电话' },
      { section: '默认联系人', key: 'email', label: '邮箱', wide: true },
    )
  }
  fields.push({ section: '备注', key: 'remark', label: '备注', type: 'textarea', hint: '只存在 ERP 里,飞书供应商表没有这一列' })
  return fields
}

const pick = (row: MasterRow | null, fields: FieldDef[], extra: Values = {}): Values =>
  Object.fromEntries(fields.map(f => [f.key, (row?.[f.key] ?? extra[f.key] ?? (f.type === 'tags' ? [] : null)) as MasterValue]))

const payLabel = (x: MasterRow) =>
  x.payment_method === '月结' ? `月结${x.monthly_days || '?'}天` : (x.payment_method ? String(x.payment_method) : '未设置')

export default function SuppliersPage() {
  const api = useMasterApi()
  const [meta, setMeta] = useState<MasterMeta | null>(null)
  const [items, setItems] = useState<MasterRow[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [syncing, setSyncing] = useState(false)
  const [q, setQ] = useState('')
  const [showDisabled, setShowDisabled] = useState(false)
  const [editing, setEditing] = useState<{ row: MasterRow | null } | null>(null)
  const [log, setLog] = useState<ChangeLog[] | null>(null)
  const [toast, setToast] = useState('')
  const say = (m: string) => { setToast(m); setTimeout(() => setToast(''), 6000) }

  const load = useCallback(async () => {
    setLoading(true); setLoadError('')
    try {
      const [m, s] = await Promise.all([api.meta(), api.list('supplier')])
      setMeta(m); setItems(s.items)
    } catch (e) { setLoadError(e instanceof Error ? e.message : String(e)) }
    finally { setLoading(false) }
  }, [api])
  useEffect(() => { load() }, [load])

  const canEdit = Boolean(meta?.can_edit)
  const dupNames = useMemo(() => {
    const n: Record<string, number> = {}
    for (const s of items) if (!s.disabled && s.name) n[String(s.name).trim().toLowerCase()] = (n[String(s.name).trim().toLowerCase()] || 0) + 1
    return new Set(Object.keys(n).filter(k => n[k] > 1))
  }, [items])

  const view = useMemo(() => {
    const s = q.trim().toLowerCase()
    return items.filter(x => (showDisabled || !x.disabled) && (!s || [x.name, x.full_name, x.code, x.category, x.business_scope,
      x.contact, ...((x.supply_tags as string[]) || [])].some(v => String(v || '').toLowerCase().includes(s))))
  }, [items, q, showDisabled])

  const fields = useMemo(() => supplierFields(meta, items, !editing?.row), [meta, items, editing])

  async function openEdit(row: MasterRow | null) {
    setEditing({ row }); setLog(null)
    if (row) { try { setLog((await api.get('supplier', row.id)).log) } catch { setLog([]) } }
  }

  // 改了默认联系人会改到主数据(updated_at 变),这里跟着刷新,免得保存时报"刚被别人改过"
  async function refreshEditing(id: string) {
    try {
      const r = await api.get('supplier', id)
      setEditing(e => (e?.row?.id === id ? { row: { ...e.row, updated_at: r.item.updated_at } } : e))
      setLog(r.log)
    } catch { /* 下次保存时后端会再查 */ }
  }

  async function submit(changed: Values) {
    if (!editing) return
    const res = editing.row
      ? await api.update('supplier', editing.row.id, changed, editing.row.updated_at)
      : await api.create('supplier', changed)
    setEditing(null)
    say(`✅ ${writeNote(res)}${res.row?.category_code ? `,类别代码 ${res.row.category_code}` : ''}`)
    await load()
  }

  async function toggleDisabled(row: MasterRow) {
    let reason: string | undefined
    if (!row.disabled) {
      const r = window.prompt(`停用「${row.name || row.full_name}」?停用后下单、选厂商时选不到,历史单据和对账照常。\n可以写一句原因(可不填):`, '')
      if (r === null) return
      reason = r.trim() || undefined
    } else if (!window.confirm(`启用「${row.name || row.full_name}」?`)) return
    try {
      await api.setDisabled('supplier', row.id, !row.disabled, reason)
      say(row.disabled ? '✅ 已启用' : '✅ 已停用')
      await load()
    } catch (e) { say(`❌ ${e instanceof Error ? e.message : String(e)}`) }
  }

  async function syncProfiles() {
    setSyncing(true)
    try {
      const d = await fetch('/api/erp/suppliers/sync', { method: 'POST' }).then(r => r.json())
      say(d.success ? `✅ 对账档案已从飞书重新同步 ${d.count} 家` : `❌ ${d.error}`)
    } catch (e) { say(`❌ ${e instanceof Error ? e.message : String(e)}`) }
    finally { setSyncing(false) }
  }

  const labels = useMemo(() => {
    const out: Record<string, string> = { category_code: '类别代码', contact: '联系人', phone: '电话', email: '邮箱' }
    for (const f of supplierFields(meta, [], true)) out[f.key] = f.label
    return out
  }, [meta])

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-6xl mx-auto space-y-4">
        <div className="flex items-center gap-3 flex-wrap">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
          <div className="flex-1 min-w-[240px]">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
              <Factory className="h-6 w-6 text-amber-600" />供应商列表
            </h1>
            <p className="text-sm text-slate-500">
              {meta?.authority === 'md'
                ? 'ERP 为准:保存后立刻生效,飞书副本自动跟上'
                : '飞书仍为准:保存会先写飞书、再同步到 ERP'}
              {' · '}付款方式决定对账规则(月结N天/款到发货/货到付款/预付款)· 停用后选不到,历史单据和对账照常
            </p>
          </div>
          <Button onClick={syncProfiles} size="sm" variant="outline" disabled={syncing} className="gap-1"
            title="把飞书供应商表重新同步到对账用的供应商档案(付款方式、联系人)。在 ERP 里保存会自动同步,只有在飞书里直接改过才需要点">
            {syncing ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}同步对账档案
          </Button>
          {canEdit && (
            <Button onClick={() => openEdit(null)} size="sm" className="bg-amber-600 hover:bg-amber-700">+ 新增供应商</Button>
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
            <Input placeholder="搜名称 / 全称 / 代码 / 类别 / 主营 / 标签" value={q} onChange={e => setQ(e.target.value)} className="pl-9 h-9 bg-white" />
          </div>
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
                        <th className="text-left px-4 py-2.5 font-medium">供应商</th>
                        <th className="text-left px-3 py-2.5 font-medium w-24">代码</th>
                        <th className="text-left px-3 py-2.5 font-medium w-36">类别</th>
                        <th className="text-left px-3 py-2.5 font-medium w-36">主营 · 供应标签</th>
                        <th className="text-left px-3 py-2.5 font-medium w-28">付款方式</th>
                        <th className="text-left px-3 py-2.5 font-medium w-36">联系人</th>
                        <th className="text-left px-3 py-2.5 font-medium w-24">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {view.length === 0 && <tr><td colSpan={7} className="text-center py-10 text-slate-400">没有匹配的供应商</td></tr>}
                      {view.map(x => {
                        const tags = (x.supply_tags as string[]) || []
                        return (
                          <tr key={x.id} className={`border-t border-slate-100 hover:bg-slate-50/60 ${x.disabled ? 'text-slate-400' : ''}`}>
                            <td className="px-4 py-2">
                              <span className="text-slate-800">{x.name || <span className="text-slate-400">(无名称)</span>}</span>
                              {x.name && dupNames.has(String(x.name).trim().toLowerCase()) && (
                                <Badge className="ml-1 text-[10px] bg-red-100 text-red-700">重名</Badge>
                              )}
                              {x.disabled && <Badge className="ml-2 text-[10px] bg-slate-200 text-slate-600">已停用</Badge>}
                              {x.full_name && x.full_name !== x.name && <div className="text-[11px] text-slate-400">{x.full_name}</div>}
                            </td>
                            <td className="px-3 py-2 font-mono text-xs text-slate-500">{x.code || '—'}</td>
                            <td className="px-3 py-2 text-xs text-slate-500">
                              {x.category || '—'}{x.category_code ? <span className="font-mono text-slate-400"> {x.category_code}</span> : null}
                            </td>
                            <td className="px-3 py-2 text-xs text-slate-500">
                              {x.business_scope || (tags.length ? '' : '—')}
                              {tags.length > 0 && <div className="text-[10px] text-teal-700">{tags.join('、')}</div>}
                            </td>
                            <td className="px-3 py-2">
                              <Badge className={`text-[10px] ${PAY_CLS[String(x.payment_method)] || 'bg-slate-100 text-slate-500'}`}>{payLabel(x)}</Badge>
                            </td>
                            <td className="px-3 py-2 text-xs text-slate-500">{[x.contact, x.phone].filter(Boolean).join(' ') || '—'}</td>
                            <td className="px-3 py-2 space-x-2 whitespace-nowrap">
                              <button onClick={() => openEdit(x)} className="text-xs text-indigo-600 hover:underline">{canEdit ? '编辑' : '查看'}</button>
                              {canEdit && <button onClick={() => toggleDisabled(x)} className="text-xs text-slate-500 hover:underline">{x.disabled ? '启用' : '停用'}</button>}
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
      </div>

      {editing && (
        <MasterDialog
          wideDialog
          title={editing.row ? `编辑供应商 ${editing.row.code || ''}` : '新增供应商'}
          subtitle={editing.row ? undefined : '填了联系人会作为默认联系人;以后在编辑里可以加多个联系人'}
          fields={fields}
          initial={pick(editing.row, fields, editing.row ? {} : { payment_method: '款到发货' })}
          readOnly={!canEdit} log={editing.row ? log : undefined} labels={labels}
          extra={editing.row ? () => (
            <ContactsPanel rid={editing.row!.id} canEdit={canEdit} say={say}
              onDefaultChanged={() => refreshEditing(editing.row!.id)} />
          ) : undefined}
          onSubmit={submit} onClose={() => { setEditing(null); load() }} />
      )}
    </div>
  )
}

interface Contact { id: string; name: string; phone: string; email: string; role: string; is_default: boolean }

// 联系人(supplier_contact,可多个);⭐默认联系人同步到主数据的 联系人/电话/邮箱
function ContactsPanel({ rid, canEdit, say, onDefaultChanged }: {
  rid: string; canEdit: boolean; say: (m: string) => void; onDefaultChanged: () => void
}) {
  const [contacts, setContacts] = useState<Contact[] | null>(null)
  const [cName, setCName] = useState(''); const [cPhone, setCPhone] = useState('')
  const [cEmail, setCEmail] = useState(''); const [cRole, setCRole] = useState('')

  const load = useCallback(async () => {
    const d = await fetch(`/api/erp/suppliers/${rid}/contacts`).then(r => r.json()).catch(() => null)
    setContacts(d?.success ? d.items || [] : [])
  }, [rid])
  useEffect(() => { load() }, [load])

  async function post(path: string, body?: unknown) {
    const d = await fetch(`/api/erp/suppliers/${rid}/contacts${path}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined,
    }).then(r => r.json()).catch(e => ({ success: false, error: String(e) }))
    if (!d.success) say(`❌ ${d.error}`)
    return d
  }
  async function add() {
    if (!cName.trim()) { say('❌ 联系人姓名必填'); return }
    const first = (contacts || []).length === 0
    const d = await post('/add', { name: cName.trim(), phone: cPhone, email: cEmail, role: cRole })
    if (d.success) {
      setCName(''); setCPhone(''); setCEmail(''); setCRole('')
      await load()
      if (first) onDefaultChanged()
    }
  }
  async function setDefault(cid: string) {
    const d = await post(`/${cid}/set-default`)
    if (d.success) { say('✅ 默认联系人已更新(同步到主数据和飞书)'); await load(); onDefaultChanged() }
  }
  async function remove(c: Contact) {
    if (!window.confirm(`删除联系人「${c.name}」?`)) return
    const d = await post(`/${c.id}/delete`)
    if (d.success) { await load(); if (c.is_default) onDefaultChanged() }
  }

  return (
    <div className="border-t pt-3">
      <div className="text-sm font-medium text-slate-700 mb-2">联系人(可多个;⭐默认联系人同步到主数据和飞书)</div>
      <div className="space-y-1.5">
        {contacts === null && <div className="text-xs text-slate-400">加载中…</div>}
        {contacts?.length === 0 && <div className="text-xs text-slate-400">暂无联系人</div>}
        {(contacts || []).map(c => (
          <div key={c.id} className="flex flex-wrap items-center gap-2 text-xs bg-slate-50 rounded-md px-2.5 py-1.5">
            <button onClick={() => canEdit && !c.is_default && setDefault(c.id)} disabled={!canEdit}
              title={c.is_default ? '默认联系人' : '设为默认'} className={c.is_default ? '' : 'opacity-30 hover:opacity-100'}>⭐</button>
            <span className="font-medium text-slate-800">{c.name}</span>
            {c.role && <span className="text-slate-400">{c.role}</span>}
            {c.phone && <span className="font-mono text-slate-500">{c.phone}</span>}
            {c.email && <span className="font-mono text-slate-500">{c.email}</span>}
            {canEdit && <button onClick={() => remove(c)} className="ml-auto text-slate-300 hover:text-red-500">×</button>}
          </div>
        ))}
      </div>
      {canEdit && (
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-1.5 mt-2">
          <Input value={cName} onChange={e => setCName(e.target.value)} placeholder="姓名*" className="h-8 text-xs" />
          <Input value={cPhone} onChange={e => setCPhone(e.target.value)} placeholder="电话" className="h-8 text-xs" />
          <Input value={cEmail} onChange={e => setCEmail(e.target.value)} placeholder="邮箱" className="h-8 text-xs" />
          <div className="flex gap-1">
            <Input value={cRole} onChange={e => setCRole(e.target.value)} placeholder="角色" className="h-8 text-xs" />
            <Button size="sm" onClick={add} className="h-8 text-xs px-2">加</Button>
          </div>
        </div>
      )}
    </div>
  )
}
