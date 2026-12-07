'use client'

// 客户与收货地址(主数据维护 · W1)。数据在 Supabase 正式表 md_customer / md_customer_address,
// 写入走 /api/erp/master/*:飞书仍为准期间,保存会先写飞书再同步回来;客户代码由飞书自动编号。
import { useCallback, useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, ChevronDown, ChevronRight, Loader2, MapPin, Search, Users } from 'lucide-react'
import { ChangeLog, MasterMeta, MasterRow, MasterValue, useMasterApi, writeNote } from '@/lib/master-api'
import { FieldDef, MasterDialog } from '@/components/erp/master/MasterDialog'

const CUSTOMER_FIELDS: FieldDef[] = [
  { key: 'short_name', label: '简称', required: true, hint: '开单时下拉里显示的名字,不能和别的客户重复' },
  { key: 'full_name', label: '全称' },
  { key: 'name_en', label: '英文名', wide: true },
  { key: 'remark', label: '备注', type: 'textarea', hint: '只存在 ERP 里,飞书客户表没有这一列' },
]

function addressFields(customers: MasterRow[]): FieldDef[] {
  return [
    { key: 'customer_id', label: '客户', type: 'select', required: true, wide: true,
      options: customers.map(c => ({ value: c.id, label: `${c.short_name || c.full_name || c.id}${c.code ? `(${c.code})` : ''}` })) },
    { key: 'alias', label: '地址别名', placeholder: '如:苏州工厂' },
    { key: 'consignee', label: '收货人' },
    { key: 'phone', label: '收货电话' },
    { key: 'is_default', label: '默认地址', type: 'bool', placeholder: '开单时优先选这个' },
    { key: 'address_cn', label: '中文地址', type: 'textarea' },
    { key: 'address_en', label: '英文地址', type: 'textarea' },
    { key: 'remark', label: '备注', type: 'textarea' },
  ]
}

type Editing =
  | { kind: 'customer'; row: MasterRow | null }
  | { kind: 'address'; row: MasterRow | null; customerId?: string }

const pick = (row: MasterRow | null, fields: FieldDef[], extra: Record<string, MasterValue> = {}) =>
  Object.fromEntries(fields.map(f => [f.key, (row?.[f.key] ?? extra[f.key] ?? (f.type === 'bool' ? false : null)) as MasterValue]))

export default function CustomersPage() {
  const api = useMasterApi()
  const [meta, setMeta] = useState<MasterMeta | null>(null)
  const [customers, setCustomers] = useState<MasterRow[]>([])
  const [addresses, setAddresses] = useState<MasterRow[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [q, setQ] = useState('')
  const [showDisabled, setShowDisabled] = useState(false)
  const [open, setOpen] = useState<Record<string, boolean>>({})
  const [editing, setEditing] = useState<Editing | null>(null)
  const [log, setLog] = useState<ChangeLog[] | null>(null)
  const [toast, setToast] = useState('')

  const say = (m: string) => { setToast(m); setTimeout(() => setToast(''), 6000) }

  const load = useCallback(async () => {
    setLoading(true); setLoadError('')
    try {
      const [m, c, a] = await Promise.all([api.meta(), api.list('customer'), api.list('address')])
      setMeta(m); setCustomers(c.items); setAddresses(a.items)
    } catch (e) { setLoadError(e instanceof Error ? e.message : String(e)) }
    finally { setLoading(false) }
  }, [api])
  useEffect(() => { load() }, [load])

  const canEdit = Boolean(meta?.can_edit)
  const byCustomer = useMemo(() => {
    const m: Record<string, MasterRow[]> = {}
    for (const a of addresses) m[(a.customer_id as string) || ''] = [...(m[(a.customer_id as string) || ''] || []), a]
    return m
  }, [addresses])
  const known = useMemo(() => new Set(customers.map(c => c.id)), [customers])
  const orphans = useMemo(() => addresses.filter(a => !a.customer_id || !known.has(a.customer_id as string)), [addresses, known])

  const view = useMemo(() => {
    const s = q.trim().toLowerCase()
    return customers.filter(c => (showDisabled || !c.disabled) && (!s || [c.code, c.short_name, c.full_name, c.name_en]
      .some(v => String(v || '').toLowerCase().includes(s))
      || (byCustomer[c.id] || []).some(a => [a.alias, a.consignee, a.address_cn, a.address_en]
        .some(v => String(v || '').toLowerCase().includes(s)))))
  }, [customers, q, showDisabled, byCustomer])

  async function openEdit(e: Editing) {
    setEditing(e)
    setLog(null)
    if (e.row) {
      try { setLog((await api.get(e.kind, e.row.id)).log) } catch { setLog([]) }
    }
  }

  async function submit(changed: Record<string, MasterValue>) {
    if (!editing) return
    const res = editing.row
      ? await api.update(editing.kind, editing.row.id, changed, editing.row.updated_at)
      : await api.create(editing.kind, changed)
    setEditing(null)
    say(`✅ ${writeNote(res)}${!editing.row && editing.kind === 'customer' && res.row?.code ? `,客户代码 ${res.row.code}` : ''}`)
    if (editing.kind === 'address' && editing.row === null && res.row?.customer_id) {
      setOpen(o => ({ ...o, [res.row.customer_id as string]: true }))
    }
    await load()
  }

  async function toggleDisabled(kind: 'customer' | 'address', row: MasterRow) {
    const name = kind === 'customer' ? (row.short_name || row.full_name) : (row.alias || row.consignee || '这条地址')
    let reason: string | undefined
    if (!row.disabled) {
      const r = window.prompt(`停用「${name}」?停用后开新单选不到,历史单据照常显示。\n可以写一句原因(可不填):`, '')
      if (r === null) return
      reason = r.trim() || undefined
    } else if (!window.confirm(`启用「${name}」?`)) return
    try {
      await api.setDisabled(kind, row.id, !row.disabled, reason)
      say(row.disabled ? '✅ 已启用' : '✅ 已停用(开新单不再显示)')
      await load()
    } catch (e) { say(`❌ ${e instanceof Error ? e.message : String(e)}`) }
  }

  const labels = useMemo(() => {
    const out: Record<string, string> = { disabled: '停用', code: '客户代码' }
    for (const k of ['customer', 'address'] as const) {
      for (const [c, f] of Object.entries(meta?.fields?.[k] || {})) out[c] = f.label
    }
    return out
  }, [meta])

  const activeCustomers = customers.filter(c => !c.disabled)

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-6xl mx-auto space-y-4">
        <div className="flex items-center gap-3 flex-wrap">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
          <div className="flex-1 min-w-[240px]">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
              <Users className="h-6 w-6 text-indigo-600" />客户与收货地址
            </h1>
            <p className="text-sm text-slate-500">
              {meta?.authority === 'md'
                ? 'ERP 为准:保存后立刻生效,飞书副本自动跟上'
                : '飞书仍为准:保存会先写飞书、再同步到 ERP;客户代码由飞书自动编号'}
              {' · '}停用后开新单选不到,历史单据照常显示
            </p>
          </div>
          {canEdit && (
            <>
              <Button size="sm" variant="outline" onClick={() => openEdit({ kind: 'address', row: null })} className="gap-1">
                <MapPin className="h-4 w-4" />新增收货地址
              </Button>
              <Button size="sm" onClick={() => openEdit({ kind: 'customer', row: null })} className="bg-indigo-600 hover:bg-indigo-700">
                + 新增客户
              </Button>
            </>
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
            <Input placeholder="搜代码 / 简称 / 全称 / 收货人 / 地址" value={q} onChange={e => setQ(e.target.value)} className="pl-9 h-9 bg-white" />
          </div>
          <label className="flex items-center gap-1.5 text-sm text-slate-600">
            <input type="checkbox" checked={showDisabled} onChange={e => setShowDisabled(e.target.checked)} />显示已停用
          </label>
        </div>

        {loading ? <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
          : loadError ? <div className="p-4 rounded-md bg-red-50 text-red-700 text-sm">读取失败:{loadError}</div>
            : (
              <div className="bg-white rounded-xl shadow-sm overflow-hidden">
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[760px] text-sm">
                    <thead className="bg-slate-100 text-slate-600">
                      <tr>
                        <th className="w-8" />
                        <th className="text-left px-3 py-2.5 font-medium w-24">客户代码</th>
                        <th className="text-left px-3 py-2.5 font-medium">简称</th>
                        <th className="text-left px-3 py-2.5 font-medium">全称</th>
                        <th className="text-left px-3 py-2.5 font-medium">英文名</th>
                        <th className="text-left px-3 py-2.5 font-medium w-24">收货地址</th>
                        <th className="text-left px-3 py-2.5 font-medium w-28">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {view.length === 0 && (
                        <tr><td colSpan={7} className="text-center py-10 text-slate-400">没有匹配的客户</td></tr>
                      )}
                      {view.map(c => {
                        const addrs = (byCustomer[c.id] || []).filter(a => showDisabled || !a.disabled)
                        return (
                          <CustomerRows key={c.id} c={c} addrs={addrs} open={Boolean(open[c.id])} canEdit={canEdit}
                            onToggle={() => setOpen(o => ({ ...o, [c.id]: !o[c.id] }))}
                            onEdit={() => openEdit({ kind: 'customer', row: c })}
                            onDisable={() => toggleDisabled('customer', c)}
                            onAddAddress={() => openEdit({ kind: 'address', row: null, customerId: c.id })}
                            onEditAddress={a => openEdit({ kind: 'address', row: a })}
                            onDisableAddress={a => toggleDisabled('address', a)} />
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

        {!loading && orphans.length > 0 && (
          <div className="bg-white rounded-xl shadow-sm p-4">
            <div className="text-sm font-medium text-slate-700 mb-2">没有挂客户的收货地址({orphans.length})</div>
            <AddressTable addrs={orphans} canEdit={canEdit}
              onEdit={a => openEdit({ kind: 'address', row: a })} onDisable={a => toggleDisabled('address', a)} />
          </div>
        )}
      </div>

      {editing?.kind === 'customer' && (
        <MasterDialog
          title={editing.row ? `编辑客户 ${editing.row.code || ''}` : '新增客户'}
          subtitle={editing.row ? undefined : '客户代码由飞书自动编号,保存后显示'}
          fields={CUSTOMER_FIELDS} initial={pick(editing.row, CUSTOMER_FIELDS)} readOnly={!canEdit}
          log={editing.row ? log : undefined} labels={labels}
          onSubmit={submit} onClose={() => setEditing(null)} />
      )}
      {editing?.kind === 'address' && (
        <MasterDialog
          title={editing.row ? '编辑收货地址' : '新增收货地址'}
          fields={addressFields(editing.row ? customers.filter(c => !c.disabled || c.id === editing.row?.customer_id) : activeCustomers)}
          initial={pick(editing.row, addressFields(customers), { customer_id: editing.customerId ?? null })}
          readOnly={!canEdit} log={editing.row ? log : undefined} labels={labels}
          onSubmit={submit} onClose={() => setEditing(null)} />
      )}
    </div>
  )
}

function CustomerRows({ c, addrs, open, canEdit, onToggle, onEdit, onDisable, onAddAddress, onEditAddress, onDisableAddress }: {
  c: MasterRow; addrs: MasterRow[]; open: boolean; canEdit: boolean
  onToggle: () => void; onEdit: () => void; onDisable: () => void; onAddAddress: () => void
  onEditAddress: (a: MasterRow) => void; onDisableAddress: (a: MasterRow) => void
}) {
  return (
    <>
      <tr className={`border-t border-slate-100 hover:bg-slate-50/60 ${c.disabled ? 'text-slate-400' : ''}`}>
        <td className="pl-3">
          <button onClick={onToggle} className="text-slate-400 hover:text-slate-700" title="收货地址">
            {open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
          </button>
        </td>
        <td className="px-3 py-2 font-mono text-xs text-slate-500">{c.code || '—'}</td>
        <td className="px-3 py-2 font-medium">
          {c.short_name || <span className="text-slate-400">(无简称)</span>}
          {c.disabled && <Badge className="ml-2 text-[10px] bg-slate-200 text-slate-600">已停用</Badge>}
        </td>
        <td className="px-3 py-2 text-slate-600">{c.full_name || '—'}</td>
        <td className="px-3 py-2 text-slate-500 text-xs">{c.name_en || '—'}</td>
        <td className="px-3 py-2">
          <button onClick={onToggle} className="text-xs text-indigo-600 hover:underline">{addrs.length} 条</button>
        </td>
        <td className="px-3 py-2 space-x-2 whitespace-nowrap">
          <button onClick={onEdit} className="text-xs text-indigo-600 hover:underline">{canEdit ? '编辑' : '查看'}</button>
          {canEdit && (
            <button onClick={onDisable} className="text-xs text-slate-500 hover:underline">{c.disabled ? '启用' : '停用'}</button>
          )}
        </td>
      </tr>
      {open && (
        <tr className="bg-slate-50/70">
          <td />
          <td colSpan={6} className="px-3 py-2">
            <AddressTable addrs={addrs} canEdit={canEdit} onEdit={onEditAddress} onDisable={onDisableAddress} />
            {canEdit && !c.disabled && (
              <button onClick={onAddAddress} className="mt-2 text-xs text-indigo-600 hover:underline">+ 给这个客户加收货地址</button>
            )}
          </td>
        </tr>
      )}
    </>
  )
}

function AddressTable({ addrs, canEdit, onEdit, onDisable }: {
  addrs: MasterRow[]; canEdit: boolean; onEdit: (a: MasterRow) => void; onDisable: (a: MasterRow) => void
}) {
  if (addrs.length === 0) return <div className="text-xs text-slate-400 py-1">还没有收货地址</div>
  return (
    <div className="space-y-1.5">
      {addrs.map(a => (
        <div key={a.id} className={`flex flex-wrap items-start gap-x-3 gap-y-0.5 text-xs bg-white rounded-md border px-2.5 py-1.5 ${a.disabled ? 'text-slate-400' : 'text-slate-700'}`}>
          <span className="font-medium">{a.alias || '(无别名)'}</span>
          {a.is_default && <Badge className="text-[10px] bg-emerald-100 text-emerald-700">默认</Badge>}
          {a.disabled && <Badge className="text-[10px] bg-slate-200 text-slate-600">已停用</Badge>}
          <span>{[a.consignee, a.phone].filter(Boolean).join(' ') || '—'}</span>
          <span className="basis-full sm:basis-auto sm:flex-1 min-w-0 break-words">
            {[a.address_cn, a.address_en].filter(Boolean).join(' / ') || '—'}
          </span>
          <span className="space-x-2 whitespace-nowrap">
            <button onClick={() => onEdit(a)} className="text-indigo-600 hover:underline">{canEdit ? '编辑' : '查看'}</button>
            {canEdit && <button onClick={() => onDisable(a)} className="text-slate-500 hover:underline">{a.disabled ? '启用' : '停用'}</button>}
          </span>
        </div>
      ))}
    </div>
  )
}
