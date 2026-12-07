'use client'

import { useEffect, useMemo, useRef, useState } from 'react'
import { Input } from '@/components/ui/input'
import Link from 'next/link'
import AsnLogistics from '@/components/erp/AsnLogistics'
import AsnQuantityEditor from '@/components/erp/AsnQuantityEditor'
import { useWwApi } from '@/lib/ww-kitting'
import { Card, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Loader2, RefreshCw, Printer, Truck, PackageCheck, Bell, FileText, Undo2 } from 'lucide-react'

interface Asn {
  quantity_revision?: number
  ww_no?: string | null
  id: string
  asn_no: string
  supplier_name: string
  po_no: string
  material: string
  material_code: string
  total_pcs: number
  boxes: number
  packs_per_box: number
  pcs_per_pack: number
  last_box_pcs: number
  status: string
  tracking_no: string
  transport_type?: 'express' | 'other'
  transport_note?: string
  remark: string
  created_at: string
  shipped_at: string | null
  report_url?: string | null
  kind?: string
  return_no?: string | null
}

interface Ret {
  id: string; return_no: string; supplier_name: string; supplier_text: string | null
  out_no: string | null; material: string; zb_code: string | null
  declared_qty: number; boxes: number | null; return_date: string; reason: string
  return_to: string; status: string; tracking_no: string | null; received_qty: number | null
  ng_txn_no: string | null; ng_out_txn_no: string | null; created_at: string
  back_qty?: number; owed_qty?: number
}
const RET_CLS: Record<string, string> = {
  '已申报': 'bg-amber-100 text-amber-700',
  '已入不良仓': 'bg-emerald-100 text-emerald-700',
  '已取消': 'bg-slate-200 text-slate-500',
}

const ST_CLS: Record<string, string> = {
  '已申报': 'bg-blue-100 text-blue-700',
  '已发货': 'bg-amber-100 text-amber-700',
  '待检': 'bg-rose-100 text-rose-700',
  '待全检': 'bg-indigo-100 text-indigo-700',
  '已收货': 'bg-emerald-100 text-emerald-700',
  '已取消': 'bg-slate-200 text-slate-500',
}
function fmt(ts: string | null) {
  if (!ts) return '—'
  const d = new Date(ts)
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}
const cnDate = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' })

export default function AsnPage() {
  const { wwRequest } = useWwApi()
  const fullRequests = useRef<Record<string, { operation_id: string; inspection_id: string; receiving_ok: boolean }>>({})
  async function toFull(a: Asn) {
    if (!window.confirm(`到货核对 ${a.asn_no}：数量 ${a.total_pcs} pcs 与外箱标签均正确，转产线全检？`)) return
    fullRequests.current[a.id] ||= { operation_id: crypto.randomUUID(), inspection_id: crypto.randomUUID(), receiving_ok: true }
    setBusy(a.id)
    try {
      const data = await wwRequest(`/api/erp/asn/${a.id}/to-full-inspection`, fullRequests.current[a.id])
      delete fullRequests.current[a.id]
      window.location.href = `/erp/full-inspections/${data.inspection.id}`
    } catch (e) { setToast(e instanceof Error ? e.message : '转全检未确认，请用原操作重试或刷新核对') }
    finally { setBusy('') }
  }
  const [items, setItems] = useState<Asn[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState('')
  const [toast, setToast] = useState('')
  const [rets, setRets] = useState<Ret[]>([])
  const [filters, setFilters] = useState({ query: '', supplier: '', po: '', material: '', status: '', from: '', to: '' })
  const [page, setPage] = useState(1)
  const [listError, setListError] = useState('')
  const updateFilter = (key: keyof typeof filters, value: string) => { setFilters(f => ({ ...f, [key]: value })); setPage(1) }
  const suppliers = useMemo(() => Array.from(new Set(items.map(a => a.supplier_name).filter(Boolean))).sort(), [items])
  const statuses = useMemo(() => Array.from(new Set([...Object.keys(ST_CLS), ...items.map(a => a.status).filter(Boolean)])), [items])
  const invalidDates = !!filters.from && !!filters.to && filters.from > filters.to
  const filtered = useMemo(() => {
    const includes = (value: string | null | undefined, search: string) => (value || '').toLowerCase().includes(search.trim().toLowerCase())
    return items.filter(a => {
      if (invalidDates) return false
      if (filters.supplier && a.supplier_name !== filters.supplier) return false
      if (filters.status && a.status !== filters.status) return false
      if (!includes(a.po_no, filters.po) || !includes(`${a.material || ''} ${a.material_code || ''}`, filters.material)) return false
      if (filters.query && ![a.asn_no, a.ww_no, a.tracking_no, a.transport_note, a.remark].some(v => includes(v, filters.query))) return false
      if (filters.from || filters.to) {
        const date = new Date(a.created_at)
        if (Number.isNaN(date.getTime())) return false
        const day = cnDate.format(date)
        if ((filters.from && day < filters.from) || (filters.to && day > filters.to)) return false
      }
      return true
    })
  }, [items, filters, invalidDates])
  const pages = Math.max(1, Math.ceil(filtered.length / 50))
  const currentPage = Math.min(page, pages)
  const visible = filtered.slice((currentPage - 1) * 50, currentPage * 50)

  async function load() {
    setLoading(true)
    setListError('')
    try {
      const [d, rt] = await Promise.all([
        fetch('/api/erp/asn/list').then(r => r.json()),
        fetch('/api/erp/subcontract-return/list').then(r => r.json()).catch(() => ({})),
      ])
      if (!d.success) throw new Error(d.error || '读取到货预告失败')
      setItems(d.items || [])
      if (rt.success) setRets((rt.items || []).filter((x: Ret) => x.status !== '已取消'))
    } catch (e) { setListError(e instanceof Error ? e.message : '读取到货预告失败，请刷新重试') }
    finally { setLoading(false) }
  }

  /* 代工厂退回预告 → 接收入不良仓(委外结存同步扣;直退原厂的同时写退供应商出库) */
  async function receiveRet(r: Ret) {
    const v = window.prompt(`接收退回 ${r.return_no} · ${r.material}
申报 ${r.declared_qty}${r.boxes ? ` / ${r.boxes}箱` : ''} · 去向 ${r.return_to} · 不良现象 ${r.reason}

实收数量(默认按申报):`, String(r.declared_qty))
    if (v === null) return
    const qty = parseFloat(v)
    if (isNaN(qty) || qty <= 0) { setToast('❌ 数量不正确'); setTimeout(() => setToast(''), 4000); return }
    setBusy(r.id)
    try {
      const d = await fetch(`/api/erp/subcontract-return/${r.id}/receive`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ received_qty: qty }),
      }).then(x => x.json())
      setToast(d.success
        ? `✅ ${r.return_no} 已入不良仓 ${d.item?.ng_txn_no || ''}${d.item?.ng_out_txn_no ? `,并按直退原厂写了退供应商出库 ${d.item.ng_out_txn_no}` : ''}${d.item?.warning ? ` ⚠ ${d.item.warning}` : ''}`
        : `❌ ${d.error}`)
      await load()
    } finally { setBusy(''); setTimeout(() => setToast(''), 8000) }
  }
  async function cancelRet(r: Ret) {
    const note = window.prompt(`取消退回预告 ${r.return_no}?  写一下原因:`, '')
    if (note === null) return
    setBusy(r.id)
    try {
      const d = await fetch(`/api/erp/subcontract-return/${r.id}/cancel`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ note }),
      }).then(x => x.json())
      setToast(d.success ? `✅ 已取消 ${r.return_no}` : `❌ ${d.error}`)
      await load()
    } finally { setBusy(''); setTimeout(() => setToast(''), 5000) }
  }
  const pendingRet = rets.filter(r => r.status === '已申报').length
  useEffect(() => { load() }, [])

  async function setStatus(a: Asn, status: string) {
    setBusy(a.id)
    try {
      const d = await fetch(`/api/erp/asn/${a.id}/status`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ status }),
      }).then(r => r.json())
      setToast(d.success ? `✅ ${a.asn_no} → ${status}` : `❌ ${d.error}`)
      await load()
    } finally {
      setBusy('')
      setTimeout(() => setToast(''), 5000)
    }
  }

  const shipped = items.filter(i => i.status === '已发货')

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-5xl mx-auto space-y-4">
        <div className="flex items-center justify-between flex-wrap gap-2">
          <div className="flex items-center gap-3">
            <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
            <div>
              <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
                <Truck className="h-6 w-6 text-amber-600" /> 到货预告（供应商发货申报）
              </h1>
              <p className="text-sm text-slate-500">供应商在门户申报→打标签→标记发货；这里确认收货、通知 IQC</p>
            </div>
          </div>
          <div className="flex gap-2">
            <Link href="/erp/supplier-accounts"><Button variant="outline" size="sm">供应商账号管理</Button></Link>
            <Button variant="outline" size="sm" onClick={load} disabled={loading}>
              <RefreshCw className={`h-4 w-4 mr-1 ${loading ? 'animate-spin' : ''}`} />刷新
            </Button>
          </div>
        </div>

        {shipped.length > 0 && (
          <div className="bg-amber-50 border border-amber-200 text-amber-800 rounded-lg px-4 py-2.5 text-sm flex items-center gap-2">
            <Bell className="h-4 w-4 shrink-0" />
            <b>{shipped.length}</b> 票在途：{shipped.map(s => `${s.supplier_name} ${s.total_pcs}pcs(${s.asn_no})`).join('、')}
            —— 请仓库留意收货、IQC 准备来料检验
          </div>
        )}

        {toast && <div className="p-3 bg-slate-800 text-white rounded-md text-sm">{toast}</div>}

        {rets.length > 0 && (
          <Card className="border-none shadow-md">
            <CardContent className="p-0">
              <div className="px-4 py-2.5 border-b flex items-center justify-between flex-wrap gap-2">
                <div className="text-sm font-semibold text-slate-800 flex items-center gap-1.5">
                  <Undo2 className="h-4 w-4 text-red-500" />委外退回预告（代工厂退不良）
                  {pendingRet > 0 && <span className="text-[11px] font-normal px-1.5 py-0.5 rounded-full bg-red-100 text-red-600">{pendingRet} 笔待接收</span>}
                </div>
                <span className="text-xs text-slate-400">代工厂在门户申报 → 这里「接收·入不良仓」→ 委外结存同步扣减。退回的料永远不进良品库。</span>
              </div>
              <div className="overflow-x-auto"><table className="w-full text-sm">
                <thead><tr className="border-b bg-slate-50 text-slate-500 text-xs">
                  <th className="text-left px-3 py-2">退回单</th>
                  <th className="text-left px-3 py-2">供应商</th>
                  <th className="text-left px-3 py-2">退回日期</th>
                  <th className="text-left px-3 py-2">出库单</th>
                  <th className="text-left px-3 py-2">物料</th>
                  <th className="text-right px-3 py-2">申报</th>
                  <th className="text-right px-3 py-2">箱数</th>
                  <th className="text-left px-3 py-2">去向</th>
                  <th className="text-right px-3 py-2" title="退给原厂的:原厂修好后按「返修回货」发回,不计款">已回/欠回</th>
                  <th className="text-left px-3 py-2">不良现象</th>
                  <th className="text-left px-3 py-2">物流</th>
                  <th className="text-center px-3 py-2">状态</th>
                  <th className="w-40" />
                </tr></thead>
                <tbody>{rets.map(r => (
                  <tr key={r.id} className="border-b hover:bg-slate-50/60">
                    <td className="px-3 py-2 font-mono text-xs">{r.return_no}</td>
                    <td className="px-3 py-2 text-xs">{r.supplier_text || r.supplier_name}</td>
                    <td className="px-3 py-2 text-xs text-slate-500">{r.return_date}</td>
                    <td className="px-3 py-2 font-mono text-xs text-indigo-700">{r.out_no || '—'}</td>
                    <td className="px-3 py-2 text-xs max-w-[180px] truncate" title={r.material}>
                      {r.material}{r.zb_code && <div className="text-[10px] text-slate-400">{r.zb_code}</div>}
                    </td>
                    <td className="px-3 py-2 text-right font-mono font-bold text-red-600">{r.declared_qty}
                      {r.received_qty !== null && r.received_qty !== r.declared_qty && <div className="text-[10px] font-normal text-slate-500">实收 {r.received_qty}</div>}</td>
                    <td className="px-3 py-2 text-right font-mono text-xs">{r.boxes ?? '—'}</td>
                    <td className="px-3 py-2 text-xs">{r.return_to}</td>
                    <td className="px-3 py-2 text-right font-mono text-xs whitespace-nowrap">
                      {r.owed_qty !== undefined
                        ? <>{r.back_qty ?? 0} / <b className={(r.owed_qty || 0) > 0 ? 'text-amber-700' : 'text-emerald-700'}>{r.owed_qty}</b></>
                        : <span className="text-slate-300">—</span>}
                    </td>
                    <td className="px-3 py-2 text-xs text-slate-600 max-w-[160px] truncate" title={r.reason}>{r.reason}</td>
                    <td className="px-3 py-2 font-mono text-[11px]">{r.tracking_no || '—'}</td>
                    <td className="px-3 py-2 text-center">
                      <Badge className={`text-[10px] ${RET_CLS[r.status] || ''}`}>{r.status}</Badge>
                      {r.ng_txn_no && <div className="text-[10px] text-slate-400 font-mono">{r.ng_txn_no}</div>}
                    </td>
                    <td className="px-3 py-2 text-right whitespace-nowrap">
                      {r.status === '已申报' && (<>
                        <Button size="sm" className="h-7 text-xs bg-red-600 hover:bg-red-700" disabled={busy === r.id} onClick={() => receiveRet(r)}>
                          <PackageCheck className="h-3 w-3 mr-1" />接收·入不良仓
                        </Button>
                        <Button variant="ghost" size="sm" className="h-7 text-xs text-slate-400 ml-1" disabled={busy === r.id} onClick={() => cancelRet(r)}>取消</Button>
                      </>)}
                      {r.status === '已入不良仓' && <Link href="/erp/inventory/ng"><Button size="sm" variant="outline" className="h-7 text-xs">不良仓</Button></Link>}
                    </td>
                  </tr>
                ))}</tbody>
              </table></div>
            </CardContent>
          </Card>
        )}

        <div className="rounded-lg border bg-white p-4 space-y-3">
          <div className="text-sm font-medium">到货预告筛选</div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
            <label className="text-xs text-slate-600">ASN / 工单 / 物流 / 备注<Input type="search" className="mt-1" placeholder="输入关键词" value={filters.query} onChange={e => updateFilter('query', e.target.value)} /></label>
            <label className="text-xs text-slate-600">供应商<select className="mt-1 w-full h-10 rounded-md border bg-white px-2 text-sm" value={filters.supplier} onChange={e => updateFilter('supplier', e.target.value)}><option value="">全部供应商</option>{suppliers.map(s => <option key={s} value={s}>{s}</option>)}</select></label>
            <label className="text-xs text-slate-600">采购单号<Input type="search" className="mt-1" placeholder="支持部分单号" value={filters.po} onChange={e => updateFilter('po', e.target.value)} /></label>
            <label className="text-xs text-slate-600">物料名称 / 编码<Input type="search" className="mt-1" placeholder="输入名称或 ZB 编码" value={filters.material} onChange={e => updateFilter('material', e.target.value)} /></label>
            <label className="text-xs text-slate-600">状态<select className="mt-1 w-full h-10 rounded-md border bg-white px-2 text-sm" value={filters.status} onChange={e => updateFilter('status', e.target.value)}><option value="">全部状态</option>{statuses.map(s => <option key={s} value={s}>{s}</option>)}</select></label>
            <div className="flex gap-2"><label className="min-w-0 flex-1 text-xs text-slate-600">申报开始日期<Input type="date" className="mt-1" value={filters.from} onChange={e => updateFilter('from', e.target.value)} /></label><label className="min-w-0 flex-1 text-xs text-slate-600">申报结束日期<Input type="date" className="mt-1" value={filters.to} onChange={e => updateFilter('to', e.target.value)} /></label></div>
          </div>
          {invalidDates && <p role="alert" className="text-sm text-red-600">开始日期不能晚于结束日期</p>}
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-slate-500"><span aria-live="polite">到货预告共 {items.length} 条，匹配 {filtered.length} 条 · 日期按北京时间，含起止当天</span><Button variant="outline" size="sm" onClick={() => { setFilters({ query: '', supplier: '', po: '', material: '', status: '', from: '', to: '' }); setPage(1) }}>清空筛选</Button></div>
        </div>
        {listError && <p role="alert" className="text-sm text-red-600">{listError}</p>}
        <Card className="border-none shadow-md">
          <CardContent className="p-0">
            {loading ? <div className="py-14 text-center text-slate-400"><Loader2 className="h-6 w-6 mx-auto animate-spin" /></div>
              : listError && items.length === 0 ? <div className="py-12 text-center text-sm text-red-600">加载失败，请点击上方刷新重试。</div>
              : items.length === 0 ? <div className="py-12 text-center text-sm text-slate-400">还没有供应商申报。先到「供应商账号管理」给供应商开账号。</div>
              : filtered.length === 0 ? <div className="py-12 text-center text-sm text-slate-400">没有符合筛选条件的到货预告，请调整或清空筛选。</div>
              : <div className="overflow-x-auto"><table className="w-full text-sm">
                  <thead><tr className="border-b bg-slate-50 text-slate-500 text-xs">
                    <th className="text-left px-3 py-2">ASN号</th>
                    <th className="text-left px-3 py-2">供应商</th>
                    <th className="text-left px-3 py-2">采购单</th>
                    <th className="text-left px-3 py-2">物料</th>
                    <th className="text-right px-3 py-2">数量</th>
                    <th className="text-left px-3 py-2">装箱</th>
                    <th className="text-left px-3 py-2">物流单号</th>
                    <th className="text-center px-3 py-2">出货报告</th>
                    <th className="text-left px-3 py-2">申报/发货</th>
                    <th className="text-center px-3 py-2">状态</th>
                    <th className="w-44" />
                  </tr></thead>
                  <tbody>{visible.map(a => (
                    <tr key={a.id} className="border-b hover:bg-slate-50/60">
                      <td className="px-3 py-2 font-mono text-xs">{a.asn_no}</td>
                      <td className="px-3 py-2 text-xs">{a.supplier_name}</td>
                      <td className="px-3 py-2 font-mono text-xs text-indigo-700">
                        {a.kind === '返修回货' && <span className="mr-1 px-1 py-0.5 rounded bg-amber-100 text-amber-700 text-[10px] font-sans" title="不连采购单、不计应付;IQC后从IQC入库会自动走返修回货入库">返修回货</span>}
                        {a.po_no}
                        {a.ww_no && <div className="mt-1 text-indigo-700">工单：{a.ww_no}</div>}
                      </td>
                      <td className="px-3 py-2 text-xs max-w-[180px] truncate" title={a.material}>
                        {a.material}
                        {a.material_code && <div className="text-[10px] text-slate-400">{a.material_code}</div>}
                      </td>
                      <td className="px-3 py-2 text-right font-mono font-bold">{a.total_pcs}</td>
                      <td className="px-3 py-2 text-[11px] text-slate-500">
                        {a.boxes}箱×{a.packs_per_box}包×{a.pcs_per_pack}
                        {a.last_box_pcs !== a.packs_per_box * a.pcs_per_pack ? `(尾箱${a.last_box_pcs})` : ''}
                      </td>
                      <td className="px-3 py-2 text-[11px]">{a.transport_type === 'other' ? <span className="text-slate-700">{a.transport_note || '其他运输方式'}</span> : <span className="font-mono">{a.tracking_no || '—'}</span>}<div className="mt-1"><AsnLogistics id={a.id} number={a.asn_no} request={wwRequest}/></div></td>
                      <td className="px-3 py-2 text-center">
                        {a.report_url ? (
                          <a href={a.report_url} target="_blank" rel="noopener noreferrer"
                            className="inline-flex items-center gap-1 text-xs text-indigo-600 hover:underline">
                            <FileText className="h-3.5 w-3.5" />查看
                          </a>
                        ) : (
                          <span className="text-[11px] text-red-400" title="新申报已强制必传;老单可让供应商在门户「补传报告」">缺</span>
                        )}
                      </td>
                      <td className="px-3 py-2 text-[11px] text-slate-500">
                        {fmt(a.created_at)}{a.shipped_at && <> → <b>{fmt(a.shipped_at)}</b></>}
                      </td>
                      <td className="px-3 py-2 text-center">
                        <Badge className={`text-[10px] ${ST_CLS[a.status] || ''}`}>{a.status}</Badge>
                      </td>
                      <td className="px-3 py-2 text-right whitespace-nowrap">
                        <AsnQuantityEditor row={a} changed={load} save={async body=>{await wwRequest(`/api/erp/asn/${a.id}/quantity`,body)}} />
                        <a href={`/api/supplier/asn/${a.id}/labels?internal=1`} target="_blank" rel="noopener noreferrer">
                          <Button variant="outline" size="sm" className="h-7 text-xs mr-1"><Printer className="h-3 w-3 mr-1" />标签</Button>
                        </a>
                        {a.status === '已发货' && (
                          <Button size="sm" className="h-7 text-xs bg-rose-600 hover:bg-rose-700"
                            disabled={busy === a.id}
                            onClick={async () => {
                              if (!window.confirm(`到货核对 ${a.asn_no}:
① 数量与ASN申报一致(${a.total_pcs} pcs)
② 外箱标签完整,料号/数量/D/C正确

两项都OK点[确定]转IQC;有问题点[取消]先联系供应商`)) return
                              const d = await fetch(`/api/erp/asn/${a.id}/to-iqc`, {
                                method: 'POST', headers: { 'Content-Type': 'application/json' },
                                body: JSON.stringify({ receiving_ok: true }),
                              }).then(r => r.json())
                              setToast(d.success ? '✅ 已转IQC,去 品质→IQC来料检验 填检验单' : `❌ ${d.error}`)
                              setTimeout(() => setToast(''), 5000)
                              if (d.success) await load()
                            }}>
                            <PackageCheck className="h-3 w-3 mr-1" />到货·转IQC
                          </Button>
                        )}
                        {a.status === '待检' && (
                          <Link href="/erp/iqc"><Button size="sm" variant="outline" className="h-7 text-xs text-rose-600 border-rose-200">IQC检验中</Button></Link>
                        )}
                        {a.status === '已发货' && <Button size="sm" variant="outline" className="ml-1 h-7 text-xs text-indigo-700" disabled={busy === a.id} onClick={() => toFull(a)}>到货·转全检</Button>}
                        {a.status === '待全检' && <Link href="/erp/full-inspections"><Button size="sm" variant="outline" className="h-7 text-xs text-indigo-700">产线全检中</Button></Link>}
                        {a.status === '已申报' && (
                          <Button variant="ghost" size="sm" className="h-7 text-xs text-slate-400"
                            disabled={busy === a.id} onClick={() => setStatus(a, '已取消')}>取消</Button>
                        )}
                      </td>
                    </tr>
                  ))}</tbody>
                </table></div>}
          </CardContent>
        </Card>

        {!loading && filtered.length > 0 && <div className="flex items-center justify-end gap-3 text-sm text-slate-600">
          <span>每页 50 条 · 第 {currentPage} / {pages} 页</span>
          <Button variant="outline" size="sm" disabled={currentPage <= 1} onClick={() => setPage(currentPage - 1)}>上一页</Button>
          <Button variant="outline" size="sm" disabled={currentPage >= pages} onClick={() => setPage(currentPage + 1)}>下一页</Button>
        </div>}
        <p className="text-xs text-slate-400">
          流程：供应商申报(±检验报告,打外箱标签) → 标记发货 → 到货选择「转IQC」或「转全检」；全检从生产栏目领取作业。
          <Link href="/erp/iqc" className="text-rose-600 underline mx-1">IQC在线检验</Link>
          (允收/拒收,非完全合格自动开品质异常单) → 从IQC入库(自动填,只补货架编码) → ASN自动闭环为已收货。
        </p>
      </div>
    </div>
  )
}
