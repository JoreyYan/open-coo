'use client'

import { Fragment, useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from '@/components/ui/dialog'
import { ArrowLeft, ClipboardPaste, Plus, Loader2, Truck, CheckCircle2, Search, ArrowUp, ArrowDown, Link2, Link2Off, Trash2, RotateCcw, ExternalLink, PackageCheck, ChevronDown, ChevronRight } from 'lucide-react'
import { cnDateInput, parseCNDateInput, startOfCNDay as todayMs, startOfCNPeriod } from '@/lib/time'

interface Row {
  record_id: string
  order_record_id: string | null
  customer_order_no: string
  line_no: string
  customer_part_no: string
  model_no: string
  product_desc: string
  order_qty: number | null
  customer_due_date: number | null
  supplier_reply_date: number | null
  expedite_date: number | null
  factory_area: string
  buyer: string
  urgency: string
  customer_note: string
  order_type: string
  order_date: number | null
  eta_days: number | null
  batch_no: number | null
  plan_qty: number | null
  plan_date: number | null
  actual_qty: number | null
  actual_date: number | null
  status: string
  remark: string
  invoices?: { invoice_no: string; inv_pdf: string; pl_pdf: string; date_ms: number | null }[]
}

interface Order {
  record_id: string
  order_no: string
  customer: string
  product: string
  part_no: string
  qty_total: number
  qty_shipped: number | null
  qty_remain: number | null
  order_date: string
  status: string
  finished: string
}

function fmtD(ms: number | null) {
  if (!ms) return '—'
  const day = cnDateInput(ms)
  if (!day) return '—'
  const [year, month, date] = day.split('-').map(Number)
  return `${year % 100}/${month}/${date}`
}
function fmtDFull(ms: number | null) {
  return ms ? cnDateInput(ms) : ''
}
function toN(v: number | string | null | undefined) { const x = parseFloat(String(v ?? '')); return isNaN(x) ? 0 : x }
// 计划批次 = 无订单量的记录(加批次创建,只有计划量);订单项有订单量
function isPlanBatch(r: Row) { return !String(r.order_qty ?? '').trim() }

const URGENCY_COLOR: Record<string, string> = {
  '急': 'bg-red-100 text-red-700', 'NG': 'bg-rose-200 text-rose-800',
  '遲': 'bg-amber-100 text-amber-700', '正常': 'bg-slate-100 text-slate-400',
}
const URGENCY_RANK: Record<string, number> = { 'NG': 0, '急': 1, '遲': 2, '正常': 3, '': 4 }
const STATUS_COLOR: Record<string, string> = {
  '待交付': 'bg-slate-100 text-slate-600', '部分交付': 'bg-blue-100 text-blue-700',
  '已交付': 'bg-emerald-100 text-emerald-700', '逾期': 'bg-red-100 text-red-700',
}
const STATUS_RANK: Record<string, number> = { '逾期': 0, '待交付': 1, '部分交付': 2, '已交付': 3 }

// 列定义：id / 表头 / 排序取值 / 是否数字右对齐
type ColId = 'order' | 'line' | 'model' | 'part' | 'desc' | 'urgency' | 'qty' | 'orderDate'
  | 'dueDate' | 'replyDate' | 'batch' | 'planQty' | 'planDate' | 'actualQty' | 'actualDate' | 'status' | 'factory' | 'buyer'

const SORT_VAL: Record<ColId, (r: Row) => string | number> = {
  order: r => r.customer_order_no, line: r => parseInt(r.line_no) || 0, model: r => r.model_no,
  part: r => r.customer_part_no, desc: r => r.product_desc, urgency: r => URGENCY_RANK[r.urgency] ?? 4,
  qty: r => r.order_qty ?? -1, orderDate: r => r.order_date ?? 0, dueDate: r => r.customer_due_date ?? Infinity,
  replyDate: r => r.supplier_reply_date ?? 0,
  batch: r => r.batch_no ?? 0, planQty: r => r.plan_qty ?? -1, planDate: r => r.plan_date ?? 0,
  actualQty: r => r.actual_qty ?? -1, actualDate: r => r.actual_date ?? 0, status: r => STATUS_RANK[r.status] ?? 1,
  factory: r => r.factory_area, buyer: r => r.buyer,
}

const GROUP_OPTS: { id: string; label: string; acc?: (r: Row) => string }[] = [
  { id: 'none', label: '不分组' },
  { id: 'order', label: '按订单号', acc: r => r.customer_order_no || '—' },
  { id: 'model', label: '按型号', acc: r => r.model_no || '—' },
  { id: 'part', label: '按客户料号', acc: r => r.customer_part_no || '—' },
  { id: 'status', label: '按状态', acc: r => r.status || '待交付' },
  { id: 'urgency', label: '按紧急度', acc: r => r.urgency || '正常' },
  { id: 'factory', label: '按厂区', acc: r => r.factory_area || '—' },
  { id: 'buyer', label: '按采购员', acc: r => r.buyer || '—' },
]

export default function DeliveryPage() {
  const [rows, setRows] = useState<Row[]>([])
  const [loading, setLoading] = useState(true)
  const [query, setQuery] = useState('')
  const [groupBy, setGroupBy] = useState('none')
  const [statusFilter, setStatusFilter] = useState('all')
  const [viewMode, setViewMode] = useState<'list' | 'week' | 'month'>('list')
  const [sortId, setSortId] = useState<ColId>('dueDate')
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('asc')

  const [importOpen, setImportOpen] = useState(false)
  const [importText, setImportText] = useState('')
  const [importing, setImporting] = useState(false)
  const [importResult, setImportResult] = useState<any>(null)

  const [batchOpen, setBatchOpen] = useState(false)
  const [batchSrc, setBatchSrc] = useState<Row | null>(null)
  const [batchNo, setBatchNo] = useState('')
  const [batchQty, setBatchQty] = useState('')
  const [batchDateMs, setBatchDateMs] = useState<number>(todayMs())
  const [batchRemark, setBatchRemark] = useState('')
  const [savingBatch, setSavingBatch] = useState(false)

  // 新建交付批次（关联订单）
  const [newOpen, setNewOpen] = useState(false)
  const [orders, setOrders] = useState<Order[]>([])
  const [ordersLoading, setOrdersLoading] = useState(false)
  const [orderQuery, setOrderQuery] = useState('')
  const [pickedOrder, setPickedOrder] = useState<Order | null>(null)
  const [nLine, setNLine] = useState('')
  const [nBatch, setNBatch] = useState('1')
  const [nQty, setNQty] = useState('')
  const [nDateMs, setNDateMs] = useState<number>(todayMs())
  const [nRemark, setNRemark] = useState('')
  const [savingNew, setSavingNew] = useState(false)

  // 给已有行关联订单
  const [linkOpen, setLinkOpen] = useState(false)
  const [linkRow, setLinkRow] = useState<Row | null>(null)
  const [linkQuery, setLinkQuery] = useState('')
  const [linking, setLinking] = useState(false)

  async function load() {
    setLoading(true)
    try {
      const d = await fetch('/api/erp/delivery/list').then(r => r.json())
      if (d.success) setRows(d.items || [])
    } catch {} finally { setLoading(false) }
  }
  useEffect(() => {
    load()
    // 支持 /erp/delivery?q=xxx 直达过滤(产品统筹等页面跳转用)
    const uq = new URLSearchParams(window.location.search).get('q')
    if (uq) setQuery(uq)
  }, [])

  async function doImport() {
    setImporting(true); setImportResult(null)
    try {
      const d = await fetch('/api/erp/delivery/import', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: importText }),
      }).then(r => r.json())
      setImportResult(d)
      if (d.success) { await load() }
    } catch (e: any) {
      setImportResult({ success: false, error: e?.message || '网络错误' })
    } finally { setImporting(false) }
  }

  // 计划批次：按 订单+项次 归到对应订单项下
  // （必须定义在 view/effStatus 之前：它们会用到 batchesOf）
  const batchesByLine = useMemo(() => {
    const m = new Map<string, Row[]>()
    for (const r of rows) {
      if (!isPlanBatch(r)) continue
      const k = r.customer_order_no + '|' + r.line_no
      if (!m.has(k)) m.set(k, [])
      m.get(k)!.push(r)
    }
    for (const arr of m.values()) arr.sort((a, b) => (a.batch_no || 0) - (b.batch_no || 0))
    return m
  }, [rows])
  const batchesOf = (r: Row) => batchesByLine.get(r.customer_order_no + '|' + r.line_no) || []

  // 订单项的已交 = 本行实际 + 其下所有计划批次的实际
  // （出货可能记在主行,也可能记在某个计划批次上,两者都要算进来）
  function deliveredOf(r: Row): number {
    const own = toN(r.actual_qty)
    if (isPlanBatch(r)) return own
    return own + batchesOf(r).reduce((s, b) => s + toN(b.actual_qty), 0)
  }

  // 派生：每行有效状态（含逾期判定）
  // 计划批次：过了计划日还没交足(没挂 INV) → 逾期标红。不自动删除:
  // 过期未交正是"承诺没兑现"的信号,删掉就看不见延误了。
  function effStatus(r: Row): string {
    if (r.status === '已交付') return '已交付'
    const delivered = deliveredOf(r)
    const target = r.plan_qty ?? r.order_qty ?? 0
    if (target > 0 && delivered >= target) return '已交付'
    const due = isPlanBatch(r) ? (r.plan_date ?? r.customer_due_date) : r.customer_due_date
    if (due && due < todayMs() && delivered < target) return '逾期'
    return r.status || '待交付'
  }

  const view = useMemo(() => {
    const q = query.trim().toLowerCase()
    let list = rows.filter(r => {
      if (isPlanBatch(r)) return false   // 计划批次不进主列表(作为订单项的子行渲染)
      if (q && !(r.customer_order_no.toLowerCase().includes(q) || r.customer_part_no.toLowerCase().includes(q)
        || r.model_no.toLowerCase().includes(q) || r.product_desc.toLowerCase().includes(q)
        || (r.buyer || '').toLowerCase().includes(q))) return false
      if (statusFilter !== 'all' && effStatus(r) !== statusFilter) return false
      return true
    })
    const acc = SORT_VAL[sortId]
    list = [...list].sort((a, b) => {
      const va = acc(a), vb = acc(b)
      let c = 0
      if (typeof va === 'number' && typeof vb === 'number') c = va - vb
      else c = String(va).localeCompare(String(vb), 'zh')
      return sortDir === 'asc' ? c : -c
    })
    return list
  }, [rows, query, statusFilter, sortId, sortDir])

  // 分组
  const grouped = useMemo(() => {
    const opt = GROUP_OPTS.find(o => o.id === groupBy)
    if (!opt || !opt.acc) return null
    const map = new Map<string, Row[]>()
    for (const r of view) {
      const k = opt.acc(r)
      if (!map.has(k)) map.set(k, [])
      map.get(k)!.push(r)
    }
    return Array.from(map.entries())
  }, [view, groupBy])

  // 计划批次折叠：默认展开,记录被折叠的订单项
  const [collapsedLines, setCollapsedLines] = useState<Set<string>>(new Set())
  const lineKey = (r: Row) => r.customer_order_no + '|' + r.line_no
  const isCollapsed = (r: Row) => collapsedLines.has(lineKey(r))
  function toggleCollapse(r: Row) {
    setCollapsedLines(prev => {
      const next = new Set(prev); const k = lineKey(r)
      next.has(k) ? next.delete(k) : next.add(k)
      return next
    })
  }

  function toggleSort(id: ColId) {
    if (sortId === id) setSortDir(d => (d === 'asc' ? 'desc' : 'asc'))
    else { setSortId(id); setSortDir('asc') }
  }

  function openAddBatch(src: Row) {
    const sameLine = rows.filter(r => r.customer_order_no === src.customer_order_no && r.line_no === src.line_no && r.batch_no)
    setBatchSrc(src); setBatchNo(String(sameLine.length + 1)); setBatchQty(''); setBatchDateMs(todayMs()); setBatchRemark('')
    setBatchOpen(true)
  }

  async function ensureOrders() {
    if (orders.length > 0) return
    setOrdersLoading(true)
    try {
      const d = await fetch('/api/erp/orders/list').then(r => r.json())
      if (d.success) setOrders((d.orders || []).filter((order: Order) => order.finished !== '订单完结'))
    } catch {} finally { setOrdersLoading(false) }
  }
  async function openNew() {
    setPickedOrder(null); setOrderQuery(''); setNLine(''); setNBatch('1'); setNQty(''); setNDateMs(todayMs()); setNRemark('')
    setNewOpen(true); ensureOrders()
  }
  function openLink(row: Row) {
    setLinkRow(row); setLinkQuery(row.customer_order_no || ''); setLinkOpen(true); ensureOrders()
  }
  async function doLink(o: Order) {
    if (!linkRow) return
    setLinking(true)
    try {
      const d = await fetch(`/api/erp/delivery/batch/${linkRow.record_id}`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ order_record_id: o.record_id }),
      }).then(r => r.json())
      if (d.success) { setLinkOpen(false); await load() }
      else alert(d.error || '关联失败')
    } finally { setLinking(false) }
  }
  async function unlink(row: Row) {
    if (!confirm('取消该行与订单的关联？')) return
    await fetch(`/api/erp/delivery/batch/${row.record_id}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ order_record_id: '' }),
    })
    await load()
  }
  function pickOrder(o: Order) {
    if (o.finished === '订单完结') return
    setPickedOrder(o)
    setNQty(o.qty_remain == null ? '' : String(o.qty_remain))
  }
  async function saveFromOrder() {
    if (!pickedOrder || pickedOrder.finished === '订单完结') return
    if (!nQty.trim() || !Number.isFinite(Number(nQty)) || Number(nQty) <= 0) {
      alert('请按实际交付安排填写大于 0 的本批数量')
      return
    }
    setSavingNew(true)
    try {
      const d = await fetch('/api/erp/delivery/from-order', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          order_record_id: pickedOrder.record_id,
          customer_order_no: pickedOrder.order_no,
          line_no: nLine,
          model_no: pickedOrder.part_no,
          product_desc: pickedOrder.product,
          order_qty: pickedOrder.qty_total || null,
          batch_no: parseFloat(nBatch) || null,
          plan_qty: parseFloat(nQty) || null,
          plan_date_ms: nDateMs,
          remark: nRemark,
        }),
      }).then(r => r.json())
      if (d.success) { setNewOpen(false); await load() }
      else alert(d.error || '新建失败')
    } finally { setSavingNew(false) }
  }
  async function saveBatch() {
    if (!batchSrc) return
    setSavingBatch(true)
    try {
      await fetch('/api/erp/delivery/batch', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          source_record_id: batchSrc.record_id, batch_no: parseFloat(batchNo) || null,
          plan_qty: parseFloat(batchQty) || null, plan_date_ms: batchDateMs, remark: batchRemark,
        }),
      })
      setBatchOpen(false); await load()
    } finally { setSavingBatch(false) }
  }
  async function markDelivered(r: Row) {
    const qty = r.plan_qty ?? r.order_qty ?? 0
    const deliveredOn = todayMs()
    const when = fmtDFull(deliveredOn)
    if (!confirm(`确认把 ${r.customer_order_no}/项次${r.line_no}${r.batch_no ? ' 批次' + r.batch_no : ''} 标记为已交付？\n实交数量 ${qty}，交付日期 ${when}`)) return
    await fetch(`/api/erp/delivery/batch/${r.record_id}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status: '已交付', actual_qty: qty, actual_date_ms: deliveredOn }),
    })
    await load()
  }
  async function saveSupplierDate(r: Row, dateStr: string) {
    const ms = parseCNDateInput(dateStr)
    if (dateStr && ms == null) return
    setRows(prev => prev.map(x => x.record_id === r.record_id ? { ...x, supplier_reply_date: ms } : x))
    await fetch(`/api/erp/delivery/batch/${r.record_id}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ supplier_reply_date_ms: ms }),
    })
  }
  async function savePlanDate(r: Row, dateStr: string) {
    const ms = parseCNDateInput(dateStr)
    if (dateStr && ms == null) return
    setRows(prev => prev.map(x => x.record_id === r.record_id ? { ...x, plan_date: ms } : x))
    await fetch(`/api/erp/delivery/batch/${r.record_id}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ plan_date_ms: ms }),
    })
  }
  async function savePlanQty(r: Row, v: string) {
    const q = v.trim() === '' ? null : parseFloat(v)
    if (q !== null && isNaN(q)) return
    setRows(prev => prev.map(x => x.record_id === r.record_id ? { ...x, plan_qty: q } : x))
    await fetch(`/api/erp/delivery/batch/${r.record_id}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ plan_qty: q ?? 0 }),
    })
  }
  async function saveRemark(r: Row, v: string) {
    if (v === (r.remark || '')) return
    setRows(prev => prev.map(x => x.record_id === r.record_id ? { ...x, remark: v } : x))
    await fetch(`/api/erp/delivery/batch/${r.record_id}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ remark: v }),
    })
  }
  async function undoDeliver(r: Row) {
    if (!confirm(`撤销 ${r.customer_order_no}/项次${r.line_no} 的交付？将清空实交数量/日期，状态回到待交付。`)) return
    await fetch(`/api/erp/delivery/batch/${r.record_id}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ undo: true }),
    })
    await load()
  }
  async function delBatch(r: Row) {
    if (!confirm(`删除 ${r.customer_order_no}/项次${r.line_no}${r.batch_no ? ' 批次' + r.batch_no : ''} 这条？`)) return
    await fetch(`/api/erp/delivery/batch/${r.record_id}`, { method: 'DELETE' })
    await load()
  }

  // 表头单元格
  const Th = ({ id, label, num }: { id: ColId; label: string; num?: boolean }) => (
    <th onClick={() => toggleSort(id)}
      className={`px-2 py-2 font-semibold text-slate-600 cursor-pointer select-none hover:bg-slate-100 whitespace-nowrap ${num ? 'text-right' : 'text-left'}`}>
      <span className="inline-flex items-center gap-0.5">
        {label}
        {sortId === id && (sortDir === 'asc' ? <ArrowUp className="h-3 w-3" /> : <ArrowDown className="h-3 w-3" />)}
      </span>
    </th>
  )

  const COLSPAN = 20
  function renderRow(r: Row) {
    const es = effStatus(r)
    const delivered = deliveredOf(r)   // 本行实际 + 子批次实际
    const gap = Math.max(toN(r.order_qty) - delivered, 0)   // 缺口=订单量−已交(计划量不参与)
    const myBatches = batchesOf(r)
    const planTotal = myBatches.reduce((s, b) => s + toN(b.plan_qty), 0)
    return (
      <tr key={r.record_id} className="border-t border-slate-100 hover:bg-violet-50/40">
        <td className="px-2 py-1.5 font-mono font-semibold whitespace-nowrap">
          {r.customer_order_no
            ? <Link href={`/erp/orders?q=${encodeURIComponent(r.customer_order_no)}`} title="跳转到订单页"
                className="text-violet-700 hover:underline inline-flex items-center gap-0.5">
                {r.customer_order_no}<ExternalLink className="h-3 w-3 opacity-50" />
              </Link>
            : <span className="text-slate-400">—</span>}
        </td>
        <td className="px-2 py-1.5 text-center text-slate-500">{r.line_no || '—'}</td>
        <td className="px-2 py-1.5 font-mono text-slate-700 whitespace-nowrap">{r.model_no || '—'}</td>
        <td className="px-2 py-1.5 font-mono text-slate-500 whitespace-nowrap">{r.customer_part_no || '—'}</td>
        <td className="px-2 py-1.5 text-slate-600 max-w-[220px] truncate" title={r.product_desc}>{r.product_desc || '—'}</td>
        <td className="px-2 py-1.5">
          {r.urgency && r.urgency !== '正常'
            ? <Badge className={`text-[10px] px-1.5 ${URGENCY_COLOR[r.urgency] || ''}`}>{r.urgency}</Badge>
            : <span className="text-slate-300">—</span>}
        </td>
        <td className="px-2 py-1.5 text-right font-mono text-slate-800">{r.order_qty ?? '—'}</td>
        <td className="px-2 py-1.5 text-right text-slate-500 whitespace-nowrap" title={fmtDFull(r.order_date)}>{fmtD(r.order_date)}</td>
        <td className="px-2 py-1.5 text-right whitespace-nowrap" title={fmtDFull(r.customer_due_date)}>
          <span className={es === '逾期' ? 'text-red-600 font-semibold' : 'text-slate-600'}>{fmtD(r.customer_due_date)}</span>
        </td>
        <td className="px-2 py-1.5 text-right whitespace-nowrap" title="厂商回复交期(可改)">
          <input type="date" value={fmtDFull(r.supplier_reply_date)} onChange={e => saveSupplierDate(r, e.target.value)}
            className="text-[11px] text-indigo-600 bg-transparent border border-transparent hover:border-indigo-200 focus:border-indigo-400 rounded px-0.5 py-0.5 cursor-pointer outline-none w-[96px]" />
        </td>
        <td className="px-2 py-1.5 text-center">
          {myBatches.length
            ? <button onClick={() => toggleCollapse(r)} title={isCollapsed(r) ? '展开计划批次' : '折叠'}
                className="inline-flex items-center gap-0.5 text-[11px] text-violet-600 hover:text-violet-800">
                {isCollapsed(r) ? <ChevronRight className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}{myBatches.length}批
              </button>
            : <span className="text-slate-300">—</span>}
        </td>
        <td className="px-2 py-1.5 text-right font-mono text-blue-700" title="计划合计(各批次计划量之和)">{planTotal > 0 ? planTotal : '—'}</td>
        <td className="px-2 py-1.5 text-right text-slate-300">—</td>
        <td className="px-2 py-1.5 text-right font-mono text-emerald-700"
            title={myBatches.length > 0 ? `本行 ${toN(r.actual_qty)} + 批次 ${delivered - toN(r.actual_qty)}` : undefined}>
          {delivered > 0 ? delivered : '—'}
        </td>
        <td className="px-2 py-1.5 text-right text-slate-500 whitespace-nowrap" title={fmtDFull(r.actual_date)}>{fmtD(r.actual_date)}</td>
        <td className="px-2 py-1.5 text-right font-mono">{gap > 0 ? <span className="text-amber-600">{gap}</span> : <span className="text-slate-300">0</span>}</td>
        <td className="px-2 py-1.5">
          <Badge className={`text-[10px] px-1.5 ${STATUS_COLOR[es] || ''}`}>{es}</Badge>
          {r.invoices && r.invoices.length > 0 && (
            <div className="mt-0.5 space-y-0.5">
              {r.invoices.map((iv, k) => (
                <div key={k} className="flex items-center gap-1 text-[10px] whitespace-nowrap">
                  {iv.inv_pdf
                    ? <a href={`/api/erp/invoice/download-pdf?file_token=${iv.inv_pdf}&kind=invoice`} target="_blank" rel="noreferrer" className="text-indigo-600 hover:underline font-mono inline-flex items-center gap-0.5" title="查看 INVOICE PDF">{iv.invoice_no}<ExternalLink className="h-2.5 w-2.5" /></a>
                    : <span className="text-slate-500 font-mono">{iv.invoice_no}</span>}
                  {iv.pl_pdf && <a href={`/api/erp/invoice/download-pdf?file_token=${iv.pl_pdf}&kind=pl`} target="_blank" rel="noreferrer" className="text-slate-400 hover:text-indigo-600" title="装箱单 PL">PL</a>}
                </div>
              ))}
            </div>
          )}
        </td>
        <td className="px-2 py-1.5" title="备注(可改,实时保存)">
          <input type="text" defaultValue={r.remark || ''} key={'rm' + r.record_id + (r.remark || '')} onBlur={e => saveRemark(r, e.target.value)}
            placeholder="加备注…" className="text-[11px] text-slate-600 bg-transparent border border-transparent hover:border-slate-200 focus:border-violet-400 rounded px-1 py-0.5 outline-none w-[140px]" />
        </td>
        <td className="px-2 py-1.5 text-center">
          {r.order_record_id
            ? <button onClick={() => unlink(r)} title="已关联订单，点击取消关联"><Link2 className="h-3.5 w-3.5 text-emerald-500 inline hover:text-red-500" /></button>
            : <button onClick={() => openLink(r)} title="点击关联订单" className="inline-flex items-center gap-0.5 text-amber-500 hover:text-violet-700"><Link2Off className="h-3.5 w-3.5" /><span className="text-[10px]">关联</span></button>}
        </td>
        <td className="px-2 py-1.5 whitespace-nowrap text-right sticky right-0 z-[5] bg-white shadow-[-6px_0_6px_-4px_rgba(0,0,0,0.08)]">
          {es === '已交付'
            ? <button onClick={() => undoDeliver(r)} title="撤销交付"
                className="inline-flex items-center text-amber-600 hover:text-amber-800 mr-1.5"><RotateCcw className="h-3.5 w-3.5" /></button>
            : <button onClick={() => markDelivered(r)} title="勾交付（会确认）"
                className="inline-flex items-center text-emerald-600 hover:text-emerald-800 mr-1.5"><CheckCircle2 className="h-4 w-4" /></button>}
          <button onClick={() => openAddBatch(r)} title="加批次"
            className="inline-flex items-center text-slate-500 hover:text-violet-700 mr-1.5"><Plus className="h-4 w-4" /></button>
          <button onClick={() => delBatch(r)} title="删除"
            className="inline-flex items-center text-slate-300 hover:text-red-600"><Trash2 className="h-3.5 w-3.5" /></button>
        </td>
      </tr>
    )
  }

  // 计划批次子行（缩进，只有 批次/计划量/计划日/备注/删）
  function renderBatchRow(b: Row) {
    return (
      <tr key={b.record_id} className="border-t border-slate-50 bg-slate-50/40">
        <td className="px-2 py-1 pl-6 text-[11px] text-slate-400 whitespace-nowrap">↳ 计划批次</td>
        <td colSpan={9}></td>
        <td className="px-2 py-1 text-center text-slate-600 text-xs">{b.batch_no}</td>
        <td className="px-2 py-1 text-right" title="计划交付数量(可改)">
          <input type="number" defaultValue={b.plan_qty ?? ''} key={'bpq' + b.record_id + (b.plan_qty ?? '')} onBlur={e => savePlanQty(b, e.target.value)}
            className="text-[11px] font-mono text-blue-700 bg-transparent border border-transparent hover:border-blue-200 focus:border-blue-400 rounded px-0.5 py-0.5 outline-none w-[56px] text-right" placeholder="—" />
        </td>
        <td className="px-2 py-1 text-right whitespace-nowrap" title="计划交付日期(可改)">
          <input type="date" value={fmtDFull(b.plan_date)} onChange={e => savePlanDate(b, e.target.value)}
            className="text-[11px] text-slate-600 bg-transparent border border-transparent hover:border-blue-200 focus:border-blue-400 rounded px-0.5 py-0.5 cursor-pointer outline-none w-[96px]" />
        </td>
        {/* 实际交付 / 实际日期 / 缺口 / 状态+INV：真实出了才有,没出的空着 */}
        <td className="px-2 py-1 text-right font-mono text-[11px] text-emerald-700">{b.actual_qty ? b.actual_qty : '—'}</td>
        <td className="px-2 py-1 text-right text-[11px] text-slate-500 whitespace-nowrap">{fmtD(b.actual_date)}</td>
        <td className="px-2 py-1 text-right font-mono text-[11px]">
          {(() => { const g = Math.max(toN(b.plan_qty) - toN(b.actual_qty), 0)
            return g > 0 ? <span className="text-amber-600">{g}</span> : <span className="text-slate-300">0</span> })()}
        </td>
        <td className="px-2 py-1">
          {(() => { const bs = effStatus(b)
            return <Badge className={`text-[9px] px-1 ${STATUS_COLOR[bs] || ''}`}>{bs}</Badge> })()}
          {b.invoices && b.invoices.length > 0 && (
            <div className="mt-0.5 space-y-0.5">
              {b.invoices.map(iv => (
                <div key={iv.invoice_no} className="text-[10px] whitespace-nowrap">
                  {iv.inv_pdf
                    ? <a href={`/api/erp/invoice/download-pdf?file_token=${iv.inv_pdf}&kind=invoice`} target="_blank" rel="noreferrer"
                         className="text-indigo-600 hover:underline font-mono inline-flex items-center gap-0.5" title="查看 INVOICE PDF">{iv.invoice_no}<ExternalLink className="h-2.5 w-2.5" /></a>
                    : <span className="font-mono text-slate-500">{iv.invoice_no}</span>}
                </div>
              ))}
            </div>
          )}
        </td>
        <td className="px-2 py-1" title="批次备注(可改)">
          <input type="text" defaultValue={b.remark || ''} key={'brm' + b.record_id + (b.remark || '')} onBlur={e => saveRemark(b, e.target.value)}
            placeholder="批次备注…" className="text-[11px] text-slate-600 bg-transparent border border-transparent hover:border-slate-200 focus:border-violet-400 rounded px-1 py-0.5 outline-none w-[140px]" />
        </td>
        <td></td>
        <td className="px-2 py-1 text-right sticky right-0 z-[5] bg-slate-50 shadow-[-6px_0_6px_-4px_rgba(0,0,0,0.08)]">
          <button onClick={() => delBatch(b)} title="删除此计划批次" className="inline-flex items-center text-slate-300 hover:text-red-600"><Trash2 className="h-3 w-3" /></button>
        </td>
      </tr>
    )
  }
  const renderLine = (r: Row) => [renderRow(r), ...(isCollapsed(r) ? [] : batchesOf(r).map(renderBatchRow))]

  const ctrlCls = "h-9 rounded-md border border-slate-200 bg-white px-3 text-sm text-slate-700 focus:outline-none focus:ring-2 focus:ring-violet-200"

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-[1500px] mx-auto space-y-4">
        <div className="flex items-center justify-between flex-wrap gap-3">
          <div className="flex items-center gap-3">
            <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" /> 返回 ERP</Button></Link>
            <div>
              <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2"><Truck className="h-6 w-6 text-violet-600" /> 交付计划</h1>
              <p className="text-sm text-slate-500">参照客户跟催表，按订单+项次分批交付，团队执行</p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <Link href="/erp/product-overview">
              <Button variant="outline" className="gap-1 border-indigo-200 text-indigo-700 hover:bg-indigo-50">
                <PackageCheck className="h-4 w-4" /> 产品统筹
              </Button>
            </Link>
            <Link href="/erp/delivery/planning">
              <Button variant="outline" className="gap-1 border-emerald-200 text-emerald-700 hover:bg-emerald-50">
                <PackageCheck className="h-4 w-4" /> 物料规划
              </Button>
            </Link>
            <Link href="/erp/delivery/reconcile-inv">
              <Button variant="outline" className="gap-1 border-indigo-200 text-indigo-700 hover:bg-indigo-50">
                <Link2 className="h-4 w-4" /> 关联历史INV
              </Button>
            </Link>
            <Button onClick={openNew} variant="outline" className="gap-1 border-violet-200 text-violet-700 hover:bg-violet-50">
              <Plus className="h-4 w-4" /> 新建交付批次
            </Button>
            <Button onClick={() => { setImportText(''); setImportResult(null); setImportOpen(true) }} className="bg-violet-600 hover:bg-violet-700 gap-1">
              <ClipboardPaste className="h-4 w-4" /> 粘贴客户跟催表导入
            </Button>
          </div>
        </div>

        {/* 工具栏 */}
        <div className="flex items-center gap-3 flex-wrap bg-white rounded-lg shadow-sm px-4 py-3">
          <div className="relative flex-1 min-w-[220px] max-w-md">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
            <Input placeholder="搜 订单号 / 客户料号 / 型号 / 品名 / 采购员" value={query} onChange={e => setQuery(e.target.value)} className="pl-9 h-9" />
          </div>
          <div className="flex items-center gap-1.5">
            <span className="text-xs text-slate-400">分组</span>
            <select value={groupBy} onChange={e => setGroupBy(e.target.value)} className={ctrlCls}>
              {GROUP_OPTS.map(o => <option key={o.id} value={o.id}>{o.label}</option>)}
            </select>
          </div>
          <div className="flex items-center gap-1.5">
            <span className="text-xs text-slate-400">状态</span>
            <select value={statusFilter} onChange={e => setStatusFilter(e.target.value)} className={ctrlCls}>
              <option value="all">全部</option>
              <option value="待交付">待交付</option>
              <option value="部分交付">部分交付</option>
              <option value="已交付">已交付</option>
              <option value="逾期">逾期</option>
            </select>
          </div>
          <div className="flex items-center gap-0.5 bg-slate-100 rounded-md p-0.5">
            {([['list', '列表'], ['week', '按周'], ['month', '按月']] as const).map(([m, lab]) => (
              <button key={m} onClick={() => setViewMode(m)}
                className={`text-xs px-2.5 py-1 rounded ${viewMode === m ? 'bg-white shadow text-violet-700 font-medium' : 'text-slate-500 hover:text-slate-700'}`}>
                {lab}
              </button>
            ))}
          </div>
          <div className="text-xs text-slate-400 ml-auto">{view.length} / {rows.length} 条</div>
        </div>

        {loading ? (
          <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
        ) : viewMode !== 'list' ? (
          <TimeAgg rows={rows} mode={viewMode} query={query}
            batchesOf={batchesOf} deliveredOf={deliveredOf}
            onJump={o => { setQuery(o); setViewMode('list') }} />
        ) : view.length === 0 ? (
          <div className="text-center py-16 text-slate-400 text-sm">无记录，点右上角「粘贴客户跟催表导入」开始</div>
        ) : (
          <div className="bg-white rounded-lg shadow-sm overflow-x-auto">
            <table className="w-full text-xs border-collapse">
              <thead className="bg-slate-50 sticky top-0 z-10">
                <tr>
                  <Th id="order" label="订单号" /><Th id="line" label="项次" /><Th id="model" label="型号" />
                  <Th id="part" label="客户料号" /><Th id="desc" label="品名" /><Th id="urgency" label="急" />
                  <Th id="qty" label="订单量" num /><Th id="orderDate" label="下单日" num /><Th id="dueDate" label="需求日" num />
                  <Th id="replyDate" label="厂商回复日" num /><Th id="batch" label="批次" /><Th id="planQty" label="计划量" num /><Th id="planDate" label="计划日" num />
                  <Th id="actualQty" label="实交" num /><Th id="actualDate" label="实交日" num />
                  <th className="px-2 py-2 font-semibold text-slate-600 text-right whitespace-nowrap">缺口</th>
                  <Th id="status" label="状态" />
                  <th className="px-2 py-2 font-semibold text-slate-600 text-left">备注</th>
                  <th className="px-2 py-2 font-semibold text-slate-600 text-center">联</th>
                  <th className="px-2 py-2 font-semibold text-slate-600 text-right sticky right-0 z-20 bg-slate-50 shadow-[-6px_0_6px_-4px_rgba(0,0,0,0.08)]">操作</th>
                </tr>
              </thead>
              <tbody>
                {grouped
                  ? grouped.map(([gk, items]) => {
                    // items 均为订单项;订单总量=各项次订单量之和,已交付=各项次实交之和(含其计划批次)
                    const totQty = items.reduce((s, x) => s + toN(x.order_qty), 0)
                    const totDeliv = items.reduce((s, x) => s + deliveredOf(x), 0)
                    const totUndeliv = Math.max(totQty - totDeliv, 0)
                    return (
                      <Fragment key={'g-' + gk}>
                        <tr className="bg-violet-50/70 border-t-2 border-violet-100">
                          <td colSpan={COLSPAN} className="px-3 py-1.5 text-xs font-semibold text-violet-800">
                            {gk} <span className="text-slate-400 font-normal">· {items.length} 项 · 订单总量 <b className="text-slate-600">{totQty}</b> · 已交付 <b className="text-emerald-700">{totDeliv}</b> · 未交付 <b className="text-amber-700">{totUndeliv}</b></span>
                          </td>
                        </tr>
                        {items.flatMap(renderLine)}
                      </Fragment>
                    )
                  })
                  : view.flatMap(renderLine)}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* 导入弹窗 */}
      <Dialog open={importOpen} onOpenChange={setImportOpen}>
        <DialogContent className="max-w-3xl">
          <DialogHeader><DialogTitle>粘贴客户跟催表导入</DialogTitle></DialogHeader>
          <p className="text-xs text-slate-500">从客户供应商门户(Supplier Portal)的「跟催資料」整段复制（含表头也行），粘到下面。系统自动按列解析、按订单号关联我们的订单，重复的会跳过。</p>
          <Textarea rows={10} value={importText} onChange={e => setImportText(e.target.value)} placeholder="催料日期	廠區	採購人員	狀態	訂單單號	項次	料號	..." className="font-mono text-xs" />
          {importResult && (
            <div className={`text-sm rounded p-2 ${importResult.success ? 'bg-emerald-50 text-emerald-700' : 'bg-red-50 text-red-700'}`}>
              {importResult.success
                ? <>✅ 导入 {importResult.created} 条，其中 {importResult.linked_to_order} 条已关联订单{importResult.duplicate ? `，跳过重复 ${importResult.duplicate} 条` : ''}{importResult.skipped ? `，跳过无效 ${importResult.skipped} 行` : ''}{importResult.errors?.length ? `，失败 ${importResult.errors.length}` : ''}</>
                : <>❌ {importResult.error}</>}
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setImportOpen(false)}>关闭</Button>
            <Button onClick={doImport} disabled={importing || !importText.trim()} className="bg-violet-600 hover:bg-violet-700">
              {importing ? <><Loader2 className="h-4 w-4 mr-1 animate-spin" />导入中</> : '解析并导入'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 加批次弹窗 */}
      <Dialog open={batchOpen} onOpenChange={setBatchOpen}>
        <DialogContent className="max-w-md">
          <DialogHeader><DialogTitle>加交付批次</DialogTitle></DialogHeader>
          {batchSrc && <div className="text-xs text-slate-500">{batchSrc.customer_order_no} · 项次{batchSrc.line_no} · {batchSrc.product_desc || batchSrc.model_no}</div>}
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1"><Label className="text-xs">批次序号</Label><Input type="number" value={batchNo} onChange={e => setBatchNo(e.target.value)} /></div>
            <div className="space-y-1"><Label className="text-xs">计划交付数量</Label><Input type="number" value={batchQty} onChange={e => setBatchQty(e.target.value)} /></div>
          </div>
          <div className="space-y-1"><Label className="text-xs">计划交付日期</Label>
            <Input type="date" value={fmtDFull(batchDateMs)} onChange={e => { const ms = parseCNDateInput(e.target.value); if (ms != null) setBatchDateMs(ms) }} />
          </div>
          <div className="space-y-1"><Label className="text-xs">备注</Label><Input value={batchRemark} onChange={e => setBatchRemark(e.target.value)} placeholder="选填" /></div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setBatchOpen(false)}>取消</Button>
            <Button onClick={saveBatch} disabled={savingBatch} className="bg-violet-600 hover:bg-violet-700">{savingBatch ? '保存中' : '保存批次'}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 新建交付批次（关联订单） */}
      <Dialog open={newOpen} onOpenChange={setNewOpen}>
        <DialogContent className="max-w-lg">
          <DialogHeader><DialogTitle>新建交付批次</DialogTitle></DialogHeader>
          {!pickedOrder ? (
            <>
              <Label className="text-xs">① 选择关联订单</Label>
              <div className="relative">
                <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
                <Input placeholder="搜 订单号 / 客户 / 产品 / 料号" value={orderQuery} onChange={e => setOrderQuery(e.target.value)} className="pl-9" autoFocus />
              </div>
              <div className="border rounded-md max-h-72 overflow-y-auto divide-y">
                {ordersLoading ? (
                  <div className="text-center py-8 text-slate-400 text-sm"><Loader2 className="h-5 w-5 animate-spin mx-auto" /></div>
                ) : (() => {
                  const q = orderQuery.trim().toLowerCase()
                  const list = (q ? orders.filter(o => o.order_no.toLowerCase().includes(q) || (o.customer || '').toLowerCase().includes(q) || (o.product || '').toLowerCase().includes(q) || (o.part_no || '').toLowerCase().includes(q)) : orders).slice(0, 50)
                  if (list.length === 0) return <div className="text-center py-8 text-slate-400 text-sm">无匹配订单</div>
                  return list.map(o => (
                    <button key={o.record_id} onClick={() => pickOrder(o)} className="w-full text-left px-3 py-2 hover:bg-violet-50 text-xs">
                      <div className="flex items-center justify-between">
                        <span className="font-mono font-semibold text-violet-700">{o.order_no || '(无号)'}</span>
                        <span className="text-slate-400">剩余 {o.qty_remain ?? '待核'} / {o.qty_total}</span>
                      </div>
                      <div className="text-slate-500 mt-0.5">{o.customer} · {o.product || o.part_no} · {o.status}</div>
                    </button>
                  ))
                })()}
              </div>
            </>
          ) : (
            <>
              <div className="bg-violet-50 rounded-md p-3 text-xs space-y-1">
                <div className="flex items-center justify-between">
                  <span className="font-mono font-bold text-violet-700">{pickedOrder.order_no}</span>
                  <button onClick={() => setPickedOrder(null)} className="text-slate-400 hover:text-violet-700">重选订单</button>
                </div>
                <div className="text-slate-600">{pickedOrder.customer} · {pickedOrder.product || pickedOrder.part_no}</div>
                <div className="text-slate-400">料号 {pickedOrder.part_no || '—'} · 订单量 {pickedOrder.qty_total} · 已出 {pickedOrder.qty_shipped ?? '待核'} · 剩余 {pickedOrder.qty_remain ?? '待核'}</div>
              </div>
              <Label className="text-xs">② 填批次信息</Label>
              <div className="grid grid-cols-3 gap-3">
                <div className="space-y-1"><Label className="text-xs text-slate-400">项次</Label><Input value={nLine} onChange={e => setNLine(e.target.value)} placeholder="选填" /></div>
                <div className="space-y-1"><Label className="text-xs text-slate-400">批次序号</Label><Input type="number" value={nBatch} onChange={e => setNBatch(e.target.value)} /></div>
                <div className="space-y-1"><Label className="text-xs text-slate-400">计划数量</Label><Input type="number" value={nQty} onChange={e => setNQty(e.target.value)} /></div>
              </div>
              <div className="space-y-1"><Label className="text-xs text-slate-400">计划交付日期</Label>
                <Input type="date" value={fmtDFull(nDateMs)} onChange={e => { const ms = parseCNDateInput(e.target.value); if (ms != null) setNDateMs(ms) }} />
              </div>
              <div className="space-y-1"><Label className="text-xs text-slate-400">备注</Label><Input value={nRemark} onChange={e => setNRemark(e.target.value)} placeholder="选填" /></div>
            </>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setNewOpen(false)}>取消</Button>
            <Button onClick={saveFromOrder} disabled={!pickedOrder || savingNew} className="bg-violet-600 hover:bg-violet-700">
              {savingNew ? '保存中' : '保存批次'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 给已有行关联订单 */}
      <Dialog open={linkOpen} onOpenChange={setLinkOpen}>
        <DialogContent className="max-w-lg">
          <DialogHeader><DialogTitle>关联订单</DialogTitle></DialogHeader>
          {linkRow && <div className="text-xs text-slate-500">为 <b className="text-violet-700 font-mono">{linkRow.customer_order_no}</b> · 项次{linkRow.line_no} · {linkRow.product_desc || linkRow.model_no} 选择关联的订单</div>}
          <div className="relative">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
            <Input placeholder="搜 订单号 / 客户 / 产品 / 料号" value={linkQuery} onChange={e => setLinkQuery(e.target.value)} className="pl-9" autoFocus />
          </div>
          <div className="border rounded-md max-h-72 overflow-y-auto divide-y">
            {ordersLoading ? (
              <div className="text-center py-8 text-slate-400 text-sm"><Loader2 className="h-5 w-5 animate-spin mx-auto" /></div>
            ) : (() => {
              const q = linkQuery.trim().toLowerCase()
              const list = (q ? orders.filter(o => o.order_no.toLowerCase().includes(q) || (o.customer || '').toLowerCase().includes(q) || (o.product || '').toLowerCase().includes(q) || (o.part_no || '').toLowerCase().includes(q)) : orders).slice(0, 50)
              if (list.length === 0) return <div className="text-center py-8 text-slate-400 text-sm">无匹配订单</div>
              return list.map(o => (
                <button key={o.record_id} onClick={() => doLink(o)} disabled={linking} className="w-full text-left px-3 py-2 hover:bg-violet-50 text-xs disabled:opacity-50">
                  <div className="flex items-center justify-between">
                    <span className="font-mono font-semibold text-violet-700">{o.order_no || '(无号)'}</span>
                    <span className="text-slate-400">剩余 {o.qty_remain ?? '待核'} / {o.qty_total}</span>
                  </div>
                  <div className="text-slate-500 mt-0.5">{o.customer} · {o.product || o.part_no} · {o.status}</div>
                </button>
              ))
            })()}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setLinkOpen(false)}>取消</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}

// ==================== 周/月 交付汇总视图 ====================
// 计划口径:计划批次的(计划日,计划量);无批次的订单项按 计划日/厂商回复日/需求日 记残量(标"未排")
// 实际口径:所有行的(实交日,实交量)。同一订单项的行与其批次是独立记录,不重复计。
interface AggUnit {
  date: number; qty: number; model: string; order: string
  line: string; batch: number | null; kind: 'plan' | 'due' | 'actual'
}

function TimeAgg({ rows, mode, query, batchesOf, deliveredOf, onJump }: {
  rows: Row[]; mode: 'week' | 'month'; query: string
  batchesOf: (r: Row) => Row[]; deliveredOf: (r: Row) => number
  onJump: (order: string) => void
}) {
  const units = useMemo(() => {
    const modelByLine = new Map<string, string>()
    for (const r of rows) {
      if (!isPlanBatch(r) && r.model_no) modelByLine.set(r.customer_order_no + '|' + r.line_no, r.model_no)
    }
    const u: AggUnit[] = []
    for (const r of rows) {
      const model = r.model_no || modelByLine.get(r.customer_order_no + '|' + r.line_no) || '(未名)'
      if (toN(r.actual_qty) > 0 && r.actual_date) {
        u.push({ date: r.actual_date, qty: toN(r.actual_qty), model, order: r.customer_order_no,
                 line: r.line_no, batch: r.batch_no, kind: 'actual' })
      }
      if (isPlanBatch(r)) {
        if (r.plan_date && toN(r.plan_qty) > 0) {
          u.push({ date: r.plan_date, qty: toN(r.plan_qty), model, order: r.customer_order_no,
                   line: r.line_no, batch: r.batch_no, kind: 'plan' })
        }
      }
    }
    for (const r of rows) {
      if (isPlanBatch(r) || batchesOf(r).length > 0) continue
      const remain = Math.max(toN(r.order_qty) - deliveredOf(r), 0)
      const date = r.plan_date ?? r.supplier_reply_date ?? r.customer_due_date
      if (remain > 0 && date) {
        u.push({ date, qty: remain, model: r.model_no || '(未名)', order: r.customer_order_no,
                 line: r.line_no, batch: null, kind: r.plan_date ? 'plan' : 'due' })
      }
    }
    return u
  }, [rows, batchesOf, deliveredOf])

  const buckets = useMemo(() => {
    const q = query.trim().toLowerCase()
    const list = q ? units.filter(x => x.model.toLowerCase().includes(q) || (x.order || '').toLowerCase().includes(q)) : units
    const map = new Map<number, { plan: number; due: number; actual: number
      planM: Map<string, number>; actualM: Map<string, number>; units: AggUnit[] }>()
    for (const x of list) {
      const key = startOfCNPeriod(x.date, mode)
      if (!map.has(key)) map.set(key, { plan: 0, due: 0, actual: 0, planM: new Map(), actualM: new Map(), units: [] })
      const b = map.get(key)!
      b.units.push(x)
      if (x.kind === 'actual') {
        b.actual += x.qty
        b.actualM.set(x.model, (b.actualM.get(x.model) || 0) + x.qty)
      } else {
        if (x.kind === 'plan') b.plan += x.qty
        else b.due += x.qty
        b.planM.set(x.model, (b.planM.get(x.model) || 0) + x.qty)
      }
    }
    for (const b of map.values()) b.units.sort((a, c) => a.date - c.date || a.order.localeCompare(c.order))
    return Array.from(map.entries()).sort((a, b) => a[0] - b[0])
  }, [units, mode, query])

  const [openKeys, setOpenKeys] = useState<Set<number>>(new Set())
  function toggleOpen(k: number) {
    setOpenKeys(prev => {
      const n = new Set(prev); n.has(k) ? n.delete(k) : n.add(k); return n
    })
  }

  const curKey = startOfCNPeriod(Date.now(), mode)

  function label(key: number) {
    if (mode === 'month') return cnDateInput(key).slice(0, 7)
    const [, month, day] = cnDateInput(key).split('-').map(Number)
    const [, endMonth, endDay] = cnDateInput(key + 6 * 86400000).split('-').map(Number)
    return `${month}/${day} ~ ${endMonth}/${endDay}`
  }

  const tot = buckets.reduce((s, [, b]) => ({
    plan: s.plan + b.plan, due: s.due + b.due, actual: s.actual + b.actual,
  }), { plan: 0, due: 0, actual: 0 })

  const chip = (m: Map<string, number>, cls: string) =>
    Array.from(m.entries()).sort((a, b) => b[1] - a[1]).map(([k, v]) => (
      <span key={k} className={`inline-block text-[10px] px-1.5 py-0.5 rounded mr-1 mb-0.5 ${cls}`}>
        {k} ×{Math.round(v)}
      </span>
    ))

  return (
    <div className="bg-white rounded-lg shadow-sm overflow-x-auto">
      <table className="w-full text-xs border-collapse">
        <thead className="bg-slate-50">
          <tr>
            <th className="px-3 py-2 text-left font-semibold text-slate-600 whitespace-nowrap">{mode === 'week' ? '周(一~日)' : '月份'}</th>
            <th className="px-3 py-2 text-right font-semibold text-slate-600">计划交付</th>
            <th className="px-3 py-2 text-right font-semibold text-slate-600" title="没排计划批次的订单项,按厂商回复日/需求日计的残量">其中按交期未排</th>
            <th className="px-3 py-2 text-right font-semibold text-slate-600">实际交付</th>
            <th className="px-3 py-2 text-right font-semibold text-slate-600" title="实际 − (计划+未排);过去的期间为负=欠交">差额</th>
            <th className="px-3 py-2 text-left font-semibold text-slate-600">计划构成</th>
            <th className="px-3 py-2 text-left font-semibold text-slate-600">实交构成</th>
          </tr>
        </thead>
        <tbody>
          {buckets.map(([key, b]) => {
            const planned = b.plan + b.due
            const diff = b.actual - planned
            const isCur = key === curKey
            const isPast = key < curKey
            const open = openKeys.has(key)
            return (
              <Fragment key={key}>
                <tr onClick={() => toggleOpen(key)}
                  className={`border-t border-slate-100 cursor-pointer ${isCur ? 'bg-violet-50/70' : isPast ? 'bg-slate-50/40' : ''} hover:bg-violet-50/40`}>
                  <td className={`px-3 py-2 font-mono whitespace-nowrap ${isCur ? 'font-bold text-violet-700' : isPast ? 'text-slate-400' : 'text-slate-700'}`}>
                    <span className="inline-flex items-center gap-1">
                      {open ? <ChevronDown className="h-3.5 w-3.5 text-slate-400" /> : <ChevronRight className="h-3.5 w-3.5 text-slate-400" />}
                      {label(key)}
                    </span>
                    {isCur && <span className="ml-1 text-[10px] bg-violet-600 text-white rounded px-1">本{mode === 'week' ? '周' : '月'}</span>}
                  </td>
                  <td className="px-3 py-2 text-right font-mono font-bold text-blue-700">{planned > 0 ? Math.round(planned) : '—'}</td>
                  <td className="px-3 py-2 text-right font-mono text-amber-600">{b.due > 0 ? Math.round(b.due) : '—'}</td>
                  <td className="px-3 py-2 text-right font-mono font-bold text-emerald-700">{b.actual > 0 ? Math.round(b.actual) : '—'}</td>
                  <td className={`px-3 py-2 text-right font-mono ${isPast && diff < 0 ? 'text-red-600 font-bold' : 'text-slate-400'}`}>
                    {planned > 0 || b.actual > 0 ? (diff > 0 ? '+' : '') + Math.round(diff) : '—'}
                  </td>
                  <td className="px-3 py-2 max-w-[300px]">{chip(b.planM, 'bg-blue-50 text-blue-700')}</td>
                  <td className="px-3 py-2 max-w-[300px]">{chip(b.actualM, 'bg-emerald-50 text-emerald-700')}</td>
                </tr>
                {open && (
                  <tr className="bg-slate-50/70">
                    <td colSpan={7} className="px-6 py-2">
                      <table className="w-full text-[11px]">
                        <thead>
                          <tr className="text-slate-400">
                            <th className="text-left px-2 py-1 font-medium">日期</th>
                            <th className="text-left px-2 py-1 font-medium">订单号</th>
                            <th className="text-center px-2 py-1 font-medium">项次</th>
                            <th className="text-center px-2 py-1 font-medium">批次</th>
                            <th className="text-left px-2 py-1 font-medium">型号</th>
                            <th className="text-right px-2 py-1 font-medium">数量</th>
                            <th className="text-left px-2 py-1 font-medium">类型</th>
                          </tr>
                        </thead>
                        <tbody>
                          {b.units.map((x, i) => (
                            <tr key={i} className="border-t border-slate-200/60">
                              <td className="px-2 py-1 font-mono text-slate-500">{fmtD(x.date)}</td>
                              <td className="px-2 py-1 font-mono">
                                <button className="text-violet-700 hover:underline"
                                  title="回列表视图查看该订单"
                                  onClick={e => { e.stopPropagation(); if (x.order) onJump(x.order) }}>
                                  {x.order || '—'}
                                </button>
                              </td>
                              <td className="px-2 py-1 text-center text-slate-500">{x.line || '—'}</td>
                              <td className="px-2 py-1 text-center">
                                {x.batch
                                  ? <span className="text-[10px] px-1.5 py-0.5 rounded bg-violet-100 text-violet-700">批{x.batch}</span>
                                  : <span className="text-slate-300">—</span>}
                              </td>
                              <td className="px-2 py-1 font-mono text-slate-600">{x.model}</td>
                              <td className="px-2 py-1 text-right font-mono font-bold">{Math.round(x.qty)}</td>
                              <td className="px-2 py-1">
                                {x.kind === 'actual'
                                  ? <span className="text-[10px] px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700">实交</span>
                                  : x.kind === 'plan'
                                    ? <span className="text-[10px] px-1.5 py-0.5 rounded bg-blue-50 text-blue-700">{x.batch ? '计划批次' : '整项计划'}</span>
                                    : <span className="text-[10px] px-1.5 py-0.5 rounded bg-amber-50 text-amber-700">按交期未排</span>}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </td>
                  </tr>
                )}
              </Fragment>
            )
          })}
          <tr className="border-t-2 border-slate-200 bg-slate-50 font-bold">
            <td className="px-3 py-2">合计</td>
            <td className="px-3 py-2 text-right font-mono text-blue-700">{Math.round(tot.plan + tot.due)}</td>
            <td className="px-3 py-2 text-right font-mono text-amber-600">{Math.round(tot.due)}</td>
            <td className="px-3 py-2 text-right font-mono text-emerald-700">{Math.round(tot.actual)}</td>
            <td colSpan={3} className="px-3 py-2 text-[11px] text-slate-400 font-normal">
              计划=计划批次+未排订单项残量(按厂商回复日/需求日);实际=实交记录;灰底=过去,紫底=当前
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  )
}
