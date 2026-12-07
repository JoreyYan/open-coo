'use client'

import { useEffect, useMemo, useState } from 'react'
import AsnLogistics from '@/components/erp/AsnLogistics'
import AsnQuantityEditor from '@/components/erp/AsnQuantityEditor'
import ProductionDataView from '@/components/erp/ProductionDataView'
import CoreTraceView from '@/components/erp/CoreTraceView'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Loader2, LogOut, Package, Truck, Printer, RefreshCw, Factory, Hash, Download } from 'lucide-react'
import { batchConsistent, downloadBatch, type CodeBatch } from '@/lib/serialCode'
import { SITE } from '@/lib/site'

// 走 Next 的 /api 反代(同源,无CORS问题);标签页也经反代返回HTML
const API = ''

interface Po {
  po_line_no?: number
  can_select_ww?: boolean
  po_record_id: string
  line_key?: string             // 采购单:物料行号。一张单多个物料时每个物料一行
  material_record_id?: string
  po_no: string
  kingdee_order_nos?: string[]
  superseded_by_replan?: boolean
  replan_order_nos?: string[]
  material: string
  material_code: string
  product?: string
  product_part_no?: string
  customer_part_no?: string
  spec: string
  qty_ordered: number
  qty_received: number
  qty_intransit?: number
  qty_remain: number
  due_ms: number | null
}
interface SupplyReplan {
  record_id: string
  original_order_nos: string[]
  kingdee_order_nos: string[]
  mapping_status?: string
  mapping_note?: string
  candidate_order_nos?: string[]
  item_desc: string
  material_code: string
  unit?: string
  source_qty: number
  qty: string
  open_qty: number
  actual_qty: string
  order_date_text: string
  arrival_status: string
  supplier_reply: string
  our_reply: string
  reported_shipped_qty?: number | null
  reported_unshipped_qty?: number | null
  source_row: number
  replan_version: number
  scheduled: {
    qty: number
    remain: number
    due_ms: number | null
    date_text: string
    precision: 'day' | 'month' | 'undated'
  }[]
}
interface Asn {
  quantity_revision?: number
  ww_no?: string | null
  id: string
  asn_no: string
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
  created_at: string
  kind?: string
  return_no?: string | null
  report_url?: string
  accepted_qty?: number | null
  rejected_qty?: number | null
  iqc_result?: string | null
  iqc_note?: string | null
  inspections?: {
    id: string; iqc_no?: string | null; qty: number; accepted_qty: number | null; rejected_qty: number | null
    result: string | null; note: string | null; status: string; completed_at?: string | null
  }[]
  issue_no?: string | null
}

// 本供应商自己的委外单(后端按采购单归属过滤),只读,只能下载序号
interface Batch extends CodeBatch {
  id: string
  po_no: string | null
  po_line_no: number | null
  item_name: string | null
  zb_code: string | null
  service_project: string | null
  created_at: string
}

function fmtD(ms: number | null) {
  if (!ms) return '—'
  const d = new Date(ms)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}
const asnDate = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' })
function declarationDay(value: string) {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '' : asnDate.format(date)
}
function replanDate(batch: SupplyReplan['scheduled'][number]) {
  if (batch.date_text) return batch.date_text
  if (batch.due_ms == null || batch.precision === 'undated') return '交期待定'
  return new Intl.DateTimeFormat('sv-SE', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  }).format(batch.due_ms)
}
function replanQty(qty: number | string, unit?: string) {
  return `${Number(qty).toLocaleString()}${unit ? ` ${unit}` : ''}`
}
const ST_CLS: Record<string, string> = {
  '已申报': 'bg-blue-100 text-blue-700',
  '已发货': 'bg-amber-100 text-amber-700',
  '待检': 'bg-rose-100 text-rose-700',
  '待入库': 'bg-cyan-100 text-cyan-700',
  '拒收': 'bg-red-100 text-red-700',
  '已收货': 'bg-emerald-100 text-emerald-700',
  '已取消': 'bg-slate-200 text-slate-500',
}
const RET_CLS: Record<string, string> = {
  '已申报': 'bg-amber-100 text-amber-700',
  '已入不良仓': 'bg-emerald-100 text-emerald-700',
  '已取消': 'bg-slate-200 text-slate-500',
}

export default function SupplierPortal() {
  const [token, setToken] = useState('')
  const [roles, setRoles] = useState<string[]>([])
  const [prodTab, setProdTab] = useState<'data' | 'trace'>('data')
  const has = (r: string) => roles.length === 0 || roles.includes(r)
  const [supplierName, setSupplierName] = useState('')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [loggingIn, setLoggingIn] = useState(false)
  const [err, setErr] = useState('')

  const [orders, setOrders] = useState<Po[]>([])
  const [replans, setReplans] = useState<SupplyReplan[]>([])
  const [asns, setAsns] = useState<Asn[]>([])
  const [asnFilters, setAsnFilters] = useState({ keyword: '', po: '', material: '', status: '', from: '', to: '' })
  const [asnPage, setAsnPage] = useState(1)
  const [asnError, setAsnError] = useState('')
  const [asnExporting, setAsnExporting] = useState(false)
  const [asnExportError, setAsnExportError] = useState('')
  const updateAsnFilter = (key: keyof typeof asnFilters, value: string) => { setAsnFilters(f => ({ ...f, [key]: value })); setAsnPage(1) }
  const asnStatuses = useMemo(() => Array.from(new Set([...Object.keys(ST_CLS), ...asns.map(a => a.status).filter(Boolean)])), [asns])
  const invalidAsnDates = !!asnFilters.from && !!asnFilters.to && asnFilters.from > asnFilters.to
  const filteredAsns = useMemo(() => {
    const contains = (value: string | null | undefined, query: string) => (value || '').toLowerCase().includes(query.trim().toLowerCase())
    return asns.filter(a => {
      if (invalidAsnDates || (asnFilters.status && a.status !== asnFilters.status)) return false
      if (!contains(a.po_no, asnFilters.po) || !contains(`${a.material || ''} ${a.material_code || ''}`, asnFilters.material)) return false
      if (asnFilters.keyword && ![a.asn_no, a.ww_no, a.tracking_no, a.transport_note].some(v => contains(v, asnFilters.keyword))) return false
      if (asnFilters.from || asnFilters.to) {
        const day = declarationDay(a.created_at)
        if (!day || (asnFilters.from && day < asnFilters.from) || (asnFilters.to && day > asnFilters.to)) return false
      }
      return true
    })
  }, [asns, asnFilters, invalidAsnDates])
  const asnPages = Math.max(1, Math.ceil(filteredAsns.length / 50))
  const currentAsnPage = Math.min(asnPage, asnPages)
  const visibleAsns = filteredAsns.slice((currentAsnPage - 1) * 50, currentAsnPage * 50)
  const [batches, setBatches] = useState<Batch[]>([])
  const [batchErr, setBatchErr] = useState('')
  const [loading, setLoading] = useState(false)
  const [toast, setToast] = useState('')

  // 申报表单
  const [decl, setDecl] = useState<Po | null>(null)
  const [wwOptions, setWwOptions] = useState<{id:string;ww_no:string;qty:number;item_name:string}[]>([])
  const [wwId, setWwId] = useState('')
  const [wwLoading, setWwLoading] = useState(false)
  const [wwError, setWwError] = useState('')
  const [wwRetry, setWwRetry] = useState(0)
  useEffect(() => {
    setWwId('');setWwOptions([]);setWwError('')
    if (!decl?.can_select_ww) { setWwLoading(false); return }
    let active=true
    setWwLoading(true)
    const params=new URLSearchParams({po_record_id:decl.po_record_id,po_line_no:String(decl.po_line_no || 1)})
    fetch(`/api/supplier/ww-options?${params}`,{headers:{Authorization:`Bearer ${token}`},cache:'no-store'})
      .then(async r=>{const d=await r.json();if(!r.ok||!d.success)throw new Error(d.error||'工单读取失败');return d.items})
      .then(rows=>{if(active)setWwOptions(rows)})
      .catch(e=>{if(active)setWwError(e.message)})
      .finally(()=>{if(active)setWwLoading(false)})
    return ()=>{active=false}
  },[decl,token,wwRetry])
  const [totalPcs, setTotalPcs] = useState('')
  const [boxes, setBoxes] = useState('')
  const [ppb, setPpb] = useState('')
  const [ppp, setPpp] = useState('')
  const [remark, setRemark] = useState('')
  const [submitting, setSubmitting] = useState(false)

  useEffect(() => {
    const t = localStorage.getItem('supplier_token') || ''
    const n = localStorage.getItem('supplier_name') || ''
    let rs: string[] = []
    try { rs = JSON.parse(localStorage.getItem('supplier_roles') || '[]') } catch {}
    if (t) { setToken(t); setSupplierName(n); setRoles(rs) }
  }, [])

  useEffect(() => { if (token) refresh() }, [token])   // eslint-disable-line react-hooks/exhaustive-deps

  async function api(path: string, opts: RequestInit = {}) {
    const r = await fetch(`${API}${path}`, {
      ...opts,
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}`, ...(opts.headers || {}) },
    })
    const d = await r.json()
    if (r.status === 401) { logout(); throw new Error('登录已过期') }
    return d
  }

  async function login() {
    setLoggingIn(true); setErr('')
    try {
      const r = await fetch(`${API}/api/supplier/login`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username, password }),
      })
      const d = await r.json()
      if (d.success) {
        const rs: string[] = d.roles || ['orders', 'finance']
        localStorage.setItem('supplier_token', d.token)
        localStorage.setItem('supplier_name', d.supplier_name)
        localStorage.setItem('supplier_roles', JSON.stringify(rs))
        setToken(d.token); setSupplierName(d.supplier_name); setRoles(rs); setPassword('')
      } else {
        setErr(d.error || '登录失败')
      }
    } catch {
      setErr('网络错误')
    } finally {
      setLoggingIn(false)
    }
  }

  function logout() {
    localStorage.removeItem('supplier_token')
    localStorage.removeItem('supplier_name')
    localStorage.removeItem('supplier_roles')
    setToken(''); setSupplierName(''); setRoles([]); setOrders([]); setReplans([]); setAsns([]); setBatches([]); setBatchErr('')
    setAsnFilters({ keyword: '', po: '', material: '', status: '', from: '', to: '' }); setAsnPage(1); setAsnError('')
    setAsnExportError('')
  }

  async function exportAsns() {
    if (!filteredAsns.length || invalidAsnDates || loading || asnError || asnExporting) return
    setAsnExporting(true)
    setAsnExportError('')
    try {
      const { Workbook } = await import('exceljs')
      const book = new Workbook()
      const sheet = book.addWorksheet('到货申报', { views: [{ state: 'frozen', ySplit: 1 }] })
      sheet.columns = [
        { header: 'ASN号', width: 24 }, { header: '申报日期', width: 14 },
        { header: '采购单号', width: 22 }, { header: '工单号', width: 18 },
        { header: '申报类型', width: 16 }, { header: '返修退回单号', width: 22 },
        { header: '物料名称', width: 36 }, { header: '物料编码', width: 18 },
        { header: '申报数量', width: 14 }, { header: '箱数', width: 10 },
        { header: '每箱包数', width: 12 }, { header: '每包件数', width: 12 },
        { header: '尾箱件数', width: 12 }, { header: '申报状态', width: 14 },
        { header: '快递单号', width: 26 }, { header: '其他运输方式', width: 28 },
        { header: '出货报告', width: 14 }, { header: 'IQC结果', width: 18 },
        { header: '允收数量', width: 14 }, { header: '拒收数量', width: 14 },
        { header: '检验意见', width: 36 }, { header: '品质议题', width: 20 },
      ]
      for (const a of filteredAsns) {
        sheet.addRow([
          a.asn_no, declarationDay(a.created_at), a.po_no, a.ww_no ?? '',
          a.kind === '返修回货' ? '返修回货·不计款' : '采购发货', a.return_no ?? '',
          a.material, a.material_code, a.total_pcs, a.boxes, a.packs_per_box, a.pcs_per_pack,
          a.last_box_pcs, a.status, a.transport_type === 'other' ? '' : a.tracking_no,
          a.transport_type === 'other' ? a.transport_note || '其他运输方式' : '',
          a.report_url ? '已上传' : '未上传', a.iqc_result ?? '',
          a.iqc_result ? a.accepted_qty ?? null : null, a.iqc_result ? a.rejected_qty ?? null : null,
          a.iqc_result ? a.iqc_note ?? '' : '', a.iqc_result ? a.issue_no ?? '' : '',
        ])
      }
      sheet.getRow(1).font = { bold: true }
      sheet.autoFilter = { from: { row: 1, column: 1 }, to: { row: sheet.rowCount, column: sheet.columns.length } }
      const buffer = await book.xlsx.writeBuffer()
      if (localStorage.getItem('supplier_token') !== token) return
      const url = URL.createObjectURL(new Blob([new Uint8Array(buffer)], {
        type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
      }))
      const link = document.createElement('a')
      link.href = url
      link.download = `到货申报_${declarationDay(new Date().toISOString())}.xlsx`
      document.body.appendChild(link)
      link.click()
      link.remove()
      setTimeout(() => URL.revokeObjectURL(url), 10000)
    } catch {
      setAsnExportError('Excel 导出失败，请重试。')
    } finally {
      setAsnExporting(false)
    }
  }

  // 对账
  interface Ship {
    out_detail_record_id: string; out_no: string; date_ms: number | null
    material: string; qty: number
    confirmed_qty: number | null; confirmed_at: string | null; diff: number | null
    returned_qty?: number
  }
  interface Stmt {
    payment_method: string; monthly_days: number | null
    monthly: { month: string; qty: number; due_date: string | null; status: string }[]
    lines: { date_ms: number | null; batch_code: string; order_no: string; zb_code: string; material: string; product: string; part_no: string; qty: number }[]
  }
  const [ships, setShips] = useState<Ship[]>([])
  const [stmt, setStmt] = useState<Stmt | null>(null)
  const [showLines, setShowLines] = useState(false)

  // 退回申报(和发货申报一样先预告,智子接收后才入不良仓并扣结存)
  interface Ret {
    id: string; return_no: string; out_no: string | null; material: string
    declared_qty: number; boxes: number | null; return_date: string; reason: string
    return_to: string; status: string; received_qty: number | null; tracking_no: string | null; created_at: string
  }
  const [rets, setRets] = useState<Ret[]>([])
  const [retTarget, setRetTarget] = useState<Ship | null>(null)
  const [retForm, setRetForm] = useState({ qty: '', boxes: '', date: '', reason: '', to: '智子', toName: '', tracking: '', note: '' })
  const [retSubmitting, setRetSubmitting] = useState(false)

  // 返修回货(原厂视角):智子退给贵司的不良,修好后发回智子仓。不挂采购单、不算钱
  interface ReworkSrc {
    id: string; return_no: string; return_date: string; material: string; zb_code: string | null
    declared_qty: number; received_qty: number | null; boxes: number | null; reason: string
    supplier_text: string | null; back_qty: number; owed_qty: number
  }
  const [reworkSrc, setReworkSrc] = useState<ReworkSrc[]>([])
  const [reworkDecl, setReworkDecl] = useState<ReworkSrc | null>(null)

  async function refresh() {
    setLoading(true)
    try {
      const ord = has('orders'), fin = has('finance')
      const [o, a, s, st, rt, rw, b] = await Promise.all([
        ord ? api('/api/supplier/orders') : Promise.resolve({}),
        ord ? api('/api/supplier/asn/list') : Promise.resolve({}),
        fin ? api('/api/supplier/recon/shipments') : Promise.resolve({}),
        fin ? api('/api/supplier/recon/statement') : Promise.resolve({}),
        fin ? api('/api/supplier/recon/returns').catch(() => ({})) : Promise.resolve({}),
        ord ? api('/api/supplier/rework/sources').catch(() => ({})) : Promise.resolve({}),
        ord ? api('/api/supplier/batch-codes').catch(() => ({ success: false, error: '网络错误' })) : Promise.resolve({}),
      ])
      if (b.success) { setBatches(b.items || []); setBatchErr('') }
      else if (ord) setBatchErr(b.error || '委外单读取失败，请刷新重试')
      if (o.success) { setOrders(o.orders || []); setReplans(o.replans || []) }
      else { setOrders([]); setReplans([]); setToast(`❌ 采购余量读取失败：${o.error || '请刷新重试'}`) }
      if (a.success) { setAsns(a.items || []); setAsnError('') }
      else if (ord) setAsnError(a.error || '申报列表读取失败，请刷新重试')
      if (s.success) setShips(s.items || [])
      if (rt.success) setRets(rt.items || [])
      if (rw.success) setReworkSrc(rw.items || [])
      if (st.success) setStmt(st as unknown as Stmt)
    } catch { setAsnError('页面数据未更新，请刷新重试') } finally { setLoading(false) }
  }

  function returnShip(s: Ship) {
    const left = s.qty - (s.returned_qty || 0)
    if (left <= 0) { setToast('❌ 该笔已全部退回'); setTimeout(() => setToast(''), 4000); return }
    setRetForm({ qty: '', boxes: '', date: new Date().toISOString().slice(0, 10), reason: '', to: '智子', toName: '', tracking: '', note: '' })
    setRetTarget(s)
  }

  async function submitReturn() {
    if (!retTarget) return
    const left = retTarget.qty - (retTarget.returned_qty || 0)
    const qty = parseFloat(retForm.qty)
    if (isNaN(qty) || qty <= 0 || qty > left + 1e-9) { setToast(`❌ 数量不正确(最多 ${left})`); setTimeout(() => setToast(''), 4000); return }
    if (!retForm.reason.trim()) { setToast('❌ 请填写不良现象'); setTimeout(() => setToast(''), 4000); return }
    if (retForm.to === '原厂' && !retForm.toName.trim()) { setToast('❌ 请填写直退的原厂名称'); setTimeout(() => setToast(''), 4000); return }
    setRetSubmitting(true)
    try {
      const d = await api('/api/supplier/recon/return', {
        method: 'POST',
        body: JSON.stringify({
          out_detail_record_id: retTarget.out_detail_record_id, qty,
          boxes: retForm.boxes ? parseInt(retForm.boxes) : 0, return_date: retForm.date,
          reason: retForm.reason, return_to: retForm.to === '原厂' ? retForm.toName.trim() : '智子',
          tracking_no: retForm.tracking, note: retForm.note,
        }),
      })
      if (d.success) { setToast(`✅ 退回申报 ${d.return_no} 已提交,智子接收后按不良品入库并扣减贵司结存`); setRetTarget(null); await refresh() }
      else setToast(`❌ ${d.error}`)
      setTimeout(() => setToast(''), 6000)
    } catch {} finally { setRetSubmitting(false) }
  }

  async function cancelReturn(r: Ret) {
    if (!window.confirm(`撤销退回申报 ${r.return_no}(${r.declared_qty})?`)) return
    try {
      const d = await api(`/api/supplier/recon/return/${r.id}/cancel`, { method: 'POST', body: '{}' })
      setToast(d.success ? `✅ 已撤销 ${r.return_no}` : `❌ ${d.error}`); setTimeout(() => setToast(''), 4000)
      if (d.success) await refresh()
    } catch {}
  }

  async function confirmShip(s: Ship) {
    const v = window.prompt(`确认收货 · ${s.material}\n出库单 ${s.out_no} · 智子发出 ${s.qty}\n\n请输入贵司实收数量:`, String(s.confirmed_qty ?? s.qty))
    if (v === null) return
    const qty = parseFloat(v)
    if (isNaN(qty) || qty < 0) { setToast('❌ 数量不正确'); setTimeout(() => setToast(''), 4000); return }
    let note = ''
    if (Math.abs(qty - s.qty) > 1e-6) {
      note = window.prompt(`实收 ${qty} 与发出 ${s.qty} 不一致,请说明差异原因:`) || ''
    }
    try {
      const d = await api('/api/supplier/recon/confirm', {
        method: 'POST',
        body: JSON.stringify({ out_detail_record_id: s.out_detail_record_id, confirmed_qty: qty, note }),
      })
      if (d.success) { setToast('✅ 已确认'); setTimeout(() => setToast(''), 3000); await refresh() }
      else { setToast(`❌ ${d.error}`); setTimeout(() => setToast(''), 5000) }
    } catch {}
  }

  function openRework(src: ReworkSrc) {
    setReworkDecl(src)
    setTotalPcs(String(src.owed_qty || ''))
    setBoxes(''); setPpb(''); setPpp(''); setRemark(''); setReportFile(null)
  }

  async function submitRework() {
    if (!reworkDecl || !planOk) return
    if (!reportFile) { setToast('❌ 必须上传返修后的检验报告才能申报'); setTimeout(() => setToast(''), 6000); return }
    setSubmitting(true)
    try {
      const d = await api('/api/supplier/asn/create-rework', {
        method: 'POST',
        body: JSON.stringify({
          return_id: reworkDecl.id, total_pcs: tp,
          boxes: bx, packs_per_box: pb, pcs_per_pack: pp, remark,
        }),
      })
      if (d.success) {
        const fd = new FormData(); fd.append('file', reportFile)
        const up = await fetch(`/api/supplier/asn/${d.id}/upload-report?token=${encodeURIComponent(token)}`,
          { method: 'POST', body: fd }).then(r => r.json()).catch(() => ({ success: false }))
        if (!up.success) {
          await api(`/api/supplier/asn/${d.id}/cancel`, { method: 'POST' }).catch(() => {})
          setToast('❌ 检验报告上传失败,申报已撤销,请重试')
          return
        }
        setReportFile(null)
        setToast(`✅ 返修回货申报成功 ${d.asn_no}，请打印外箱标签;此单不挂采购单、不计货款`)
        setReworkDecl(null)
        await refresh()
      } else {
        setToast(`❌ ${d.error}`)
      }
    } catch {
      setToast('❌ 网络错误')
    } finally {
      setSubmitting(false)
      setTimeout(() => setToast(''), 6000)
    }
  }

  function openDecl(po: Po) {
    setDeclRequestId(crypto.randomUUID())
    setDecl(po)
    setTotalPcs(String(po.qty_remain || ''))
    setBoxes(''); setPpb(''); setPpp(''); setRemark('')
  }

  const [declRequestId, setDeclRequestId] = useState('')
  const tp = parseFloat(totalPcs) || 0
  const bx = parseInt(boxes) || 0
  const pb = parseInt(ppb) || 0
  const pp = parseFloat(ppp) || 0
  const full = pb * pp
  const lastBox = bx > 0 && full > 0 ? tp - full * (bx - 1) : 0
  const planOk = Number.isFinite(tp) && tp > 0 && tp <= (decl?.qty_remain || 0) && bx > 0 && pb > 0 && pp > 0 && lastBox > 0 && lastBox <= full

  const [reportFile, setReportFile] = useState<File | null>(null)
  async function submitDecl() {
    if (!decl || !planOk || (decl.can_select_ww && (wwLoading || wwError))) return
    if (!reportFile) { setToast('❌ 必须上传出厂检验报告才能申报'); setTimeout(() => setToast(''), 6000); return }
    setSubmitting(true)
    try {
      const d = await api('/api/supplier/asn/create', {
        method: 'POST',
        body: JSON.stringify({
          request_id: declRequestId,
          po_record_id: decl.po_record_id, material_record_id: decl.material_record_id, total_pcs: tp,
          po_line_no: decl.po_line_no || 1, ww_order_id: decl.can_select_ww ? (wwId || undefined) : undefined,
          boxes: bx, packs_per_box: pb, pcs_per_pack: pp, remark,
        }),
      })
      if (d.success) {
        // 报告必传:上传失败则撤销刚建的ASN,保证不存在无报告的申报
        const fd = new FormData(); fd.append('file', reportFile)
        const up = await fetch(`/api/supplier/asn/${d.id}/upload-report?token=${encodeURIComponent(token)}`,
          { method: 'POST', body: fd }).then(r => r.json()).catch(() => ({ success: false }))
        if (!up.success) {
          const cancelled = await api(`/api/supplier/asn/${d.id}/cancel`, { method: 'POST' }).catch(() => null)
          if (cancelled?.success) setDeclRequestId(crypto.randomUUID())
          setToast(cancelled?.success ? '❌ 检验报告上传失败，申报已撤销、占用已释放，请重试' : '❌ 报告上传失败，撤销结果待核对，请在申报列表确认后再操作')
          return
        }
        setReportFile(null)
        setToast(`✅ 申报成功 ${d.asn_no}，请打印外箱标签`)
        setDecl(null)
        await refresh()
      } else {
        setToast(`❌ ${d.error || '申报失败'}`)
      }
    } catch {} finally {
      setSubmitting(false)
      setTimeout(() => setToast(''), 6000)
    }
  }

  const logisticsRequest = (path: string, body?: Record<string, unknown>) => api(path, body === undefined ? {} : {method:'POST', body:JSON.stringify(body)})

  // ---------- 登录页 ----------
  if (!token) {
    return (
      <div className="min-h-screen bg-slate-100 flex items-center justify-center px-4">
        <Card className="w-full max-w-sm border-none shadow-lg">
          <CardHeader>
            <CardTitle className="text-center text-lg flex items-center justify-center gap-2">
              <Factory className="h-5 w-5 text-indigo-600" /> {SITE.COMPANY_SHORT} · 供应商门户
            </CardTitle>
            <p className="text-xs text-slate-400 text-center">查看订单 · 发货申报 · 打印外箱标签</p>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="space-y-1.5">
              <Label className="text-xs">账号</Label>
              <Input value={username} onChange={e => setUsername(e.target.value)} placeholder={`由${SITE.COMPANY_SHORT}分配`} />
            </div>
            <div className="space-y-1.5">
              <Label className="text-xs">密码</Label>
              <Input type="password" value={password} onChange={e => setPassword(e.target.value)}
                onKeyDown={e => e.key === 'Enter' && login()} />
            </div>
            {err && <div className="text-xs text-red-600">{err}</div>}
            <Button className="w-full bg-indigo-600 hover:bg-indigo-700" style={{ backgroundColor: '#4f46e5', color: '#ffffff' }} onClick={login} disabled={loggingIn}>
              {loggingIn ? <Loader2 className="h-4 w-4 animate-spin" /> : '登录'}
            </Button>
          </CardContent>
        </Card>
      </div>
    )
  }

  // ---------- 门户 ----------
  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      {/* 发货申报表加了快递单号、出货报告两列,4xl(896px)放不下会把 IQC 结果挤成竖条;放宽到 6xl,窄屏照旧横向滚动 */}
      <div className="max-w-6xl mx-auto space-y-4">
        <div className="flex items-center justify-between flex-wrap gap-2">
          <div>
            <h1 className="text-xl font-bold text-slate-900 flex items-center gap-2">
              <Factory className="h-5 w-5 text-indigo-600" /> {supplierName}
            </h1>
            <p className="text-xs text-slate-400">{SITE.COMPANY_SHORT}供应商门户 · 发货前请先申报并贴外箱标签</p>
          </div>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={refresh} disabled={loading}>
              <RefreshCw className={`h-4 w-4 mr-1 ${loading ? 'animate-spin' : ''}`} />刷新
            </Button>
            <Button variant="ghost" size="sm" onClick={logout}><LogOut className="h-4 w-4 mr-1" />退出</Button>
          </div>
        </div>

        {toast && <div className="p-3 bg-slate-800 text-white rounded-md text-sm">{toast}</div>}

        {has('orders') && <>
        {replans.length > 0 && <Card className="border-none shadow-md">
          <CardHeader className="pb-2">
            <CardTitle className="text-base flex items-center gap-1.5">
              <Package className="h-4 w-4 text-emerald-600" /> 合单供应计划 · 只读
            </CardTitle>
            <p className="text-xs text-slate-500 mt-1">未交数量及分批交期以本区计划为准。请按下方原采购单申报实际发货；供应商已报发货不等于智子已收货，收货核销按物料统筹分配。</p>
          </CardHeader>
          <CardContent className="p-0">
            <div className="overflow-x-auto"><table className="w-full text-sm">
              <thead><tr className="border-b bg-emerald-50 text-slate-600 text-xs">
                <th className="text-left px-3 py-2">金蝶编号／对应原采购单</th>
                <th className="text-left px-3 py-2">物料</th>
                <th className="text-right px-3 py-2">计划数量</th>
                <th className="text-right px-3 py-2">剩余待收</th>
                <th className="text-left px-3 py-2">新单下单日期</th>
                <th className="text-left px-3 py-2">剩余分批交期</th>
                <th className="text-left px-3 py-2">供应商回复／我方确认</th>
              </tr></thead>
              <tbody>{replans.map(plan => (
                <tr key={plan.record_id} className="border-b align-top">
                  <td className="px-3 py-2 min-w-[220px]">
                    <div className="font-mono text-xs text-emerald-700 whitespace-pre-line">{plan.kingdee_order_nos.join('\n') || '未提供金蝶编号'}</div>
                    <div className="text-[10px] text-slate-500 mt-1">对应原单：{plan.original_order_nos.join(' / ') || '待核对'}</div>
                    {plan.mapping_status === 'inferred' && <div className="text-[10px] text-amber-700">按数量 / 批次对应</div>}
                    {plan.mapping_status === 'conflict' && <div className="text-[10px] text-red-600">原单到货情况需核对</div>}
                    {plan.mapping_note && <div className="text-[10px] text-slate-500 max-w-[260px] mt-1" title={plan.mapping_note}>{plan.mapping_note}</div>}
                    <div className="text-[10px] text-slate-400">来源第{plan.source_row}行 · 计划版本{plan.replan_version}</div>
                  </td>
                  <td className="px-3 py-2 min-w-[160px]">
                    <div>{plan.item_desc}</div>
                    <div className="font-mono text-[10px] text-slate-400">{plan.material_code}</div>
                    <div className="text-xs text-slate-500 mt-1">{plan.arrival_status}</div>
                  </td>
                  <td className="px-3 py-2 text-right font-mono whitespace-nowrap">
                    {replanQty(plan.qty, plan.unit)}
                    {Number(plan.qty) !== plan.source_qty && <div className="text-[10px] text-slate-400">原表 {replanQty(plan.source_qty, plan.unit)}</div>}
                  </td>
                  <td className="px-3 py-2 text-right whitespace-nowrap">
                    <div className="font-mono font-bold">{replanQty(plan.open_qty, plan.unit)}</div>
                    {plan.actual_qty && <div className="text-[10px] text-slate-400">收货核销 {replanQty(plan.actual_qty, plan.unit)}</div>}
                  </td>
                  <td className="px-3 py-2 text-xs whitespace-nowrap">{plan.order_date_text || '—'}</td>
                  <td className="px-3 py-2 min-w-[180px] text-xs">
                    {plan.scheduled.filter(batch => batch.remain > 0).length === 0
                      ? <span className="text-slate-400">已核销</span>
                      : plan.scheduled.filter(batch => batch.remain > 0).map((batch, index) => (
                        <div key={index} className="mb-1">{replanQty(batch.remain, plan.unit)} · {replanDate(batch)}</div>
                      ))}
                  </td>
                  <td className="px-3 py-2 min-w-[250px] max-w-[360px] text-xs whitespace-pre-wrap break-words">
                    <div>{plan.supplier_reply || '供应商未回复'}</div>
                    {plan.our_reply && <div className="mt-1 text-indigo-700">我方：{plan.our_reply}</div>}
                    {plan.reported_shipped_qty != null && <div className="mt-1 text-slate-500">
                      供应商报发 {replanQty(plan.reported_shipped_qty, plan.unit)}
                      {plan.reported_unshipped_qty != null && `，未发 ${replanQty(plan.reported_unshipped_qty, plan.unit)}`}
                    </div>}
                  </td>
                </tr>
              ))}</tbody>
            </table></div>
          </CardContent>
        </Card>}
        <Card className="border-none shadow-md">
          <CardHeader className="pb-2"><CardTitle className="text-base flex items-center gap-1.5">
            <Package className="h-4 w-4 text-indigo-600" /> {replans.length > 0 ? '原采购单 · 发货申报' : '未完结订单'}</CardTitle></CardHeader>
          <CardContent className="p-0">
            {loading ? <div className="py-10 text-center text-slate-400"><Loader2 className="h-5 w-5 mx-auto animate-spin" /></div>
              : orders.length === 0 ? <div className="py-8 text-center text-sm text-slate-400">暂无未完结订单</div>
              : <div className="overflow-x-auto"><table className="w-full text-sm">
                  <thead><tr className="border-b bg-slate-50 text-slate-500 text-xs">
                    <th className="text-left px-3 py-2">采购单号</th>
                    <th className="text-left px-3 py-2">产品(为谁生产)</th>
                    <th className="text-left px-3 py-2">物料</th>
                    <th className="text-right px-3 py-2">订购</th>
                    <th className="text-right px-3 py-2">已收</th>
                    <th className="text-right px-3 py-2">预告占用</th>
                    <th className="text-right px-3 py-2">可申报</th>
                    <th className="text-left px-3 py-2">交期</th>
                    <th className="w-28 px-3 py-2 text-right">操作</th>
                  </tr></thead>
                  <tbody>{orders.map(o => (
                    <tr key={o.line_key || (o.po_record_id + o.po_no)} className="border-b hover:bg-slate-50/60">
                      <td className="px-3 py-2 font-mono text-indigo-700">{o.po_no}
                        {o.superseded_by_replan && <div className="text-[10px] font-sans text-slate-500 mt-1">未交供应已合单，按上方新计划跟进</div>}
                        {o.superseded_by_replan && o.replan_order_nos?.length ? <div className="text-[10px] text-slate-400 mt-1">{o.replan_order_nos.join(' / ')}</div> : null}
                      </td>
                      <td className="px-3 py-2">
                        <div className="max-w-[220px] font-medium text-slate-800">{o.product || '—'}</div>
                        <div className="text-[10px] text-slate-400 font-mono">
                          {[o.product_part_no, o.customer_part_no && `客户料号 ${o.customer_part_no}`].filter(Boolean).join(' · ')}
                        </div>
                      </td>
                      <td className="px-3 py-2">
                        <div className="max-w-[220px]">{o.material}</div>
                        {o.material_code && <div className="text-[10px] text-slate-400">{o.material_code}</div>}
                      </td>
                      <td className="px-3 py-2 text-right font-mono">{o.qty_ordered}</td>
                      <td className="px-3 py-2 text-right font-mono text-slate-500">{o.qty_received}</td>
                      <td className="px-3 py-2 text-right font-mono text-amber-600">{o.qty_intransit || '—'}</td>
                      <td className="px-3 py-2 text-right font-mono font-bold">{o.qty_remain}</td>
                      <td className="px-3 py-2 text-xs">{fmtD(o.due_ms)}</td>
                      <td className="px-3 py-2 text-right whitespace-nowrap">
                        <Button size="sm" className="h-7 text-xs bg-indigo-600 hover:bg-indigo-700"
                          style={{ backgroundColor: '#4f46e5', color: '#ffffff' }}
                          disabled={o.qty_remain <= 0} onClick={() => openDecl(o)}>发货申报</Button>
                      </td>
                    </tr>
                  ))}</tbody>
                </table></div>}
          </CardContent>
        </Card>

        {(batches.length > 0 || batchErr) && (
          <Card className="border-none shadow-md">
            <CardHeader className="pb-2"><CardTitle className="text-base flex items-center gap-1.5">
              <Hash className="h-4 w-4 text-teal-600" /> 委外单序号下载</CardTitle>
              <p className="text-xs text-slate-400 mt-1">贵司承接的委外单及成品序号号段，下载后用于镭射/打码。这里只能下载，不能新开委外单；同一批重复下载，内容完全一致。</p>
            </CardHeader>
            <CardContent className="p-0">
              {batchErr ? <div className="py-6 text-center text-sm text-red-600">{batchErr}</div>
                : <div className="overflow-x-auto"><table className="w-full text-sm">
                  <thead><tr className="border-b bg-slate-50 text-slate-500 text-xs">
                    <th className="text-left px-3 py-2">委外单</th>
                    <th className="text-left px-3 py-2">采购单</th>
                    <th className="text-left px-3 py-2">物料 / 项目</th>
                    <th className="text-right px-3 py-2">数量</th>
                    <th className="text-left px-3 py-2">序号范围</th>
                    <th className="text-right px-3 py-2">下载</th>
                  </tr></thead>
                  <tbody>{batches.map(r => (
                    <tr key={r.id} className="border-b hover:bg-slate-50/60 align-top">
                      <td className="px-3 py-2 font-mono text-teal-700">{r.ww_no}
                        <div className="text-[10px] text-slate-400">{String(r.created_at || '').slice(0, 10)}</div></td>
                      <td className="px-3 py-2 font-mono text-xs">
                        {r.po_no || '—'}{r.po_line_no && r.po_line_no > 1 ? ` 第${r.po_line_no}行` : ''}</td>
                      <td className="px-3 py-2">
                        <div className="max-w-[200px]">{r.item_name || '—'}</div>
                        <div className="text-[10px] text-slate-400">{[r.zb_code, r.service_project].filter(Boolean).join(' · ')}</div>
                      </td>
                      <td className="px-3 py-2 text-right font-mono">{r.qty}</td>
                      <td className="px-3 py-2 font-mono text-xs whitespace-nowrap">{r.first_code}<br />{r.last_code}</td>
                      <td className="px-3 py-2 text-right">
                        {batchConsistent(r) ? <div className="flex flex-col items-end gap-1">
                          <Button size="sm" className="h-7 text-xs bg-teal-600 hover:bg-teal-700" onClick={() => downloadBatch(r, 'csv')}>
                            <Download className="h-3 w-3 mr-1" />表格（网址+序号）</Button>
                          <div className="flex gap-1">
                            <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => downloadBatch(r, 'url')}>只要网址</Button>
                            <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => downloadBatch(r, 'code')}>只要序号</Button>
                          </div>
                        </div> : <span className="text-xs text-red-600">号码校验未通过，已暂停下载，请联系智子</span>}
                      </td>
                    </tr>
                  ))}</tbody>
                </table></div>}
            </CardContent>
          </Card>
        )}

        {reworkSrc.length > 0 && (
          <Card className="border-none shadow-md">
            <CardHeader className="pb-2"><CardTitle className="text-base flex items-center gap-1.5">
              🔧 返修回货（智子退回的不良,修好后发回）
              {reworkSrc.some(r => r.owed_qty > 0) &&
                <span className="text-[11px] font-normal px-1.5 py-0.5 rounded-full bg-amber-100 text-amber-700">
                  欠回 {reworkSrc.reduce((n, r) => n + r.owed_qty, 0)}</span>}
            </CardTitle>
            <p className="text-xs text-slate-400 mt-1">这些是智子退给贵司的不良料。修好后在这里申报回货,流程和发货申报一样(传报告、打标签、标记发货),但<b>不挂采购单、不计货款</b>,不会冲抵任何订单。</p>
            </CardHeader>
            <CardContent className="p-0">
              <div className="overflow-x-auto"><table className="w-full text-sm">
                <thead><tr className="border-b bg-slate-50 text-slate-500 text-xs">
                  <th className="text-left px-3 py-2">退回单</th>
                  <th className="text-left px-3 py-2">退回日期</th>
                  <th className="text-left px-3 py-2">物料</th>
                  <th className="text-right px-3 py-2">退回数量</th>
                  <th className="text-left px-3 py-2">不良现象</th>
                  <th className="text-right px-3 py-2">已回货</th>
                  <th className="text-right px-3 py-2">欠回货</th>
                  <th className="w-24" />
                </tr></thead>
                <tbody>{reworkSrc.map(r => (
                  <tr key={r.id} className={`border-b hover:bg-slate-50/60 ${r.owed_qty > 0 ? '' : 'text-slate-400'}`}>
                    <td className="px-3 py-2 font-mono text-xs">{r.return_no}</td>
                    <td className="px-3 py-2 text-xs">{r.return_date}</td>
                    <td className="px-3 py-2 text-xs">{r.material}{r.zb_code && <div className="text-[10px] text-slate-400 font-mono">{r.zb_code}</div>}</td>
                    <td className="px-3 py-2 text-right font-mono">{r.received_qty ?? r.declared_qty}</td>
                    <td className="px-3 py-2 text-xs max-w-[160px] truncate" title={r.reason}>{r.reason}</td>
                    <td className="px-3 py-2 text-right font-mono text-xs">{r.back_qty}</td>
                    <td className="px-3 py-2 text-right font-mono font-bold text-amber-700">{r.owed_qty}</td>
                    <td className="px-3 py-2 text-right">
                      {r.owed_qty > 0 && <Button size="sm" className="h-7 text-xs bg-amber-600 hover:bg-amber-700"
                        onClick={() => openRework(r)}>申报回货</Button>}
                    </td>
                  </tr>
                ))}</tbody>
              </table></div>
            </CardContent>
          </Card>
        )}

        <Card className="border-none shadow-md">
          <CardHeader className="pb-2"><CardTitle className="text-base flex items-center gap-1.5">
            <Truck className="h-4 w-4 text-amber-600" /> 我的发货申报</CardTitle></CardHeader>
          <div className="px-4 pb-4 space-y-3">
            <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-3">
              <label className="text-xs text-slate-600">ASN / 工单 / 物流<Input type="search" className="mt-1" placeholder="输入单号关键词" value={asnFilters.keyword} onChange={e => updateAsnFilter('keyword', e.target.value)} /></label>
              <label className="text-xs text-slate-600">采购单号<Input type="search" className="mt-1" placeholder="支持部分单号" value={asnFilters.po} onChange={e => updateAsnFilter('po', e.target.value)} /></label>
              <label className="text-xs text-slate-600">物料名称 / 编码<Input type="search" className="mt-1" placeholder="名称或 ZB 编码" value={asnFilters.material} onChange={e => updateAsnFilter('material', e.target.value)} /></label>
              <label className="text-xs text-slate-600">申报状态<select className="mt-1 w-full h-10 rounded-md border bg-white px-2 text-sm" value={asnFilters.status} onChange={e => updateAsnFilter('status', e.target.value)}><option value="">全部状态</option>{asnStatuses.map(s => <option key={s} value={s}>{s}</option>)}</select></label>
              <label className="text-xs text-slate-600">申报开始日期<Input type="date" className="mt-1" value={asnFilters.from} onChange={e => updateAsnFilter('from', e.target.value)} /></label>
              <label className="text-xs text-slate-600">申报结束日期<Input type="date" className="mt-1" value={asnFilters.to} onChange={e => updateAsnFilter('to', e.target.value)} /></label>
            </div>
            {invalidAsnDates && <p role="alert" className="text-sm text-red-600">开始日期不能晚于结束日期</p>}
            {asnError && <p role="alert" className="text-sm text-red-600">{asnError}</p>}
            {asnExportError && <p role="alert" className="text-sm text-red-600">{asnExportError}</p>}
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
              <span aria-live="polite">共 {asns.length} 条，匹配 {filteredAsns.length} 条 · 日期按北京时间，包含起止当天</span>
              <div className="flex flex-wrap gap-2">
                <Button variant="outline" size="sm" onClick={() => { setAsnFilters({ keyword: '', po: '', material: '', status: '', from: '', to: '' }); setAsnPage(1) }}>清空筛选</Button>
                <Button variant="outline" size="sm" onClick={exportAsns} disabled={asnExporting || loading || !!asnError || invalidAsnDates || !filteredAsns.length}>
                  <Download className="h-4 w-4" /> {asnExporting ? '导出中…' : `导出 Excel（${filteredAsns.length} 条）`}
                </Button>
              </div>
            </div>
          </div>
          <CardContent className="p-0">
            {asns.length === 0 ? <div className="py-8 text-center text-sm text-slate-400">{loading ? '读取申报中…' : asnError ? '申报列表未能加载，请刷新重试' : '还没有申报记录'}</div>
              : filteredAsns.length === 0 ? <div className="py-8 text-center text-sm text-slate-400">没有符合条件的申报，请调整或清空筛选。</div>
              : <div className="overflow-x-auto"><table className="w-full text-sm">
                  <thead><tr className="border-b bg-slate-50 text-slate-500 text-xs">
                    <th className="text-left px-3 py-2">ASN号</th>
                    <th className="text-left px-3 py-2">采购单</th>
                    <th className="text-left px-3 py-2">物料</th>
                    <th className="text-right px-3 py-2">数量</th>
                    <th className="text-left px-3 py-2">装箱</th>
                    <th className="text-center px-3 py-2">状态</th>
                    <th className="text-left px-3 py-2 whitespace-nowrap">快递单号</th>
                    <th className="text-center px-3 py-2 whitespace-nowrap">出货报告</th>
                    <th className="text-left px-3 py-2">IQC结果</th>
                    <th className="w-40" />
                  </tr></thead>
                  <tbody>{visibleAsns.map(a => (
                    <tr key={a.id} className="border-b hover:bg-slate-50/60">
                      <td className="px-3 py-2 font-mono text-xs">{a.asn_no}<div className="mt-1 text-[10px] text-slate-400">{declarationDay(a.created_at) || '—'}</div></td>
                      <td className="px-3 py-2 font-mono text-xs">
                        {a.kind === '返修回货' && <span className="mr-1 px-1 py-0.5 rounded bg-amber-100 text-amber-700 text-[10px] font-sans">返修回货·不计款</span>}
                        {a.po_no}
                        {a.ww_no && <div className="mt-1 text-indigo-700">工单：{a.ww_no}</div>}
                      </td>
                      <td className="px-3 py-2 text-xs max-w-[180px] truncate" title={a.material}>{a.material}</td>
                      <td className="px-3 py-2 text-right font-mono">{a.total_pcs}</td>
                      <td className="px-3 py-2 text-[11px] text-slate-500">
                        {a.boxes}箱×{a.packs_per_box}包×{a.pcs_per_pack}{a.last_box_pcs !== a.packs_per_box * a.pcs_per_pack ? `（尾箱${a.last_box_pcs}）` : ''}
                      </td>
                      <td className="px-3 py-2 text-center">
                        <Badge className={`text-[10px] ${ST_CLS[a.status] || ''}`}>{a.status}</Badge>
                      </td>
                      {/* 供应商自己填的快递单号和上传的出货报告,以前只在我方「到货管理」能看到 */}
                      <td className="px-3 py-2 font-mono text-[11px] whitespace-nowrap">
                        {a.transport_type === 'other' ? <span className="font-sans text-slate-700">{a.transport_note || '其他运输方式'}</span> : a.tracking_no || <span className="text-slate-300 font-sans">—</span>}<div className="mt-1"><AsnLogistics id={a.id} number={a.asn_no} supplier request={logisticsRequest} onSaved={refresh}/></div>
                      </td>
                      <td className="px-3 py-2 text-center text-[11px] whitespace-nowrap">
                        {a.report_url
                          ? <a href={a.report_url} target="_blank" rel="noopener noreferrer"
                              className="text-indigo-600 hover:underline">查看</a>
                          : <span className="text-red-500" title="出厂检验报告必传,请在右侧「补传报告」上传">缺</span>}
                      </td>
                      <td className="px-3 py-2 text-[11px]">
                        {a.iqc_result ? (
                          <div>
                            <span className={a.iqc_result === '完全合格' ? 'text-emerald-700 font-medium' : a.iqc_result === '免报告放行' ? 'text-blue-700 font-medium' : 'text-red-600 font-medium'}>{a.iqc_result}</span>
                            <div className="text-slate-500">允收 {a.accepted_qty ?? '-'} · 拒收 {a.rejected_qty ?? '-'}</div>
                            {(a.inspections || []).filter(x => x.result).length > 1 && (
                              <div className="mt-1 space-y-0.5 border-l-2 border-slate-200 pl-1.5">
                                <div className="text-slate-400">分批检验 {(a.inspections || []).filter(x => x.result).length} 批：</div>
                                {(a.inspections || []).filter(x => x.result).map((x, i) => (
                                  <div key={x.id} className="flex items-center gap-1">
                                    <span className="text-slate-500">{x.iqc_no ? <b className="font-mono text-slate-600">{x.iqc_no}</b> : `第${i + 1}批`} {x.qty}pcs · 允收{x.accepted_qty ?? '-'}/拒收{x.rejected_qty ?? '-'}</span>
                                    <a href={`${API}/api/supplier/iqc/${x.id}/export?token=${encodeURIComponent(token)}`}
                                      target="_blank" rel="noopener noreferrer"
                                      className="text-indigo-600 hover:underline">报告↓</a>
                                  </div>
                                ))}
                              </div>
                            )}
                            {(a.inspections || []).filter(x => x.result).length === 1 && (
                              <a href={`${API}/api/supplier/iqc/${(a.inspections || []).filter(x => x.result)[0].id}/export?token=${encodeURIComponent(token)}`}
                                target="_blank" rel="noopener noreferrer"
                                className="text-indigo-600 hover:underline">检验报告↓</a>
                            )}
                            {a.iqc_note && <div className="text-slate-400 max-w-[160px] truncate" title={a.iqc_note}>意见: {a.iqc_note}</div>}
                            {a.issue_no && <div className="font-mono text-red-500">品质议题 {a.issue_no}</div>}
                          </div>
                        ) : <span className="text-slate-300">—</span>}
                      </td>
                      <td className="px-3 py-2 text-right whitespace-nowrap">
                        <a href={`${API}/api/supplier/asn/${a.id}/labels?token=${encodeURIComponent(token)}`}
                          target="_blank" rel="noopener noreferrer">
                          <Button variant="outline" size="sm" className="h-7 text-xs mr-1">
                            <Printer className="h-3 w-3 mr-1" />标签
                          </Button>
                        </a>
                        {(a.status === '已申报' || a.status === '已发货') && !a.report_url && (
                          /* 出厂检验报告必传:没报告的老申报在这里补,否则我方无法收货转IQC */
                          <label className="inline-flex items-center h-7 px-2 mr-1 text-xs rounded-md bg-red-50 text-red-600 border border-red-200 cursor-pointer hover:bg-red-100">
                            补传报告*
                            <input type="file" accept=".pdf,image/*,.xlsx,.xls,.doc,.docx" className="hidden"
                              onChange={async e => {
                                const f = e.target.files?.[0]
                                if (!f) return
                                const fd = new FormData(); fd.append('file', f)
                                const d = await fetch(`${API}/api/supplier/asn/${a.id}/upload-report?token=${encodeURIComponent(token)}`,
                                  { method: 'POST', body: fd }).then(r => r.json()).catch(() => ({ success: false }))
                                setToast(d.success ? `✅ ${a.asn_no} 检验报告已补传` : `❌ 上传失败 ${d.error || ''}`)
                                setTimeout(() => setToast(''), 5000)
                                if (d.success) await refresh()
                              }} />
                          </label>
                        )}
                        <AsnQuantityEditor row={a} changed={refresh} save={async body=>{
                          const result=await api(`/api/supplier/asn/${a.id}/quantity`,{method:'POST',body:JSON.stringify(body)})
                          if(!result.success) throw new Error(result.error || '数量修改失败')
                        }} />
                        {(a.status === '已申报' || a.status === '已发货') && (
                          <Button size="sm" variant="ghost" className="h-7 text-xs text-slate-400 hover:text-red-500 mr-1"
                            onClick={async () => {
                              if (!window.confirm(`撤销 ${a.asn_no}?撤销后可重新申报`)) return
                              const d = await api(`/api/supplier/asn/${a.id}/cancel`, { method: 'POST' })
                              setToast(d.success ? `已撤销 ${a.asn_no}` : `❌ ${d.error}`)
                              setTimeout(() => setToast(''), 5000)
                              if (d.success) await refresh()
                            }}>撤销</Button>
                        )}
                        {a.status === '已申报' && (
                          <AsnLogistics id={a.id} number={a.asn_no} supplier ship request={logisticsRequest} onSaved={refresh}/>
                        )}
                      </td>
                    </tr>
                  ))}</tbody>
                </table></div>}
            {filteredAsns.length > 0 && <div className="flex items-center justify-end gap-3 p-3 text-xs text-slate-600">
              <span>每页 50 条 · 第 {currentAsnPage} / {asnPages} 页</span>
              <Button variant="outline" size="sm" disabled={currentAsnPage <= 1} onClick={() => setAsnPage(currentAsnPage - 1)}>上一页</Button>
              <Button variant="outline" size="sm" disabled={currentAsnPage >= asnPages} onClick={() => setAsnPage(currentAsnPage + 1)}>下一页</Button>
            </div>}
          </CardContent>
        </Card>

        </>}

        {has('finance') && <><Card className="border-none shadow-md">
          <CardHeader className="pb-2"><CardTitle className="text-base flex items-center gap-1.5">
            📦 收货确认（物料对账）
            {ships.filter(s => s.confirmed_qty === null).length > 0 &&
              <span className="text-[11px] font-normal px-1.5 py-0.5 rounded-full bg-red-100 text-red-600">
                {ships.filter(s => s.confirmed_qty === null).length} 笔待确认</span>}
          </CardTitle>
          <p className="text-xs text-slate-400 mt-1">智子发给贵司的物料,请核对实收数量并确认;有差异请填实际数并备注。发现不良请点「退回」申报(数量/箱数/退回日期/不良现象/去向),智子接收后按不良品入库并从贵司结存扣除,不会进良品库。</p>
          </CardHeader>
          <CardContent className="p-0">
            {ships.length === 0 ? <div className="py-8 text-center text-sm text-slate-400">暂无发料记录</div>
              : <div className="overflow-x-auto"><table className="w-full text-sm">
                  <thead><tr className="border-b bg-slate-50 text-slate-500 text-xs">
                    <th className="text-left px-3 py-2">日期</th>
                    <th className="text-left px-3 py-2">出库单</th>
                    <th className="text-left px-3 py-2">物料</th>
                    <th className="text-right px-3 py-2">发出数量</th>
                    <th className="text-right px-3 py-2">贵司确认</th>
                    <th className="text-right px-3 py-2">已退回</th>
                    <th className="text-left px-3 py-2">操作</th>
                  </tr></thead>
                  <tbody>{ships.map(s => (
                    <tr key={s.out_detail_record_id} className="border-b border-slate-50">
                      <td className="px-3 py-2 text-xs text-slate-500">{s.date_ms ? new Date(s.date_ms).toLocaleDateString('zh-CN') : '—'}</td>
                      <td className="px-3 py-2 font-mono text-xs">{s.out_no}</td>
                      <td className="px-3 py-2 text-xs">{s.material}</td>
                      <td className="px-3 py-2 text-right font-mono">{s.qty}</td>
                      <td className="px-3 py-2 text-right">
                        {s.confirmed_qty === null ? <span className="text-amber-500 text-xs">待确认</span>
                          : <span className={`font-mono ${s.diff ? 'text-red-600 font-bold' : 'text-emerald-700'}`}>
                              {s.confirmed_qty}{s.diff ? ` (差${s.diff > 0 ? '+' : ''}${s.diff})` : ' ✓'}</span>}
                      </td>
                      <td className="px-3 py-2 text-right font-mono text-xs">
                        {s.returned_qty ? <span className="text-red-600">{s.returned_qty}</span> : <span className="text-slate-300">—</span>}
                      </td>
                      <td className="px-3 py-2 whitespace-nowrap">
                        <button onClick={() => confirmShip(s)}
                          className="text-xs text-indigo-600 hover:underline">{s.confirmed_qty === null ? '确认收货' : '改'}</button>
                        {s.qty - (s.returned_qty || 0) > 0 && (
                          <button onClick={() => returnShip(s)} title="退回不良料给智子(按不良品接收,不入良品库)"
                            className="ml-2 text-xs text-red-600 hover:underline">退回</button>
                        )}
                      </td>
                    </tr>
                  ))}</tbody>
                </table></div>}
          </CardContent>
        </Card>

        <Card className="border-none shadow-md">
          <CardHeader className="pb-2"><CardTitle className="text-base flex items-center gap-1.5">
            ↩️ 退回申报记录
            {rets.filter(r => r.status === '已申报').length > 0 &&
              <span className="text-[11px] font-normal px-1.5 py-0.5 rounded-full bg-amber-100 text-amber-700">
                {rets.filter(r => r.status === '已申报').length} 笔待智子接收</span>}
          </CardTitle>
          <p className="text-xs text-slate-400 mt-1">已申报 = 等智子接收;已入不良仓 = 智子已接收并从贵司结存扣除。接收前可撤销。</p>
          </CardHeader>
          <CardContent className="p-0">
            {rets.length === 0 ? <div className="py-8 text-center text-sm text-slate-400">暂无退回申报</div>
              : <div className="overflow-x-auto"><table className="w-full text-sm">
                  <thead><tr className="border-b bg-slate-50 text-slate-500 text-xs">
                    <th className="text-left px-3 py-2">退回单</th>
                    <th className="text-left px-3 py-2">退回日期</th>
                    <th className="text-left px-3 py-2">出库单</th>
                    <th className="text-left px-3 py-2">物料</th>
                    <th className="text-right px-3 py-2">申报数量</th>
                    <th className="text-right px-3 py-2">箱数</th>
                    <th className="text-left px-3 py-2">去向</th>
                    <th className="text-left px-3 py-2">不良现象</th>
                    <th className="text-center px-3 py-2">状态</th>
                    <th className="w-16" />
                  </tr></thead>
                  <tbody>{rets.map(r => (
                    <tr key={r.id} className="border-b border-slate-50">
                      <td className="px-3 py-2 font-mono text-xs">{r.return_no}</td>
                      <td className="px-3 py-2 text-xs text-slate-500">{r.return_date}</td>
                      <td className="px-3 py-2 font-mono text-xs">{r.out_no || '—'}</td>
                      <td className="px-3 py-2 text-xs">{r.material}</td>
                      <td className="px-3 py-2 text-right font-mono">{r.declared_qty}
                        {r.received_qty !== null && r.received_qty !== r.declared_qty && <span className="text-red-600 text-xs"> (实收{r.received_qty})</span>}</td>
                      <td className="px-3 py-2 text-right font-mono text-xs">{r.boxes ?? '—'}</td>
                      <td className="px-3 py-2 text-xs">{r.return_to}</td>
                      <td className="px-3 py-2 text-xs text-slate-600 max-w-[180px] truncate" title={r.reason}>{r.reason}</td>
                      <td className="px-3 py-2 text-center"><Badge className={`text-[10px] ${RET_CLS[r.status] || ''}`}>{r.status}</Badge></td>
                      <td className="px-3 py-2 text-right">
                        {r.status === '已申报' && <button onClick={() => cancelReturn(r)} className="text-xs text-slate-400 hover:text-red-600">撤销</button>}
                      </td>
                    </tr>
                  ))}</tbody>
                </table></div>}
          </CardContent>
        </Card>

        <Card className="border-none shadow-md">
          <CardHeader className="pb-2"><CardTitle className="text-base flex items-center gap-1.5">
            📋 收货对账
            {stmt && <span className="text-[11px] font-normal text-slate-400">
              付款条款: {stmt.payment_method === '月结' ? `月结${stmt.monthly_days}天` : stmt.payment_method}</span>}
          </CardTitle>
          <p className="text-xs text-slate-400 mt-1">按智子入库记录核对收货数量；月结按收货当月月底起算。</p>
          </CardHeader>
          <CardContent className="p-0">
            {!stmt || stmt.monthly.length === 0 ? <div className="py-8 text-center text-sm text-slate-400">暂无收货对账数据</div>
              : <>
                <div className="overflow-x-auto"><table className="w-full text-sm">
                  <thead><tr className="border-b bg-slate-50 text-slate-500 text-xs">
                    <th className="text-left px-3 py-2">收货月份</th>
                    <th className="text-right px-3 py-2">收货数量</th>
                    <th className="text-left px-3 py-2">应结日期</th>
                    <th className="text-left px-3 py-2">状态</th>
                  </tr></thead>
                  <tbody>{stmt.monthly.map(m => (
                    <tr key={m.month} className="border-b border-slate-50">
                      <td className="px-3 py-2 font-mono">{m.month}</td>
                      <td className="px-3 py-2 text-right font-mono">{m.qty.toLocaleString()}</td>
                      <td className="px-3 py-2 text-xs">{m.due_date || '—'}</td>
                      <td className="px-3 py-2">
                        <span className={`text-[10px] px-1.5 py-0.5 rounded ${m.status === '已到期' ? 'bg-red-100 text-red-600' : m.status === '未到期' ? 'bg-emerald-100 text-emerald-700' : 'bg-slate-100 text-slate-500'}`}>{m.status}</span>
                      </td>
                    </tr>
                  ))}</tbody>
                </table></div>
                <div className="px-3 py-2 text-xs text-slate-500 border-t flex gap-4">
                  <button onClick={() => setShowLines(v => !v)} className="ml-auto text-indigo-600 hover:underline">{showLines ? '收起' : '查看'}收货明细({stmt.lines.length})</button>
                </div>
                {showLines && <div className="overflow-x-auto border-t"><table className="w-full text-xs">
                  <thead><tr className="bg-slate-50 text-slate-400">
                    <th className="text-left px-3 py-1.5">入库日期</th><th className="text-left px-3 py-1.5">入库批次</th>
                    <th className="text-left px-3 py-1.5">采购单</th><th className="text-left px-3 py-1.5">ZB编码</th>
                    <th className="text-left px-3 py-1.5">物料</th><th className="text-left px-3 py-1.5">产品/料号</th>
                    <th className="text-right px-3 py-1.5">入库数量</th>
                  </tr></thead>
                  <tbody>{stmt.lines.map((l, i) => (
                    <tr key={i} className="border-t border-slate-50">
                      <td className="px-3 py-1.5 text-slate-500">{l.date_ms ? new Date(l.date_ms).toLocaleDateString('zh-CN') : '—'}</td>
                      <td className="px-3 py-1.5 font-mono">{l.batch_code}</td>
                      <td className="px-3 py-1.5 font-mono">{l.order_no}</td>
                      <td className="px-3 py-1.5 font-mono text-emerald-700">{l.zb_code || '—'}</td>
                      <td className="px-3 py-1.5">{l.material}</td>
                      <td className="px-3 py-1.5 text-slate-500">{l.product}{l.part_no && <span className="font-mono"> {l.part_no}</span>}</td>
                      <td className="px-3 py-1.5 text-right font-mono">{l.qty}</td>
                    </tr>
                  ))}</tbody>
                </table></div>}
              </>}
          </CardContent>
        </Card></>}

        {has('production') && (
          <Card className="border-none shadow-md">
            <CardHeader className="pb-0">
              {/* 两块内容都很长,做成子导航切换,别堆在一起滚 */}
              <div className="flex gap-1 border-b -mb-px">
                {([
                  ['data', '📊 产线数据', '批次体检 · 质量分析 · Cpk趋势 · 合格/异常/未合格'],
                  ['trace', '🔗 磁芯追溯', '同一编号跨工位的测量档案与感值漂移'],
                ] as const).map(([k, label, hint]) => (
                  <button key={k} onClick={() => setProdTab(k)} title={hint}
                    className={`px-4 py-2 text-sm font-medium border-b-2 -mb-px transition ${
                      prodTab === k
                        ? 'border-indigo-600 text-indigo-700'
                        : 'border-transparent text-slate-500 hover:text-slate-700'}`}>
                    {label}
                  </button>
                ))}
                <span className="ml-auto self-center text-[11px] text-slate-400 pb-2">
                  {prodTab === 'data' ? '批次体检 · 质量分析 · Cpk趋势 · 导出' : '单颗档案 · 两站对比 · 漂移与离群'}
                </span>
              </div>
            </CardHeader>
            <CardContent className="pt-4">
              {prodTab === 'data'
                ? <div className="-mx-6"><ProductionDataView mode="supplier" token={token} /></div>
                : <CoreTraceView mode="supplier" token={token} />}
            </CardContent>
          </Card>
        )}
      </div>

      {/* 申报弹窗 */}
      <Dialog open={!!decl} onOpenChange={o => !o && setDecl(null)}>
        <DialogContent>
          <DialogHeader><DialogTitle>发货申报 · {decl?.po_no}</DialogTitle></DialogHeader>
          {decl?.can_select_ww && <div className="space-y-1">
            <Label htmlFor="asn-ww-order">委外工单（选填）</Label>
            <select id="asn-ww-order" className="w-full rounded-md border p-2 text-sm" value={wwId} disabled={wwLoading||submitting||!!wwError}
              onChange={e=>setWwId(e.target.value)}>
              <option value="">{wwLoading?'正在读取工单…':'不关联工单'}</option>
              {wwOptions.map(w=><option key={w.id} value={w.id}>{w.ww_no} · {w.item_name} · 工单数量 {w.qty}</option>)}
            </select>
            {wwError?<div role="alert" className="text-xs text-red-600">{wwError} <button type="button" className="underline" onClick={()=>setWwRetry(v=>v+1)}>重试</button></div>
              :<p className="text-xs text-slate-500">{!wwLoading && !wwOptions.length?'此采购单行暂无有效委外工单，可按普通物料申报。':'仅显示当前采购单行对应的有效工单，发货数量仍按本次实际填写。'}</p>}
          </div>}
          <div className="space-y-3 text-sm">
            <div className="text-xs text-slate-500 bg-slate-50 rounded p-2">
              {decl?.material}{decl?.material_code && ` · ${decl.material_code}`}<br />
              订购 {decl?.qty_ordered} · 已收 {decl?.qty_received} · 已占用 {decl?.qty_intransit || 0} · 可申报 <b>{decl?.qty_remain}</b>
              <p className="mt-1 text-xs">提交预告即占用余量，取消后释放；实际入库时转为已收货，不重复扣减。</p>
              {tp > (decl?.qty_remain || 0) && <p className="text-red-600">本次申报超过可申报数量，请减少数量或刷新订单。</p>}
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1"><Label className="text-xs">本次发货数量(pcs)</Label>
                <Input value={totalPcs} onChange={e => setTotalPcs(e.target.value)} inputMode="decimal" /></div>
              <div className="space-y-1"><Label className="text-xs">箱数</Label>
                <Input value={boxes} onChange={e => setBoxes(e.target.value)} inputMode="numeric" /></div>
              <div className="space-y-1"><Label className="text-xs">每箱几包</Label>
                <Input value={ppb} onChange={e => setPpb(e.target.value)} inputMode="numeric" /></div>
              <div className="space-y-1"><Label className="text-xs">每包几pcs</Label>
                <Input value={ppp} onChange={e => setPpp(e.target.value)} inputMode="decimal" /></div>
            </div>
            {bx > 0 && pb > 0 && pp > 0 && (
              <div className={`text-xs rounded p-2 ${planOk ? 'bg-emerald-50 text-emerald-700' : 'bg-red-50 text-red-600'}`}>
                {planOk
                  ? <>整箱 {bx - 1} 箱 × {full} pcs + 尾箱 {lastBox} pcs = {tp} pcs ✓（共 {bx} 张外箱标签）</>
                  : full * bx < tp
                    ? `装不下：${bx}箱最多 ${full * bx} pcs < ${tp} pcs`
                    : `箱数偏多：${bx - 1} 箱就装得下 ${tp} pcs`}
              </div>
            )}
            <div className="space-y-1"><Label className="text-xs">出厂检验报告 <span className="text-red-500">*（必传，PDF/照片）</span></Label>
              <input type="file" accept=".pdf,image/*,.xlsx,.xls,.doc,.docx"
                onChange={e => setReportFile(e.target.files?.[0] || null)}
                className="w-full text-xs border rounded-md p-1.5 bg-slate-50" />
              {reportFile
                ? <div className="text-[11px] text-emerald-700">已选: {reportFile.name}</div>
                : <div className="text-[11px] text-red-500">未上传出厂检验报告无法提交申报</div>}
            </div>
            <div className="space-y-1"><Label className="text-xs">备注(选填)</Label>
              <Input value={remark} onChange={e => setRemark(e.target.value)} placeholder="批次号/D-C等" /></div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDecl(null)}>取消</Button>
            <Button onClick={submitDecl} disabled={!planOk || !reportFile || submitting || (!!decl?.can_select_ww && (wwLoading || !!wwError))} className="bg-indigo-600 hover:bg-indigo-700" style={{ backgroundColor: '#4f46e5', color: '#ffffff' }}>
              {submitting ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : null}提交申报
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 标记发货 */}
      {/* 返修回货申报 */}
      <Dialog open={!!reworkDecl} onOpenChange={o => !o && setReworkDecl(null)}>
        <DialogContent>
          <DialogHeader><DialogTitle>返修回货申报 · {reworkDecl?.return_no}</DialogTitle></DialogHeader>
          <div className="space-y-3 text-sm">
            <div className="text-xs text-slate-500 bg-amber-50 rounded p-2">
              {reworkDecl?.material}{reworkDecl?.zb_code && ` · ${reworkDecl.zb_code}`}<br />
              退回 {reworkDecl?.received_qty ?? reworkDecl?.declared_qty} · 已回货 {reworkDecl?.back_qty} · 欠回 <b>{reworkDecl?.owed_qty}</b>
              <div className="mt-1 text-amber-700">此单不挂采购单、不计货款,只把修好的料发回智子仓。</div>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1"><Label className="text-xs">本次回货数量(pcs)</Label>
                <Input value={totalPcs} onChange={e => setTotalPcs(e.target.value)} inputMode="decimal" /></div>
              <div className="space-y-1"><Label className="text-xs">箱数</Label>
                <Input value={boxes} onChange={e => setBoxes(e.target.value)} inputMode="numeric" /></div>
              <div className="space-y-1"><Label className="text-xs">每箱几包</Label>
                <Input value={ppb} onChange={e => setPpb(e.target.value)} inputMode="numeric" /></div>
              <div className="space-y-1"><Label className="text-xs">每包几pcs</Label>
                <Input value={ppp} onChange={e => setPpp(e.target.value)} inputMode="decimal" /></div>
            </div>
            {bx > 0 && pb > 0 && pp > 0 && (
              <div className={`text-xs rounded p-2 ${planOk ? 'bg-emerald-50 text-emerald-700' : 'bg-red-50 text-red-600'}`}>
                {planOk
                  ? <>整箱 {bx - 1} 箱 × {full} pcs + 尾箱 {lastBox} pcs = {tp} pcs ✓（共 {bx} 张外箱标签）</>
                  : full * bx < tp
                    ? `装不下：${bx}箱最多 ${full * bx} pcs < ${tp} pcs`
                    : `箱数偏多：${bx - 1} 箱就装得下 ${tp} pcs`}
              </div>
            )}
            <div className="space-y-1"><Label className="text-xs">返修后检验报告 <span className="text-red-500">*（必传，PDF/照片）</span></Label>
              <input type="file" accept=".pdf,image/*,.xlsx,.xls,.doc,.docx"
                onChange={e => setReportFile(e.target.files?.[0] || null)}
                className="w-full text-xs border rounded-md p-1.5 bg-slate-50" />
              {reportFile
                ? <div className="text-[11px] text-emerald-700">已选: {reportFile.name}</div>
                : <div className="text-[11px] text-red-500">未上传返修后检验报告无法提交申报</div>}
            </div>
            <div className="space-y-1"><Label className="text-xs">备注(选填)</Label>
              <Input value={remark} onChange={e => setRemark(e.target.value)} placeholder="返修方式/批次号等" /></div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setReworkDecl(null)}>取消</Button>
            <Button onClick={submitRework} disabled={!planOk || !reportFile || submitting} className="bg-amber-600 hover:bg-amber-700">
              {submitting ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : null}提交回货申报
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 退回申报 */}
      <Dialog open={!!retTarget} onOpenChange={o => !o && setRetTarget(null)}>
        <DialogContent>
          <DialogHeader><DialogTitle>退回申报 · {retTarget?.material}</DialogTitle></DialogHeader>
          <div className="space-y-3 text-sm">
            <p className="text-xs text-slate-500">出库单 {retTarget?.out_no} · 智子发出 {retTarget?.qty}{retTarget?.returned_qty ? ` · 已申报退回 ${retTarget.returned_qty}` : ''}。
              和发货申报一样先申报,智子接收后按不良品入库并从贵司结存扣除,不会进良品库。</p>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1"><Label className="text-xs">退回数量 *（最多 {retTarget ? retTarget.qty - (retTarget.returned_qty || 0) : 0}）</Label>
                <Input type="number" value={retForm.qty} onChange={e => setRetForm(f => ({ ...f, qty: e.target.value }))} /></div>
              <div className="space-y-1"><Label className="text-xs">箱数</Label>
                <Input type="number" value={retForm.boxes} onChange={e => setRetForm(f => ({ ...f, boxes: e.target.value }))} /></div>
              <div className="space-y-1"><Label className="text-xs">退回日期 *</Label>
                <Input type="date" value={retForm.date} onChange={e => setRetForm(f => ({ ...f, date: e.target.value }))} /></div>
              <div className="space-y-1"><Label className="text-xs">退回去向 *</Label>
                <select className="w-full h-9 border border-slate-300 rounded-md px-2 text-sm bg-white" value={retForm.to}
                  onChange={e => setRetForm(f => ({ ...f, to: e.target.value }))}>
                  <option value="智子">退给智子（进智子不良仓）</option>
                  <option value="原厂">直接退原厂（如磁芯厂）</option>
                </select></div>
              {retForm.to === '原厂' && <div className="space-y-1 col-span-2"><Label className="text-xs">原厂名称 *</Label>
                <Input placeholder="如:某某磁材股份有限公司" value={retForm.toName} onChange={e => setRetForm(f => ({ ...f, toName: e.target.value }))} /></div>}
            </div>
            <div className="space-y-1"><Label className="text-xs">不良现象 *</Label>
              <Input placeholder="如:感值不良、磁芯崩边、尺寸超差" value={retForm.reason} onChange={e => setRetForm(f => ({ ...f, reason: e.target.value }))} /></div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1"><Label className="text-xs">物流单号</Label>
                <Input value={retForm.tracking} onChange={e => setRetForm(f => ({ ...f, tracking: e.target.value }))} /></div>
              <div className="space-y-1"><Label className="text-xs">备注</Label>
                <Input value={retForm.note} onChange={e => setRetForm(f => ({ ...f, note: e.target.value }))} /></div>
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRetTarget(null)}>取消</Button>
            <Button onClick={submitReturn} disabled={retSubmitting} className="bg-red-600 hover:bg-red-700">{retSubmitting ? '提交中…' : '提交退回申报'}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>


    </div>
  )
}
