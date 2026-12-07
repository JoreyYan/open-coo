'use client'

import { useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Loader2, RefreshCw } from 'lucide-react'
import WwKitting from '@/components/erp/WwKitting'
import { useWwApi } from '@/lib/ww-kitting'
import { getApiUrl } from '@/lib/api-config'

interface WorkOrder {
  id: string
  ww_no: string
  po_no: string | null
  po_line_no: number | null
  supplier_name: string | null
  item_name: string | null
  zb_code: string | null
  service_project: string | null
  qty: number
  completed_qty: number | null
  declared_qty: number | null
  status: string | null
  first_code: string
  last_code: string
  note: string | null
  created_by: string | null
  created_at: string | null
}

const PAGE_SIZE = 50
const display = (value: string | null) => value || '—'
function createdTime(value: string | null) {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })
}

export default function WorkOrderListPage() {
  const { wwRequest } = useWwApi()
  const [items, setItems] = useState<WorkOrder[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [completedQtyError, setCompletedQtyError] = useState('')
  const [reload, setReload] = useState(0)
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState('')
  const [page, setPage] = useState(1)
  const [kitStatus, setKitStatus] = useState<Record<string, { confirmed: boolean; ready: boolean; has_plan: boolean }>>({})
  const [kitError, setKitError] = useState('')
  const [kitLoaded, setKitLoaded] = useState(false)
  const [kitReload, setKitReload] = useState(0)
  useEffect(() => {
    let active = true
    setKitLoaded(false)
    wwRequest('/api/erp/ww/kitting/status').then(d => { if(active){setKitStatus(d.items);setKitError('');setKitLoaded(true)} })
      .catch(e => { if(active)setKitError(e.message) })
    return () => { active = false }
  }, [reload, kitReload, wwRequest])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    async function load() {
      try {
        const response = await fetch(getApiUrl('/api/erp/ww/list'), { signal: controller.signal, cache: 'no-store' })
        const data = await response.json()
        if (!response.ok || !data.success || !Array.isArray(data.items)) {
          throw new Error(data.error || '读取委外工单失败')
        }
        if (!controller.signal.aborted) { setItems(data.items); setCompletedQtyError([data.completed_qty_error, data.declared_qty_error].filter(Boolean).join('；')); setPage(1) }
      } catch (e) {
        if (!controller.signal.aborted) setError(e instanceof Error ? e.message : '网络错误，请重试')
      } finally {
        if (!controller.signal.aborted) setLoading(false)
      }
    }
    load()
    return () => controller.abort()
  }, [reload])

  const statuses = useMemo(() => Array.from(new Set(items.map(r => r.status).filter((s): s is string => !!s))).sort(), [items])
  const filtered = useMemo(() => {
    const key = query.trim().toLowerCase()
    return items.filter(r => (status === '__all__' || (status ? r.status === status : r.status !== '作废')) && (!key ||
      [r.ww_no, r.po_no, r.supplier_name, r.item_name, r.zb_code, r.service_project, r.first_code, r.last_code, r.note]
        .some(value => (value || '').toLowerCase().includes(key))))
  }, [items, query, status])
  const pages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE))
  const currentPage = Math.min(page, pages)
  const visible = filtered.slice((currentPage - 1) * PAGE_SIZE, currentPage * PAGE_SIZE)

  return (
    <div className="min-h-screen bg-slate-50 px-4 py-6">
      <div className="max-w-7xl mx-auto space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-xl font-semibold text-slate-900">委外工单列表</h1>
            <p className="mt-1 text-sm text-slate-500">默认隐藏作废工单；选择“全部状态”或“作废”可查看历史记录，编号始终保留。</p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" disabled={loading} onClick={() => setReload(v => v + 1)}>
              <RefreshCw className={`mr-2 h-4 w-4 ${loading ? 'animate-spin' : ''}`} />刷新
            </Button>
            <Button variant="outline" asChild><Link href="/tools/batch-codes">批次条码下载</Link></Button>
            <Button asChild><Link href="/erp/procurement/ww-new">开委外生成单</Link></Button>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-3 rounded-lg border bg-white p-4">
          <Input type="search" aria-label="搜索委外工单" className="flex-1 min-w-60"
            placeholder="搜索委外单号、加工单号、代工厂、物料名称、项目或条码"
            value={query} onChange={e => { setQuery(e.target.value); setPage(1) }} />
          <select aria-label="工单状态" className="h-10 rounded-md border px-3 text-sm" value={status}
            onChange={e => { setStatus(e.target.value); setPage(1) }}>
            <option value="">未作废（默认）</option>
            <option value="__all__">全部状态</option>
            {statuses.map(s => <option key={s} value={s}>{s}</option>)}
          </select>
          {(query || status) && <Button variant="ghost" onClick={() => { setQuery(''); setStatus(''); setPage(1) }}>清除筛选</Button>}
        </div>
        {kitError && <p role="alert" className="text-sm text-amber-700">配料状态暂不可用：{kitError}</p>}
        {loading ? (
          <div role="status" className="flex justify-center gap-2 py-16 text-slate-500"><Loader2 className="h-5 w-5 animate-spin" />正在读取委外工单…</div>
        ) : error ? (
          <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-4 text-red-700">
            <p>读取失败：{error}</p><Button className="mt-3" variant="outline" onClick={() => setReload(v => v + 1)}>重试</Button>
          </div>
        ) : (
          <>
            <p className="text-sm text-slate-600" aria-live="polite">共 {items.length} 张工单，当前匹配 {filtered.length} 张{completedQtyError && <span className="ml-2 text-amber-700">{completedQtyError}，请稍后刷新</span>}</p>
            <div className="overflow-x-auto rounded-lg border bg-white">
              <table className="w-full text-sm">
                <thead className="bg-slate-100 text-slate-600"><tr>
                  {['委外单号 / 创建时间', '组合加工单 / 行号', '代工厂', '物料名称 / ZB编码', '项目', '计划数量', '产线已完成', '到货已申报', '状态', '首号 / 末号', '配料 / 已发料确认'].map(h =>
                    <th key={h} scope="col" className="whitespace-nowrap px-4 py-3 text-left font-medium">{h}</th>)}
                </tr></thead>
                <tbody>
                  {visible.map(r => <tr key={r.id} className="border-t align-top hover:bg-slate-50">
                    <td className="px-4 py-3 whitespace-nowrap"><div className="font-medium">{r.ww_no}</div><div className="mt-1 text-xs text-slate-500">{createdTime(r.created_at)}</div></td>
                    <td className="px-4 py-3 whitespace-nowrap">{display(r.po_no)}<div className="mt-1 text-xs text-slate-500">行号：{r.po_line_no ?? '—'}</div></td>
                    <td className="px-4 py-3 min-w-40">{display(r.supplier_name)}</td>
                    <td className="px-4 py-3 min-w-48">{display(r.item_name)}<div className="mt-1 text-xs text-slate-500">{display(r.zb_code)}</div></td>
                    <td className="px-4 py-3">{display(r.service_project)}</td>
                    <td className="px-4 py-3 tabular-nums">{r.qty.toLocaleString('zh-CN')}</td>
                    <td className="px-4 py-3 tabular-nums font-medium text-emerald-700" title="工单条码范围内，最新产线测试为 PASS 的去重数量">{r.completed_qty == null ? '—' : r.completed_qty.toLocaleString('zh-CN')}</td>
                    <td className="px-4 py-3 tabular-nums font-medium text-blue-700" title="关联本工单的有效到货申报累计数量，不含取消申报和返修回货">{r.declared_qty == null ? '—' : r.declared_qty.toLocaleString('zh-CN')}</td>
                    <td className="px-4 py-3 whitespace-nowrap"><span className={`rounded px-2 py-1 text-xs ${r.status === '作废' ? 'bg-slate-100 text-slate-500' : 'bg-blue-50 text-blue-700'}`}>{display(r.status)}</span></td>
                    <td className="px-4 py-3 font-mono whitespace-nowrap">{display(r.first_code)}<div>{display(r.last_code)}</div></td>
                    <td className="px-4 py-3"><WwKitting orderId={r.id} revoked={r.status === '作废'} summary={kitStatus[r.id]} statusKnown={kitLoaded && !kitError} changed={() => setKitReload(v => v + 1)} /></td>
                  </tr>)}
                  {!visible.length && <tr><td colSpan={11} className="px-4 py-16 text-center text-slate-500">{items.length ? '没有符合条件的委外工单，请调整筛选条件。' : '暂无委外工单，开立后会自动出现在这里。'}</td></tr>}
                </tbody>
              </table>
            </div>
            <div className="flex items-center justify-end gap-3 text-sm text-slate-600">
              <span>每页 {PAGE_SIZE} 张 · 第 {currentPage} / {pages} 页</span>
              <Button variant="outline" disabled={currentPage <= 1} onClick={() => setPage(currentPage - 1)}>上一页</Button>
              <Button variant="outline" disabled={currentPage >= pages} onClick={() => setPage(currentPage + 1)}>下一页</Button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
