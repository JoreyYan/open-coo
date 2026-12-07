'use client'

import { KittingData, useWwApi } from '@/lib/ww-kitting'
import { outboundBatchNumberError } from '@/lib/batch-number'

import { useEffect, useMemo, useState } from 'react'
import { useRouter } from 'next/navigation'
import Link from 'next/link'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from '@/components/ui/dialog'
import { Checkbox } from '@/components/ui/checkbox'
import { ScrollArea } from '@/components/ui/scroll-area'
import {
  ArrowLeft, Plus, Trash2, Loader2, Search, Package, PackageCheck, AlertCircle,
} from 'lucide-react'

// 报废:自检超标(超出对供应商约定的额外指标)等自担损失的处置出库,计入损耗统计
const PURPOSES = ['生产', '打样', '验证', '实验', '借出', '返工', '报废', '其他', '出货']

interface Customer {
  record_id: string
  name: string
  full_name: string
  contact: string
}

interface Supplier {
  record_id: string
  name: string
  full_name: string
  contact: string
  phone: string
  email: string
  category: string
  business: string
}

interface Batch {
  batch_record_id: string
  batch_code: string
  batch_number?: string
  material_record_id: string
  material_name: string
  material_no: string
  manufacturer_spec: string
  factory_material_no: string
  service_project: string
  service_project_record_id: string
  in_stock: number
  supplier: string
  remark: string
}

interface ItemRow extends Batch {
  qty: string
  entered_batch_number: string
}

function todayMs() {
  const d = new Date()
  d.setHours(0, 0, 0, 0)
  return d.getTime()
}

function fmtDate(ms: number) {
  const d = new Date(ms)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

export default function OutboundApplyPage() {
  const { wwRequest, authenticatedFetch } = useWwApi()
  const router = useRouter()

  // 抬头字段
  const [dateMs, setDateMs] = useState<number>(todayMs())
  const [purpose, setPurpose] = useState<string>('生产')
  const [customerRid, setCustomerRid] = useState('')
  const [supplierRid, setSupplierRid] = useState('')
  const [receiver, setReceiver] = useState('')
  const [trackingNo, setTrackingNo] = useState('')
  const [relatedOrder, setRelatedOrder] = useState('')
  const [remark, setRemark] = useState('')

  // 候选数据
  const [customers, setCustomers] = useState<Customer[]>([])
  const [suppliers, setSuppliers] = useState<Supplier[]>([])
  const [batches, setBatches] = useState<Batch[]>([])
  const [loadingMeta, setLoadingMeta] = useState(true)

  // 明细行
  const [items, setItems] = useState<ItemRow[]>([])

  // 物料多选弹窗
  const [pickerOpen, setPickerOpen] = useState(false)
  const [pickerQuery, setPickerQuery] = useState('')
  const [pickerSelected, setPickerSelected] = useState<Set<string>>(new Set())

  // 供应商 / 客户 搜索弹窗
  const [partyPickerOpen, setPartyPickerOpen] = useState(false)
  const [partyQuery, setPartyQuery] = useState('')

  // 提交
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState('')
  const [submitted, setSubmitted] = useState<{ order_no: string; detail_errors: any[] } | null>(null)

  const [wwId, setWwId] = useState('')
  const [ww, setWw] = useState<KittingData | null>(null)
  const [wwError, setWwError] = useState('')
  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get('ww_order_id') || ''
    setWwId(id)
    if (!id) return
    let active = true
    wwRequest(`/api/erp/ww/kitting/${encodeURIComponent(id)}`).then(d => {
      if (active) { setWw(d); setRelatedOrder(d.order.ww_no); setPurpose('生产') }
    }).catch(e => { if(active)setWwError(e.message) })
    return () => { active = false }
  }, [wwRequest])
  useEffect(() => {
    if (!ww) return
    const supplier = suppliers.find(s => s.name === ww.order.supplier_name || s.full_name === ww.order.supplier_name)
    if (supplier) setSupplierRid(supplier.record_id)
  }, [ww, suppliers])

  const isShipping = purpose === '出货'

  // 初次加载：同时拉三张表
  useEffect(() => {
    let cancelled = false
    const load = async () => {
      setLoadingMeta(true)
      try {
        const [c, s, b] = await Promise.all([
          fetch('/api/erp/outbound/customers').then(r => r.json()),
          fetch('/api/erp/outbound/suppliers').then(r => r.json()),
          fetch('/api/erp/outbound/warehouse-batches?only_available=1').then(r => r.json()),
        ])
        if (cancelled) return
        if (c.success) setCustomers(c.customers || [])
        if (s.success) setSuppliers(s.suppliers || [])
        if (b.success) setBatches(b.batches || [])
      } catch (e) {
        // ignore, UI 会显示空
      } finally {
        if (!cancelled) setLoadingMeta(false)
      }
    }
    load()
    return () => { cancelled = true }
  }, [])

  // 选择客户/供应商后，自动带出 收货人/对接人（用户仍可改）
  useEffect(() => {
    if (isShipping && customerRid) {
      const c = customers.find(x => x.record_id === customerRid)
      if (c && c.contact) setReceiver(c.contact)
    }
  }, [customerRid, isShipping, customers])

  useEffect(() => {
    if (!isShipping && supplierRid) {
      const s = suppliers.find(x => x.record_id === supplierRid)
      if (s && s.contact) setReceiver(s.contact)
    }
  }, [supplierRid, isShipping, suppliers])

  // 用途切换时清空对方的选择
  useEffect(() => {
    if (isShipping) {
      setSupplierRid('')
    } else {
      setCustomerRid('')
    }
  }, [isShipping])

  // 按用途分类过滤供应商：生产 → 变压器加工；其他 → 全部
  const filteredSuppliers = useMemo(() => {
    if (wwId) return suppliers.filter(s => s.name === ww?.order.supplier_name || s.full_name === ww?.order.supplier_name)
    if (purpose === '生产') {
      return suppliers.filter(s => s.category === '变压器加工')
    }
    return suppliers
  }, [purpose, suppliers, wwId, ww])

  // 用途/供应商列表变化时，若当前选中的供应商不在过滤结果里，清空选择
  useEffect(() => {
    if (!supplierRid) return
    if (!filteredSuppliers.some(s => s.record_id === supplierRid)) {
      setSupplierRid('')
      setReceiver('')
    }
  }, [filteredSuppliers, supplierRid])

  // 弹窗搜索过滤
  const filteredBatches = useMemo(() => {
    const q = pickerQuery.trim().toLowerCase()
    const available = wwId ? batches.filter(b => ww?.progress.some(p => p.material_record_id === b.material_record_id && (p.remaining_qty || 0) > 0)) : batches
    if (!q) return available
    return available.filter(b =>
      b.batch_code.toLowerCase().includes(q) || (b.batch_number || '').toLowerCase().includes(q) ||
      b.material_name.toLowerCase().includes(q) ||
      b.material_no.toLowerCase().includes(q) ||
      b.manufacturer_spec.toLowerCase().includes(q) ||
      b.service_project.toLowerCase().includes(q)
    )
  }, [batches, pickerQuery, wwId, ww])

  // 已添加的批次 id 集合（避免重复添加）
  const addedBatchIds = useMemo(() => new Set(items.map(it => it.batch_record_id)), [items])

  // 打开弹窗时：把已添加的预勾选上
  function openPicker() {
    setPickerSelected(new Set(addedBatchIds))
    setPickerQuery('')
    setPickerOpen(true)
  }

  function togglePick(batchId: string) {
    const next = new Set(pickerSelected)
    if (next.has(batchId)) next.delete(batchId)
    else next.add(batchId)
    setPickerSelected(next)
  }

  function confirmPick() {
    // 已有的保留（保留用户填的 qty），新加的填空 qty
    const existing = new Map(items.map(it => [it.batch_record_id, it]))
    const next: ItemRow[] = []
    pickerSelected.forEach(id => {
      const prev = existing.get(id)
      if (prev) {
        next.push(prev)
      } else {
        const b = batches.find(x => x.batch_record_id === id)
        if (b) next.push({ ...b, qty: '', entered_batch_number: b.batch_number || '' })
      }
    })
    setItems(next)
    setPickerOpen(false)
  }

  function removeItem(batchId: string) {
    setItems(items.filter(it => it.batch_record_id !== batchId))
  }

  function updateItemQty(batchId: string, qty: string) {
    setItems(items.map(it => it.batch_record_id === batchId ? { ...it, qty } : it))
  }

  // 校验
  function validate(): string | null {
    if (wwId && (!ww || wwError)) return wwError || '正在加载工单配料计划，请稍候'
    if (ww) {
      const totals: Record<string, number> = {}
      for (const it of items) totals[it.material_record_id] = (totals[it.material_record_id] || 0) + (Number(it.qty) || 0)
      if (items.some(it => !ww.progress.some(p => p.material_record_id === it.material_record_id))) return '物料不在工单配料计划中'
      if (ww.progress.some(p => (totals[p.material_record_id] || 0) > (p.remaining_qty || 0) + 0.000001)) return '出库数量超过工单剩余应发数量'
    }
    if (!purpose) return '请选择用途分类'
    if (isShipping && !customerRid) return '出货必须选择客户'
    // 报废没有真实收货方,供应商选填(选了可追责到来料厂商)
    if (!isShipping && purpose !== '报废' && !supplierRid) return '请选择供应商'
    if (!receiver.trim()) return '请填写收货人/对接人'
    if (items.length === 0) return '请至少添加一条出库明细'
    for (const it of items) {
      if ((!isShipping || it.material_no.toUpperCase().startsWith('ZB') || it.batch_number) && !it.entered_batch_number.trim()) return '请填写每条原材料明细的入库批号'
      if (it.batch_number && it.entered_batch_number.trim() !== it.batch_number) return '批号与所选库存不一致'
      const numberError = outboundBatchNumberError(it.entered_batch_number, it.batch_number, !isShipping || it.material_no.toUpperCase().startsWith('ZB') || !!it.batch_number)
      if (numberError) return numberError
      const q = parseFloat(it.qty)
      if (isNaN(q) || q <= 0) {
        return `「${it.material_name || it.batch_code}」 出库数量必须大于 0`
      }
      if (q > it.in_stock) {
        return `「${it.material_name || it.batch_code}」 出库数量(${q}) 超过在库数量(${it.in_stock})`
      }
    }
    return null
  }

  async function handleSubmit() {
    const err = validate()
    if (err) {
      setSubmitError(err)
      return
    }
    setSubmitError('')
    setSubmitting(true)
    try {
      const customerName = isShipping
        ? (customers.find(c => c.record_id === customerRid)?.name || '')
        : ''
      const supplierName = !isShipping
        ? (suppliers.find(s => s.record_id === supplierRid)?.name || '')
        : ''
      const payload = {
        date_ms: dateMs,
        purpose,
        customer_record_id: isShipping ? customerRid : null,
        supplier_record_id: isShipping ? null : supplierRid,
        customer_name: customerName,
        supplier_name: supplierName,
        receiver,
        tracking_no: trackingNo,
        related_order: relatedOrder,
        ww_order_id: wwId || undefined,
        ww_plan_revision: ww?.revision,
        remark,
        items: items.map(it => ({
          batch_record_id: it.batch_record_id,
          material_record_id: it.material_record_id,
          service_project_record_id: it.service_project_record_id,
          material_no: it.material_no,
          manufacturer_spec: it.manufacturer_spec,
          factory_material_no: it.factory_material_no,
          // PDF 渲染需要的显示字段
          material_name_text: it.material_name,
          batch_code: it.batch_code,
          batch_number: it.entered_batch_number.trim(),
          service_project_text: it.service_project,
          qty: parseFloat(it.qty) || 0,
        })),
      }
      const res = await authenticatedFetch('/api/erp/outbound/submit', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      })
      const data = await res.json()
      if (!res.ok || !data.success) {
        setSubmitError([data.error || '提交失败', ...(data.preflight_errors || []).map((e: { index: number; error: string }) => `第 ${e.index + 1} 行：${e.error}`)].join('；'))
      } else {
        setSubmitted({ order_no: data.order_no, detail_errors: [...(data.detail_errors || []), ...(data.stock_warnings || []).map((w: {msg: string}) => ({error:w.msg}))] })
      }
    } catch (e: any) {
      setSubmitError('网络请求失败：' + (e?.message || String(e)))
    } finally {
      setSubmitting(false)
    }
  }

  // 提交成功页
  if (submitted) {
    return (
      <div className="min-h-screen bg-slate-50 py-12 px-4">
        <div className="max-w-xl mx-auto">
          <Card className="border-none shadow-lg">
            <CardHeader>
              <div className="flex items-center gap-2 text-green-600">
                <PackageCheck className="h-6 w-6" />
                <CardTitle>出库申请已提交</CardTitle>
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="bg-green-50 rounded-lg p-4">
                <div className="text-sm text-slate-600">出库单号</div>
                <div className="text-2xl font-bold font-mono text-green-700">{submitted.order_no}</div>
              </div>
              {submitted.detail_errors.length > 0 && (
                <div className="bg-amber-50 border border-amber-200 rounded-lg p-3 text-sm">
                  <div className="font-medium text-amber-700 mb-1">
                    ⚠️ 有 {submitted.detail_errors.length} 项出库异常，请核对记录，勿重复提交
                  </div>
                  <pre className="text-xs text-amber-800 whitespace-pre-wrap">
                    {JSON.stringify(submitted.detail_errors, null, 2)}
                  </pre>
                </div>
              )}
              <div className="flex gap-2 pt-2">
                <Button
                  variant="outline"
                  className="flex-1"
                  onClick={() => {
                    if (wwId) { router.push('/erp/procurement/ww-orders'); return }
                    setSubmitted(null)
                    setItems([])
                    setRemark('')
                    setTrackingNo('')
                    setRelatedOrder('')
                  }}
                >
                  {wwId ? '返回工单核对 / 确认' : '再来一单'}
                </Button>
                <Button
                  className="flex-1 bg-rose-600 hover:bg-rose-700"
                  onClick={() => router.push('/erp/outbound')}
                >
                  查看出库记录
                </Button>
                <Button
                  variant="outline"
                  className="flex-1"
                  onClick={() => router.push('/erp')}
                >
                  返回 ERP
                </Button>
              </div>
            </CardContent>
          </Card>
        </div>
      </div>
    )
  }

  return (
    <div className="min-h-screen bg-slate-50 py-8 px-4">
      <div className="max-w-6xl mx-auto space-y-6">
        {/* 顶部 */}
        <div className="flex items-center gap-3">
          <Link href="/erp">
            <Button variant="ghost" size="sm" className="gap-1">
              <ArrowLeft className="h-4 w-4" /> 返回 ERP
            </Button>
          </Link>
          <div>
            <h1 className="text-2xl font-bold text-slate-900">出库申请</h1>
            <p className="text-sm text-slate-500">填写抬头 + 选择仓库批次 → 一键生成出库单</p>
          </div>
        </div>

        {/* 基本信息 */}
        {wwId && <div className="rounded-lg border border-blue-200 bg-blue-50 p-4 text-sm">
          <div className="font-medium">委外工单配料出库：{ww?.order.ww_no || '加载中…'}</div>
          {wwError && <p role="alert" className="text-red-600">{wwError}</p>}
          {ww?.progress.map(p => <div key={p.material_record_id}>{p.name} · 应发 {p.qty} · 已发 {p.issued_qty} · 待发 {p.remaining_qty}</div>)}
          <Link href="/erp/procurement/ww-orders" className="text-blue-700 underline">返回委外工单列表</Link>
        </div>}
        <Card className="border-none shadow-md">
          <CardHeader className="pb-3">
            <CardTitle className="text-base">基本信息</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid grid-cols-2 gap-4">
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">出库日期</Label>
                <Input
                  type="date"
                  value={fmtDate(dateMs)}
                  onChange={e => {
                    const v = e.target.value
                    if (v) setDateMs(new Date(v + 'T00:00:00').getTime())
                  }}
                />
              </div>
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">用途分类 <span className="text-red-500">*</span></Label>
                <select
                  className="w-full h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm focus:outline-none focus:ring-1 focus:ring-ring"
                  value={purpose} disabled={!!wwId}
                  onChange={e => setPurpose(e.target.value)}
                >
                  {PURPOSES.map(p => <option key={p} value={p}>{p}</option>)}
                </select>
              </div>
            </div>

            {/* 客户 OR 供应商：可搜索 */}
            {isShipping ? (
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">
                  客户 <span className="text-red-500">*</span>
                  <span className="ml-2 text-slate-400">（出货必填）</span>
                </Label>
                <Button
                  type="button"
                  variant="outline"
                  className="w-full justify-between font-normal"
                  disabled={loadingMeta}
                  onClick={() => { setPartyQuery(''); setPartyPickerOpen(true) }}
                >
                  <span className={customerRid ? 'text-slate-900' : 'text-slate-400'}>
                    {loadingMeta
                      ? '加载中...'
                      : customerRid
                        ? (customers.find(c => c.record_id === customerRid)?.name || '已选')
                        : '点击搜索 / 选择客户'}
                  </span>
                  <Search className="h-4 w-4 opacity-60" />
                </Button>
              </div>
            ) : (
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">
                  供应商 {purpose !== '报废' && <span className="text-red-500">*</span>}
                  {purpose === '生产' && (
                    <span className="ml-2 text-blue-600">（已过滤：变压器加工）</span>
                  )}
                  {purpose === '报废' && (
                    <span className="ml-2 text-amber-600">（选填：报废无收货方，选来料厂商便于统计追责）</span>
                  )}
                </Label>
                <Button
                  type="button"
                  variant="outline"
                  className="w-full justify-between font-normal"
                  disabled={loadingMeta || filteredSuppliers.length === 0}
                  onClick={() => { setPartyQuery(''); setPartyPickerOpen(true) }}
                >
                  <span className={supplierRid ? 'text-slate-900' : 'text-slate-400'}>
                    {loadingMeta
                      ? '加载中...'
                      : filteredSuppliers.length === 0
                        ? (purpose === '生产' ? '无变压器加工类供应商' : '暂无供应商')
                        : supplierRid
                          ? (() => {
                              const s = filteredSuppliers.find(x => x.record_id === supplierRid)
                              return s ? `${s.name}${s.contact ? `（${s.contact}）` : ''}` : '已选'
                            })()
                          : `点击搜索 / 选择供应商（共 ${filteredSuppliers.length} 家）`}
                  </span>
                  <Search className="h-4 w-4 opacity-60" />
                </Button>
                {purpose === '生产' && !wwId && filteredSuppliers.length > 0 && (
                  <p className="text-[10px] text-slate-400">
                    已过滤至 {filteredSuppliers.length} 家变压器加工供应商
                  </p>
                )}
              </div>
            )}

            <div className="grid grid-cols-2 gap-4">
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">
                  收货人 / 对接人 <span className="text-red-500">*</span>
                  <span className="ml-2 text-slate-400">（可手动修改）</span>
                </Label>
                <Input
                  placeholder={isShipping ? '选客户后自动带出' : '选供应商后自动带出'}
                  value={receiver}
                  onChange={e => setReceiver(e.target.value)}
                />
              </div>
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">物流单号</Label>
                <Input
                  placeholder="选填"
                  value={trackingNo}
                  onChange={e => setTrackingNo(e.target.value)}
                />
              </div>
            </div>

            <div className="grid grid-cols-2 gap-4">
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">关联订单</Label>
                <Input
                  placeholder="选填"
                  value={relatedOrder} readOnly={!!wwId}
                  onChange={e => setRelatedOrder(e.target.value)}
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <Label className="text-xs text-slate-500">备注</Label>
              <Textarea
                placeholder="选填"
                rows={2}
                value={remark}
                onChange={e => setRemark(e.target.value)}
              />
            </div>
          </CardContent>
        </Card>

        {/* 出库明细 */}
        <Card className="border-none shadow-md">
          <CardHeader className="pb-3">
            <div className="flex items-center justify-between">
              <div>
                <CardTitle className="text-base">出库明细</CardTitle>
                <CardDescription className="text-xs">从仓库批次中选择要出库的物料</CardDescription>
              </div>
              <Button size="sm" onClick={openPicker} className="gap-1" disabled={loadingMeta}>
                <Plus className="h-4 w-4" /> 添加物料
              </Button>
            </div>
          </CardHeader>
          <CardContent>
            {items.length === 0 ? (
              <div className="text-center py-10 text-slate-400 text-sm">
                <Package className="h-8 w-8 mx-auto mb-2 opacity-40" />
                尚未添加物料，点击右上角「添加物料」开始
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b text-slate-500">
                      <th className="text-left py-2 px-2 font-medium whitespace-nowrap">物料 / 批次</th>
                      <th className="text-left py-2 px-2 font-medium whitespace-nowrap">物料编号</th>
                      <th className="text-left py-2 px-2 font-medium whitespace-nowrap">厂家型号规格</th>
                      <th className="text-left py-2 px-2 font-medium whitespace-nowrap">代工厂流转料号</th>
                      <th className="text-left py-2 px-2 font-medium whitespace-nowrap">服务项目</th>
                      <th className="text-right py-2 px-2 font-medium whitespace-nowrap">在库</th>
                      <th className="text-right py-2 px-2 font-medium w-28 whitespace-nowrap">出库数量 *</th>
                      <th className="w-10" />
                    </tr>
                  </thead>
                  <tbody>
                    {items.map(it => (
                      <tr key={it.batch_record_id} className="border-b last:border-0 hover:bg-slate-50/50">
                        <td className="py-2.5 px-2">
                          <div className="font-medium text-slate-800">{it.material_name || '—'}</div>
                          <div className="text-[11px] text-slate-400 font-mono">{it.batch_code}</div>
                          <label className="mt-2 block text-xs text-slate-500">入库批号{(!isShipping || it.material_no.toUpperCase().startsWith('ZB')) ? ' *' : ''}
                            <Input aria-label={`入库批号 ${it.batch_code}`} className="mt-1 min-w-40" value={it.entered_batch_number} maxLength={it.batch_number ? 100 : 8} inputMode={it.batch_number ? 'text' : 'numeric'} pattern={it.batch_number ? undefined : '[0-9]{8}'} readOnly={!!it.batch_number}
                              onChange={e => setItems(items.map(x => x.batch_record_id === it.batch_record_id ? { ...x, entered_batch_number: e.target.value } : x))}
                              placeholder="YYMMDD＋01–99" />
                          </label>
                        </td>
                        <td className="py-2.5 px-2 text-slate-600 text-xs font-mono">{it.material_no || '—'}</td>
                        <td className="py-2.5 px-2 text-slate-600 text-xs font-mono">{it.manufacturer_spec || '—'}</td>
                        <td className="py-2.5 px-2 text-slate-600 text-xs font-mono">{it.factory_material_no || '—'}</td>
                        <td className="py-2.5 px-2 text-slate-600 text-xs">{it.service_project || '—'}</td>
                        <td className="py-2.5 px-2 text-right text-slate-500 font-mono">{it.in_stock}</td>
                        <td className="py-2.5 px-2">
                          <Input
                            type="number"
                            step="1"
                            min="0"
                            max={it.in_stock}
                            value={it.qty}
                            onChange={e => updateItemQty(it.batch_record_id, e.target.value)}
                            className="h-8 text-right"
                          />
                        </td>
                        <td className="py-2.5 text-right">
                          <Button
                            variant="ghost"
                            size="sm"
                            onClick={() => removeItem(it.batch_record_id)}
                            className="text-slate-400 hover:text-red-500 h-8 w-8 p-0"
                          >
                            <Trash2 className="h-4 w-4" />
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

        {/* 错误 + 提交 */}
        {submitError && (
          <div className="flex items-center gap-2 p-3 bg-red-50 border border-red-200 rounded-md text-red-700 text-sm">
            <AlertCircle className="h-4 w-4 shrink-0" />
            {submitError}
          </div>
        )}

        <div className="flex justify-end gap-2 pb-12">
          <Button variant="outline" onClick={() => router.push('/erp')}>取消</Button>
          <Button
            onClick={handleSubmit}
            disabled={submitting || loadingMeta || items.length === 0}
            className="min-w-32"
          >
            {submitting ? (
              <><Loader2 className="h-4 w-4 mr-2 animate-spin" /> 提交中...</>
            ) : (
              <><PackageCheck className="h-4 w-4 mr-2" /> 提交出库申请</>
            )}
          </Button>
        </div>
      </div>

      {/* 供应商 / 客户 搜索弹窗 */}
      <Dialog open={partyPickerOpen} onOpenChange={setPartyPickerOpen}>
        <DialogContent className="max-w-xl max-h-[80vh] flex flex-col">
          <DialogHeader>
            <DialogTitle>{isShipping ? '选择客户' : '选择供应商'}</DialogTitle>
          </DialogHeader>
          <div className="relative">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
            <Input
              autoFocus
              placeholder={isShipping ? '搜索客户名 / 联系人' : '搜索供应商名 / 联系人 / 类别 / 业务'}
              value={partyQuery}
              onChange={e => setPartyQuery(e.target.value)}
              className="pl-9"
            />
          </div>
          <ScrollArea className="flex-1 border rounded-md min-h-[200px]">
            {(() => {
              const q = partyQuery.trim().toLowerCase()
              const list = isShipping ? customers : filteredSuppliers
              const filtered = q
                ? list.filter((x: any) =>
                    (x.name || '').toLowerCase().includes(q) ||
                    (x.full_name || '').toLowerCase().includes(q) ||
                    (x.contact || '').toLowerCase().includes(q) ||
                    (x.category || '').toLowerCase().includes(q) ||
                    (x.business || '').toLowerCase().includes(q)
                  )
                : list
              if (filtered.length === 0) {
                return (
                  <div className="text-center py-10 text-slate-400 text-sm">
                    {list.length === 0 ? '暂无可选项' : '无匹配结果'}
                  </div>
                )
              }
              return (
                <div className="divide-y">
                  {filtered.map((x: any) => (
                    <button
                      key={x.record_id}
                      type="button"
                      onClick={() => {
                        if (isShipping) {
                          setCustomerRid(x.record_id)
                          if (x.contact) setReceiver(x.contact)
                        } else {
                          setSupplierRid(x.record_id)
                          if (x.contact) setReceiver(x.contact)
                        }
                        setPartyPickerOpen(false)
                      }}
                      className="w-full text-left p-3 hover:bg-blue-50 transition-colors"
                    >
                      <div className="font-medium text-slate-800">{x.name}</div>
                      <div className="text-xs text-slate-500 mt-1 space-x-2">
                        {x.contact && <span>{x.contact}</span>}
                        {x.phone && <span>· {x.phone}</span>}
                        {x.category && <span>· {x.category}</span>}
                        {x.business && <span>· {x.business}</span>}
                      </div>
                    </button>
                  ))}
                </div>
              )
            })()}
          </ScrollArea>
          <DialogFooter className="text-xs text-slate-400">
            点击任一行直接选中
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 物料多选弹窗 */}
      <Dialog open={pickerOpen} onOpenChange={setPickerOpen}>
        <DialogContent className="max-w-3xl max-h-[85vh] flex flex-col">
          <DialogHeader>
            <DialogTitle>选择仓库批次</DialogTitle>
          </DialogHeader>

          <div className="relative">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
            <Input
              placeholder="搜索库存编码 / 物料名称 / 物料编号 / 厂家型号 / 服务项目"
              value={pickerQuery}
              onChange={e => setPickerQuery(e.target.value)}
              className="pl-9"
            />
          </div>

          <ScrollArea className="flex-1 border rounded-md">
            {filteredBatches.length === 0 ? (
              <div className="text-center py-10 text-slate-400 text-sm">
                {batches.length === 0 ? '暂无可用的仓库批次' : '无匹配结果'}
              </div>
            ) : (
              <div className="divide-y">
                {filteredBatches.map(b => {
                  const checked = pickerSelected.has(b.batch_record_id)
                  return (
                    <label
                      key={b.batch_record_id}
                      className={`flex items-start gap-3 p-3 cursor-pointer hover:bg-slate-50 ${checked ? 'bg-blue-50/50' : ''}`}
                    >
                      <Checkbox
                        checked={checked}
                        onCheckedChange={() => togglePick(b.batch_record_id)}
                        className="mt-0.5"
                      />
                      <div className="flex-1 min-w-0">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="font-medium text-slate-800">{b.material_name || '—'}</span>
                          <Badge variant="secondary" className="text-[10px] font-mono">
                            {b.batch_code}{b.batch_number ? ` · 入库批号 ${b.batch_number}` : ''}
                          </Badge>
                          {b.material_no && (
                            <Badge variant="outline" className="text-[10px] font-mono">
                              {b.material_no}
                            </Badge>
                          )}
                          <span className="ml-auto text-xs text-slate-500">
                            在库 <span className="font-mono font-medium text-slate-700">{b.in_stock}</span>
                          </span>
                        </div>
                        <div className="text-xs text-slate-500 mt-1 space-x-3">
                          {b.manufacturer_spec && <span>厂家规格: {b.manufacturer_spec}</span>}
                          {b.service_project && <span>· {b.service_project}</span>}
                          {b.factory_material_no && <span>· 流转料号 {b.factory_material_no}</span>}
                        </div>
                      </div>
                    </label>
                  )
                })}
              </div>
            )}
          </ScrollArea>

          <DialogFooter className="flex items-center justify-between sm:justify-between">
            <div className="text-sm text-slate-500">
              已选 <b className="text-slate-700">{pickerSelected.size}</b> 条
            </div>
            <div className="flex gap-2">
              <Button variant="outline" onClick={() => setPickerOpen(false)}>取消</Button>
              <Button onClick={confirmPick}>确认</Button>
            </div>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
