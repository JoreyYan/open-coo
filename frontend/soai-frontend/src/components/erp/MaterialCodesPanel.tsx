'use client'

// 新料号对照(/erp/material-list 的第二个标签):基础物料清单 8 位新料号 ↔ ZB。
// 新料号为主、ZB 为辅;两套号多对多。「较可能」的对照标待核对,有权限的人点 ✓ 才算定。
// 写入要「主数据维护」角色(后端核验);没权限的人只能看。
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Check, Loader2, Plus, RefreshCw, Search, X } from 'lucide-react'
import { MasterDialog, type FieldDef } from '@/components/erp/master/MasterDialog'
import type { MasterValue } from '@/lib/master-api'
import { MaterialApiError, useMaterialCodesApi, type Material, type MaterialLink } from '@/lib/material-codes'

const CATEGORY_HINT = '前 2 位大类:10 磁芯 · 11 PCB · 12 线材 · 13 外壳/板 · 14 胶带/绝缘/陶瓷/套管 · 15 电阻电容 · 16 胶 · 17 五金 · 18 锡/铜箔 · 50 成品'
const FIELDS: FieldDef[] = [
  { key: 'name', label: '品名', required: true },
  { key: 'project', label: '项目', placeholder: '22KW / CMCDMC / HVCMC / 67KW' },
  { key: 'description', label: '描述', type: 'textarea', hint: '规格、厂牌、项目,按清单原文写' },
  { key: 'unit', label: '单位', placeholder: 'PCS / KG / M' },
  {
    key: 'attr', label: '物料属性', type: 'select',
    options: ['外购', '委外', '自制'].map(v => ({ value: v, label: v })),
  },
  { key: 'maker', label: '厂商' },
  { key: 'note', label: '备注', type: 'textarea' },
]
const CODE_FIELD: FieldDef = { key: 'code', label: '新料号(8 位数字)', required: true, placeholder: '如 14010009', hint: CATEGORY_HINT, wide: true }

type Filter = '全部' | '待核对' | '未对上' | '多对多' | '已停用'

const pick = (m: Material | null): Record<string, MasterValue> =>
  Object.fromEntries(FIELDS.map(f => [f.key, ((m as unknown as Record<string, MasterValue>)?.[f.key] ?? null)]))

export function MaterialCodesPanel({ zbNames, onChanged }: {
  zbNames: Record<string, string>          // 物料列表里的子件名,后端没给名称时补上
  onChanged?: () => void
}) {
  const api = useMaterialCodesApi()
  const [items, setItems] = useState<Material[]>([])
  const [canEdit, setCanEdit] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [needSql, setNeedSql] = useState(false)
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<Filter>('全部')
  const [editing, setEditing] = useState<{ row: Material | null } | null>(null)
  const [adding, setAdding] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState('')
  const [toast, setToast] = useState('')
  const say = (m: string) => { setToast(m); setTimeout(() => setToast(''), 6000) }

  const load = useCallback(async () => {
    setLoading(true); setError(''); setNeedSql(false)
    try {
      const d = await api.list()
      setItems(d.items || []); setCanEdit(Boolean(d.can_edit))
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      setNeedSql(e instanceof MaterialApiError && e.needSql)
    } finally { setLoading(false) }
  }, [api])

  useEffect(() => { load() }, [load])

  // ZB → 挂了它的新料号(看一个 ZB 是不是被几个新号共用)
  const codesOfZb = useMemo(() => {
    const m: Record<string, string[]> = {}
    for (const it of items) for (const l of it.zbs) (m[l.zb_code] ||= []).push(it.code)
    return m
  }, [items])

  const stats = useMemo(() => ({
    total: items.filter(i => !i.disabled).length,
    linked: items.filter(i => !i.disabled && i.zbs.length > 0).length,
    likely: items.filter(i => !i.disabled && i.zbs.some(l => l.confidence === '较可能')).length,
    none: items.filter(i => !i.disabled && i.zbs.length === 0).length,
  }), [items])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return items.filter(it => {
      if (filter === '已停用') { if (!it.disabled) return false } else if (it.disabled) return false
      if (filter === '待核对' && !it.zbs.some(l => l.confidence === '较可能')) return false
      if (filter === '未对上' && it.zbs.length > 0) return false
      if (filter === '多对多' && !(it.zbs.length > 1 || it.zbs.some(l => (codesOfZb[l.zb_code] || []).length > 1))) return false
      if (q) {
        const hay = [it.code, it.name, it.description, it.project, it.maker, it.legacy_name, it.note,
          ...it.zbs.flatMap(l => [l.zb_code, l.zb_name || zbNames[l.zb_code] || ''])].join(' ').toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
  }, [items, query, filter, codesOfZb, zbNames])

  async function run(key: string, fn: () => Promise<unknown>, ok: string) {
    setBusy(key)
    try { await fn(); say(ok); await load(); onChanged?.() }
    catch (e) { say(e instanceof Error ? e.message : String(e)) }
    finally { setBusy('') }
  }

  async function submit(changed: Record<string, MasterValue>, all: Record<string, MasterValue>) {
    if (editing?.row) {
      await api.update(editing.row.code, changed)
      say('已保存')
    } else {
      const code = String(all.code || '').trim()
      if (!/^\d{8}$/.test(code)) throw new Error('新料号要 8 位数字')
      await api.create({ ...all, code })
      say(`已新增 ${code}`)
    }
    setEditing(null); await load(); onChanged?.()
  }

  function addZb(code: string) {
    const zb = (adding[code] || '').trim()
    if (!zb) return
    run(`add:${code}`, async () => { await api.addZb(code, zb); setAdding(p => ({ ...p, [code]: '' })) }, `${code} 已对上 ${zb.toUpperCase()}`)
  }

  function removeZb(code: string, l: MaterialLink) {
    if (!window.confirm(`去掉 ${code} ↔ ${l.zb_code} 这条对照?\n(只删对照,子件和新料号都还在)`)) return
    run(`rm:${code}:${l.zb_code}`, () => api.removeZb(code, l.zb_code), `已去掉 ${code} ↔ ${l.zb_code}`)
  }

  const chip = (v: Filter, n?: number) => (
    <button key={v} onClick={() => setFilter(v)}
      className={`px-3 h-8 text-sm rounded-md border transition-colors ${filter === v
        ? 'bg-violet-600 text-white border-violet-600' : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-50'}`}>
      {v}{n !== undefined && <span className="ml-1 opacity-70">{n}</span>}
    </button>
  )

  if (needSql) {
    return (
      <div className="bg-amber-50 border border-amber-200 text-amber-800 rounded-lg p-4 text-sm">
        新料号表还没建。请在 Supabase SQL Editor 执行 <code className="font-mono">backend/sql/md_material.sql</code>,
        再跑 <code className="font-mono">backend/scripts/import_material_codes.py --apply</code> 导入首批 64 个新料号。
      </div>
    )
  }

  return (
    <div>
      <div className="flex flex-wrap items-center gap-2 mb-3">
        {chip('全部', stats.total)}
        {chip('待核对', stats.likely)}
        {chip('未对上', stats.none)}
        {chip('多对多')}
        {chip('已停用')}
        <div className="relative w-56 md:w-72 ml-2">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
          <Input placeholder="搜新料号、ZB、名称、厂商…" className="pl-9 h-8" value={query} onChange={e => setQuery(e.target.value)} />
        </div>
        <Button variant="ghost" size="icon" onClick={load} disabled={loading} className="text-slate-500 h-8 w-8">
          <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} />
        </Button>
        <div className="ml-auto flex items-center gap-3">
          <span className="text-sm text-slate-400">已对上 {stats.linked} / {stats.total}</span>
          {canEdit && (
            <Button size="sm" onClick={() => setEditing({ row: null })} className="bg-violet-600 hover:bg-violet-700 h-8">
              <Plus className="h-4 w-4 mr-1" />新增新料号
            </Button>
          )}
        </div>
      </div>
      <div className="text-xs text-slate-500 mb-3">
        新料号为主显示,ZB 为辅;系统内部(BOM、采购、库存、资料)照旧按 ZB 关联。「待核对」= 按名称和档案比对出来、还没人确认的对照。
        {!canEdit && ' 你只能查看;要维护请找管理员在权限页加「主数据维护」。'}
      </div>

      {error && <div className="mb-3 p-3 rounded-md bg-red-50 text-red-700 text-sm">{error}</div>}

      <div className="bg-white rounded-lg border border-slate-200 shadow-sm overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="bg-slate-50 text-slate-500 text-xs">
            <tr>
              <th className="text-left font-medium px-3 py-2 w-[110px]">新料号</th>
              <th className="text-left font-medium px-3 py-2 min-w-[220px]">品名 / 描述</th>
              <th className="text-left font-medium px-3 py-2 w-[110px]">属性 / 厂商</th>
              <th className="text-left font-medium px-3 py-2 min-w-[300px]">对应 ZB(系统内部编码)</th>
              <th className="text-left font-medium px-3 py-2 min-w-[180px] hidden lg:table-cell">备注</th>
              {canEdit && <th className="px-3 py-2 w-[90px]"></th>}
            </tr>
          </thead>
          <tbody>
            {loading && items.length === 0 ? (
              <tr><td colSpan={6} className="h-28 text-center text-slate-500">加载中...</td></tr>
            ) : filtered.length === 0 ? (
              <tr><td colSpan={6} className="h-28 text-center text-slate-500">{query || filter !== '全部' ? '没有符合条件的新料号' : '还没有新料号'}</td></tr>
            ) : filtered.map(it => (
              <tr key={it.code} className={`border-t align-top ${it.disabled ? 'opacity-60' : ''}`}>
                <td className="px-3 py-2">
                  <div className="font-mono font-semibold text-violet-700">{it.code}</div>
                  {it.project && <div className="text-[11px] text-slate-500 mt-0.5">{it.project}</div>}
                  {it.disabled && <div className="text-[11px] text-slate-500">已停用</div>}
                </td>
                <td className="px-3 py-2">
                  <div className="font-medium text-slate-900">{it.name}</div>
                  {it.description && <div className="text-xs text-slate-500 whitespace-pre-line break-all">{it.description}</div>}
                </td>
                <td className="px-3 py-2 text-xs text-slate-600">
                  <div>{it.attr || '-'}{it.unit ? ` · ${it.unit}` : ''}</div>
                  <div className="text-slate-500">{it.maker || ''}</div>
                </td>
                <td className="px-3 py-2">
                  {it.zbs.length === 0 && <div className="text-xs text-amber-700">还没对上 ZB</div>}
                  <div className="space-y-1">
                    {it.zbs.map(l => {
                      const shared = (codesOfZb[l.zb_code] || []).filter(c => c !== it.code)
                      const k = `${it.code}:${l.zb_code}`
                      return (
                        <div key={l.zb_code} className="flex items-start gap-1.5 text-xs">
                          <span className="font-mono text-slate-700 whitespace-nowrap">{l.zb_code}</span>
                          <span className="text-slate-600 flex-1 min-w-0" title={l.note || ''}>
                            {l.zb_name || zbNames[l.zb_code] || <span className="text-slate-400">(名称未取到)</span>}
                            {l.confidence === '较可能' && <span className="ml-1 px-1 rounded bg-amber-100 text-amber-700">待核对</span>}
                            {shared.length > 0 && (
                              <span className="ml-1 px-1 rounded bg-sky-100 text-sky-700" title={`这个 ZB 还对应:${shared.join('、')}`}>
                                共用 {shared.length + 1} 个新号
                              </span>
                            )}
                          </span>
                          {canEdit && l.confidence === '较可能' && (
                            <button title="核对无误" disabled={busy !== ''}
                              onClick={() => run(`ok:${k}`, () => api.confirmZb(it.code, l.zb_code), `${it.code} ↔ ${l.zb_code} 已核对`)}
                              className="text-emerald-600 hover:text-emerald-800 disabled:opacity-40">
                              {busy === `ok:${k}` ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}
                            </button>
                          )}
                          {canEdit && (
                            <button title="去掉这条对照" disabled={busy !== ''} onClick={() => removeZb(it.code, l)}
                              className="text-slate-400 hover:text-red-600 disabled:opacity-40">
                              {busy === `rm:${k}` ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <X className="h-3.5 w-3.5" />}
                            </button>
                          )}
                        </div>
                      )
                    })}
                  </div>
                  {canEdit && !it.disabled && (
                    <div className="flex items-center gap-1 mt-1.5">
                      <Input value={adding[it.code] || ''} placeholder="ZB-000123"
                        onChange={e => setAdding(p => ({ ...p, [it.code]: e.target.value }))}
                        onKeyDown={e => { if (e.key === 'Enter') addZb(it.code) }}
                        className="h-7 text-xs font-mono w-32" />
                      <Button variant="outline" size="sm" className="h-7 px-2 text-xs" disabled={busy !== '' || !(adding[it.code] || '').trim()}
                        onClick={() => addZb(it.code)}>
                        {busy === `add:${it.code}` ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : '对上'}
                      </Button>
                    </div>
                  )}
                </td>
                <td className="px-3 py-2 text-xs text-slate-500 hidden lg:table-cell">
                  {it.legacy_name && <div>清单原写:{it.legacy_name}</div>}
                  {it.note && <div className="whitespace-pre-line break-all">{it.note}</div>}
                </td>
                {canEdit && (
                  <td className="px-3 py-2 text-right whitespace-nowrap">
                    <button className="text-xs text-indigo-600 hover:underline" onClick={() => setEditing({ row: it })}>编辑</button>
                    <button className="text-xs text-slate-500 hover:underline ml-2" disabled={busy !== ''}
                      onClick={() => {
                        if (!it.disabled && !window.confirm(`停用 ${it.code}?停用后不再显示在 ZB 上,历史不受影响。`)) return
                        run(`dis:${it.code}`, () => api.setDisabled(it.code, !it.disabled), it.disabled ? `已启用 ${it.code}` : `已停用 ${it.code}`)
                      }}>
                      {it.disabled ? '启用' : '停用'}
                    </button>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {toast && (
        <div className="fixed bottom-6 left-1/2 -translate-x-1/2 bg-slate-900 text-white text-sm px-4 py-2 rounded-lg shadow-lg z-50">{toast}</div>
      )}

      {editing && (
        <MasterDialog
          title={editing.row ? `编辑新料号 ${editing.row.code}` : '新增新料号'}
          subtitle={editing.row ? '料号本身不能改;对照 ZB 在列表里加减' : '建好以后在列表里给它对上 ZB'}
          fields={editing.row ? FIELDS : [CODE_FIELD, ...FIELDS]}
          initial={editing.row ? pick(editing.row) : { ...pick(null), code: null }}
          onSubmit={submit} onClose={() => setEditing(null)} />
      )}
    </div>
  )
}
