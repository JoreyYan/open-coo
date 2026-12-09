'use client'

import { useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Card, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Plus, Search, ClipboardList, Loader2 } from 'lucide-react'
import { fmtCNDate } from '@/lib/time'
import {
  CustomerOrder, OrderKind, ORDER_KIND_LABELS, orderItemName,
  isOrderKindKnown, orderKindLabel, orderPartNoLabel, orderUnitLabel, summarizeOrderQuantities,
} from '@/lib/orderMetadata'

type SortKey =
  | 'order_date_desc' | 'order_date_asc'
  | 'promise_date_asc' | 'promise_date_desc'
  | 'order_no_desc' | 'order_no_asc'
  | 'qty_desc' | 'qty_asc'
  | 'amount_desc' | 'amount_asc'

const SORT_OPTIONS: { key: SortKey; label: string }[] = [
  { key: 'order_date_desc', label: '下单日期 ↓（最新）' },
  { key: 'order_date_asc',  label: '下单日期 ↑（最早）' },
  { key: 'promise_date_asc',  label: '交期 ↑（最近）' },
  { key: 'promise_date_desc', label: '交期 ↓（最远）' },
  { key: 'order_no_desc', label: '订单号 ↓' },
  { key: 'order_no_asc',  label: '订单号 ↑' },
  { key: 'qty_desc',  label: '数量 ↓（多→少）' },
  { key: 'qty_asc',   label: '数量 ↑（少→多）' },
  { key: 'amount_desc', label: '金额 ↓（高→低）' },
  { key: 'amount_asc',  label: '金额 ↑（低→高）' },
]

function fmtDate(ms: number | null) {
  return ms ? fmtCNDate(ms) : '—'
}

export default function OrdersPage() {
  const [orders, setOrders] = useState<CustomerOrder[]>([])
  const [loading, setLoading] = useState(true)
  const [exporting, setExporting] = useState(false)
  const [exportError, setExportError] = useState('')
  const [query, setQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [kindFilter, setKindFilter] = useState<OrderKind | 'needs_review' | ''>('')
  const [showFinished, setShowFinished] = useState(false)
  const [sortBy, setSortBy] = useState<SortKey>('order_date_desc')

  useEffect(() => {
    fetch('/api/erp/orders/list')
      .then(r => r.json())
      .then(d => { if (d.success) setOrders(d.orders || []) })
      .catch(() => {})
      .finally(() => setLoading(false))
  }, [])

  // 支持 /erp/orders?q=订单号 预填搜索（从交付计划等页跳转过来时定位订单）
  useEffect(() => {
    const q = new URLSearchParams(window.location.search).get('q')
    if (q) { setQuery(q); setShowFinished(true) }  // 显示全部(含已完结)以便定位到目标订单
  }, [])

  const filtered = useMemo(() => {
    let list = orders
    if (!showFinished) list = list.filter(o => o.finished !== '订单完结')
    if (statusFilter) list = list.filter(o => o.status === statusFilter)
    if (kindFilter === 'needs_review') list = list.filter(o => o.item_metadata_status === 'needs_review' || !isOrderKindKnown(o.order_kind))
    else if (kindFilter) list = list.filter(o => o.item_metadata_status !== 'needs_review' && o.order_kind === kindFilter)
    const q = query.trim().toLowerCase()
    if (q) {
      list = list.filter(o => [o.order_no, o.customer, o.item_description, o.product, o.part_no,
        o.customer_line_no, o.unit, o.order_kind, orderKindLabel(o.order_kind, o.item_metadata_status)]
        .some(value => (value || '').toLowerCase().includes(q)))
    }
    // 排序
    const sorted = [...list]
    const cmp = (a: number, b: number) => a - b
    switch (sortBy) {
      case 'order_date_desc': sorted.sort((a, b) => cmp(b.order_date_ms || 0, a.order_date_ms || 0)); break
      case 'order_date_asc':  sorted.sort((a, b) => cmp(a.order_date_ms || 0, b.order_date_ms || 0)); break
      case 'promise_date_asc':  sorted.sort((a, b) => cmp(a.promise_date || Infinity, b.promise_date || Infinity)); break
      case 'promise_date_desc': sorted.sort((a, b) => cmp(b.promise_date || 0, a.promise_date || 0)); break
      case 'order_no_desc': sorted.sort((a, b) => (b.order_no || '').localeCompare(a.order_no || '')); break
      case 'order_no_asc':  sorted.sort((a, b) => (a.order_no || '').localeCompare(b.order_no || '')); break
      case 'qty_desc': sorted.sort((a, b) => cmp(b.qty_total, a.qty_total)); break
      case 'qty_asc':  sorted.sort((a, b) => cmp(a.qty_total, b.qty_total)); break
      case 'amount_desc': sorted.sort((a, b) => cmp(b.amount, a.amount)); break
      case 'amount_asc':  sorted.sort((a, b) => cmp(a.amount, b.amount)); break
    }
    return sorted
  }, [orders, query, statusFilter, kindFilter, showFinished, sortBy])

  const totals = useMemo(() => ({
    count: filtered.length,
    quantities: summarizeOrderQuantities(filtered),
    amount: filtered.reduce((s, o) => s + o.amount, 0),
  }), [filtered])

  async function exportExcel() {
    setExporting(true); setExportError('')
    try {
      const { Workbook } = await import('exceljs')
      const book = new Workbook()
      const sheet = book.addWorksheet('订单管理')
      sheet.addRow(['订单号', '客户', '订单类型', '客户项次', 'PO原文品名', '关联产品', '内部料号',
        '订单数量', '单位', '单价', '订单金额', '下单日期', '约定交期', '订单原件', '状态', '备注'])
      // Use the same filtered and sorted rows as the table, including finished-order visibility.
      for (const o of filtered) {
        sheet.addRow([String(o.order_no || ''), o.customer || '',
          orderKindLabel(o.order_kind, o.item_metadata_status), o.customer_line_no || '', o.item_description || '',
          o.product || '', orderPartNoLabel(o), o.qty_total, orderUnitLabel(o.unit), o.unit_price, o.amount,
          o.order_date || '', fmtDate(o.promise_date), (o.attachments || []).map(a => a.name).join('；'),
          o.finished === '订单完结' ? '完结' : o.status || '', o.remark || ''])
      }
      sheet.getRow(1).font = { bold: true }
      sheet.views = [{ state: 'frozen', ySplit: 1 }]
      sheet.autoFilter = { from: {row: 1, column: 1}, to: {row: sheet.rowCount, column: 16} }
      sheet.columns.forEach((col, i) => { col.width = [24, 28, 16, 14, 56, 40, 22, 16, 14, 18, 22, 18, 18, 40, 14, 56][i] })
      sheet.getColumn(10).numFmt = '0.00##########'
      sheet.getColumn(11).numFmt = '#,##0.00'
      const buffer = await book.xlsx.writeBuffer()
      const url = URL.createObjectURL(new Blob([new Uint8Array(buffer)], {type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}))
      const link = document.createElement('a'); link.href = url
      link.download = `订单管理_${fmtDate(Date.now())}.xlsx`
      document.body.appendChild(link); link.click(); link.remove()
      setTimeout(() => URL.revokeObjectURL(url), 10000)
    } catch { setExportError('Excel 导出失败，请重试。') }
    finally { setExporting(false) }
  }

  return (
    <div className="min-h-screen bg-slate-50 py-8 px-4">
      <div className="max-w-7xl mx-auto space-y-6">
        <div className="flex items-center justify-between flex-wrap gap-3">
          <div className="flex items-center gap-3">
            <Link href="/erp">
              <Button variant="ghost" size="sm" className="gap-1">
                <ArrowLeft className="h-4 w-4" /> 返回 ERP
              </Button>
            </Link>
            <div>
              <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
                <ClipboardList className="h-6 w-6 text-blue-600" /> 订单管理
              </h1>
              <p className="text-sm text-slate-500">登记客户订购的品名、数量、单位、价格与订单原件。</p>
            </div>
          </div>
          <div className="flex gap-2">
          <Link href="/erp/delivery"><Button variant="outline">查看交付计划</Button></Link>
          <Link href="/erp/orders/new">
            <Button className="bg-blue-600 hover:bg-blue-700 gap-1">
              <Plus className="h-4 w-4" /> 新建订单
            </Button>
          </Link>
          </div>
        </div>

        {/* 搜索 + 过滤 */}
        <Card className="border-none shadow-md">
          <CardContent className="pt-5 pb-4">
            <div className="flex items-center gap-3 flex-wrap">
              <div className="relative flex-1 min-w-64">
                <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
                <Input
                  placeholder="搜订单号 / 客户 / 品名 / 料号 / 项次 / 单位"
                  value={query}
                  onChange={e => setQuery(e.target.value)}
                  className="pl-9"
                />
              </div>
              <select
                className="h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm"
                value={kindFilter}
                onChange={e => setKindFilter(e.target.value as OrderKind | 'needs_review' | '')}
                aria-label="订单类型筛选"
              >
                <option value="">全部类型</option>
                {Object.entries(ORDER_KIND_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                <option value="needs_review">待核分类</option>
              </select>
              <select
                className="h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm"
                value={statusFilter}
                onChange={e => setStatusFilter(e.target.value)}
              >
                <option value="">全部状态</option>
                <option value="已下单">已下单</option>
                <option value="预下单">预下单</option>
              </select>
              <select
                className="h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm"
                value={sortBy}
                onChange={e => setSortBy(e.target.value as SortKey)}
                title="排序"
              >
                {SORT_OPTIONS.map(opt => (
                  <option key={opt.key} value={opt.key}>排序：{opt.label}</option>
                ))}
              </select>
              <label className="flex items-center gap-1.5 text-xs text-slate-600 cursor-pointer">
                <input
                  type="checkbox"
                  checked={showFinished}
                  onChange={e => setShowFinished(e.target.checked)}
                />
                显示已完结订单
              </label>
              <Button variant="outline" onClick={exportExcel} disabled={loading || exporting || filtered.length === 0}>
                {exporting ? '导出中…' : `导出 Excel（${filtered.length} 条）`}
              </Button>
            </div>
            {exportError && <p role="alert" className="text-sm text-red-600 mt-2">{exportError}</p>}
            {!loading && (
              <div className="mt-3 flex flex-wrap gap-x-5 gap-y-2 text-xs text-slate-500">
                <span>共 <b className="text-slate-800">{totals.count}</b> 条订单</span>
                {totals.quantities.map(quantity => <span key={quantity.key}>订单量（{quantity.label}） <b className="text-slate-800 font-mono">{quantity.quantity.toLocaleString()}</b></span>)}
                <span>订单总金额 <b className="text-blue-700 font-mono">¥ {totals.amount.toLocaleString(undefined, { maximumFractionDigits: 2 })}</b></span>
              </div>
            )}
          </CardContent>
        </Card>

        {/* 列表 */}
        <Card className="border-none shadow-md">
          <CardContent className="p-0">
            {loading ? (
              <div className="text-center py-12 text-slate-400">
                <Loader2 className="h-5 w-5 animate-spin mx-auto mb-2" /> 加载中...
              </div>
            ) : filtered.length === 0 ? (
              <div className="text-center py-12 text-slate-400 text-sm">
                {orders.length === 0 ? '暂无订单' : '无匹配结果'}
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead className="bg-slate-50 sticky top-0">
                    <tr className="border-b text-slate-500">
                      <th className="text-left py-2 px-3 font-medium">订单号</th>
                      <th className="text-left py-2 px-3 font-medium">客户</th>
                      <th className="text-left py-2 px-3 font-medium">类型</th>
                      <th className="text-left py-2 px-3 font-medium">客户项次</th>
                      <th className="text-left py-2 px-3 font-medium min-w-60">订单品名 / 关联产品</th>
                      <th className="text-right py-2 px-3 font-medium">订单数量</th>
                      <th className="text-right py-2 px-3 font-medium">单价</th>
                      <th className="text-right py-2 px-3 font-medium">订单金额</th>
                      <th className="text-left py-2 px-3 font-medium">约定交期</th>
                      <th className="text-center py-2 px-3 font-medium">原件</th>
                      <th className="text-center py-2 px-3 font-medium">状态</th>
                      <th className="text-center py-2 px-3 font-medium">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filtered.map(o => (
                      <tr
                        key={o.record_id}
                        className={`border-b last:border-0 hover:bg-blue-50/30 ${o.finished === '订单完结' ? 'opacity-50' : ''}`}
                      >
                        <td className="py-2.5 px-3 font-mono whitespace-nowrap"><Link className="text-blue-700 hover:underline" href={`/erp/orders/${encodeURIComponent(o.record_id)}`}>{o.order_no || '—'}</Link></td>
                        <td className="py-2.5 px-3">{o.customer || '—'}</td>
                        <td className="py-2.5 px-3 whitespace-nowrap">{orderKindLabel(o.order_kind, o.item_metadata_status)}</td>
                        <td className="py-2.5 px-3 font-mono">{o.customer_line_no || '—'}</td>
                        <td className="py-2.5 px-3">
                          <div className="font-medium text-slate-800 whitespace-pre-wrap">{orderItemName(o)}</div>
                          {o.item_description && o.product && <div className="mt-0.5 text-slate-500">关联产品：{o.product}</div>}
                          <div className="mt-0.5 font-mono text-[10px] text-slate-500">内部料号：{orderPartNoLabel(o)}</div>
                          {o.item_metadata_status === 'needs_review' && <div className="mt-1 text-amber-700">资料待核：{o.item_metadata_error || '请核对订单原件。'}</div>}
                        </td>
                        <td className="py-2.5 px-3 text-right font-mono whitespace-nowrap">{o.qty_total.toLocaleString()} <span className="text-slate-500">{orderUnitLabel(o.unit)}</span></td>
                        <td className="py-2.5 px-3 text-right font-mono text-slate-600">¥{o.unit_price.toLocaleString(undefined, { maximumFractionDigits: 10 })}</td>
                        <td className="py-2.5 px-3 text-right font-mono">¥{o.amount.toLocaleString(undefined, { maximumFractionDigits: 2 })}</td>
                        <td className="py-2.5 px-3 text-slate-500">{fmtDate(o.promise_date)}</td>
                        <td className="py-2.5 px-3 text-center whitespace-nowrap">
                          {(o.attachments || []).length > 0 ? (
                            (o.attachments || []).map((a, i) => (
                              <a key={a.file_token}
                                href={`/api/erp/orders/download-attachment?file_token=${encodeURIComponent(a.file_token)}`}
                                target="_blank" rel="noopener noreferrer"
                                title={a.name}
                                className="inline-block text-blue-600 hover:underline text-xs mr-1">
                                📄{(o.attachments || []).length > 1 ? i + 1 : ''}
                              </a>
                            ))
                          ) : (
                            <span className="text-slate-300 text-xs">—</span>
                          )}
                        </td>
                        <td className="py-2.5 px-3 text-center">
                          <Badge variant={o.finished === '订单完结' ? 'secondary' : 'default'} className="text-[10px]">
                            {o.finished === '订单完结' ? '完结' : o.status || '—'}
                          </Badge>
                        </td>
                        <td className="py-2.5 px-3 text-center whitespace-nowrap">
                          <Button asChild variant="outline" size="sm">
                            <Link href={`/erp/orders/${encodeURIComponent(o.record_id)}/edit`}>修改订单</Link>
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
