'use client'

import { useEffect, useRef, useState } from 'react'
import { X } from 'lucide-react'
import { getApiUrl } from '@/lib/api-config'
import { useWwApi } from '@/lib/ww-kitting'

interface Props {
  people: { id: string; name: string }[]; categories: Record<string, string>; initialCategory: string
  products: { code: string; name: string }[]; initialScope: string
  onClose: () => void; onCreated: (text: string) => Promise<void>
}

/** An uncertain submission retains its UUID so retries cannot register a second task. */
export default function CreateTask({ people, products, initialScope, categories, initialCategory, onClose, onCreated }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const { authenticatedFetch } = useWwApi()
  const [draft, setDraft] = useState(() => ({ title: '', owner_id: '', category: initialCategory, due_date: '', ref: '', detail: '', scope_kind: initialScope === 'system' ? 'system' : initialScope.startsWith('NEW:') ? 'new_product' : 'product', product_code: products.some(p => p.code === initialScope) ? initialScope : '', customer_code: initialScope.startsWith('NEW:') ? initialScope.slice(4) : '', request_key: crypto.randomUUID() }))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => { dialog.current?.showModal() }, [])
  async function save() {
    setSaving(true); setError('')
    try {
      const response = await authenticatedFetch(getApiUrl('/api/erp/coo/tasks'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(draft) })
      const data = await response.json()
      if (!response.ok || !data.success) throw new Error(data.error || '登记暂未确认，请保留当前表单重试')
      await onCreated(`已登记 ${data.task.task_no}，负责人：${data.task.owner}`)
    } catch (e) { setError(e instanceof Error ? e.message : '登记暂未确认，请保留当前表单重试') }
    finally { setSaving(false) }
  }
  const input = 'border rounded-lg p-2 mt-1 w-full'
  return <dialog ref={dialog} onCancel={e => { e.preventDefault(); if (!saving) onClose() }} aria-labelledby="create-task-title" className="m-auto w-[min(94vw,580px)] max-h-[90vh] overflow-auto rounded-2xl p-6 shadow-2xl backdrop:bg-black/40 text-slate-900">
    <div className="flex justify-between gap-4 mb-5"><div><h2 id="create-task-title" className="text-xl font-semibold">新增任务</h2><p className="text-sm text-slate-500 mt-1">先明确事情，再指定分类、责任人和期限。</p></div><button aria-label="关闭新增任务" disabled={saving} onClick={onClose}><X size={20} /></button></div>
    <form onSubmit={e => { e.preventDefault(); void save() }} className="space-y-4">
      <fieldset disabled={saving} className="space-y-4">
        <div className="grid grid-cols-2 gap-3"><label className="text-sm">事项归属<select value={draft.scope_kind} onChange={e => setDraft({ ...draft, scope_kind: e.target.value, product_code: '', customer_code: '' })} className={input}><option value="product">具体产品料号（Z料号）</option><option value="new_product">新品 / 客户型号（待建料号）</option><option value="system">系统（不属于具体产品）</option></select></label>{draft.scope_kind === 'product' && <label className="text-sm">产品料号<select required value={draft.product_code} onChange={e => setDraft({ ...draft, product_code: e.target.value })} className={input}><option value="">请选择产品料号</option>{products.map(p => <option key={p.code} value={p.code}>{p.code} · {p.name}</option>)}</select></label>}{draft.scope_kind === 'new_product' && <label className="text-sm">新品 / 客户料号<input required maxLength={100} value={draft.customer_code} onChange={e => setDraft({ ...draft, customer_code: e.target.value })} className={input} placeholder="如：乐马 63760HF-2000-90" /></label>}</div>
        {draft.scope_kind === 'product' && <label className="block text-sm">关联客户料号 / 项目代号（可选）<input maxLength={100} value={draft.customer_code} onChange={e => setDraft({ ...draft, customer_code: e.target.value })} className={input} placeholder="如：M12-000235、63760HF-2000-90" /></label>}
        <label className="block text-sm">要做什么<input required maxLength={200} value={draft.title} onChange={e => setDraft({ ...draft, title: e.target.value })} className={input} placeholder="描述可验收的一件事" /></label>
        <div className="grid grid-cols-2 gap-3"><label className="text-sm">业务分类<select value={draft.category} onChange={e => setDraft({ ...draft, category: e.target.value })} className={input}>{Object.entries(categories).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label><label className="text-sm">负责人（飞书成员）<select required value={draft.owner_id} onChange={e => setDraft({ ...draft, owner_id: e.target.value })} className={input}><option value="">请选择</option>{people.slice().sort((a, b) => a.name.localeCompare(b.name, 'zh')).map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label></div>
        <div className="grid grid-cols-2 gap-3"><label className="text-sm">截止日期<input type="date" value={draft.due_date} onChange={e => setDraft({ ...draft, due_date: e.target.value })} className={input} /></label><label className="text-sm">关联单号<input maxLength={100} value={draft.ref} onChange={e => setDraft({ ...draft, ref: e.target.value })} className={input} placeholder="议题、采购单等（可选）" /></label></div>
        <label className="block text-sm">验收要求 / 说明<textarea maxLength={2000} rows={3} value={draft.detail} onChange={e => setDraft({ ...draft, detail: e.target.value })} className={input} placeholder="什么结果算完成，需要哪些凭证" /></label>
      </fieldset>
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
      <div className="flex justify-end gap-3"><button type="button" disabled={saving} onClick={onClose} className="border rounded-lg px-4 py-2">取消</button><button type="submit" disabled={saving} className="rounded-lg bg-blue-600 text-white px-4 py-2 disabled:opacity-50">{saving ? '正在登记…' : '登记任务'}</button></div>
    </form>
  </dialog>
}
