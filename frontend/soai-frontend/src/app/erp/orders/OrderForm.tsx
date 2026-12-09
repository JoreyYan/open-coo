'use client'

import { useEffect, useMemo, useState } from 'react'
import { useRouter } from 'next/navigation'
import Link from 'next/link'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { ArrowLeft, Loader2, ClipboardList, AlertCircle, CheckCircle2 } from 'lucide-react'
import { CustomerOrder, OrderKind, ORDER_KIND_LABELS } from '@/lib/orderMetadata'
import { useWwApi } from '@/lib/ww-kitting'
import { fmtCNDate } from '@/lib/time'

interface Customer { record_id: string; name: string; full_name?: string }
interface Product { record_id: string; name: string; part_number: string; display: string }

function todayMs() { return new Date(fmtCNDate(Date.now()) + 'T00:00:00+08:00').getTime() }
function todayStr() {
  return fmtCNDate(Date.now()).replaceAll('-', '/')
}
function fmtDate(ms: number) {
  return fmtCNDate(ms)
}

export type EditableOrder = CustomerOrder & {
  customer_record_id: string
  edit_version: number | null
}

export default function OrderForm({ original }: { original?: EditableOrder }) {
  const router = useRouter()
  const { authenticatedFetch } = useWwApi()
  const detailUrl = original ? `/erp/orders/${encodeURIComponent(original.record_id)}` : '/erp/orders'

  // 数据源
  const [allCustomers, setAllCustomers] = useState<Customer[]>([])  // 客户表所有客户
  const [products, setProducts] = useState<Product[]>([])

  // 表单
  const [orderNo, setOrderNo] = useState(original?.order_no ?? '')
  const [customerRid, setCustomerRid] = useState(original?.customer_record_id ?? '')
  const [productRid, setProductRid] = useState(original?.product_record_id ?? '')
  const [orderKind, setOrderKind] = useState<OrderKind | ''>(original?.order_kind ?? 'product')
  const [itemDescription, setItemDescription] = useState(original?.item_description ?? '')
  const [customerLineNo, setCustomerLineNo] = useState(original?.customer_line_no ?? '')
  const [unit, setUnit] = useState(original?.unit ?? 'pcs')
  const [qtyTotal, setQtyTotal] = useState(original ? String(original.qty_total) : '')
  const [unitPrice, setUnitPrice] = useState(original ? String(original.unit_price) : '')
  const [orderDateStr, setOrderDateStr] = useState(original?.order_date ?? todayStr())
  const [promiseDateMs, setPromiseDateMs] = useState<number | null>(original ? original.promise_date ?? null : todayMs())
  const [paymentTerms, setPaymentTerms] = useState(original?.payment_terms ?? 'B60 月結60天期票(25日)')
  const [status, setStatus] = useState(original?.status ?? '已下单')
  const [remark, setRemark] = useState(original?.remark ?? '')

  const [poFiles, setPoFiles] = useState<File[]>([])

  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState('')
  const [submitted, setSubmitted] = useState<{ order_no: string; record_id: string } | null>(null)
  const [attachMsg, setAttachMsg] = useState('')

  // 拉客户列表
  useEffect(() => {
    fetch('/api/erp/orders/customers')
      .then(r => r.json())
      .then(d => { if (d.success) setAllCustomers(d.all_customers || []) })
      .catch(() => {})
  }, [])

  // 选客户后拉产品
  useEffect(() => {
    if (!customerRid || orderKind === 'tooling') return
    const controller = new AbortController()
    fetch(`/api/erp/orders/products?customer_record_id=${encodeURIComponent(customerRid)}`, { signal: controller.signal })
      .then(r => r.json())
      .then(d => { if (d.success && !controller.signal.aborted) setProducts(d.products || []) })
      .catch(() => {})
    return () => controller.abort()
  }, [customerRid, orderKind])

  const totalAmount = useMemo(() => {
    const amount = Number(qtyTotal) * Number(unitPrice)
    return Number.isFinite(amount) ? amount : 0
  }, [qtyTotal, unitPrice])

  function validate(): string | null {
    if (!orderKind) return '请核对订单原件并选择订单类型'
    if (!orderNo.trim() && (!original || original.order_no !== orderNo)) return '请填写订单号码'
    if (!customerRid && (!original || original.customer_record_id !== customerRid)) return '请选择客户'
    if (orderKind === 'product' && !productRid &&
      (!original || original.order_kind !== orderKind || original.product_record_id !== productRid)) {
      return '产品订单请选择关联产品'
    }
    if (orderKind !== 'product' && !itemDescription.trim()) return '请按客户 PO 填写样品或模具品名'
    if (!original && !unit.trim()) return '请按客户 PO 填写数量单位'
    const q = Number(qtyTotal)
    if ((!original || qtyTotal !== String(original.qty_total)) &&
      (!qtyTotal.trim() || !Number.isFinite(q) || q <= 0)) return '下单数量必须是大于 0 的有效数值'
    const p = Number(unitPrice)
    if (!unitPrice.trim() || !Number.isFinite(p) || p < 0) return '单价必须是大于或等于 0 的有效数值，免费样品请填 0'
    if (!Number.isFinite(q * p)) return '订单金额超出有效范围，请核对数量和单价'
    return null
  }

  async function handleSubmit() {
    const err = validate()
    if (err) { setSubmitError(err); return }
    setSubmitError(''); setSubmitting(true)
    try {
      const payload = {
        order_no: orderNo.trim(),
        customer_record_id: customerRid,
        product_record_id: orderKind === 'tooling' ? '' : productRid,
        order_kind: orderKind,
        item_description: itemDescription.trim(),
        customer_line_no: customerLineNo.trim(),
        unit: unit.trim(),
        qty_total: Number(qtyTotal),
        unit_price: Number(unitPrice),
        order_date: orderDateStr,
        promise_date_ms: promiseDateMs,
        payment_terms: paymentTerms,
        status,
        remark,
      }
      const before = original && {
        order_no: original.order_no,
        customer_record_id: original.customer_record_id,
        product_record_id: original.product_record_id,
        order_kind: original.order_kind,
        item_description: original.item_description,
        customer_line_no: original.customer_line_no,
        unit: original.unit,
        qty_total: original.qty_total,
        unit_price: original.unit_price,
        order_date: original.order_date,
        promise_date_ms: original.promise_date ?? null,
        payment_terms: original.payment_terms,
        status: original.status,
        remark: original.remark ?? '',
      }
      const body = before && original
        ? { ...Object.fromEntries((Object.keys(payload) as (keyof typeof payload)[])
            .filter(key => payload[key] !== before[key]).map(key => [key, payload[key]])),
          edit_version: original.edit_version }
        : payload
      const res = await authenticatedFetch(original ? `/api${detailUrl}` : '/api/erp/orders/create', {
        method: original ? 'PUT' : 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      const d = await res.json()
      if (!res.ok || !d.success) {
        setSubmitError(d.error || (original ? '保存失败' : '创建失败'))
      } else {
        // 订单建好后上传 PO 附件（失败不影响订单创建，提示即可）
        if (poFiles.length > 0) {
          try {
            const fd = new FormData()
            poFiles.forEach(f => fd.append('files', f))
            const ur = await authenticatedFetch(`/api/erp/orders/${d.record_id}/attachment`, { method: 'POST', body: fd })
            const ud = await ur.json()
            setAttachMsg(ud.success
              ? `已上传附件 ${ud.uploaded?.length ?? poFiles.length} 个`
              : `⚠ 附件上传失败：${ud.error || '未知错误'}。订单已创建，请在订单详情核对后补传附件，勿重复建单。`)
          } catch {
            setAttachMsg('⚠ 附件上传结果未确认。订单已创建，请在订单详情核对后补传附件，勿重复建单。')
          }
        }
        setSubmitted({ order_no: d.order_no, record_id: d.record_id })
      }
    } catch (error: unknown) {
      setSubmitError('网络请求失败：' + (error instanceof Error ? error.message : String(error)))
    } finally {
      setSubmitting(false)
    }
  }

  if (submitted) {
    return (
      <div className="min-h-screen bg-slate-50 py-12 px-4">
        <div className="max-w-xl mx-auto">
          <Card className="border-none shadow-lg">
            <CardHeader>
              <div className="flex items-center gap-2 text-green-600">
                <CheckCircle2 className="h-6 w-6" />
                <CardTitle>{original ? '订单修改已保存' : '订单已创建'}</CardTitle>
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="bg-blue-50 rounded-lg p-4">
                <div className="text-sm text-slate-600">订单号</div>
                <div className="text-2xl font-bold font-mono text-blue-700">{submitted.order_no}</div>
              </div>
              {attachMsg && (
                <div className={`text-sm rounded-md px-3 py-2 ${attachMsg.startsWith('⚠') ? 'bg-orange-50 text-orange-700' : 'bg-green-50 text-green-700'}`}>
                  {attachMsg}
                </div>
              )}
              <div className="flex gap-2 pt-2">
                {!original && <Button
                  variant="outline"
                  className="flex-1"
                  onClick={() => {
                    setSubmitted(null)
                    setOrderNo(''); setQtyTotal(''); setUnitPrice(''); setRemark('')
                    setItemDescription(''); setCustomerLineNo('')
                    setPoFiles([]); setAttachMsg('')
                  }}
                >
                  再建一单
                </Button>}
                <Button
                  className="flex-1 bg-blue-600 hover:bg-blue-700"
                  onClick={() => router.push(`/erp/orders/${encodeURIComponent(submitted.record_id)}`)}
                >
                  查看订单详情
                </Button>
                <Button variant="outline" className="flex-1" onClick={() => router.push('/erp')}>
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
      <div className="max-w-3xl mx-auto space-y-6">
        <div className="flex items-center gap-3">
          <Link href={detailUrl}>
            <Button variant="ghost" size="sm" className="gap-1">
              <ArrowLeft className="h-4 w-4" /> {original ? '返回订单详情' : '返回订单列表'}
            </Button>
          </Link>
          <div>
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
              <ClipboardList className="h-6 w-6 text-blue-600" /> {original ? '修改订单' : '新建订单'}
            </h1>
          </div>
        </div>

        <Card className="border-none shadow-md">
          <CardHeader className="pb-3">
            <CardTitle className="text-base">订单信息</CardTitle>
            <CardDescription className="text-xs">带 * 的为必填</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid grid-cols-2 gap-4">
              {/* 订单号 */}
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">订单号码 <span className="text-red-500">*</span></Label>
                <Input value={orderNo} onChange={e => setOrderNo(e.target.value)} placeholder="0100175XXX" />
              </div>
              {/* 状态 */}
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">订单状态</Label>
                <select
                  className="w-full h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm"
                  value={status}
                  onChange={e => setStatus(e.target.value)}
                >
                  {!['已下单', '预下单'].includes(status) && <option value={status}>{status || '未设置'}</option>}
                  <option value="已下单">已下单</option>
                  <option value="预下单">预下单</option>
                </select>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-4">
              <div className="space-y-1.5">
                <Label htmlFor="order-kind" className="text-xs text-slate-500">订单类型 <span className="text-red-500">*</span></Label>
                <select id="order-kind" className="w-full h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm" value={orderKind} onChange={e => {
                  const kind = e.target.value as OrderKind
                  setOrderKind(kind)
                  if (kind === 'tooling') setProductRid('')
                }}>
                  {!orderKind && <option value="">请选择</option>}
                  {Object.entries(ORDER_KIND_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                </select>
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="customer-line-no" className="text-xs text-slate-500">客户项次</Label>
                <Input id="customer-line-no" value={customerLineNo} onChange={e => setCustomerLineNo(e.target.value)} placeholder="按客户 PO 原文填写，如 0010" />
              </div>
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="item-description" className="text-xs text-slate-500">PO原文品名 {orderKind !== 'product' && <span className="text-red-500">*</span>}</Label>
              <Textarea id="item-description" rows={2} value={itemDescription} onChange={e => setItemDescription(e.target.value)} placeholder={orderKind === 'tooling' ? '按客户 PO 填写模具名称与规格' : orderKind === 'sample' ? '按客户 PO 填写样品名称与规格' : '保留客户 PO 上的原文品名与规格'} />
            </div>

            {/* 客户：关联到客户表 */}
            <div className="space-y-1.5">
              <Label className="text-xs text-slate-500">客户 <span className="text-red-500">*</span></Label>
              <select
                className="w-full h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm"
                value={customerRid}
                onChange={e => {
                  setCustomerRid(e.target.value)
                  setProducts([])
                  setProductRid('')
                }}
              >
                <option value="">{allCustomers.length === 0 ? '加载中...' : '-- 选客户 --'}</option>
                {original?.customer_record_id && !allCustomers.some(c => c.record_id === original.customer_record_id) &&
                  <option value={original.customer_record_id}>{original.customer || original.customer_record_id}</option>}
                {allCustomers.map(c => (
                  <option key={c.record_id} value={c.record_id}>{c.name}</option>
                ))}
              </select>
              <p className="text-[10px] text-slate-400">客户从客户表选取，新客户请先去飞书客户表添加</p>
            </div>

            {/* 产品（按客户过滤） */}
            {orderKind === 'tooling' ? <p className="text-sm text-slate-500">模具订单不关联正式产品；母产品信息可填写在备注中。</p> : (
            <div className="space-y-1.5">
              <Label className="text-xs text-slate-500">关联产品 {orderKind === 'product' ? <span className="text-red-500">*</span> : <span>（可选）</span>}</Label>
              <select
                className="w-full h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm"
                value={productRid}
                onChange={e => setProductRid(e.target.value)}
                disabled={!customerRid}
              >
                <option value="">{customerRid ? (orderKind !== 'product' ? '暂不关联正式产品' : products.length === 0 ? '该客户暂无产品' : '-- 选产品 --') : '请先选客户'}</option>
                {original?.product_record_id && customerRid === original.customer_record_id &&
                  !products.some(p => p.record_id === original.product_record_id) &&
                  <option value={original.product_record_id}>{original.product || original.part_no || original.product_record_id}</option>}
                {products.map(p => (
                  <option key={p.record_id} value={p.record_id}>{p.display}</option>
                ))}
              </select>
              {orderKind !== 'product' && <p className="text-xs text-slate-500">尚未建立正式料号时可按原文品名登记，内部料号保留待明确。</p>}
            </div>
            )}

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
              {/* 数量 */}
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">下单数量 (QTY) <span className="text-red-500">*</span></Label>
                <Input type="number" step="any" min="0" value={qtyTotal} onChange={e => setQtyTotal(e.target.value)} placeholder="0" />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="order-unit" className="text-xs text-slate-500">数量单位 {!original && <span className="text-red-500">*</span>}</Label>
                <Input id="order-unit" value={unit} onChange={e => setUnit(e.target.value)} placeholder="按 PO 原文，如 pcs / EA" list="order-unit-options" />
                <datalist id="order-unit-options"><option value="pcs" /><option value="EA" /><option value="SET" /></datalist>
              </div>
              {/* 单价 */}
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">单价 (RMB) <span className="text-red-500">*</span></Label>
                <Input type="number" step="any" min="0" value={unitPrice} onChange={e => setUnitPrice(e.target.value)} placeholder="免费样品填 0" />
              </div>
            </div>

            {qtyTotal.trim() !== '' && unitPrice.trim() !== '' && (
              <div className="bg-blue-50 rounded p-2 text-sm">
                总金额：<b className="text-blue-700 font-mono">¥ {totalAmount.toLocaleString(undefined, { maximumFractionDigits: 2 })}</b>
              </div>
            )}

            <div className="grid grid-cols-2 gap-4">
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">下单日期</Label>
                <Input value={orderDateStr} onChange={e => setOrderDateStr(e.target.value)} placeholder="2026/05/27" />
                <p className="text-[10px] text-slate-400">飞书订单表用文本存这个字段，建议格式 YYYY/MM/DD</p>
              </div>
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">交期 (PromiseDate)</Label>
                <Input
                  type="date"
                  value={promiseDateMs == null ? '' : fmtDate(promiseDateMs)}
                  onChange={e => {
                    const v = e.target.value
                    setPromiseDateMs(v ? new Date(v + 'T00:00:00+08:00').getTime() : null)
                  }}
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <Label className="text-xs text-slate-500">PAYMENT TERMS</Label>
              <select
                className="w-full h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm"
                value={paymentTerms}
                onChange={e => setPaymentTerms(e.target.value)}
              >
                {original && <option value="">未设置</option>}
                {original?.payment_terms && !['B60 月結60天期票(25日)', 'B60 月結90天商票(25日)', 'TADV T/T IN ADVANCE'].includes(original.payment_terms) &&
                  <option value={original.payment_terms}>{original.payment_terms}</option>}
                <option value="B60 月結60天期票(25日)">B60 月結60天期票(25日)</option>
                <option value="B60 月結90天商票(25日)">B60 月結90天商票(25日)</option>
                <option value="TADV T/T IN ADVANCE">TADV T/T IN ADVANCE</option>
              </select>
            </div>

            <div className="space-y-1.5">
              <Label className="text-xs text-slate-500">备注</Label>
              <Textarea rows={2} value={remark} onChange={e => setRemark(e.target.value)} placeholder="选填" />
            </div>

            {!original && <div className="space-y-1.5">
              <Label className="text-xs text-slate-500">订单附件（客户 PO PDF，可多选）</Label>
              <Input
                type="file"
                accept=".pdf,application/pdf"
                multiple
                className="cursor-pointer file:mr-3 file:rounded file:border-0 file:bg-slate-100 file:px-3 file:py-1 file:text-xs"
                onChange={e => {
                  const picked = Array.from(e.target.files || [])
                  if (picked.length) setPoFiles(prev => [...prev, ...picked])
                  e.target.value = ''
                }}
              />
              {poFiles.length > 0 && (
                <ul className="space-y-1 pt-1">
                  {poFiles.map((f, i) => (
                    <li key={i} className="flex items-center justify-between text-xs bg-slate-50 border border-slate-200 rounded px-2 py-1">
                      <span className="truncate">{f.name} <span className="text-slate-400">({(f.size / 1024).toFixed(0)} KB)</span></span>
                      <button type="button" className="text-red-500 hover:text-red-700 ml-2 shrink-0"
                        onClick={() => setPoFiles(prev => prev.filter((_, j) => j !== i))}>移除</button>
                    </li>
                  ))}
                </ul>
              )}
              <p className="text-[10px] text-slate-400">创建订单后自动上传到飞书订单表「订单附件」字段</p>
            </div>}
          </CardContent>
        </Card>

        {submitError && (
          <div className="flex items-center gap-2 p-3 bg-red-50 border border-red-200 rounded-md text-red-700 text-sm">
            <AlertCircle className="h-4 w-4 shrink-0" /> {submitError}
          </div>
        )}

        <div className="flex justify-end gap-2 pb-12">
          <Button variant="outline" onClick={() => router.push(detailUrl)} disabled={submitting}>取消</Button>
          <Button onClick={handleSubmit} disabled={submitting} className="min-w-32 bg-blue-600 hover:bg-blue-700">
            {submitting ? (
              <><Loader2 className="h-4 w-4 mr-2 animate-spin" /> {original ? '保存中...' : '创建中...'}</>
            ) : (
              <><CheckCircle2 className="h-4 w-4 mr-2" /> {original ? '保存修改' : '创建订单'}</>
            )}
          </Button>
        </div>
      </div>
    </div>
  )
}
