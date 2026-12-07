'use client'

import { useCallback, useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { useWwApi } from '@/lib/ww-kitting'

type Row = {
  id: string; asn_no: string; supplier_key: string; supplier_name: string; po_no: string
  material: string; material_code: string; total_pcs: number; inbounded_qty: number
  created_at: string; status: string; kind: string; inspection_status: string
  inspection_results: string; stock_status: string; tracking_no: string; remark: string
}
const day = (value: string) => value ? new Date(value).toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' }) : ''
const number = (value: number) => value.toLocaleString('zh-CN', { maximumFractionDigits: 6 })
const emptyColumns = {
  supplier: '', date: '', po: '', material: '', kind: '', qtyMin: '', qtyMax: '',
  status: '', inspection: '', result: '', receivedMin: '', receivedMax: '', stock: '',
}
type ColumnFilters = typeof emptyColumns
const contains = (value: string, query: string) => value.toLowerCase().includes(query.trim().toLowerCase())
const inRange = (value: number, min: string, max: string) =>
  (min === '' || value >= Number(min)) && (max === '' || value <= Number(max))

export default function PurchaseReconciliation() {
  const { wwRequest } = useWwApi()
  const [rows, setRows] = useState<Row[]>([])
  const [suppliers, setSuppliers] = useState<{ id: string; name: string }[]>([])
  const [supplier, setSupplier] = useState('')
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [search, setSearch] = useState('')
  const [columns, setColumns] = useState<ColumnFilters>(emptyColumns)
  const setColumn = (key: keyof ColumnFilters, value: string) => setColumns(previous => ({ ...previous, [key]: value }))
  const [page, setPage] = useState(1)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const refresh = useCallback(async () => {
    setLoading(true); setError('')
    try {
      const data = await wwRequest('/api/erp/purchase-reconciliation')
      setRows(data.items); setSuppliers(data.suppliers)
    } catch (e) {
      setRows([]); setSuppliers([])
      setError(e instanceof Error ? e.message : '读取失败')
    } finally { setLoading(false) }
  }, [wwRequest])
  useEffect(() => { void refresh() }, [refresh])
  useEffect(() => { setPage(1) }, [supplier, start, end, search, columns, rows])
  const invalidDates = Boolean(start && end && start > end)
  const invalidQuantities = (columns.qtyMin !== '' && columns.qtyMax !== '' && Number(columns.qtyMin) > Number(columns.qtyMax)) ||
    (columns.receivedMin !== '' && columns.receivedMax !== '' && Number(columns.receivedMin) > Number(columns.receivedMax))
  const options = (key: 'kind' | 'status' | 'inspection_status' | 'stock_status') =>
    [...new Set(rows.map(row => row[key]).filter(Boolean))].sort((a, b) => a.localeCompare(b, 'zh-CN'))
  const filtered = useMemo(() => rows.filter(r => !invalidDates &&
    (!supplier || r.supplier_key === supplier) && (!start || day(r.created_at) >= start) &&
    (!end || day(r.created_at) <= end) &&
    [r.asn_no, r.po_no, r.material, r.material_code, r.supplier_name].join(' ').toLowerCase().includes(search.trim().toLowerCase()) &&
    !invalidQuantities && contains([r.supplier_name, r.asn_no].join(' '), columns.supplier) &&
    (!columns.date || day(r.created_at) === columns.date) && contains(r.po_no || '', columns.po) &&
    contains([r.material, r.material_code].join(' '), columns.material) &&
    (!columns.kind || r.kind === columns.kind) && inRange(r.total_pcs, columns.qtyMin, columns.qtyMax) &&
    (!columns.status || r.status === columns.status) && (!columns.inspection || r.inspection_status === columns.inspection) &&
    contains(r.inspection_results || '', columns.result) && inRange(r.inbounded_qty, columns.receivedMin, columns.receivedMax) &&
    (!columns.stock || r.stock_status === columns.stock)
  ), [rows, supplier, start, end, search, columns, invalidDates, invalidQuantities])
  const inputClass = 'w-full min-w-28 rounded border bg-white p-2 text-xs font-normal text-slate-700'
  const textFilter = (key: keyof ColumnFilters, label: string, type = 'text') =>
    <input aria-label={label} className={inputClass} type={type} placeholder={label} value={columns[key]} onChange={e => setColumn(key, e.target.value)} />
  const selectFilter = (key: keyof ColumnFilters, field: 'kind' | 'status' | 'inspection_status' | 'stock_status', label: string) =>
    <select aria-label={label} className={inputClass} value={columns[key]} onChange={e => setColumn(key, e.target.value)}>
      <option value="">全部</option>{options(field).map(value => <option key={value} value={value}>{value}</option>)}
    </select>
  const pages = Math.max(1, Math.ceil(filtered.length / 50))
  const currentPage = Math.min(page, pages)
  const exportCsv = () => {
    const headings = ['供应商', '到货预告号', '申报日期', '采购单号', '物料', 'ZB编码', '类型', '申报数量', '预告状态', '检验状态', '检验结论', '已入库数量', '入库状态', '物流单号', '备注']
    const escape = (value: unknown) => {
      const text = String(value ?? '')
      return '"' + (/^[\s]*[=+@-]/.test(text) ? "'" + text : text).replaceAll('"', '""') + '"'
    }
    const records = filtered.map(r => [r.supplier_name, r.asn_no, day(r.created_at), r.po_no, r.material, r.material_code, r.kind, r.total_pcs, r.status, r.inspection_status, r.inspection_results, r.inbounded_qty, r.stock_status, r.tracking_no, r.remark])
    const url = URL.createObjectURL(new Blob(['\uFEFF' + [headings, ...records].map(row => row.map(escape).join(',')).join('\r\n')], { type: 'text/csv;charset=utf-8' }))
    const a = document.createElement('a'); a.href = url; a.download = '采购对账.csv'; a.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
  return <main className="mx-auto max-w-[1600px] p-6 space-y-5">
    <div className="flex flex-wrap justify-between gap-3"><div><h1 className="text-2xl font-semibold">采购对账</h1>
      <p className="mt-2 text-sm text-slate-500">直接读取供应商到货预告，每张预告仅列一次；不含已取消、已作废记录。</p></div>
      <div className="flex items-center gap-3"><Link className="text-blue-600" href="/erp/asn">查看到货预告</Link>
        <button className="rounded border px-4 py-2" disabled={loading} onClick={() => void refresh()}>刷新</button>
        <button className="rounded bg-slate-900 px-4 py-2 text-white disabled:opacity-40" disabled={loading || !filtered.length || !!error} onClick={exportCsv}>导出对账表</button></div></div>
    <div className="flex flex-wrap gap-4 rounded-xl border bg-white p-4">
      <label className="text-sm">供应商<select className="ml-2 rounded border p-2 max-w-80" value={supplier} onChange={e => setSupplier(e.target.value)}>
        <option value="">全部供应商</option>{suppliers.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
      <label className="text-sm">申报日期从<input aria-label="开始日期" className="ml-2 rounded border p-2" type="date" value={start} onChange={e => setStart(e.target.value)} /></label>
      <label className="text-sm">至<input aria-label="结束日期" className="ml-2 rounded border p-2" type="date" value={end} onChange={e => setEnd(e.target.value)} /></label>
      <input aria-label="搜索对账记录" className="min-w-64 flex-1 rounded border p-2" placeholder="搜索预告号、采购单、物料、ZB编码" value={search} onChange={e => setSearch(e.target.value)} />
      <button className="rounded border px-3 py-2 text-sm" onClick={() => {
        setSupplier(''); setStart(''); setEnd(''); setSearch(''); setColumns(emptyColumns)
      }}>清空全部筛选</button>
    </div>
    {invalidDates && <p role="alert" className="text-red-600">开始日期不能晚于结束日期。</p>}
    {invalidQuantities && <p role="alert" className="text-red-600">数量下限不能大于上限。</p>}
    {error && <p role="alert" className="rounded bg-red-50 p-4 text-red-700">{error}</p>}
    <p className="text-sm text-slate-600">当前 {filtered.length} 张预告。申报数量用于核对到货申报，不代表应付款；返修回货单独标识。已入库数量取自关联 IQC 的入库记录，历史数量不完整时标记“数量待核对”。</p>
    <div className="overflow-x-auto rounded-xl border bg-white"><table className="w-full min-w-[1450px] text-sm">
      <thead className="bg-slate-50 text-left"><tr>{['供应商 / 预告号', '申报日期', '采购单号', '物料 / ZB编码', '类型', '申报数量', '预告状态', '检验状态 / 结论', '已入库数量', '入库状态'].map(t => <th scope="col" className="p-3 whitespace-nowrap" key={t}>{t}</th>)}</tr>
        <tr className="align-top">
          <td className="px-3 pb-3">{textFilter('supplier', '筛选供应商或预告号')}</td>
          <td className="px-3 pb-3">{textFilter('date', '筛选申报日期', 'date')}</td>
          <td className="px-3 pb-3">{textFilter('po', '筛选采购单号')}</td>
          <td className="px-3 pb-3">{textFilter('material', '筛选物料或ZB编码')}</td>
          <td className="px-3 pb-3">{selectFilter('kind', 'kind', '筛选类型')}</td>
          <td className="px-3 pb-3"><div className="space-y-1">{textFilter('qtyMin', '申报数量下限', 'number')}{textFilter('qtyMax', '申报数量上限', 'number')}</div></td>
          <td className="px-3 pb-3">{selectFilter('status', 'status', '筛选预告状态')}</td>
          <td className="px-3 pb-3"><div className="space-y-1">{selectFilter('inspection', 'inspection_status', '筛选检验状态')}{textFilter('result', '筛选检验结论')}</div></td>
          <td className="px-3 pb-3"><div className="space-y-1">{textFilter('receivedMin', '已入库数量下限', 'number')}{textFilter('receivedMax', '已入库数量上限', 'number')}</div></td>
          <td className="px-3 pb-3">{selectFilter('stock', 'stock_status', '筛选入库状态')}</td>
        </tr>
      </thead>
      <tbody>{loading ? <tr><td className="p-8 text-center" colSpan={10}>正在读取到货预告…</td></tr> : filtered.slice((currentPage - 1) * 50, currentPage * 50).map(r =>
        <tr className="border-t" key={r.id}><td className="p-3">{r.supplier_name}<div className="text-slate-500">{r.asn_no}</div></td>
          <td className="p-3 whitespace-nowrap">{day(r.created_at)}</td><td className="p-3">{r.po_no}</td>
          <td className="p-3">{r.material}<div className="text-slate-500">{r.material_code || '—'}</div></td>
          <td className="p-3">{r.kind}</td><td className="p-3">{number(r.total_pcs)}</td><td className="p-3">{r.status}</td>
          <td className="p-3">{r.inspection_status}<div className="text-slate-500">{r.inspection_results}</div></td>
          <td className="p-3">{number(r.inbounded_qty)}</td><td className="p-3">{r.stock_status}</td></tr>)}
        {!loading && !filtered.length && <tr><td className="p-8 text-center text-slate-500" colSpan={10}>{error ? '暂时无法读取数据' : '没有符合条件的到货预告'}</td></tr>}</tbody>
    </table></div>
    <div className="flex justify-end items-center gap-4 text-sm"><span>每页 50 条 · 第 {currentPage} / {pages} 页</span>
      <button disabled={currentPage <= 1} className="rounded border px-3 py-2 disabled:opacity-40" onClick={() => setPage(currentPage - 1)}>上一页</button>
      <button disabled={currentPage >= pages} className="rounded border px-3 py-2 disabled:opacity-40" onClick={() => setPage(currentPage + 1)}>下一页</button></div>
  </main>
}
