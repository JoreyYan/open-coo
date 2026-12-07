'use client'

// 出货主体(主数据维护 · W1):出货单 / 报价单抬头用的我方公司。数据在 md_seller,写入走 /api/erp/master/*。
import { useCallback, useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Building2, Loader2 } from 'lucide-react'
import { ChangeLog, MasterMeta, MasterRow, MasterValue, useMasterApi, writeNote } from '@/lib/master-api'
import { FieldDef, MasterDialog } from '@/components/erp/master/MasterDialog'

const FIELDS: FieldDef[] = [
  { key: 'short_name', label: '主体简称', required: true, hint: '开出货单时下拉里显示的名字' },
  { key: 'tax_no', label: '税号' },
  { key: 'name_cn', label: '中文公司名', wide: true },
  { key: 'name_en', label: '英文公司名', wide: true },
  { key: 'address_cn', label: '中文地址', type: 'textarea' },
  { key: 'address_en', label: '英文地址', type: 'textarea' },
  { key: 'contact', label: '联系人' },
  { key: 'phone', label: '电话' },
  { key: 'email', label: '邮箱', wide: true },
  { key: 'remark', label: '备注', type: 'textarea' },
]

const pick = (row: MasterRow | null) =>
  Object.fromEntries(FIELDS.map(f => [f.key, (row?.[f.key] ?? null) as MasterValue]))

export default function SellersPage() {
  const api = useMasterApi()
  const [meta, setMeta] = useState<MasterMeta | null>(null)
  const [rows, setRows] = useState<MasterRow[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [showDisabled, setShowDisabled] = useState(false)
  const [editing, setEditing] = useState<{ row: MasterRow | null } | null>(null)
  const [log, setLog] = useState<ChangeLog[] | null>(null)
  const [toast, setToast] = useState('')
  const say = (m: string) => { setToast(m); setTimeout(() => setToast(''), 6000) }

  const load = useCallback(async () => {
    setLoading(true); setLoadError('')
    try {
      const [m, s] = await Promise.all([api.meta(), api.list('seller')])
      setMeta(m); setRows(s.items)
    } catch (e) { setLoadError(e instanceof Error ? e.message : String(e)) }
    finally { setLoading(false) }
  }, [api])
  useEffect(() => { load() }, [load])

  const canEdit = Boolean(meta?.can_edit)
  const view = useMemo(() => rows.filter(r => showDisabled || !r.disabled), [rows, showDisabled])
  const labels = useMemo(() => {
    const out: Record<string, string> = { disabled: '停用' }
    for (const [c, f] of Object.entries(meta?.fields?.seller || {})) out[c] = f.label
    return out
  }, [meta])

  async function openEdit(row: MasterRow | null) {
    setEditing({ row }); setLog(null)
    if (row) {
      try { setLog((await api.get('seller', row.id)).log) } catch { setLog([]) }
    }
  }

  async function submit(changed: Record<string, MasterValue>) {
    if (!editing) return
    const res = editing.row
      ? await api.update('seller', editing.row.id, changed, editing.row.updated_at)
      : await api.create('seller', changed)
    setEditing(null)
    say(`✅ ${writeNote(res)}`)
    await load()
  }

  async function toggleDisabled(row: MasterRow) {
    let reason: string | undefined
    if (!row.disabled) {
      const r = window.prompt(`停用「${row.short_name}」?停用后开新出货单选不到,历史单据照常显示。\n可以写一句原因(可不填):`, '')
      if (r === null) return
      reason = r.trim() || undefined
    } else if (!window.confirm(`启用「${row.short_name}」?`)) return
    try {
      await api.setDisabled('seller', row.id, !row.disabled, reason)
      say(row.disabled ? '✅ 已启用' : '✅ 已停用(开新单不再显示)')
      await load()
    } catch (e) { say(`❌ ${e instanceof Error ? e.message : String(e)}`) }
  }

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-6xl mx-auto space-y-4">
        <div className="flex items-center gap-3 flex-wrap">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
          <div className="flex-1 min-w-[240px]">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
              <Building2 className="h-6 w-6 text-indigo-600" />出货主体
            </h1>
            <p className="text-sm text-slate-500">
              出货单、报价单抬头用的我方公司 ·{' '}
              {meta?.authority === 'md' ? 'ERP 为准,飞书副本自动跟上' : '飞书仍为准:保存会先写飞书、再同步到 ERP'}
            </p>
          </div>
          {canEdit && (
            <Button size="sm" onClick={() => openEdit(null)} className="bg-indigo-600 hover:bg-indigo-700">+ 新增出货主体</Button>
          )}
        </div>

        {toast && <div className="p-3 bg-slate-800 text-white rounded-md text-sm">{toast}</div>}
        {meta && !canEdit && (
          <div className="p-3 rounded-md bg-amber-50 text-amber-800 text-sm">
            只读:要新建或修改,请找管理员在「设置 → 权限管理」把你加进「主数据维护」。
          </div>
        )}
        <label className="flex items-center gap-1.5 text-sm text-slate-600">
          <input type="checkbox" checked={showDisabled} onChange={e => setShowDisabled(e.target.checked)} />显示已停用
        </label>

        {loading ? <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
          : loadError ? <div className="p-4 rounded-md bg-red-50 text-red-700 text-sm">读取失败:{loadError}</div>
            : (
              <div className="grid gap-3 md:grid-cols-2">
                {view.length === 0 && <div className="text-slate-400 text-sm">没有出货主体</div>}
                {view.map(r => (
                  <div key={r.id} className={`bg-white rounded-xl shadow-sm p-4 text-sm ${r.disabled ? 'opacity-60' : ''}`}>
                    <div className="flex items-start gap-2">
                      <div className="flex-1 min-w-0">
                        <div className="font-semibold text-slate-900">
                          {r.short_name}
                          {r.disabled && <Badge className="ml-2 text-[10px] bg-slate-200 text-slate-600">已停用</Badge>}
                        </div>
                        <div className="text-slate-600">{r.name_cn || '—'}</div>
                        <div className="text-xs text-slate-500">{r.name_en || ''}</div>
                      </div>
                      <div className="space-x-2 whitespace-nowrap">
                        <button onClick={() => openEdit(r)} className="text-xs text-indigo-600 hover:underline">{canEdit ? '编辑' : '查看'}</button>
                        {canEdit && <button onClick={() => toggleDisabled(r)} className="text-xs text-slate-500 hover:underline">{r.disabled ? '启用' : '停用'}</button>}
                      </div>
                    </div>
                    <div className="mt-2 grid grid-cols-[4.5rem_1fr] gap-x-2 gap-y-0.5 text-xs text-slate-600">
                      <span className="text-slate-400">税号</span><span className="break-all">{r.tax_no || '—'}</span>
                      <span className="text-slate-400">地址</span><span className="break-words">{r.address_cn || '—'}</span>
                      <span className="text-slate-400">英文地址</span><span className="break-words">{r.address_en || '—'}</span>
                      <span className="text-slate-400">联系</span>
                      <span className="break-all">{[r.contact, r.phone, r.email].filter(Boolean).join(' · ') || '—'}</span>
                    </div>
                  </div>
                ))}
              </div>
            )}
      </div>

      {editing && (
        <MasterDialog
          title={editing.row ? `编辑出货主体 ${editing.row.short_name || ''}` : '新增出货主体'}
          fields={FIELDS} initial={pick(editing.row)} readOnly={!canEdit}
          log={editing.row ? log : undefined} labels={labels}
          onSubmit={submit} onClose={() => setEditing(null)} />
      )}
    </div>
  )
}
