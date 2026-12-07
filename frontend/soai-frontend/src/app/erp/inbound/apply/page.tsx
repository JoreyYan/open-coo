'use client'

import { useWwApi } from '@/lib/ww-kitting'

import { batchNumberError } from '@/lib/batch-number'

import { useEffect, useMemo, useRef, useState } from 'react'
import { useRouter } from 'next/navigation'
import Link from 'next/link'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from '@/components/ui/dialog'
import { ScrollArea } from '@/components/ui/scroll-area'
import {
  ArrowLeft, Search, Loader2, AlertCircle, CheckCircle2, PackagePlus,
} from 'lucide-react'

interface PurchaseOrder {
  record_id: string
  line_key: string              // 采购单:物料行号。一张单多个物料时每个物料一行
  line_no?: number
  line_count?: number
  material_code?: string
  order_no: string
  status: string
  purchaser: string
  material_record_id: string
  material: string
  model_spec: string
  supplier_record_id: string
  supplier: string
  qty_total: number
  qty_shipped: number
  qty_remain: number
  unit: string
  unit_price: string
  currency: string
  deliver_date: number | null
  receive_addr: string
  receive_contact: string
  service_project: string
}

function todayMs() { const d = new Date(); d.setHours(0,0,0,0); return d.getTime() }
function fmtDate(ms: number | null) {
  if (!ms) return ''
  const d = new Date(ms)
  return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`
}

export default function NewInboundPage() {
  const router = useRouter()
  const { wwRequest } = useWwApi()
  const [canDirect, setCanDirect] = useState(false)
  const [directMode, setDirectMode] = useState(false)
  const [directReason, setDirectReason] = useState('')
  useEffect(() => {
    let active = true
    wwRequest('/api/erp/inbound/direct-capability').then(d => { if (active) setCanDirect(d.allowed === true) }).catch(() => { if (active) setCanDirect(false) })
    return () => { active = false }
  }, [wwRequest])

  const [orders, setOrders] = useState<PurchaseOrder[]>([])
  const [receivers, setReceivers] = useState<string[]>([])
  const [loadingMeta, setLoadingMeta] = useState(true)

  const [pickerOpen, setPickerOpen] = useState(false)
  const [pickerQuery, setPickerQuery] = useState('')
  const [selectedOrderId, setSelectedOrderId] = useState('')

  // 入库字段
  const [qty, setQty] = useState('')
  const [unitPrice, setUnitPrice] = useState('')
  const [receiveDateMs, setReceiveDateMs] = useState<number>(todayMs())
  const [receiverName, setReceiverName] = useState('')
  const [batchNumber, setBatchNumber] = useState('')
  const [batchRemark, setBatchRemark] = useState('')
  const [remark, setRemark] = useState('')

  // QC
  const [iqcFiles, setIqcFiles] = useState<File[]>([])
  const [shelfLocation, setShelfLocation] = useState('')
  // 从IQC入库:?from_iqc=<id> 自动填采购单/数量/IQC资料,只需补货架编码
  const [fromIqc, setFromIqc] = useState<string>('')
  const [iqcUrls, setIqcUrls] = useState<string[]>([])
  const [iqcInfo, setIqcInfo] = useState<string>('')
  // 从IQC入库:订单列表到了再按 采购单+物料编码 选中那一行(多物料单不能只按采购单选)
  const [iqcPick, setIqcPick] = useState<{ po: string; code: string } | null>(null)
  // 返修回货(原厂修好发回的、我们退出去的不良):不连采购单,采购已到货/应付都不动
  const [rework, setRework] = useState<{ return_no: string; asn_no: string; zb_code: string; material: string; supplier: string } | null>(null)
  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get('from_iqc')
    if (!id) return
    setFromIqc(id)
    fetch(`/api/erp/iqc/${id}/detail`).then(r => r.json()).then(d => {
      if (!d.success) return
      const insp = d.inspection
      if (insp.status !== '已完成' || Number(insp.accepted_qty || 0) <= Number(insp.inbounded_qty || 0)) {
        setSubmitError('该 IQC 尚未检验完成或已无可入库数量'); return
      }
      const ctx = insp.receiving_context
      if (ctx) {
        setReceivingContext(ctx)
        if (!insp.inbounded_qty) setBatchNumber(ctx.batch_number || '')
        setReceiveDateMs(ctx.receive_date_ms || todayMs())
        setReceiverName(ctx.receiver_name || '')
        setRemark(ctx.remark || '')
        setShelfLocation(ctx.shelf_location || '')
      }
      if (insp.asn_kind === '返修回货') {
        setRework({ return_no: insp.return_no || '', asn_no: insp.asn_no || '', zb_code: insp.material_code || '',
          material: insp.material || '', supplier: insp.supplier_name || '' })
      } else if (insp.po_record_id) setIqcPick({ po: insp.po_record_id, code: insp.material_code || '' })
      if (insp.accepted_qty != null) setQty(String(Math.max(insp.accepted_qty - (insp.inbounded_qty || 0), 0)))
      // 自动带入全部检验资料: 我方IQC附件 + 外观照片 + 供应商检验报告 + 系统检验报告(实时导出)
      const urls: string[] = [
        ...(insp.files || []).map((f: { file_url: string }) => f.file_url),
        ...(insp.photos || []).map((p: { url: string }) => p.url),
      ]
      if (insp.supplier_report_url) urls.push(insp.supplier_report_url)
      urls.push(`${window.location.origin}/api/erp/iqc/${id}/export`)
      setIqcUrls(urls)
      setBatchRemark(`${ctx?.batch_remark || ''} IQC:${insp.result || ''}${insp.issue_no ? ' ' + insp.issue_no : ''} ${insp.asn_no || ''}`.trim())
      setIqcInfo(`${insp.asn_no || insp.iqc_no || ''} · ${insp.material} · 判定[${insp.result}] 允收${insp.accepted_qty} 拒收${insp.rejected_qty ?? 0}`)
    }).catch(() => {})
  }, [])
  // 已完成IQC待入库列表(仓库侧入口)
  const [iqcDone, setIqcDone] = useState<{ id: string; asn_no: string; material: string; qty: number; accepted_qty: number | null; result: string | null; supplier_name: string }[]>([])
  useEffect(() => {
    if (new URLSearchParams(window.location.search).get('from_iqc')) return
    fetch('/api/erp/iqc/list?status=已完成').then(r => r.json())
      .then(d => {
        if (d.success) setIqcDone((d.items || []).filter(
          (x: { accepted_qty: number | null; qty: number }) => (x.accepted_qty ?? x.qty ?? 0) > 0))
      }).catch(() => {})
  }, [])
  const requestId = useRef('')
  const [receivingContext, setReceivingContext] = useState<Record<string, any> | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState('')
  const [submitted, setSubmitted] = useState<any | null>(null)

  useEffect(() => {
    let cancelled = false
    const load = async () => {
      setLoadingMeta(true)
      try {
        const [r, rr, nm] = await Promise.all([
          fetch('/api/erp/inbound/purchase-orders').then(r => r.json()),
          fetch('/api/erp/inbound/receivers').then(r => r.json()),
          fetch('/api/erp/user-names').then(r => r.json()).catch(() => ({})),
        ])
        if (cancelled) return
        if (r.success) setOrders(r.orders || [])
        if (rr.success) {
          setReceivers(rr.receivers || [])
          // 收货人默认=登录账户(邮箱→姓名映射,在收货人选项里才预选)
          try {
            const em = (JSON.parse(localStorage.getItem('auth_user') || '{}').email || '').toLowerCase()
            const myName = em ? (nm.names?.[em] || '') : ''
            if (myName && (rr.receivers || []).includes(myName)) setReceiverName(p => p || myName)
          } catch {}
        }
      } finally {
        if (!cancelled) setLoadingMeta(false)
      }
    }
    load()
    return () => { cancelled = true }
  }, [])

  const selectedOrder = useMemo(() => orders.find(o => o.line_key === selectedOrderId), [orders, selectedOrderId])
  useEffect(() => {
    if (!iqcPick || orders.length === 0) return
    const hit = orders.find(o => o.record_id === iqcPick.po && (!iqcPick.code || o.material_code === iqcPick.code))

    if (hit) setSelectedOrderId(hit.line_key)
    setIqcPick(null)
  }, [iqcPick, orders])

  // 选单后自动带出单价 + 默认入库剩余量
  // 依赖selectedOrder(而非Id): from_iqc先设Id、订单列表后到,等列表加载完这里才能补上单价
  useEffect(() => {
    if (selectedOrder) {
      setUnitPrice(receivingContext?.unit_price != null ? String(receivingContext.unit_price) : selectedOrder.unit_price || '')
      setQty(q => (fromIqc && q) ? q : String(selectedOrder.qty_remain))
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedOrder, receivingContext])

  const filteredOrders = useMemo(() => {
    const q = pickerQuery.trim().toLowerCase()
    if (!q) return orders
    return orders.filter(o =>
      o.order_no.toLowerCase().includes(q) ||
      o.material.toLowerCase().includes(q) ||
      o.supplier.toLowerCase().includes(q) ||
      o.model_spec.toLowerCase().includes(q)
    )
  }, [orders, pickerQuery])

  function validate(): string | null {
    if (!selectedOrder && !rework) return '请选择采购单'
    const numberError = batchNumberError(batchNumber)
    if (numberError) return numberError
    const q = parseFloat(qty)
    if (isNaN(q) || q <= 0) return '本次入库数量必须大于 0'
    return null
  }

  async function uploadIqcFiles(): Promise<string[]> {
    const urls: string[] = []
    for (const f of iqcFiles) {
      const fd = new FormData()
      fd.append('file', f)
      const d = await fetch('/api/erp/inbound/upload-iqc', { method: 'POST', body: fd }).then(r => r.json())
      if (!d.success) throw new Error(`IQC文件「${f.name}」上传失败: ${d.error}`)
      urls.push(d.url)
    }
    return urls
  }

  async function handleSubmit() {
    const err = validate()
    if (err) { setSubmitError(err); return }
    if (directMode && !fromIqc) {
      if (!canDirect || !directReason.trim()) { setSubmitError('请填写直接入库原因'); return }
      if (!window.confirm(`确认跳过 IQC，按采购单 ${selectedOrder?.order_no} 直接入库 ${qty}？`)) return
    }
    if (fromIqc && iqcFiles.length === 0 && iqcUrls.length === 0) { setSubmitError('所有入库必须上传IQC资料(检验报告/照片)'); return }
    setSubmitError(''); setSubmitting(true)
    try {
      const uploaded = await uploadIqcFiles()
      const allIqcUrls = [...iqcUrls, ...uploaded]
      if (rework) {
        const res = await fetch('/api/erp/inbound/rework', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            zb_code: rework.zb_code, material_name: rework.material,
            qty: parseFloat(qty) || 0, receive_date_ms: receiveDateMs, receiver_name: receiverName,
            batch_number: batchNumber.trim(), batch_remark: batchRemark, remark, iqc_files: allIqcUrls, shelf_location: shelfLocation,
            return_no: rework.return_no, asn_no: rework.asn_no,
            iqc_id: fromIqc, supplier: rework.supplier,
          }),
        })
        const d = await res.json()
        if (!res.ok || !d.success) { setSubmitError(d.error || '提交失败'); return }
        if (fromIqc && !d.iqc_marked) {
          try {
            await fetch(`/api/erp/iqc/${fromIqc}/mark-inbound`, {
              method: 'POST', headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ qty: parseFloat(qty) || 0 }),
            })
          } catch {}
        }
        setSubmitted(d)
        return
      }
      if (!requestId.current) requestId.current = crypto.randomUUID()
      const payload: any = {
        receipt_request_id: requestId.current,
        purchase_order_id: selectedOrder!.record_id,
        material_record_id: selectedOrder!.material_record_id,
        qty: parseFloat(qty) || 0,
        unit_price: parseFloat(unitPrice) || 0,
        receive_date_ms: receiveDateMs,
        receiver_name: receiverName,
        batch_number: batchNumber.trim(), batch_remark: batchRemark,
        remark,
        iqc_id: fromIqc,
        line_key: selectedOrder!.line_key,
        iqc_files: allIqcUrls,
        shelf_location: shelfLocation,
      }
      if (!fromIqc && directMode) {
        const d = await wwRequest('/api/erp/inbound/direct', { ...payload, direct_reason: directReason.trim() })
        setSubmitted(d)
        return
      }
      if (!fromIqc) {
        if (!requestId.current) requestId.current = crypto.randomUUID()
        const res = await fetch('/api/erp/inbound/to-iqc', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ ...payload, request_id: requestId.current }),
        })
        const d = await res.json()
        if (!res.ok || !d.success) { setSubmitError(d.error || '送检失败'); return }
        setSubmitted({ ...d, sent_to_iqc: true })
        return
      }
      const post = (extra: Record<string, unknown> = {}) =>
        fetch('/api/erp/inbound/submit', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ ...payload, ...extra }),
        })

      let res = await post()
      let d = await res.json()
      // 后端查到同单+同量+同日期的既有批次时返回 409 duplicate,要前端确认后带
      // allow_duplicate 重发。以前没接这一步,提示写着"请在确认后重试"却没有任何
      // 地方能确认,用户就卡死在这儿了。
      if (res.status === 409 && d?.duplicate) {
        if (!window.confirm(`${d.error}

确定要再入一条相同的吗？`)) {
          setSubmitError('已取消。若这批货确实已经入过库，就不用再提交了。')
          return
        }
        res = await post({ allow_duplicate: true })
        d = await res.json()
      }
      if (!res.ok || !d.success) {
        setSubmitError(d.error || '提交失败')
      } else {
        if (fromIqc && !d.iqc_marked) {
          try {
            await fetch(`/api/erp/iqc/${fromIqc}/mark-inbound`, {
              method: 'POST', headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ qty: parseFloat(qty) || 0 }),   // 本次入库数,后端累计,收满才闭环
            })
          } catch {}
        }
        setSubmitted(d)
      }
    } catch (e: any) {
      setSubmitError('网络错误：' + (e?.message || String(e)))
    } finally {
      setSubmitting(false)
    }
  }

  if (submitted?.sent_to_iqc) return (
    <div className="max-w-xl mx-auto p-8 space-y-4">
      <h1 className="text-xl font-bold text-emerald-700">已提交 IQC 来料检验</h1>
      <p>检验单：{submitted.inspection.iqc_no || submitted.inspection.id}</p>
      <p>当前为待检状态，尚未增加库存。检验完成后请从“IQC 入库”办理入库。</p>
      <Link href="/erp/iqc"><Button>查看 IQC 待检列表</Button></Link>
      <a href="/erp/inbound/apply" className="ml-4 underline">继续新建送检</a>
    </div>
  )
  if (submitted) {
    return (
      <div className="min-h-screen bg-slate-50 py-12 px-4">
        <div className="max-w-xl mx-auto">
          <Card className="border-none shadow-lg">
            <CardHeader>
              <div className="flex items-center gap-2 text-emerald-600">
                <CheckCircle2 className="h-6 w-6" />
                <CardTitle>入库成功</CardTitle>
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="bg-emerald-50 rounded-lg p-4">
                <div className="text-sm text-slate-600">库存编码</div>
                <div className="text-2xl font-bold font-mono text-emerald-700">{submitted.batch_code}</div>
                <div className="mt-2 text-sm text-slate-600">入库批号：<b className="font-mono">{batchNumber.trim()}</b></div>
              </div>
              <div className="text-sm text-slate-500 space-y-1">
                <div>📋 采购单：{submitted.order_no}</div>
                <div>📦 累计已到：{submitted.qty_shipped_total}</div>
                <div>🏷️ 到货状态：<b className={submitted.status_after === '全部到货' ? 'text-emerald-700' : 'text-orange-600'}>{submitted.status_after}</b></div>
                {submitted.qc_record_id && <div>🔍 已生成来料检验记录</div>}
                {submitted.pdf_warning && <div className="text-amber-700">⚠️ {submitted.pdf_warning}</div>}
              </div>
              <div className="flex gap-2 pt-2">
                <Button variant="outline" onClick={() => router.push('/erp/inbound/from-iqc')}>返回 IQC 入库</Button>
                <Button className="flex-1 bg-emerald-600 hover:bg-emerald-700" onClick={() => router.push('/erp/inbound')}>
                  查看入库记录
                </Button>
                <Button variant="outline" className="flex-1" onClick={() => router.push('/erp')}>返回 ERP</Button>
              </div>
            </CardContent>
          </Card>
        </div>
      </div>
    )
  }

  return (
    <div className="min-h-screen bg-slate-50 py-8 px-4">
      <div className="max-w-4xl mx-auto space-y-6">
        <div className="flex items-center gap-3">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" /> 返回 ERP</Button></Link>
          <div>
            <h1 className="text-2xl font-bold text-slate-900">{fromIqc ? '从 IQC 入库' : directMode ? '管理员直接入库' : '新建入库 · 送检'}</h1>
            <p className="text-sm text-slate-500">{fromIqc ? '检验完成 → 按允收数量入库' : directMode ? '关联采购单 → 填写入库信息和原因 → 直接增加库存' : '选择采购单 → 填写收货信息 → 提交 IQC 来料检验 → 检验完成后从 IQC 入库'}</p>
          </div>
        </div>

        <div className="text-xs bg-blue-50 text-blue-700 border border-blue-100 rounded-md px-3 py-2">
          🔎 仅显示 <b>采购目的 = 批量 / 研发样品</b> 且 <b>未全部到货</b> 的采购单（模具不进物料仓，不走此流程）
          <br />
          研发样品入库后计在库存，但<b>不计入物料规划的量产可用量</b>，在规划页单列「研发在库」。
        </div>

        {/* 已完成IQC待入库:仓库这边的从IQC入库入口 */}
        {!fromIqc && iqcDone.length > 0 && (
          <div className="bg-rose-50 border border-rose-200 rounded-md px-3 py-2 space-y-1">
            <div className="text-xs font-medium text-rose-700">🛡 有 {iqcDone.length} 张已完成IQC待入库(点击自动带入采购单/数量/检验资料):</div>
            {iqcDone.map(r => (
              /* 用原生a整页跳转:from_iqc参数在挂载时读取,Link同页导航不会重新触发 */
              <a key={r.id} href={`/erp/inbound/apply?from_iqc=${r.id}`}
                className="block text-xs text-rose-700 hover:underline">
                → {r.asn_no} · {r.material} ×{r.accepted_qty ?? r.qty} · [{r.result}] {r.supplier_name}
              </a>
            ))}
          </div>
        )}

        {!fromIqc && canDirect && (
          <Card className="border-amber-200 bg-amber-50">
            <CardContent className="pt-4 space-y-3">
              <label className="flex gap-2 items-center text-sm font-medium">
                <input type="checkbox" checked={directMode} disabled={submitting} onChange={e => setDirectMode(e.target.checked)} />
                管理员直接入库（必须关联采购单）
              </label>
              {directMode && <>
                <p className="text-sm text-amber-800">本次跳过 IQC，提交后直接增加库存，并记录操作人和原因。</p>
                <Label htmlFor="direct-reason">直接入库原因 *</Label>
                <Textarea id="direct-reason" maxLength={120} value={directReason} disabled={submitting} onChange={e => setDirectReason(e.target.value)} placeholder="请填写直接入库原因，最多120字" />
              </>}
            </CardContent>
          </Card>
        )}

        {/* 选采购单 */}
        <Card className="border-none shadow-md">
          <CardHeader className="pb-3">
            <div className="flex items-center justify-between">
              <div>
                <CardTitle className="text-base">{rework ? '返修回货（不连采购单）' : '采购单'}</CardTitle>
                <CardDescription className="text-xs">{rework ? '原厂把我们退回的不良修好发回来,已付过钱,不冲抵任何采购单' : '只显示「批量采购 + 未全部到货」的订单'}</CardDescription>
              </div>
              <Button size="sm" onClick={() => setPickerOpen(true)} disabled={loadingMeta || !!rework || !!fromIqc} variant={selectedOrder ? 'outline' : 'default'}>
                {loadingMeta ? <><Loader2 className="h-4 w-4 mr-1 animate-spin" />加载中</> : selectedOrder ? '重新选择' : '选择采购单'}
              </Button>
            </div>
          </CardHeader>
          <CardContent>
            {rework ? (
              <div className="rounded-md bg-amber-50 border border-amber-200 p-3 text-sm space-y-1">
                <div className="font-semibold text-amber-800">返修回货 · {rework.return_no} · {rework.asn_no}</div>
                <div className="text-slate-700">{rework.material} <span className="font-mono text-xs text-slate-500">{rework.zb_code}</span> · {rework.supplier}</div>
                <div className="text-xs text-amber-700">这批料建成 <b>ERP 自有批次</b>(RW-开头),不在飞书仓库表建记录:采购单已到货和供应商应付都不会动;实时库存、交付计划、出库选批次都能看到它。</div>
              </div>
            ) : !selectedOrder ? (
              <div className="text-center py-8 text-slate-400 text-sm">未选采购单</div>
            ) : (
              <div className="space-y-3">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="font-mono font-bold text-lg text-slate-800">{selectedOrder.order_no}</span>
                  {(selectedOrder.line_count ?? 1) > 1 && (
                    <Badge className="bg-violet-100 text-violet-700 hover:bg-violet-100">多物料单 · 第 {selectedOrder.line_no}/{selectedOrder.line_count} 个物料</Badge>
                  )}
                  <Badge className={selectedOrder.status === '部分到货' ? 'bg-orange-100 text-orange-700 hover:bg-orange-100' : 'bg-blue-100 text-blue-700 hover:bg-blue-100'}>
                    {selectedOrder.status}
                  </Badge>
                </div>
                <div className="grid grid-cols-3 gap-3 text-xs">
                  <div className="bg-slate-50 rounded p-2">
                    <div className="text-slate-400">供应商</div>
                    <div className="text-slate-800">{selectedOrder.supplier}</div>
                  </div>
                  <div className="bg-slate-50 rounded p-2">
                    <div className="text-slate-400">物料</div>
                    <div className="text-slate-800">{selectedOrder.material}</div>
                    {selectedOrder.model_spec && <div className="font-mono text-[10px] text-slate-500">{selectedOrder.model_spec}</div>}
                  </div>
                  <div className="bg-slate-50 rounded p-2">
                    <div className="text-slate-400">采购主体</div>
                    <div className="text-slate-800">{selectedOrder.purchaser}</div>
                  </div>
                </div>
                <div className="grid grid-cols-3 gap-3 text-xs">
                  <div className="bg-slate-100 rounded p-2">
                    <div className="text-slate-500">{(selectedOrder.line_count ?? 1) > 1 ? '本物料采购数' : '采购总数'}</div>
                    <div className="font-mono font-bold text-slate-800 text-base">{selectedOrder.qty_total} {selectedOrder.unit}</div>
                  </div>
                  <div className="bg-blue-50 rounded p-2">
                    <div className="text-blue-600">已入库</div>
                    <div className="font-mono font-bold text-blue-700 text-base">{selectedOrder.qty_shipped} {selectedOrder.unit}</div>
                  </div>
                  <div className="bg-emerald-50 rounded p-2">
                    <div className="text-emerald-600">剩余未到</div>
                    <div className="font-mono font-bold text-emerald-700 text-base">{selectedOrder.qty_remain} {selectedOrder.unit}</div>
                  </div>
                </div>
              </div>
            )}
          </CardContent>
        </Card>

        {/* 入库信息 */}
        {(selectedOrder || rework) && (
          <>
            <Card className="border-none shadow-md">
              <CardHeader className="pb-3"><CardTitle className="text-base">{fromIqc || directMode ? '本次入库信息' : '本次收货信息（待检）'}</CardTitle></CardHeader>
              <CardContent className="space-y-4">
                <div className="grid grid-cols-3 gap-4">
                  <div className="space-y-1.5">
                    <Label className="text-xs text-slate-500">{fromIqc || directMode ? '本次入库数量 *' : '本次送检数量 *'}</Label>
                    <Input type="number" step="1" min="0" value={qty} onChange={e => setQty(e.target.value)} className="text-right" />
                    <p className="text-[10px] text-slate-400">{selectedOrder ? `采购剩余 ${selectedOrder.qty_remain}；送检不会增加库存` : '返修回货:不计采购到货'}</p>
                  </div>
                  <div className="space-y-1.5">
                    <Label className="text-xs text-slate-500">入库单价 ({selectedOrder ? selectedOrder.currency : '返修回货不计价'})</Label>
                    <Input type="number" step="0.0001" value={unitPrice} onChange={e => setUnitPrice(e.target.value)} className="text-right" disabled={!!rework} />
                  </div>
                  <div className="space-y-1.5">
                    <Label className="text-xs text-slate-500">{fromIqc ? '入库日期' : '收货日期'}</Label>
                    <Input type="date" value={fmtDate(receiveDateMs)} onChange={e => {
                      if (e.target.value) setReceiveDateMs(new Date(e.target.value + 'T00:00:00').getTime())
                    }} />
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-4">
                  <div className="space-y-1.5">
                    <Label className="text-xs text-slate-500">收货人</Label>
                    <select
                      className="w-full h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm"
                      value={receiverName}
                      onChange={e => setReceiverName(e.target.value)}>
                      <option value="">-- 选择收货人 --</option>
                      {receivers.map(n => <option key={n} value={n}>{n}</option>)}
                    </select>
                  </div>
                  <div className="space-y-1.5">
                    <Label className="text-xs text-slate-500">货架编码(库位 区-层-位)</Label>
                    <Input value={shelfLocation} onChange={e => setShelfLocation(e.target.value.toUpperCase())}
                      placeholder="如 A-1-1,入库即分配库位" className="font-mono" />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="batch-number" className="text-xs text-slate-500">入库批号 *</Label>
                    <Input id="batch-number" value={batchNumber} maxLength={8} inputMode="numeric" pattern="[0-9]{8}" required onChange={e => setBatchNumber(e.target.value)} placeholder="YYMMDD＋01–99，如26091901" />
                    <p className="text-xs text-slate-400">共8位：年份2位＋月日4位＋流水号2位（01–99）。系统库存编码仍保留。</p>
                  </div>
                  <div className="space-y-1.5">
                    <Label className="text-xs text-slate-500">批次备注</Label>
                    <Input value={batchRemark} onChange={e => setBatchRemark(e.target.value)} placeholder="如：外箱潮湿 / 第二批到货" />
                  </div>
                </div>

                <div className="space-y-1.5">
                  <Label className="text-xs text-slate-500">备注</Label>
                  <Textarea rows={2} value={remark} onChange={e => setRemark(e.target.value)} />
                </div>

                {iqcInfo && (
                  <div className="p-2.5 rounded-md bg-rose-50 border border-rose-200 text-xs text-rose-700">
                    从IQC入库:{iqcInfo} · 检验资料已自动带入({iqcUrls.length}件),提交后ASN自动闭环
                  </div>
                )}
                {/* IQC资料:所有入库强制;从IQC入库已自动带入则不再必传 */}
                <div className={`space-y-1.5 border rounded-md p-3 ${iqcUrls.length > 0 ? 'border-emerald-200 bg-emerald-50/50' : 'border-amber-200 bg-amber-50/50'}`}>
                  <Label className={`text-xs font-semibold ${iqcUrls.length > 0 ? 'text-emerald-800' : 'text-amber-800'}`}>
                    {fromIqc ? 'IQC资料' : '随货资料（选填，检验结果由 IQC 填写）'}{iqcUrls.length > 0 ? `（已自动带入 ${iqcUrls.length} 件,可再补传）` : (fromIqc ? ' *（必传：检验报告/来料检验照片，可多选）' : '')}
                  </Label>
                  {iqcUrls.length > 0 && (
                    <div className="text-[11px] text-emerald-700 space-y-0.5">
                      {iqcUrls.map((u, i) => (
                        <a key={i} href={u} target="_blank" rel="noopener noreferrer" className="block truncate hover:underline">
                          ✓ {u.includes('/export') ? '系统检验报告(含统计,实时生成)' : decodeURIComponent(u.split('/').pop() || u)}
                        </a>
                      ))}
                    </div>
                  )}
                  <label className="inline-flex items-center gap-1.5 text-xs px-3 py-1.5 border rounded-md bg-white cursor-pointer hover:bg-slate-50 w-fit text-slate-600">
                    📎 {iqcUrls.length > 0 ? '补传文件' : '选择文件(可多选)'}
                    <input type="file" multiple accept="image/*,.pdf,.xlsx,.xls,.doc,.docx"
                      onChange={e => setIqcFiles(Array.from(e.target.files || []))}
                      className="hidden" />
                  </label>
                  {iqcFiles.length > 0
                    ? <div className="text-[11px] text-emerald-700">已选 {iqcFiles.length} 个文件: {iqcFiles.map(f => f.name).join('、')}</div>
                    : iqcUrls.length === 0 && <div className="text-[11px] text-red-500">{fromIqc ? '未上传IQC资料将无法提交入库' : '可上传供应商报告或收货照片'}</div>}
                </div>
              </CardContent>
            </Card>

          </>
        )}

        {submitError && (
          <div className="flex items-center gap-2 p-3 bg-red-50 border border-red-200 rounded-md text-red-700 text-sm">
            <AlertCircle className="h-4 w-4 shrink-0" /> {submitError}
          </div>
        )}

        <div className="flex justify-end gap-2 pb-12">
          <Button variant="outline" onClick={() => router.push('/erp')}>取消</Button>
          <Button onClick={handleSubmit} disabled={submitting || !(selectedOrder || rework)} className="min-w-36 bg-emerald-600 hover:bg-emerald-700">
            {submitting
              ? <><Loader2 className="h-4 w-4 mr-2 animate-spin" />提交中...</>
              : <><PackagePlus className="h-4 w-4 mr-2" />{fromIqc ? '提交入库' : directMode ? '管理员直接入库' : '提交 IQC 来料检验'}</>}
          </Button>
        </div>
      </div>

      {/* 采购单选择弹窗 */}
      <Dialog open={pickerOpen} onOpenChange={setPickerOpen}>
        <DialogContent className="max-w-3xl max-h-[85vh] flex flex-col">
          <DialogHeader><DialogTitle>选择采购单</DialogTitle></DialogHeader>
          <div className="relative">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
            <Input placeholder="搜索订单号 / 物料 / 供应商 / 型号"
              value={pickerQuery} onChange={e => setPickerQuery(e.target.value)} className="pl-9" />
          </div>
          <ScrollArea className="flex-1 min-h-0 max-h-[60vh] border rounded-md">
            {filteredOrders.length === 0 ? (
              <div className="text-center py-10 text-slate-400 text-sm">{orders.length === 0 ? '没有未到货的采购单' : '无匹配结果'}</div>
            ) : (
              <div className="divide-y">
                {filteredOrders.map(o => (
                  <label key={o.line_key}
                    className={`flex items-start gap-3 p-3 cursor-pointer hover:bg-slate-50 ${selectedOrderId === o.line_key ? 'bg-emerald-50/50' : ''}`}
                    onClick={() => { setSelectedOrderId(o.line_key); setPickerOpen(false) }}>
                    <input type="radio" readOnly checked={selectedOrderId === o.line_key} className="mt-1" />
                    <div className="flex-1 min-w-0">
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="font-mono font-medium text-slate-800">{o.order_no}</span>
                        {(o.line_count ?? 1) > 1 && (
                          <span className="text-[10px] px-1.5 py-0.5 rounded bg-violet-100 text-violet-700">物料 {o.line_no}/{o.line_count}</span>
                        )}
                        <Badge className={o.status === '部分到货' ? 'bg-orange-100 text-orange-700 hover:bg-orange-100 text-[10px]' : 'bg-blue-100 text-blue-700 hover:bg-blue-100 text-[10px]'}>
                          {o.status}
                        </Badge>
                        <span className="ml-auto text-xs text-slate-500">
                          剩余 <b className="font-mono text-emerald-700">{o.qty_remain}</b> / {o.qty_total}
                        </span>
                      </div>
                      <div className="text-xs text-slate-500 mt-1 space-x-3">
                        <span>物料：{o.material}</span>
                        <span>· 供应商：{o.supplier}</span>
                        {o.model_spec && <span>· {o.model_spec}</span>}
                      </div>
                    </div>
                  </label>
                ))}
              </div>
            )}
          </ScrollArea>
          <DialogFooter>
            <Button variant="outline" onClick={() => setPickerOpen(false)}>取消</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
