'use client'
import Link from 'next/link'
import { PoHeaderEditor } from '@/components/erp/PoHeaderEditor'

import { useState, useEffect } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ChevronLeft, RefreshCw, Loader2, Truck, ClipboardList, Search } from 'lucide-react'
import { useRouter } from 'next/navigation'
import { getApiUrl, API_ENDPOINTS } from '@/lib/api-config'
import { useWwApi } from '@/lib/ww-kitting'

interface DraftItem {
  record_id: string
  item_desc: string
  draft_status: string
  requester: string
  qty: string
  unit: string
  price: string
  approval_comment: string
  order_no: string
}

interface ExecItem {
  record_id: string
  order_no: string
  kingdee_order_nos?: string[]
  original_order_nos?: string[]
  mapping_status?: 'matched' | 'inferred' | 'pending' | 'conflict' | 'legacy_group'
  mapping_note?: string
  candidate_order_nos?: string[]
  is_replan?: boolean
  superseded_by_replan?: boolean
  replan_version?: number
  source_row?: number
  source_qty?: number
  order_date_text?: string
  due_date_text?: string
  supplier_reply?: string
  our_reply?: string
  scheduled?: { qty: number; remain: number; due_ms: number | null; date_text: string; precision: string }[]
  receipt_basis?: string
  item_desc: string
  qty: string
  order_date_ms: number | null
  delivery_date_ms: number | null
  delivery_progress: string
  arrival_status: string
  actual_qty: string
  actual_date: string
  service_project: string
  pdf_file_token: string
  supplier: string
  open_qty?: number | null     // 未结数量 = 下单量 − 已到货
  open_lines?: { item: string; open: number }[] | null   // 一张单多个物料时逐行未结
  pdf_url?: string          // ERP 自建采购单的PDF(存 Supabase,直链)
  unit_price?: number | null // 自建单的单价(在行表上,可改);飞书执行行没有这个字段
  is_erp_po?: boolean        // ERP 自建采购单:供应商/单价可以直接在看板上改
}

function fmtMs(ms: number | null) {
  if (!ms) return ''
  return chinaDay(ms)
}

function fmtQty(n: number) {
  return Number.isInteger(n) ? n.toLocaleString() : n.toLocaleString(undefined, { maximumFractionDigits: 2 })
}

const DRAFT_STATUS_COLORS: Record<string, string> = {
  '草稿': 'bg-gray-100 text-gray-700',
  '待审批': 'bg-yellow-100 text-yellow-700',
  '已审批': 'bg-green-100 text-green-700',
  '已驳回': 'bg-red-100 text-red-700',
}

const ARRIVAL_STATUS_COLORS: Record<string, string> = {
  '已到货': 'bg-green-100 text-green-700',
  '部分到货': 'bg-yellow-100 text-yellow-700',
  '未到货': 'bg-red-100 text-red-700',
  '在途': 'bg-blue-100 text-blue-700',
}

/** 完成状态优先采用明确到货状态，其次采用未结数量；进展备注不作为交完依据。 */
function bucketOf(e: ExecItem): '未交完' | '已交完' | '已合单（历史）' {
  if (e.superseded_by_replan) return '已合单（历史）'
  if (e.arrival_status === '全部到货') return '已交完'
  if (e.open_lines?.some(line => line.open > 0)) return '未交完'
  return e.open_qty != null && Number.isFinite(e.open_qty) && e.open_qty <= 0 ? '已交完' : '未交完'
}

const BUCKET_META: Record<string, { color: string; hint: string }> = {
  未交完: { color: 'bg-amber-100 text-amber-700', hint: '按下单时间从早到晚排列，未填写日期的订单放在最后' },
  已交完: { color: 'bg-green-100 text-green-700', hint: '全部到货或未结数量为零的订单，按下单时间排列' },
  '已合单（历史）': { color: 'bg-slate-100 text-slate-600', hint: '原采购及收货记录保留，未交供应已按金蝶新计划计算' },
}

function chinaDay(ms: number | null) {
  if (!ms) return ''
  return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(ms)
}

function orderDay(e: ExecItem) { return e.order_date_text || fmtMs(e.order_date_ms) }
function dueDay(e: ExecItem) { return e.due_date_text || fmtMs(e.delivery_date_ms) }

function originalNumbers(e: ExecItem) {
  return e.is_replan ? (e.original_order_nos || []).join(' / ') : e.order_no || ''
}

function trackSort(a: ExecItem, b: ExecItem) {
  const date = (value: number | null) => value != null && Number.isFinite(value) && value > 0 ? value : Number.MAX_SAFE_INTEGER
  return date(a.order_date_ms) - date(b.order_date_ms)
    || a.order_no.localeCompare(b.order_no, undefined, { numeric: true })
    || a.record_id.localeCompare(b.record_id)
}

function matchesSearch(item: ExecItem, query: string): boolean {
  const term = query.trim().toLowerCase()
  return !term || [item.order_no, ...(item.original_order_nos || []), ...(item.candidate_order_nos || []), ...(item.kingdee_order_nos || []), item.item_desc, item.supplier, item.service_project]
    .some(value => (value || '').toLowerCase().includes(term))
}


const columns: {title: string; value: (e: ExecItem) => string | number}[] = [
  {title: '原采购单号', value: e => originalNumbers(e) || (e.is_replan ? '待核对' : '')},
  {title: '金蝶订单号', value: e => (e.kingdee_order_nos || []).join(' / ')},
  {title: '采购标的', value: e => [e.item_desc, e.service_project].filter(Boolean).join(' / ')},
  {title: '供应商', value: e => e.supplier || ''},
  {title: '数量', value: e => e.qty || ''},
  {title: '下单时间', value: e => orderDay(e)},
  {title: '交期', value: e => e.is_replan ? (e.scheduled || []).filter(b => b.remain > 0).map(b => `${b.remain}pcs ${b.date_text || '交期待定'}`).join('；') : dueDay(e)},
  {title: '交期进展', value: e => e.delivery_progress || ''},
  {title: '到货状态', value: e => e.arrival_status || ''},
  {title: '实际到货', value: e => [e.actual_qty, e.actual_date].filter(Boolean).join(' / ')},
  {title: '未结数量', value: e => e.open_qty == null ? '' : Math.max(0, e.open_qty)},
  {title: '单价', value: e => e.unit_price ?? ''},
  {title: '采购单', value: e => e.pdf_url || e.pdf_file_token ? '有PDF' : '无'},
]

export default function ProcurementDashboard() {
  const router = useRouter()
  const { authenticatedFetch } = useWwApi()
  const [drafts, setDrafts] = useState<DraftItem[]>([])
  const [execution, setExecution] = useState<ExecItem[]>([])
  const [searchQuery, setSearchQuery] = useState('')
  const [columnFilters, setColumnFilters] = useState<Record<string, string>>({})
  const [exporting, setExporting] = useState(false)
  const [exportError, setExportError] = useState('')
  const [filtersOpen, setFiltersOpen] = useState(false)
  const [supplierFilter, setSupplierFilter] = useState('')
  const [projectFilter, setProjectFilter] = useState('')
  const [deliveryFilter, setDeliveryFilter] = useState('')
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [searchOpenBucket, setSearchOpenBucket] = useState<Record<string, boolean>>({})
  // 未交完、已交完分别展示，均默认展开
  const [openBucket, setOpenBucket] = useState<Record<string, boolean>>({ 未交完: true, 已交完: true, '已合单（历史）': false })
  const [loading, setLoading] = useState(true)
  const [names, setNames] = useState<Record<string, string>>({})
  useEffect(() => {
    fetch('/api/erp/user-names').then(r => r.json())
      .then(d => { if (d.success) setNames(d.names || {}) }).catch(() => {})
  }, [])
  // 老草单只存了邮箱:显示时映射成 姓名+邮箱
  const asName = (v: string) => {
    const em = (v || '').trim().toLowerCase()
    return names[em] ? `${names[em]} ${v}` : v
  }

  const fetchData = async () => {
    setLoading(true)
    try {
      const res = await fetch(getApiUrl(API_ENDPOINTS.ERP_PROCUREMENT_DASHBOARD), { cache: 'no-store' })
      const data = await res.json()
      if (data.success) {
        setDrafts(data.drafts || [])
        setExecution(data.execution || [])
      } else {
        console.error('Dashboard fetch error:', data.error)
      }
    } catch (e) {
      console.error('Dashboard fetch failed', e)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { fetchData() }, [])

  const [savingId, setSavingId] = useState('')
  function updateExecLocal(rid: string, patch: Partial<ExecItem>) {
    setExecution(prev => prev.map(e => (e.record_id === rid ? { ...e, ...patch } : e)))
  }
  async function saveExec(rid: string, body: Record<string, unknown>) {
    setSavingId(rid)
    try {
      const row = execution.find(e => e.record_id === rid)
      const payload = row?.is_replan ? { ...body, expected_replan_version: row.replan_version } : body
      const response = await authenticatedFetch(`/api/erp/procurement/execution/${encodeURIComponent(rid)}`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
      })
      const result = await response.json()
      if (!response.ok || !result.success) throw new Error(result.error || '保存结果未确认，请刷新核对后重试')
      if (row?.is_replan) await fetchData()
    } catch (e) {
      await fetchData()
      window.alert(e instanceof Error ? e.message : '保存结果未确认，请刷新核对后重试')
    } finally { setSavingId('') }
  }

  async function editKingdee(e: ExecItem) {
    const text = window.prompt('填写已核实的金蝶订单号；多个号码用逗号分隔。旧采购单号保留。', (e.kingdee_order_nos || []).join(', '))
    if (text === null) return
    const values = text.trim() ? text.trim().toUpperCase().split(/[\s,，;；]+/) : []
    if (values.length > 20 || values.some(value => !/^CGDD-\d{6}-\d{6}$/.test(value))) {
      window.alert('金蝶订单号格式应为 CGDD-261030-000005，一次最多填写20个。')
      return
    }
    const numbers = [...new Set(values)]
    if (JSON.stringify(numbers) === JSON.stringify(e.kingdee_order_nos || [])) return
    updateExecLocal(e.record_id, { kingdee_order_nos: numbers })
    await saveExec(e.record_id, { kingdee_order_nos: numbers, expected_kingdee_order_nos: e.kingdee_order_nos || [] })
  }

  const [cancelling, setCancelling] = useState('')
  async function cancelPo(orderNo: string) {
    const reason = window.prompt(`撤销采购单 ${orderNo}?\n\n撤销后:不再计入物料规划在途、不能再入库、退出催货表。\n请输入撤销原因(可留空):`)
    if (reason === null) return   // 点了取消
    let by = ''
    try { by = JSON.parse(localStorage.getItem('auth_user') || '{}').email || '' } catch {}
    setCancelling(orderNo)
    try {
      const d = await fetch(getApiUrl('/api/erp/procurement/cancel-po'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ order_no: orderNo, by, reason }),
      }).then(r => r.json())
      if (d.success) { await fetchData() } else { alert(`撤销失败: ${d.error}`) }
    } catch (e: any) { alert('网络错误: ' + (e?.message || e)) } finally { setCancelling('') }
  }

  // Group drafts by status
  const draftGroups = ['草稿', '待审批', '已审批', '已驳回']
  const filterCount = [...Object.values(columnFilters), supplierFilter, projectFilter, deliveryFilter, dateFrom, dateTo].filter(Boolean).length
  const searching = searchQuery.trim() !== '' || filterCount > 0
  const suppliers = [...new Set(execution.map(e => e.supplier?.trim()).filter(Boolean))].sort((a,b) => a.localeCompare(b, 'zh-CN'))
  const projects = [...new Set(execution.map(e => e.service_project?.trim()).filter(Boolean))].sort((a,b) => a.localeCompare(b, 'zh-CN'))
  const invalidDateRange = Boolean(dateFrom && dateTo && dateFrom > dateTo)
  function clearFilters() {
    setColumnFilters({}); setSearchQuery(''); setSupplierFilter(''); setProjectFilter(''); setDeliveryFilter(''); setDateFrom(''); setDateTo(''); setSearchOpenBucket({})
  }
  const filteredExecution = execution.filter(item => {
    const date = orderDay(item)
    return !invalidDateRange && matchesSearch(item, searchQuery)
      && columns.every(c => String(c.value(item)).toLowerCase().includes((columnFilters[c.title] || '').trim().toLowerCase()))
      && (!supplierFilter || item.supplier?.trim() === supplierFilter)
      && (!projectFilter || item.service_project?.trim() === projectFilter)
      && (!deliveryFilter || bucketOf(item) === deliveryFilter)
      && (!dateFrom || Boolean(date && date >= dateFrom))
      && (!dateTo || Boolean(date && date <= dateTo))
  })
  // 数量未知的订单也保留在未交完区，避免漏跟进
  const openOrders = filteredExecution.filter(e => bucketOf(e) === '未交完').length

  async function exportExcel() {
    setExporting(true); setExportError('')
    try {
      const { Workbook } = await import('exceljs')
      const book = new Workbook()
      for (const bucket of ['未交完', '已交完', '已合单（历史）'] as const) {
        const sheet = book.addWorksheet(bucket)
        sheet.addRow(columns.map(c => c.title))
        filteredExecution.filter(e => bucketOf(e) === bucket).sort(trackSort)
          .forEach(e => sheet.addRow(columns.map(c => c.value(e))))
        sheet.getRow(1).font = { bold: true }
        sheet.views = [{ state: 'frozen', ySplit: 1 }]
        sheet.autoFilter = { from: {row: 1, column: 1}, to: {row: Math.max(1, sheet.rowCount), column: columns.length} }
        sheet.columns.forEach((col, i) => { col.width = [24, 32, 48, 32, 18, 16, 16, 52, 16, 28, 18, 18, 14][i] })
      }
      const buffer = await book.xlsx.writeBuffer()
      const url = URL.createObjectURL(new Blob([new Uint8Array(buffer)], {type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}))
      const a = document.createElement('a'); a.href = url
      a.download = `采购看板_${fmtMs(Date.now())}.xlsx`; a.click()
      setTimeout(() => URL.revokeObjectURL(url), 10000)
    } catch { setExportError('Excel 导出失败，请重试。') }
    finally { setExporting(false) }
  }

  return (
    <div className="min-h-screen bg-slate-50 flex flex-col">
      {/* Top bar */}
      <div className="bg-white border-b sticky top-0 z-10 px-4 h-14 flex items-center shadow-sm">
        <Button variant="ghost" size="sm" onClick={() => router.push('/erp')} className="text-slate-600">
          <ChevronLeft className="h-4 w-4 mr-1" />
          返回 ERP
        </Button>
        <div className="h-4 w-px bg-slate-200 mx-2" />
        <span className="font-semibold text-slate-800">采购看板</span>
        <div className="flex-1" />
        <Button variant="ghost" size="icon" onClick={fetchData} disabled={loading}>
          <RefreshCw className={`h-4 w-4 text-slate-500 ${loading ? 'animate-spin' : ''}`} />
        </Button>
      </div>

      {loading ? (
        <div className="flex-1 flex items-center justify-center">
          <Loader2 className="h-8 w-8 animate-spin text-slate-400" />
        </div>
      ) : (
        <div className="flex-1 overflow-y-auto p-4 lg:p-6 space-y-6 max-w-7xl mx-auto w-full">
          {/* 草单流程已整体迁至 请购页(草稿)+审批中心(待审批/记录),看板只看正式订单与执行 */}

          {/* ── 采购执行区 ── */}
          <section>
            <div className="flex flex-wrap items-center gap-2 mb-3">
              <Truck className="h-5 w-5 text-green-600" />
              <h2 className="text-lg font-semibold text-slate-800">采购执行跟踪 <span className="text-xs font-normal text-slate-500">原采购单号 ↔ 金蝶订单号 · 逐行对应</span></h2>
              <span className="text-xs text-slate-400" role="status">{searching ? `匹配 ${filteredExecution.length} / ${execution.length} 条` : `共 ${execution.length} 条`}</span>
              <span className="text-xs px-2 py-0.5 rounded-full bg-amber-100 text-amber-700" title="下单量 − 已到货 > 0 的采购单">未结订单 {openOrders} 张</span>
            </div>
            <div role="search" aria-label="采购看板搜索" className="flex flex-wrap items-center gap-2 mb-4">
              <div className="relative w-full sm:max-w-md">
                <Search aria-hidden="true" className="absolute left-3 top-3 h-4 w-4 text-slate-400 pointer-events-none" />
                <Input
                  type="search"
                  aria-label="按名称或订单号搜索"
                  placeholder="搜索物料、供应商、项目、旧单号或金蝶订单号"
                  value={searchQuery}
                  onChange={event => {
                    setSearchQuery(event.target.value)
                    setSearchOpenBucket({})
                  }}
                  className="pl-9 bg-white"
                />
              </div>
              <Button variant="outline" size="sm" aria-expanded={filtersOpen} aria-controls="procurement-filters" onClick={() => setFiltersOpen(v => !v)}>筛选{filterCount > 0 ? `（${filterCount}）` : ''}</Button>
              {searching && <Button variant="outline" size="sm" onClick={clearFilters}>清空筛选</Button>}
              <Button variant="outline" size="sm" onClick={exportExcel} disabled={exporting || !filteredExecution.length}>{exporting ? '导出中…' : `导出 Excel（${filteredExecution.length} 条）`}</Button>
              {exportError && <span role="alert" className="text-red-600 text-sm">{exportError}</span>}
            </div>
            {filtersOpen && <div id="procurement-filters" className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3 mb-4 p-4 border rounded-lg bg-white" onChange={() => setSearchOpenBucket({})}>
              <label className="text-sm text-slate-600">供应商
                <select className="block w-full border rounded p-2 mt-1" value={supplierFilter} onChange={e => setSupplierFilter(e.target.value)}>
                  <option value="">全部供应商</option>{suppliers.map(v => <option key={v} value={v}>{v}</option>)}
                </select>
              </label>
              <label className="text-sm text-slate-600">项目
                <select className="block w-full border rounded p-2 mt-1" value={projectFilter} onChange={e => setProjectFilter(e.target.value)}>
                  <option value="">全部项目</option>{projects.map(v => <option key={v} value={v}>{v}</option>)}
                </select>
              </label>
              <label className="text-sm text-slate-600">交付状态
                <select className="block w-full border rounded p-2 mt-1" value={deliveryFilter} onChange={e => setDeliveryFilter(e.target.value)}>
                  <option value="">全部状态</option><option value="未交完">未交完</option><option value="已交完">已交完</option><option value="已合单（历史）">已合单（历史）</option>
                </select>
              </label>
              <label className="text-sm text-slate-600">下单开始日期<Input className="mt-1" type="date" value={dateFrom} max={dateTo || undefined} onChange={e => setDateFrom(e.target.value)} /></label>
              <label className="text-sm text-slate-600">下单结束日期<Input className="mt-1" type="date" value={dateTo} min={dateFrom || undefined} onChange={e => setDateTo(e.target.value)} /></label>
            </div>}
            {invalidDateRange && <p role="alert" className="text-sm text-red-600 mb-3">开始日期不能晚于结束日期，请调整日期范围。</p>}
            {filteredExecution.length === 0 ? (
              <div className="text-sm text-slate-500 py-8 text-center">
                {execution.length === 0 ? '暂无采购执行记录' : '没有匹配的采购记录，请调整搜索或筛选条件，或清空筛选。'}
              </div>
            ) : (
              <div className="space-y-4">
                {(['未交完', '已交完', '已合单（历史）'] as const).map(bucket => {
                  const bucketRows = filteredExecution.filter(e => bucketOf(e) === bucket)
                  if (bucketRows.length === 0) return null
                  const open = searching ? (searchOpenBucket[bucket] ?? true) : Boolean(openBucket[bucket])
                  const meta = BUCKET_META[bucket]
                  const overdue = bucket === '未交完'
                    ? bucketRows.filter(e => e.delivery_date_ms && e.delivery_date_ms < Date.now()).length : 0
                  return (
                    <div key={bucket} className="rounded-lg border border-slate-200 bg-white/60">
                      <button aria-expanded={open} onClick={() => {
                        if (searching) setSearchOpenBucket(p => ({ ...p, [bucket]: !open }))
                        else setOpenBucket(p => ({ ...p, [bucket]: !open }))
                      }}
                        className="w-full flex items-center gap-2 px-3 py-2 text-left hover:bg-slate-50 rounded-lg">
                        <span className={`text-xs px-2 py-0.5 rounded-full font-medium ${meta.color}`}>{bucket}</span>
                        <span className="text-sm font-semibold text-slate-700">{bucketRows.length} 条</span>
                        {overdue > 0 && <span className="text-xs px-2 py-0.5 rounded-full bg-red-100 text-red-600">逾期 {overdue}</span>}
                        <span className="text-xs text-slate-400">{meta.hint}</span>
                        <span className="ml-auto text-slate-400 text-xs">{open ? '收起 ▲' : '展开 ▼'}</span>
                      </button>
                      {open && (
                <div className="space-y-4 p-3 pt-0">
                    <div className="bg-white rounded-lg border border-slate-200 shadow-sm overflow-x-auto">
                      <table className="w-full text-sm">
                        <thead>
                          <tr className="bg-slate-50 text-left">
                            <th className="px-4 py-2.5 font-medium text-slate-600 whitespace-nowrap">原采购单号</th>
                            <th className="px-4 py-2.5 font-medium text-slate-600 whitespace-nowrap">金蝶订单号</th>
                            <th className="px-4 py-2.5 font-medium text-slate-600">采购标的</th>
                            <th className="px-4 py-2.5 font-medium text-slate-600">供应商</th>
                            <th className="px-4 py-2.5 font-medium text-slate-600">数量</th>
                            <th className="px-4 py-2.5 font-medium text-slate-600">下单时间</th>
                            <th className="px-4 py-2.5 font-medium text-slate-600">交期</th>
                            <th className="px-4 py-2.5 font-medium text-slate-600">交期进展</th>
                            <th className="px-4 py-2.5 font-medium text-slate-600">到货状态</th>
                            <th className="px-4 py-2.5 font-medium text-slate-600">实际到货</th>
                            <th className="px-4 py-2.5 font-medium text-slate-600 whitespace-nowrap" title="下单量 − 已到货">未结数量</th>
                            <th className="px-4 py-2.5 font-medium text-slate-600 whitespace-nowrap" title="自建采购单可直接改">单价</th>
                            <th className="px-4 py-2.5 font-medium text-slate-600">采购单</th>
                            <th className="px-4 py-2.5 font-medium text-slate-600">操作</th>
                          </tr>
                          <tr>{columns.map(c => <th key={c.title} className="px-2 pb-2"><Input type="search" aria-label={`筛选${c.title}`} placeholder={`筛选${c.title}`} value={columnFilters[c.title] || ''} onChange={ev => { setColumnFilters(prev => ({...prev, [c.title]: ev.target.value})); setSearchOpenBucket({}) }} className="min-w-[110px] bg-white font-normal" /></th>)}<th /></tr>
                        </thead>
                        <tbody>
                          {[...bucketRows].sort(trackSort).map((e) => (
                            <tr key={e.record_id} className="border-t border-slate-100 hover:bg-slate-50/50">
                              <td className="px-4 py-2.5 text-xs min-w-[150px]">
                                {e.is_replan ? <>
                                  {(e.original_order_nos?.length ?? 0) > 0
                                    ? e.original_order_nos!.map(number => <div key={number} className="font-mono text-blue-600 whitespace-nowrap">{number}</div>)
                                    : <span className="text-amber-700">待核对</span>}
                                  {e.mapping_status === 'inferred' && <div className="text-[10px] text-amber-700 mt-1" title={e.mapping_note}>按数量 / 批次对应</div>}
                                  {e.mapping_status === 'conflict' && <div className="text-[10px] text-red-600 mt-1" title={e.mapping_note}>原单收货需核对</div>}
                                  {(e.mapping_status === 'pending' || e.mapping_status === 'legacy_group') && e.candidate_order_nos?.length ? <details className="mt-1 text-[10px] text-slate-500"><summary className="cursor-pointer">查看候选</summary>{e.candidate_order_nos.join(' / ')}</details> : null}
                                  {e.mapping_note && <div className="text-[10px] text-slate-500 mt-1 max-w-[210px] line-clamp-2" title={e.mapping_note}>{e.mapping_note}</div>}
                                </> : <span className="font-mono text-blue-600">{e.order_no || '-'}</span>}
                                {e.superseded_by_replan && <div className="text-[10px] text-slate-500">未交已转金蝶计划</div>}
                              </td>
                              <td className="px-4 py-2.5 text-xs min-w-[210px]">
                                {(e.kingdee_order_nos || []).map(number => <div key={number} className="font-mono text-slate-700 whitespace-nowrap">{number}</div>)}
                                {e.is_replan ? <span className="text-[10px] text-emerald-700">合单计划 · 来源第{e.source_row}行</span> : e.superseded_by_replan ? <span className="text-[10px] text-slate-500">合单组关联</span> : <button type="button" onClick={() => editKingdee(e)} disabled={savingId === e.record_id}
                                  aria-label={`编辑${e.order_no}的金蝶订单号`}
                                  className="text-blue-600 hover:underline disabled:opacity-40">
                                  {(e.kingdee_order_nos?.length ?? 0) > 0 ? '编辑' : '关联金蝶号'}
                                </button>}
                              </td>
                              <td className="px-4 py-2.5 text-slate-900">{e.item_desc}<div className="text-xs text-slate-400">{e.service_project || '未关联项目'}</div></td>
                              <td className="px-4 py-2.5 text-slate-700 text-xs whitespace-nowrap max-w-[180px]" title={e.supplier}>
                                {e.is_erp_po
                                  ? <input type="text" defaultValue={e.supplier || ''} placeholder="填供应商"
                                      onBlur={ev => {
                                        const v = ev.target.value.trim()
                                        if (v !== (e.supplier || '')) {
                                          updateExecLocal(e.record_id, { supplier: v })
                                          saveExec(e.record_id, { supplier_name: v, supplier_rid: null })
                                        }
                                      }}
                                      className="border border-emerald-200 rounded px-1.5 py-0.5 text-xs w-[150px] focus:outline-none focus:ring-1 focus:ring-emerald-300" />
                                  : <span className="truncate block">{e.supplier || '-'}</span>}
                              </td>
                              <td className="px-4 py-2.5 text-slate-600">{e.qty || '-'}{e.is_replan && <div className="text-[10px] text-emerald-700">新单重排量</div>}</td>
                              <td className="px-4 py-2.5 text-slate-500 text-xs whitespace-nowrap">{orderDay(e) || '-'}</td>
                              <td className="px-4 py-2.5">
                                {e.is_replan && (e.scheduled?.length || 0) > 1 ? <div className="min-w-[180px] text-xs space-y-1">{e.scheduled!.filter(b => b.remain > 0).map((b, i) => <div key={i}>{fmtQty(b.remain)}pcs · {b.date_text || '交期待定'}</div>)}</div> : <>
                                <input type="date" value={dueDay(e)} disabled={e.superseded_by_replan}
                                  onChange={ev => {
                                    const ms = ev.target.value ? new Date(ev.target.value + 'T00:00:00+08:00').getTime() : null
                                    updateExecLocal(e.record_id, { delivery_date_ms: ms })
                                    saveExec(e.record_id, { delivery_date_ms: ms })
                                  }}
                                  className="border border-slate-200 rounded px-2 py-1 text-xs w-[130px] focus:outline-none focus:ring-1 focus:ring-blue-300 disabled:bg-slate-100" />
                                  {e.is_replan && e.scheduled?.[0]?.date_text && <div className="text-[10px] text-slate-500 mt-1 max-w-[180px]">{e.scheduled[0].date_text}</div>}
                                  </>}
                              </td>
                              <td className="px-4 py-2.5">
                                {e.is_replan && <div className="text-xs w-[270px] whitespace-pre-wrap mb-1 text-slate-700">{e.supplier_reply || '供应商尚未回复交期'}</div>}
                                <textarea value={e.is_replan ? e.our_reply || '' : e.delivery_progress} placeholder={e.is_replan ? '我方跟进记录…' : '填进展…'} rows={3} disabled={e.superseded_by_replan}
                                  aria-label={`${e.order_no}交期进展`}
                                  onChange={ev => updateExecLocal(e.record_id, e.is_replan ? { our_reply: ev.target.value } : { delivery_progress: ev.target.value })}
                                  onBlur={ev => saveExec(e.record_id, { delivery_progress: ev.target.value })}
                                  className="border border-slate-200 rounded px-2 py-1 text-xs w-[270px] min-h-[64px] focus:outline-none focus:ring-1 focus:ring-blue-300" />
                              </td>
                              <td className="px-4 py-2.5">
                                <span className={`text-xs px-2 py-0.5 rounded-full ${ARRIVAL_STATUS_COLORS[e.arrival_status] || 'bg-slate-100 text-slate-600'}`}>
                                  {e.arrival_status || '-'}
                                </span>
                              </td>
                              <td className="px-4 py-2.5 text-slate-600">
                                {e.actual_qty ? `${e.actual_qty}` : '-'}
                                {e.actual_date ? ` (${e.actual_date})` : ''}
                                {e.is_replan && e.actual_qty && <div className="text-[10px] text-slate-400 max-w-[160px]" title={e.receipt_basis}>已核收货 · 统筹分配</div>}
                              </td>
                              <td className="px-4 py-2.5 whitespace-nowrap"
                                title={(e.open_lines || []).map(l => `${l.item}: 未结 ${fmtQty(l.open)}`).join('；') || undefined}>
                                {e.open_qty == null ? <span className="text-slate-300">-</span>
                                  : e.open_qty > 0 ? <b className="text-amber-700">{fmtQty(e.open_qty)}</b>
                                  : <span className="text-slate-300">0</span>}
                                {(e.open_lines?.length ?? 0) > 1 && (
                                  <div className="text-[10px] text-slate-400">{e.open_lines!.map(l => fmtQty(l.open)).join(' / ')}</div>
                                )}
                              </td>
                              <td className="px-4 py-2.5 whitespace-nowrap">
                                {e.is_replan ? <span className="text-xs text-slate-400">按原采购单追溯</span> : <Link href={`/erp/procurement/prices?q=${encodeURIComponent(e.order_no || '')}`} className="text-blue-600 hover:underline text-xs">
                                  {e.is_erp_po ? (e.unit_price ?? '填写单价') : '查看 / 改价'}
                                </Link>}
                              </td>
                              <td className="px-4 py-2.5">
                                {e.pdf_url
                                  ? <a href={e.pdf_url} target="_blank" rel="noopener noreferrer" className="text-blue-600 hover:underline text-xs whitespace-nowrap">查看PDF</a>
                                  : e.pdf_file_token
                                  ? <a href={getApiUrl(`/api/erp/procurement/download-pdf?file_token=${e.pdf_file_token}`)} target="_blank" rel="noopener noreferrer" className="text-blue-600 hover:underline text-xs whitespace-nowrap">查看PDF</a>
                                  : <span className="text-slate-400 text-xs">{e.is_replan ? '供应商合单回复' : '无'}</span>}
                                {savingId === e.record_id && <span className="text-[10px] text-slate-400 ml-1">保存中…</span>}
                              </td>
                              <td className="px-4 py-2.5">
                                {e.is_replan ? <span className="text-xs text-emerald-700">已纳入统筹</span> : <>
                                <PoHeaderEditor orderKey={e.is_erp_po ? e.record_id : `order:${e.order_no}`} orderNo={e.order_no} onSaved={fetchData} />
                                <button onClick={() => cancelPo(e.order_no)}
                                  disabled={cancelling === e.order_no || !e.order_no}
                                  className="text-xs text-red-500 border border-red-200 rounded px-2 py-0.5 hover:bg-red-50 disabled:opacity-40 whitespace-nowrap">
                                  {cancelling === e.order_no ? '撤销中…' : '撤销'}
                                </button>
                                </>}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                </div>
                      )}
                    </div>
                  )
                })}
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  )
}
