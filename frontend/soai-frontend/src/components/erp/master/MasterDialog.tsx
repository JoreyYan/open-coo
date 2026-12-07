'use client'

// 主数据编辑弹窗(客户 / 收货地址 / 出货主体 / 产品 / 子件 / 供应商 共用)。
// 只把改动过的字段交给 onSubmit;空字符串当作"清空"(null)。
import { ReactNode, useId, useMemo, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Loader2, X } from 'lucide-react'
import type { ChangeLog, MasterValue } from '@/lib/master-api'

export interface FieldOption { value: string; label: string; disabled?: boolean }

export interface FieldDef {
  key: string
  label: string
  // text 文本 / textarea 多行 / bool 勾选 / select 下拉 / number 数字 / date 日期
  // multi 从列表里多选(关联)/ tags 自由填写的标签(多选)/ combo 可自填、带建议的文本 / readonly 只显示不提交
  type?: 'text' | 'textarea' | 'bool' | 'select' | 'number' | 'date' | 'multi' | 'tags' | 'combo' | 'readonly'
  options?: FieldOption[]          // select / multi
  suggestions?: string[]           // combo / tags
  required?: boolean
  placeholder?: string
  hint?: string
  wide?: boolean
  section?: string                 // 和上一个字段不同时,在这里起一个小标题
  show?: (values: Values) => boolean
}

type Values = Record<string, MasterValue>

const ARRAY_TYPES = new Set(['multi', 'tags'])

function norm(f: FieldDef, v: MasterValue | undefined): MasterValue {
  if (ARRAY_TYPES.has(f.type || '')) return Array.isArray(v) ? v.map(x => String(x).trim()).filter(Boolean) : []
  if (f.type === 'bool') return Boolean(v)
  if (f.type === 'number') {
    if (v === null || v === undefined) return null
    const s = String(v).trim().replace(/,/g, '')
    if (s === '') return null
    const n = Number(s)
    return Number.isFinite(n) ? n : s          // 填错的原样交给后端,由后端报"要填数字"
  }
  if (typeof v === 'string') return v.trim() === '' ? null : v.trim()
  return v === undefined ? null : v
}

function same(a: MasterValue, b: MasterValue) {
  return Array.isArray(a) || Array.isArray(b) ? JSON.stringify(a) === JSON.stringify(b) : a === b
}

export function changedValues(fields: FieldDef[], initial: Values, current: Values): Values {
  const out: Values = {}
  for (const f of fields) {
    if (f.type === 'readonly') continue
    const a = norm(f, initial[f.key]), b = norm(f, current[f.key])
    if (!same(a, b)) out[f.key] = b
  }
  return out
}

export function MasterDialog({ title, subtitle, fields, initial, readOnly, log, labels, logNames, extra, extraOnTop, wideDialog, onSubmit, onClose }: {
  title: string
  subtitle?: ReactNode
  fields: FieldDef[]
  initial: Values
  readOnly?: boolean
  log?: ChangeLog[] | null
  labels?: Record<string, string>
  logNames?: (key: string, v: MasterValue) => MasterValue   // 修改记录里把关联 id 换成名字
  extra?: (values: Values) => ReactNode     // 附加内容(产品料号预览、供应商联系人)
  extraOnTop?: boolean                       // 放在字段上面(默认在字段下面)
  wideDialog?: boolean
  onSubmit: (changed: Values, all: Values) => Promise<void>
  onClose: () => void
}) {
  const [values, setValues] = useState<Values>(initial)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const set = (k: string, v: MasterValue) => setValues(p => ({ ...p, [k]: v }))
  const visible = fields.filter(f => !f.show || f.show(values))

  async function save() {
    for (const f of visible) {
      const v = norm(f, values[f.key])
      if (f.required && (v === null || (Array.isArray(v) && v.length === 0))) { setError(`${f.label}不能为空`); return }
    }
    const changed = changedValues(fields, initial, values)
    if (Object.keys(changed).length === 0) { onClose(); return }
    setSaving(true); setError('')
    try { await onSubmit(changed, values) } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setSaving(false) }
  }

  return (
    <div className="fixed inset-0 bg-black/30 z-50 flex items-center justify-center p-4" onClick={onClose}>
      <div className={`bg-white rounded-xl shadow-xl p-5 w-full ${wideDialog ? 'max-w-[760px]' : 'max-w-[600px]'} max-h-[88vh] overflow-y-auto`}
        onClick={e => e.stopPropagation()}>
        <div className="font-semibold text-slate-900">{title}</div>
        {subtitle && <div className="text-xs text-slate-500 mt-0.5">{subtitle}</div>}
        {extra && extraOnTop && <div className="sticky -top-5 z-10 bg-white pt-3 pb-1">{extra(values)}</div>}
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-sm mt-3">
          {visible.map((f, i) => (
            <FieldBlock key={f.key} f={f} value={values[f.key]} readOnly={readOnly} onChange={v => set(f.key, v)}
              heading={f.section && f.section !== visible[i - 1]?.section ? f.section : undefined} />
          ))}
        </div>
        {extra && !extraOnTop && <div className="mt-3">{extra(values)}</div>}
        {error && <div className="mt-3 p-2.5 rounded-md bg-red-50 text-red-700 text-sm">{error}</div>}
        <div className="flex justify-end gap-2 mt-4">
          <Button variant="outline" size="sm" onClick={onClose}>{readOnly ? '关闭' : '取消'}</Button>
          {!readOnly && (
            <Button size="sm" onClick={save} disabled={saving} className="bg-indigo-600 hover:bg-indigo-700">
              {saving && <Loader2 className="h-4 w-4 mr-1 animate-spin" />}保存
            </Button>
          )}
        </div>
        {log !== undefined && <ChangeLogList log={log} labels={labels || {}} names={logNames} />}
      </div>
    </div>
  )
}

function FieldBlock({ f, value, readOnly, onChange, heading }: {
  f: FieldDef; value: MasterValue | undefined; readOnly?: boolean; onChange: (v: MasterValue) => void; heading?: string
}) {
  const wide = f.wide || f.type === 'textarea' || f.type === 'multi' || f.type === 'tags'
  const listId = `dl-${f.key}`
  const text = value === null || value === undefined ? '' : String(value)
  // 多选、标签里有好几个按钮和输入框,不能包在 <label> 里(点哪都会跳到第一个输入框)
  const Wrap = f.type === 'multi' || f.type === 'tags' || f.type === 'readonly' ? 'div' : 'label'
  return (
    <>
      {heading && <div className="sm:col-span-2 text-xs font-semibold text-slate-700 border-b pb-1 mt-2">{heading}</div>}
      <Wrap className={wide ? 'sm:col-span-2' : ''}>
        <div className="text-xs text-slate-500 mb-1">{f.label}{f.required && ' *'}</div>
        {f.type === 'readonly' ? (
          <div className="min-h-9 px-2.5 py-1.5 rounded-md bg-slate-50 text-slate-600 break-words">
            {Array.isArray(value) ? (value.join('、') || '—') : (text || '—')}
          </div>
        ) : f.type === 'bool' ? (
          <span className="flex items-center gap-2 h-9">
            <input type="checkbox" disabled={readOnly} checked={Boolean(value)}
              onChange={e => onChange(e.target.checked)} className="h-4 w-4" />
            <span className="text-slate-600">{f.placeholder || '是'}</span>
          </span>
        ) : f.type === 'select' ? (
          <select disabled={readOnly} value={text} onChange={e => onChange(e.target.value || null)}
            className="w-full h-9 border rounded-md px-2 text-sm bg-white disabled:bg-slate-50">
            <option value="">{f.placeholder || '— 请选择 —'}</option>
            {(f.options || []).filter(o => !o.disabled || o.value === text).map(o => (
              <option key={o.value} value={o.value}>{o.label}{o.disabled ? '(已停用)' : ''}</option>
            ))}
          </select>
        ) : f.type === 'textarea' ? (
          <textarea disabled={readOnly} rows={2} value={text} placeholder={f.placeholder}
            onChange={e => onChange(e.target.value)}
            className="w-full border rounded-md px-2.5 py-1.5 text-sm disabled:bg-slate-50" />
        ) : f.type === 'multi' ? (
          <MultiPick options={f.options || []} value={Array.isArray(value) ? value : []} readOnly={readOnly}
            placeholder={f.placeholder} onChange={onChange} />
        ) : f.type === 'tags' ? (
          <TagInput value={Array.isArray(value) ? value : []} suggestions={f.suggestions || []} readOnly={readOnly}
            placeholder={f.placeholder} onChange={onChange} />
        ) : (
          <>
            <Input disabled={readOnly} value={text} placeholder={f.placeholder} list={f.type === 'combo' ? listId : undefined}
              type={f.type === 'date' ? 'date' : 'text'} inputMode={f.type === 'number' ? 'decimal' : undefined}
              onChange={e => onChange(e.target.value)} className="h-9" />
            {f.type === 'combo' && (
              <datalist id={listId}>{(f.suggestions || []).map(s => <option key={s} value={s} />)}</datalist>
            )}
          </>
        )}
        {f.hint && <div className="text-[11px] text-slate-400 mt-0.5">{f.hint}</div>}
      </Wrap>
    </>
  )
}

// 从列表里多选(关联字段):已选的显示成小块,下面搜索后点选。已停用的不能新选,原来选着的保留。
function MultiPick({ options, value, readOnly, placeholder, onChange }: {
  options: FieldOption[]; value: string[]; readOnly?: boolean; placeholder?: string; onChange: (v: string[]) => void
}) {
  const [q, setQ] = useState('')
  const byValue = useMemo(() => new Map(options.map(o => [o.value, o])), [options])
  const hits = useMemo(() => {
    const s = q.trim().toLowerCase()
    if (!s) return []
    return options.filter(o => !o.disabled && !value.includes(o.value) && o.label.toLowerCase().includes(s)).slice(0, 30)
  }, [q, options, value])
  return (
    <div className="border rounded-md p-1.5 bg-white">
      <div className="flex flex-wrap gap-1">
        {value.length === 0 && <span className="text-xs text-slate-400 px-1 py-0.5">未选</span>}
        {value.map(v => {
          const o = byValue.get(v)
          return (
            <span key={v} className={`inline-flex items-center gap-1 text-xs rounded px-1.5 py-0.5 ${o?.disabled ? 'bg-slate-100 text-slate-400' : 'bg-indigo-50 text-indigo-700'}`}>
              {o ? o.label : v}{o?.disabled ? '(已停用)' : !o ? '(找不到)' : ''}
              {!readOnly && (
                <button type="button" onClick={() => onChange(value.filter(x => x !== v))} className="hover:text-red-600">
                  <X className="h-3 w-3" />
                </button>
              )}
            </span>
          )
        })}
      </div>
      {!readOnly && (
        <>
          <Input value={q} onChange={e => setQ(e.target.value)} placeholder={placeholder || '输入关键字查找后点选'}
            className="h-8 mt-1.5 text-xs" />
          {hits.length > 0 && (
            <div className="mt-1 max-h-40 overflow-y-auto border rounded-md divide-y">
              {hits.map(o => (
                <button key={o.value} type="button" onClick={() => { onChange([...value, o.value]); setQ('') }}
                  className="block w-full text-left text-xs px-2 py-1.5 hover:bg-indigo-50">{o.label}</button>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  )
}

// 自由填写的标签(飞书多选):回车或逗号加一个;下拉里有已用过的。
function TagInput({ value, suggestions, readOnly, placeholder, onChange }: {
  value: string[]; suggestions: string[]; readOnly?: boolean; placeholder?: string; onChange: (v: string[]) => void
}) {
  const [draft, setDraft] = useState('')
  const listId = `tags-${useId().replace(/:/g, '')}`
  function add(raw: string) {
    const parts = raw.split(/[,,、]/).map(s => s.trim()).filter(Boolean)
    const next = [...value]
    for (const p of parts) if (!next.includes(p)) next.push(p)
    onChange(next)
    setDraft('')
  }
  return (
    <div className="border rounded-md p-1.5 bg-white">
      <div className="flex flex-wrap gap-1">
        {value.length === 0 && <span className="text-xs text-slate-400 px-1 py-0.5">无</span>}
        {value.map((v, i) => (
          <span key={`${v}-${i}`} className="inline-flex items-center gap-1 text-xs rounded px-1.5 py-0.5 bg-teal-50 text-teal-700">
            {v}
            {!readOnly && (
              <button type="button" onClick={() => onChange(value.filter((_, j) => j !== i))} className="hover:text-red-600">
                <X className="h-3 w-3" />
              </button>
            )}
          </span>
        ))}
      </div>
      {!readOnly && (
        <>
          <Input value={draft} list={listId} placeholder={placeholder || '输入后回车添加'} className="h-8 mt-1.5 text-xs"
            onChange={e => setDraft(e.target.value)}
            onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); if (draft.trim()) add(draft) } }}
            onBlur={() => { if (draft.trim()) add(draft) }} />
          <datalist id={listId}>{suggestions.filter(s => !value.includes(s)).map(s => <option key={s} value={s} />)}</datalist>
        </>
      )}
    </div>
  )
}

const ACTION: Record<string, string> = { create: '新建', update: '修改', disable: '停用', enable: '启用' }
const VIA: Record<string, string> = {
  'master-api': 'ERP 主数据页', 'supplier-page': '供应商页', 'supplier-contact': '供应商联系人',
  'invoice-address': '开出货单时新增', 'subitem-review': '子件审批', 'subitem-rename': '子件改名',
}

function show(v: MasterValue): string {
  if (v === null || v === undefined || v === '') return '空'
  if (Array.isArray(v)) return v.length ? v.join('、') : '空'
  if (typeof v === 'boolean') return v ? '是' : '否'
  return String(v)
}

export function ChangeLogList({ log, labels, names }: {
  log: ChangeLog[] | null; labels: Record<string, string>; names?: (key: string, v: MasterValue) => MasterValue
}) {
  const fmt = (k: string, v: MasterValue) => show(names ? names(k, v) : v)
  return (
    <div className="border-t mt-4 pt-3">
      <div className="text-sm font-medium text-slate-700 mb-2">修改记录</div>
      {log === null ? <div className="text-xs text-slate-400">加载中…</div>
        : log.length === 0 ? <div className="text-xs text-slate-400">还没有在 ERP 里改过(之前在飞书里的改动不在这里)</div>
          : (
            <div className="space-y-1.5">
              {log.map(l => (
                <div key={l.id} className="text-xs bg-slate-50 rounded-md px-2.5 py-1.5">
                  <div className="text-slate-500">
                    {new Date(l.at).toLocaleString('zh-CN', { hour12: false })} · {l.actor || '未登录入口'} ·{' '}
                    <span className="text-slate-700 font-medium">{ACTION[l.action] || l.action}</span>
                    {l.via && <span> · {VIA[l.via] || l.via}</span>}
                    {l.note && <span> · {l.note}</span>}
                  </div>
                  {l.action !== 'disable' && l.action !== 'enable' && (
                    <div className="text-slate-700 mt-0.5 break-all">
                      {Object.entries(l.changes || {}).map(([k, [a, b]]) => (
                        <div key={k}>{labels[k] || k}:{l.action === 'create' ? fmt(k, b) : `${fmt(k, a)} → ${fmt(k, b)}`}</div>
                      ))}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
    </div>
  )
}
