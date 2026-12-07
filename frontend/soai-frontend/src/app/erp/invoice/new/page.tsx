'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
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
import { ArrowLeft, Plus, Trash2, Loader2, Search, FileText, AlertCircle, CheckCircle2 } from 'lucide-react'
import { initialInvoiceRead, InvoiceReadChannel, type InvoiceReadState } from '@/lib/invoice-read'

const PRODUCT_CATS = ['变压器', '电感', '变压器+电感', '其他']
const STAGES = ['研发(包括小批量)', '量产']
const SHIP_METHODS = ['BY AIR', 'BY SEA', 'BY TRUCK', 'BY EXPRESS']
const PRICE_TERMS = ['DDP', 'FOB', 'CIF', 'EXW', 'DAP']

interface Seller { record_id: string; name: string; name_en: string; name_cn: string; address_en: string; address_cn: string; phone: string; email: string }
interface Address { record_id: string; alias: string; receiver: string; phone: string; address_en: string; address_cn: string; is_default: boolean; remark: string }
interface Customer { record_id: string; name: string; full_name: string; name_en: string; addresses: Address[] }
interface Order {
  record_id: string; order_no: string; customer: string; order_date: string
  payment_terms: string; unit_price: string; part_no: string
  qty_total: number; qty_shipped: number | null; qty_remain: number | null
  status: string; finished: string; remark: string
  // 从产品带出（只读展示）
  product_record_id: string
  product_name: string
  customs_name: string
  product_name_en: string
  hs_code: string
  material: string
  unit_net_weight: number
  unit_gross_weight: number
  customer_part_no: string
  usage: string
}
interface ItemRow extends Order {
  ship_qty: string
  unit_price_use: string
  // 每行可填的包装信息
  packing: string
  boxes: string
  volume_cbm: string
  item_remark: string
  // 交付批次来源（可选）
  delivery_batch_record_id?: string
  order_record_id_real?: string   // 批次关联的订单 record_id
  line_no?: string
  batch_no?: string
}

interface Batch {
  batch_record_id: string; customer: string; order_no: string; line_no: string; batch_no: string
  order_record_id: string; part_no: string; product_desc: string
  order_qty: number; plan_qty: number; actual_qty: number; qty_remain: number; status: string
  linked_order: boolean; product_record_id: string; product_name: string; unit_price: string
  customs_name: string; product_name_en: string; hs_code: string; material: string
  unit_net_weight: number; unit_gross_weight: number; customer_part_no: string
  is_plan_batch: boolean; plan_date_ms: number | null
}

/** 待开票的出库明细（用途=出货） */
interface PendingOut {
  outbound_detail_record_id: string
  outbound_master_record_id: string
  outbound_no: string
  date_ms: number | null
  customer: string
  material: string
  product: string            // 服务项目=该出库行对应的成品
  product_record_id: string
  part_no: string
  qty: number
  invoiced_qty: number
  qty_remain: number
  status: string
}

function hasKnownShippingQuantities(order: Order): order is Order & { qty_shipped: number; qty_remain: number } {
  return typeof order.qty_shipped === 'number' && Number.isFinite(order.qty_shipped)
    && typeof order.qty_remain === 'number' && Number.isFinite(order.qty_remain)
}

function todayMs() { const d = new Date(); d.setHours(0,0,0,0); return d.getTime() }
function fmtDate(ms: number) {
  const d = new Date(ms)
  return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`
}

function CandidateReadStatus({ label, state, retry }: { label: string; state: Pick<InvoiceReadState<unknown>, 'status' | 'error'>; retry: () => void }) {
  if (state.status === 'ready') return null
  return state.status === 'loading'
    ? <div className="flex items-center gap-2 p-3 text-sm text-slate-500" role="status"><Loader2 className="h-4 w-4 animate-spin" />正在加载{label}…</div>
    : <div role="alert" className="flex flex-wrap items-center gap-2 rounded border border-red-200 bg-red-50 p-3 text-sm text-red-700">
      <span className="min-w-0 flex-1">{label}加载失败：{state.error}</span><Button type="button" size="sm" variant="outline" onClick={retry}>重试{label}</Button>
    </div>
}

export default function NewInvoicePage() {
  const router = useRouter()

  // 候选数据
  const [sellerRead, setSellerRead] = useState(initialInvoiceRead<Seller>)
  const [customerRead, setCustomerRead] = useState(initialInvoiceRead<Customer>)
  const [orderRead, setOrderRead] = useState(initialInvoiceRead<Order>)
  const [batchRead, setBatchRead] = useState(initialInvoiceRead<Batch>)
  const sellers = sellerRead.rows, customers = customerRead.rows, orders = orderRead.rows, batches = batchRead.rows
  const readers = useMemo(() => ({ sellers: new InvoiceReadChannel<Seller>(), customers: new InvoiceReadChannel<Customer>(),
    orders: new InvoiceReadChannel<Order>(), batches: new InvoiceReadChannel<Batch>(), outbound: new InvoiceReadChannel<PendingOut>() }), [])
  const [pickerMode, setPickerMode] = useState<'order' | 'batch'>('batch')
  const loadingMeta = sellerRead.status === 'loading' || customerRead.status === 'loading'

  // 抬头
  const [shipDateMs, setShipDateMs] = useState<number>(todayMs())
  const [sellerRid, setSellerRid] = useState('')
  const sellerInitialized = useRef(false)
  const [customerRid, setCustomerRid] = useState('')
  const [addressRid, setAddressRid] = useState('')
  const addressCustomer = useRef('')
  const [productCat, setProductCat] = useState('变压器')
  const [stage, setStage] = useState('研发(包括小批量)')
  const [shipMethod, setShipMethod] = useState('BY AIR')
  const [priceTerms, setPriceTerms] = useState('DDP')
  const [paymentTerms, setPaymentTerms] = useState('B60 月結60天期票(25日)')
  const [contractNo, setContractNo] = useState('')
  const [fromPlace, setFromPlace] = useState('CHINA')
  const [toPlace, setToPlace] = useState('')
  const [vessel, setVessel] = useState('')
  const [remark, setRemark] = useState('')

  // 托盘汇总（整单层，不属于明细行）
  const [palletCount, setPalletCount] = useState('')

  // 明细
  const [items, setItems] = useState<ItemRow[]>([])

  // 关联出库单（必做）：出库明细 record_id → 本次开票分摊数量
  const [outRead, setOutRead] = useState<{ customerId: string; state: InvoiceReadState<PendingOut> }>({ customerId: '', state: initialInvoiceRead<PendingOut>() })
  const pendingOuts = outRead.customerId === customerRid ? outRead.state.rows : []
  const [outAlloc, setOutAlloc] = useState<Record<string, string>>({})
  const outboundReady = outRead.customerId === customerRid && outRead.state.status === 'ready'
  const loadingOuts = !!customerRid && (outRead.customerId !== customerRid || outRead.state.status === 'loading')
  const [outRetry, setOutRetry] = useState(0)

  // 订单选择弹窗
  const [pickerOpen, setPickerOpen] = useState(false)
  const [pickerQuery, setPickerQuery] = useState('')
  const [pickerSelected, setPickerSelected] = useState<Set<string>>(new Set())

  // 提交
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState('')
  const [submitted, setSubmitted] = useState<{ invoice_no: string; pdf_warning: string } | null>(null)

  const loadSellers = useCallback(() => readers.sellers.load('/api/erp/invoice/sellers', 'sellers', state => {
    setSellerRead(current => state.status === 'ready' ? state : { ...state, rows: current.rows })
    if (state.status === 'ready' && state.rows.length && !sellerInitialized.current) {
      sellerInitialized.current = true
      setSellerRid(current => current || state.rows[0].record_id)
    }
  }), [readers])
  const loadCustomers = useCallback(() => readers.customers.load('/api/erp/invoice/customers', 'customers',
    state => setCustomerRead(current => state.status === 'ready' ? state : { ...state, rows: current.rows })), [readers])
  const loadOrders = useCallback(() => readers.orders.load('/api/erp/invoice/orders', 'orders', setOrderRead), [readers])
  const loadBatches = useCallback(() => readers.batches.load('/api/erp/invoice/delivery-batches', 'batches', setBatchRead), [readers])
  useEffect(() => {
    void loadSellers(); void loadCustomers(); void loadOrders(); void loadBatches()
    return () => { readers.sellers.cancel(); readers.customers.cancel(); readers.orders.cancel(); readers.batches.cancel() }
  }, [loadSellers, loadCustomers, loadOrders, loadBatches, readers])

  // 选客户后：拉该客户「未开票完」的出库明细（用途=出货）
  useEffect(() => {
    const name = customers.find(c => c.record_id === customerRid)?.name || ''
    if (!name) {
      readers.outbound.cancel()
      setOutRead({ customerId: customerRid, state: { status: 'ready', rows: [], error: '' } })
      return
    }
    void readers.outbound.load(`/api/erp/outbound/pending-invoice?customer_name=${encodeURIComponent(name)}`, 'items',
      state => setOutRead({ customerId: customerRid, state }))
    return () => readers.outbound.cancel()
  }, [customerRid, customers, outRetry, readers])
  useEffect(() => { setOutAlloc({}) }, [customerRid])

  // 选客户后：自动选默认地址
  useEffect(() => {
    if (!customerRid) { addressCustomer.current = ''; setAddressRid(''); return }
    const c = customers.find(x => x.record_id === customerRid)
    if (!c) return
    if (addressCustomer.current === customerRid) return
    addressCustomer.current = customerRid
    const def = c.addresses.find(a => a.is_default) || c.addresses[0]
    setAddressRid(def?.record_id || '')
  }, [customerRid, customers])

  const currentCustomer = useMemo(
    () => customers.find(c => c.record_id === customerRid),
    [customerRid, customers]
  )
  const customerAddresses = currentCustomer?.addresses || []
  const pickerRead = pickerMode === 'batch' ? batchRead : orderRead

  // 弹窗搜索过滤（只显示未选的、当前客户的、未完结订单）
  const filteredOrders = useMemo(() => {
    const q = pickerQuery.trim().toLowerCase()
    const customerShort = currentCustomer?.name || ''
    return orders.filter(o => {
      if (customerShort && o.customer && !o.customer.includes(customerShort)) return false
      if (o.qty_remain !== null && o.qty_remain <= 0) return false
      if (!q) return true
      return (
        o.order_no.toLowerCase().includes(q) ||
        o.part_no.toLowerCase().includes(q) ||
        (o.remark || '').toLowerCase().includes(q)
      )
    })
  }, [orders, pickerQuery, currentCustomer])

  const filteredBatches = useMemo(() => {
    const q = pickerQuery.trim().toLowerCase()
    const customerShort = currentCustomer?.name || ''
    const list = batches.filter(b => {
      if (customerShort && b.customer && !b.customer.includes(customerShort)) return false
      if (b.qty_remain <= 0) return false
      if (!q) return true
      return b.order_no.toLowerCase().includes(q) || (b.part_no || '').toLowerCase().includes(q)
        || (b.product_desc || '').toLowerCase().includes(q) || (b.line_no || '').toLowerCase().includes(q)
    })
    // 同订单+项次的计划批次紧跟在其订单项下面（订单项在前，批次按序号）
    return [...list].sort((a, b) => {
      const k = (x: Batch) => x.order_no + '|' + String(x.line_no).padStart(4, '0')
      const c = k(a).localeCompare(k(b))
      if (c !== 0) return c
      if (a.is_plan_batch !== b.is_plan_batch) return a.is_plan_batch ? 1 : -1
      return (Number(a.batch_no) || 0) - (Number(b.batch_no) || 0)
    })
  }, [batches, pickerQuery, currentCustomer])

  const addedOrderIds = useMemo(() => new Set(items.map(i => i.record_id)), [items])

  function openPicker() {
    if (customerRead.status !== 'ready' || !currentCustomer) {
      setSubmitError('请先选择客户')
      return
    }
    setSubmitError('')
    setPickerSelected(new Set(addedOrderIds))
    setPickerQuery('')
    setPickerOpen(true)
  }

  function togglePick(oid: string) {
    const next = new Set(pickerSelected)
    if (next.has(oid)) next.delete(oid)
    else {
      const order = orders.find(candidate => candidate.record_id === oid)
      if (order && !hasKnownShippingQuantities(order)) {
        setSubmitError(`「${order.order_no}」已出数量待核，请先核对已出数量后再开票`)
        return
      }
      next.add(oid)
    }
    setPickerSelected(next)
  }

  function confirmPick() {
    if (customerRead.status !== 'ready' || !currentCustomer || pickerRead.status !== 'ready') {
      setSubmitError('候选数据尚未加载成功，请先重试后再确认')
      return
    }
    const exist = new Map(items.map(i => [i.record_id, i]))
    const next: ItemRow[] = []
    for (const id of pickerSelected) {
      const prev = exist.get(id)
      const o = orders.find(x => x.record_id === id)
      if (o && !hasKnownShippingQuantities(o)) {
        setSubmitError(`「${o.order_no}」已出数量待核，请先核对已出数量后再开票`)
        return
      }
      if (prev) {
        if (!hasKnownShippingQuantities(prev)) {
          setSubmitError(`「${prev.order_no}」已出数量待核，请先核对已出数量后再开票`)
          return
        }
        next.push(prev)
      } else {
        if (o) { next.push({ ...o, ship_qty: String(o.qty_remain), unit_price_use: o.unit_price || '', packing: '', boxes: '', volume_cbm: '', item_remark: '' }); continue }
        const b = batches.find(x => x.batch_record_id === id)
        if (!b) { setSubmitError('所选订单或批次资料尚未加载成功或已经变化，请重试核对'); return }
        if (b) next.push({
          record_id: b.batch_record_id, order_no: b.order_no, customer: b.customer,
          order_date: '', payment_terms: '', unit_price: b.unit_price, part_no: b.part_no,
          qty_total: b.order_qty, qty_shipped: b.actual_qty, qty_remain: b.qty_remain,
          status: b.status, finished: '', remark: '',
          product_record_id: b.product_record_id, product_name: b.product_name,
          customs_name: b.customs_name, product_name_en: b.product_name_en, hs_code: b.hs_code,
          material: b.material, unit_net_weight: b.unit_net_weight, unit_gross_weight: b.unit_gross_weight,
          customer_part_no: b.customer_part_no, usage: '',
          ship_qty: String(b.qty_remain), unit_price_use: b.unit_price || '',
          packing: '', boxes: '', volume_cbm: '', item_remark: '',
          delivery_batch_record_id: b.batch_record_id, order_record_id_real: b.order_record_id,
          line_no: b.line_no, batch_no: b.batch_no,
        })
      }
    }
    setItems(next)
    setPickerOpen(false)
  }

  function updateItem(rid: string, patch: Partial<ItemRow>) {
    setItems(items.map(i => i.record_id === rid ? { ...i, ...patch } : i))
  }
  function removeItem(rid: string) {
    setItems(items.filter(i => i.record_id !== rid))
  }

  // 关联出库的分摊合计
  const allocTotal = useMemo(
    () => Object.values(outAlloc).reduce((s, v) => s + (parseFloat(v) || 0), 0),
    [outAlloc])
  const itemsTotal = useMemo(
    () => items.reduce((s, i) => s + (parseFloat(i.ship_qty) || 0), 0),
    [items])

  // 校验
  function validate(): string | null {
    if (sellerRead.status !== 'ready') return '出货主体尚未加载成功，请先重试'
    if (customerRead.status !== 'ready') return '客户尚未加载成功，请先重试'
    if (!sellerRid) return '请选择出货主体'
    if (!customerRid) return '请选择客户'
    if (!currentCustomer) return '所选客户已不在当前候选中，请重新核对'
    if (!sellers.some(seller => seller.record_id === sellerRid)) return '所选出货主体已不在当前候选中，请重新核对'
    if (addressRid && !customerAddresses.some(address => address.record_id === addressRid)) return '所选收货地址已变化，请重新核对'
    if (!outboundReady) return '出库候选尚未加载成功，请先重试核对，不能按空列表直接开票'
    if (items.length === 0) return '请至少添加一条出货明细'
    for (const it of items) {
      const order = orders.find(candidate => candidate.record_id === it.record_id)
      if (!hasKnownShippingQuantities(it) || (order && !hasKnownShippingQuantities(order))) {
        return `「${it.order_no}」已出数量待核，请先核对已出数量后再开票`
      }
      const q = parseFloat(it.ship_qty)
      if (isNaN(q) || q <= 0) return `「${it.order_no}」 出货数量必须大于 0`
      if (q > it.qty_remain) return `「${it.order_no}」 出货数量 (${q}) 超过剩余可出 (${it.qty_remain})`
    }
    // 必须关联出库单，且不得超过各条可开量。
    // 关联池只含 2026-07-21(历史截止线)起的出库单;池子为空=这批货全是历史出库,
    // 按历史平账放行(不强制关联)。池子非空则必须关满。
    const picked = Object.entries(outAlloc).filter(([, v]) => (parseFloat(v) || 0) > 0)
    if (pendingOuts.length === 0 && picked.length === 0) return null
    if (picked.length === 0) return '请关联出库单（本次开票的货是从哪几条出库记录出的）'
    for (const [id, v] of picked) {
      const po = pendingOuts.find(p => p.outbound_detail_record_id === id)
      if (!po) return '已选出库记录已变化，请重新核对关联后再提交'
      const q = parseFloat(v) || 0
      if (q > po.qty_remain + 1e-6)
        return `出库单「${po.outbound_no}」${po.material} 可开 ${po.qty_remain}，填了 ${q}，超出`
    }
    if (Math.abs(allocTotal - itemsTotal) > 1e-6)
      return `关联出库数量合计 ${allocTotal} 与开票总数量 ${itemsTotal} 不一致，请核对`
    return null
  }

  /** 把明细按「出库分摊」拆行：一行只对应一条出库记录。
   *  例：某料号出货 62，来自 OUT-A 44 + OUT-B 18 → 拆成 44 和 18 两行明细。
   *  按顺序贪心分配；同一料号优先匹配物料名相近的出库记录。 */
  function buildItemsWithOutbound() {
    const base = (it: ItemRow, qty: number, outId: string, outMaster: string) => ({
      order_record_id: it.order_record_id_real || it.record_id,
      delivery_batch_record_id: it.delivery_batch_record_id || '',
      outbound_detail_record_id: outId,
      outbound_master_record_id: outMaster,
      order_no: it.order_no,
      line_no: it.line_no || '',
      product: it.product_name || it.part_no,
      part_no: it.part_no,
      customer_part_no: it.customer_part_no || '',
      usage: it.usage || '',
      hs_code: it.hs_code,
      product_name_en: it.product_name_en,
      customs_name: it.customs_name,
      material: it.material,
      unit_net_weight: it.unit_net_weight || 0,
      unit_gross_weight: it.unit_gross_weight || 0,
      qty,
      unit_price: parseFloat(it.unit_price_use) || 0,
      packing: it.packing,
      // 箱数/体积只记在拆出的第一行，避免重复累加
      boxes: 0,
      volume_cbm: 0,
      remark: it.item_remark,
    })
    // 待分配的出库额度队列(带该出库行对应的产品,用于配对)
    const queue = Object.entries(outAlloc)
      .map(([id, v]) => {
        const po = pendingOuts.find(p => p.outbound_detail_record_id === id)
        return { id, left: parseFloat(v) || 0, po }
      })
      .filter(x => x.left > 0)
    // 出库行 ↔ 明细行 是否同一个品:优先产品link精确匹配,再退化为名称包含
    const isMatch = (q: typeof queue[number], it: ItemRow) => {
      const po = q.po
      if (!po) return false
      if (po.product_record_id && it.product_record_id)
        return po.product_record_id === it.product_record_id
      const prod = (it.product_name || '').trim()
      const part = (it.part_no || '').trim()
      const hay = `${po.product || ''}|${po.material || ''}|${po.part_no || ''}`
      return !!((prod && hay.includes(prod)) || (part && hay.includes(part)))
    }
    const out: any[] = []
    const pushRow = (it: ItemRow, take: number, q: { id: string; po?: PendingOut } | null, firstRef: { v: boolean }) => {
      const row = base(it, take, q?.id || '', q?.po?.outbound_master_record_id || '')
      if (firstRef.v) {
        row.boxes = parseFloat(it.boxes) || 0
        row.volume_cbm = parseFloat(it.volume_cbm) || 0
        firstRef.v = false
      }
      out.push(row)
    }
    // 两遍分配:第一遍每条明细只吃「同品」的出库额度;第二遍剩余的才按顺序吃(兜底)。
    // 以前是纯FIFO,品会串(HVCMC吃到22kw的出库),开出来的INV自己"变行"。
    const remaining: { it: ItemRow; qty: number; firstRef: { v: boolean } }[] = []
    for (const it of items) {
      let qty = parseFloat(it.ship_qty) || 0
      const firstRef = { v: true }
      for (const q of queue) {
        if (qty <= 1e-6) break
        if (q.left <= 1e-6 || !isMatch(q, it)) continue
        const take = Math.min(qty, q.left)
        pushRow(it, take, q, firstRef)
        qty -= take; q.left -= take
      }
      if (qty > 1e-6) remaining.push({ it, qty, firstRef })
    }
    for (const r of remaining) {
      let qty = r.qty
      for (const q of queue) {
        if (qty <= 1e-6) break
        if (q.left <= 1e-6) continue
        const take = Math.min(qty, q.left)
        pushRow(r.it, take, q, r.firstRef)
        qty -= take; q.left -= take
      }
      if (qty > 1e-6) pushRow(r.it, qty, null, r.firstRef)   // 额度不足兜底(validate已挡)
    }
    return out
  }

  async function handleSubmit(allowDuplicate = false) {
    const err = validate()
    if (err) { setSubmitError(err); return }
    setSubmitError(''); setSubmitting(true)
    try {
      const payload = {
        allow_duplicate: allowDuplicate,
        date_ms: shipDateMs,
        customer_record_id: customerRid,
        seller_record_id: sellerRid,
        address_record_id: addressRid || null,
        shipping_method: shipMethod,
        price_terms: priceTerms,
        product_category: productCat,
        stage,
        payment_terms: paymentTerms,
        contract_no: contractNo,
        from_place: fromPlace,
        to_place: toPlace,
        vessel,
        remark,
        // 托盘汇总（整单层，只需数量）
        pallet_count: parseFloat(palletCount) || 0,
        items: buildItemsWithOutbound(),
      }
      const res = await fetch('/api/erp/invoice/submit', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      })
      const data = await res.json()
      if (!res.ok || !data.success) {
        setSubmitError(data.error || '提交失败')
      } else {
        setSubmitted({ invoice_no: data.invoice_no, pdf_warning: data.pdf_warning || '' })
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
                <CheckCircle2 className="h-6 w-6" />
                <CardTitle>出货单已生成</CardTitle>
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="bg-green-50 rounded-lg p-4">
                <div className="text-sm text-slate-600">INVOICE 号</div>
                <div className="text-2xl font-bold font-mono text-green-700">{submitted.invoice_no}</div>
              </div>
              {submitted.pdf_warning && (
                <div className="bg-amber-50 border border-amber-200 rounded-md p-3 text-sm text-amber-700">
                  ⚠️ {submitted.pdf_warning}
                </div>
              )}
              <div className="text-sm text-slate-500">
                ✓ INVOICE PDF 和 PL PDF 已生成并上传到飞书主表<br />
                ✓ 订单的"已出数量"已自动更新
              </div>
              <div className="flex gap-2 pt-2">
                <Button
                  variant="outline"
                  className="flex-1"
                  onClick={() => {
                    setSubmitted(null)
                    setItems([])
                    setRemark('')
                    setContractNo('')
                    setVessel('')
                  }}
                >
                  再开一单
                </Button>
                <Button className="flex-1 bg-indigo-600 hover:bg-indigo-700" onClick={() => router.push('/erp/invoice')}>
                  查看发票列表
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
      <div className="max-w-6xl mx-auto space-y-6">
        <div className="flex items-center gap-3">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" /> 返回 ERP</Button></Link>
          <div>
            <h1 className="text-2xl font-bold text-slate-900">新建出货单 (INVOICE)</h1>
            <p className="text-sm text-slate-500">选订单 + 填抬头 → 一键生成 INVOICE + PL 两份 PDF</p>
          </div>
        </div>

        {/* 抬头 */}
        <Card className="border-none shadow-md">
          <CardHeader className="pb-3"><CardTitle className="text-base">基本信息</CardTitle></CardHeader>
          <CardContent className="space-y-4">
            <div className="grid grid-cols-4 gap-4">
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">出货日期</Label>
                <Input type="date" value={fmtDate(shipDateMs)} onChange={e => {
                  if (e.target.value) setShipDateMs(new Date(e.target.value + 'T00:00:00').getTime())
                }} />
              </div>
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">出货主体 *</Label>
                <select className="w-full h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm"
                  value={sellerRid} onChange={e => setSellerRid(e.target.value)} disabled={sellerRead.status !== 'ready'}>
                  <option value="">{sellerRead.status === 'loading' ? '加载中...' : '-- 选择 --'}</option>
                  {sellers.map(s => <option key={s.record_id} value={s.record_id}>{s.name}</option>)}
                </select>
                {sellerRead.status !== 'ready' && <CandidateReadStatus label="出货主体" state={sellerRead} retry={loadSellers} />}
              </div>
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">主要产品类别 *</Label>
                <select className="w-full h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm"
                  value={productCat} onChange={e => setProductCat(e.target.value)}>
                  {PRODUCT_CATS.map(p => <option key={p} value={p}>{p}</option>)}
                </select>
              </div>
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">出货阶段 *</Label>
                <select className="w-full h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm"
                  value={stage} onChange={e => setStage(e.target.value)}>
                  {STAGES.map(p => <option key={p} value={p}>{p}</option>)}
                </select>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-4">
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">客户 *</Label>
                <select className="w-full h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm"
                  value={customerRid} onChange={e => {
                    setCustomerRid(e.target.value)
                    setItems([]) // 切客户清空明细
                  }} disabled={customerRead.status !== 'ready'}>
                  <option value="">{customerRead.status === 'loading' ? '加载中...' : '-- 选择客户 --'}</option>
                  {customers.map(c => <option key={c.record_id} value={c.record_id}>
                    {c.name}{c.name_en ? ` · ${c.name_en}` : ''}
                  </option>)}
                </select>
                {customerRead.status !== 'ready' && <CandidateReadStatus label="客户" state={customerRead} retry={loadCustomers} />}
              </div>
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">
                  收货地址
                  {customerAddresses.length > 0 && <span className="ml-2 text-slate-400">（共 {customerAddresses.length} 条，自动选默认）</span>}
                </Label>
                <select className="w-full h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm"
                  value={addressRid} onChange={e => setAddressRid(e.target.value)}
                  disabled={!customerRid || customerAddresses.length === 0}>
                  <option value="">
                    {!customerRid ? '请先选客户' : customerAddresses.length === 0 ? '该客户无地址记录' : '-- 不指定 --'}
                  </option>
                  {customerAddresses.map(a => (
                    <option key={a.record_id} value={a.record_id}>
                      {a.alias}{a.is_default ? '（默认）' : ''}{a.receiver ? ` · ${a.receiver}` : ''}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="grid grid-cols-4 gap-4">
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">运输方式</Label>
                <select className="w-full h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm"
                  value={shipMethod} onChange={e => setShipMethod(e.target.value)}>
                  {SHIP_METHODS.map(m => <option key={m} value={m}>{m}</option>)}
                </select>
              </div>
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">价格条款</Label>
                <select className="w-full h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm"
                  value={priceTerms} onChange={e => setPriceTerms(e.target.value)}>
                  {PRICE_TERMS.map(m => <option key={m} value={m}>{m}</option>)}
                </select>
              </div>
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">起运地</Label>
                <Input value={fromPlace} onChange={e => setFromPlace(e.target.value)} />
              </div>
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">目的地</Label>
                <Input value={toPlace} onChange={e => setToPlace(e.target.value)} placeholder="TAIWAN,CHINA" />
              </div>
            </div>

            <div className="grid grid-cols-3 gap-4">
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">PAYMENT TERMS</Label>
                <Input value={paymentTerms} onChange={e => setPaymentTerms(e.target.value)} />
              </div>
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">合同号</Label>
                <Input value={contractNo} onChange={e => setContractNo(e.target.value)} placeholder="选填" />
              </div>
              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">船名航次</Label>
                <Input value={vessel} onChange={e => setVessel(e.target.value)} placeholder="选填" />
              </div>
            </div>
          </CardContent>
        </Card>

        {/* 明细 */}
        <Card className="border-none shadow-md">
          <CardHeader className="pb-3">
            <div className="flex items-center justify-between">
              <div>
                <CardTitle className="text-base">出货明细</CardTitle>
                <CardDescription className="text-xs">
                  报关品名 / 英文名 / HS / 材质 从产品型号自动带出（不可编辑）· 数量/价格/包装需逐行填写
                </CardDescription>
              </div>
              <Button size="sm" onClick={openPicker} className="gap-1" disabled={customerRead.status !== 'ready'}>
                <Plus className="h-4 w-4" /> 添加订单
              </Button>
            </div>
          </CardHeader>
          <CardContent>
            {items.length === 0 ? (
              <div className="text-center py-10 text-slate-400 text-sm">
                {currentCustomer ? '点击右上角「添加订单」开始' : '请先选择客户，再添加订单明细'}
              </div>
            ) : (
              <div className="space-y-3">
                {items.map((it, idx) => (
                  <div key={it.record_id} className="border border-slate-200 rounded-lg p-3 bg-white">
                    {/* 头部：订单号 + 产品信息 + 删除 */}
                    <div className="flex items-start justify-between mb-3 pb-2 border-b border-slate-100">
                      <div className="flex-1">
                        <div className="flex items-center gap-2 mb-1 flex-wrap">
                          <span className="w-6 h-6 rounded-full bg-indigo-100 text-indigo-700 flex items-center justify-center text-xs font-bold">
                            {idx + 1}
                          </span>
                          <span className="font-mono font-semibold text-slate-800">{it.order_no}</span>
                          <Badge variant="outline" className="text-[10px] font-mono">智子 {it.part_no}</Badge>
                          {it.customer_part_no && (
                            <Badge className="bg-indigo-50 text-indigo-700 hover:bg-indigo-100 text-[10px] font-mono">
                              客户 {it.customer_part_no}
                            </Badge>
                          )}
                          <span className="ml-auto text-xs text-slate-500">剩余可出 <span className="font-mono font-medium text-slate-700">{hasKnownShippingQuantities(it) ? it.qty_remain : '待核'}</span></span>
                        </div>
                        {/* 产品带出字段（只读） */}
                        <div className="grid grid-cols-6 gap-2 mt-2 text-[11px]">
                          <div className="bg-slate-50 rounded px-2 py-1">
                            <div className="text-slate-400">报关品名</div>
                            <div className="text-slate-700 truncate">{it.customs_name || '—'}</div>
                          </div>
                          <div className="bg-slate-50 rounded px-2 py-1">
                            <div className="text-slate-400">商品名称 (EN)</div>
                            <div className="text-slate-700 truncate">{it.product_name_en || '—'}</div>
                          </div>
                          <div className="bg-slate-50 rounded px-2 py-1">
                            <div className="text-slate-400">HS 编码</div>
                            <div className="text-slate-700 font-mono truncate">{it.hs_code || '—'}</div>
                          </div>
                          <div className="bg-slate-50 rounded px-2 py-1">
                            <div className="text-slate-400">材质</div>
                            <div className="text-slate-700 truncate">{it.material || '—'}</div>
                          </div>
                          <div className="bg-slate-50 rounded px-2 py-1">
                            <div className="text-slate-400">单件净重 (KG)</div>
                            <div className="text-slate-700 font-mono">{it.unit_net_weight || '—'}</div>
                          </div>
                          <div className="bg-slate-50 rounded px-2 py-1">
                            <div className="text-slate-400">单件毛重 (KG)</div>
                            <div className="text-slate-700 font-mono">{it.unit_gross_weight || '—'}</div>
                          </div>
                        </div>
                      </div>
                      <Button variant="ghost" size="sm" onClick={() => removeItem(it.record_id)} className="h-8 w-8 p-0 ml-2 shrink-0">
                        <Trash2 className="h-4 w-4 text-red-500" />
                      </Button>
                    </div>

                    {(() => {
                      const q = parseFloat(it.ship_qty) || 0
                      const totalNet = (q * (it.unit_net_weight || 0)).toFixed(3)
                      const totalGross = (q * (it.unit_gross_weight || 0)).toFixed(3)
                      return (
                        <>
                          {/* 数量与价格 */}
                          <div className="grid grid-cols-2 gap-3 mb-3">
                            <div className="space-y-1">
                              <Label className="text-xs text-slate-500">出货数量 *</Label>
                              <Input type="number" step="1" min="0" max={it.qty_remain ?? undefined}
                                disabled={!hasKnownShippingQuantities(it)}
                                value={it.ship_qty}
                                onChange={e => updateItem(it.record_id, { ship_qty: e.target.value })}
                                className="h-8 text-right" />
                            </div>
                            <div className="space-y-1">
                              <Label className="text-xs text-slate-500">单价 (RMB)</Label>
                              <Input type="number" step="0.01"
                                value={it.unit_price_use}
                                onChange={e => updateItem(it.record_id, { unit_price_use: e.target.value })}
                                className="h-8 text-right" />
                            </div>
                          </div>

                          {/* 自动计算的重量（只读，实时显示） */}
                          <div className="grid grid-cols-2 gap-3 mb-3 text-xs">
                            <div className="bg-emerald-50 border border-emerald-100 rounded px-3 py-1.5 flex items-center justify-between">
                              <span className="text-emerald-700">总净重</span>
                              <span className="font-mono font-bold text-emerald-800">{totalNet} KG</span>
                            </div>
                            <div className="bg-amber-50 border border-amber-100 rounded px-3 py-1.5 flex items-center justify-between">
                              <span className="text-amber-700">总毛重</span>
                              <span className="font-mono font-bold text-amber-800">{totalGross} KG</span>
                            </div>
                          </div>

                          {/* 包装信息 —— 每行填 箱数+体积；托盘信息在整单层填一次 */}
                          <div className="grid grid-cols-2 gap-3">
                            <div className="space-y-1">
                              <Label className="text-xs text-slate-500">箱数 (CTNs)</Label>
                              <Input type="number" step="1" min="0"
                                value={it.boxes}
                                onChange={e => updateItem(it.record_id, { boxes: e.target.value })}
                                className="h-8 text-right" placeholder="0" />
                            </div>
                            <div className="space-y-1">
                              <Label className="text-xs text-slate-500">体积 (CBM)</Label>
                              <Input type="number" step="0.001"
                                value={it.volume_cbm}
                                onChange={e => updateItem(it.record_id, { volume_cbm: e.target.value })}
                                className="h-8 text-right" placeholder="0" />
                            </div>
                          </div>
                        </>
                      )
                    })()}
                  </div>
                ))}

                {/* 汇总行 */}
                <div className="flex items-center justify-end gap-5 pt-2 text-sm border-t pt-3 flex-wrap">
                  <span className="text-slate-500">共 <b className="text-slate-800">{items.length}</b> 项</span>
                  <span className="text-slate-500">总数量 <b className="text-slate-800 font-mono">{items.reduce((s, i) => s + (parseFloat(i.ship_qty) || 0), 0)}</b></span>
                  <span className="text-slate-500">总金额 <b className="text-indigo-700 font-mono">¥ {items.reduce((s, i) => s + (parseFloat(i.ship_qty) || 0) * (parseFloat(i.unit_price_use) || 0), 0).toFixed(2)}</b></span>
                  <span className="text-slate-500">总净重 <b className="text-emerald-700 font-mono">{items.reduce((s, i) => s + (parseFloat(i.ship_qty) || 0) * (i.unit_net_weight || 0), 0).toFixed(3)} KG</b></span>
                  <span className="text-slate-500">总毛重 <b className="text-amber-700 font-mono">{items.reduce((s, i) => s + (parseFloat(i.ship_qty) || 0) * (i.unit_gross_weight || 0), 0).toFixed(3)} KG</b></span>
                  <span className="text-slate-500">总箱数 <b className="text-slate-800 font-mono">{items.reduce((s, i) => s + (parseFloat(i.boxes) || 0), 0)}</b></span>
                  {palletCount && <span className="text-slate-500">总托盘 <b className="text-amber-700 font-mono">{palletCount} PLTs</b></span>}
                  <span className="text-slate-500">总体积 <b className="text-slate-800 font-mono">{items.reduce((s, i) => s + (parseFloat(i.volume_cbm) || 0), 0).toFixed(3)} CBM</b></span>
                </div>
              </div>
            )}
          </CardContent>
        </Card>

        {/* 关联出库单（必做）：本次开票的货是从哪几条出库记录出的 */}
        <Card className="border-none shadow-md">
          <CardHeader className="pb-3">
            <CardTitle className="text-base flex items-center gap-2">
              关联出库单 <span className="text-red-500">*</span>
              <span className="text-xs font-normal text-slate-500">
                填每条出库记录本次开票多少，合计需等于开票总数量 ·
                只列 <b>2026-07-21</b> 起的出库（之前的按历史平账，不强制关联）
              </span>
            </CardTitle>
          </CardHeader>
          <CardContent>
            {!customerRid ? (
              <div className="text-sm text-slate-400 py-4">请先选择客户</div>
            ) : loadingOuts ? (
              <div className="text-sm text-slate-400 py-4 flex items-center gap-2">
                <Loader2 className="h-4 w-4 animate-spin" />加载出库记录…
              </div>
            ) : outRead.state.status === 'error' ? (
              <CandidateReadStatus label="出库记录" state={outRead.state} retry={() => setOutRetry(value => value + 1)} />
            ) : pendingOuts.length === 0 ? (
              <div className="text-sm text-slate-600 bg-slate-50 border border-slate-200 rounded-md p-3">
                该客户没有 2026-07-21 之后「未开票完」的出库记录。
                <b>若这批货是 7-21 之前出的（历史平账），可直接提交，不强制关联</b>；
                若是新出的货，请先到
                <a href="/erp/outbound/apply" target="_blank" className="text-indigo-600 underline mx-1">出库管理</a>
                补出库单再回来开票。
              </div>
            ) : (
              <>
                <div className="rounded-md border overflow-hidden">
                  <table className="w-full text-sm">
                    <thead className="bg-slate-50 text-slate-500">
                      <tr>
                        <th className="text-left px-3 py-2 font-medium">出库单</th>
                        <th className="text-left px-3 py-2 font-medium">日期</th>
                        <th className="text-left px-3 py-2 font-medium">产品</th>
                        <th className="text-left px-3 py-2 font-medium">物料</th>
                        <th className="text-right px-3 py-2 font-medium">出库</th>
                        <th className="text-right px-3 py-2 font-medium">已开票</th>
                        <th className="text-right px-3 py-2 font-medium">可开</th>
                        <th className="text-right px-3 py-2 font-medium w-32">本次开票</th>
                      </tr>
                    </thead>
                    <tbody>
                      {pendingOuts.map(p => {
                        const v = outAlloc[p.outbound_detail_record_id] || ''
                        const num = parseFloat(v) || 0
                        const over = num > p.qty_remain + 1e-6
                        return (
                          <tr key={p.outbound_detail_record_id} className={`border-t ${num > 0 ? 'bg-indigo-50/40' : ''}`}>
                            <td className="px-3 py-2 font-mono text-xs">{p.outbound_no}</td>
                            <td className="px-3 py-2 text-xs text-slate-500">{p.date_ms ? fmtDate(p.date_ms) : '—'}</td>
                            <td className="px-3 py-2 text-xs text-indigo-700">{p.product || '—'}</td>
                            <td className="px-3 py-2 text-xs">{p.material || p.part_no || '—'}</td>
                            <td className="px-3 py-2 text-right font-mono text-xs">{p.qty}</td>
                            <td className="px-3 py-2 text-right font-mono text-xs text-slate-500">{p.invoiced_qty}</td>
                            <td className="px-3 py-2 text-right font-mono text-xs text-emerald-700 font-medium">{p.qty_remain}</td>
                            <td className="px-3 py-2 text-right">
                              <Input type="number" step="1" min="0" max={p.qty_remain}
                                value={v}
                                onChange={e => setOutAlloc({ ...outAlloc, [p.outbound_detail_record_id]: e.target.value })}
                                className={`h-8 text-right text-sm ${over ? 'border-red-400 text-red-600' : ''}`}
                                placeholder="0" />
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
                <div className="flex items-center gap-4 mt-3 text-sm">
                  <button type="button"
                    className="text-xs text-indigo-600 hover:underline"
                    onClick={() => {
                      // 按品自动分配:每条明细优先吃同产品的出库额度,吃不满再吃其他
                      const left: Record<string, number> = {}
                      for (const p of pendingOuts) left[p.outbound_detail_record_id] = p.qty_remain
                      const next: Record<string, number> = {}
                      const eat = (p: PendingOut, amt: number) => {
                        const take = Math.min(amt, left[p.outbound_detail_record_id] || 0)
                        if (take > 0) {
                          next[p.outbound_detail_record_id] = (next[p.outbound_detail_record_id] || 0) + take
                          left[p.outbound_detail_record_id] -= take
                        }
                        return take
                      }
                      const match = (p: PendingOut, it: ItemRow) =>
                        (p.product_record_id && it.product_record_id)
                          ? p.product_record_id === it.product_record_id
                          : !!(((it.product_name || '').trim() && `${p.product}|${p.material}|${p.part_no}`.includes((it.product_name || '').trim()))
                            || ((it.part_no || '').trim() && `${p.product}|${p.material}|${p.part_no}`.includes((it.part_no || '').trim())))
                      const leftovers: { it: ItemRow; qty: number }[] = []
                      for (const it of items) {
                        let need = parseFloat(it.ship_qty) || 0
                        for (const p of pendingOuts) {
                          if (need <= 0) break
                          if (match(p, it)) need -= eat(p, need)
                        }
                        if (need > 0) leftovers.push({ it, qty: need })
                      }
                      for (const lo of leftovers) {
                        let need = lo.qty
                        for (const p of pendingOuts) {
                          if (need <= 0) break
                          need -= eat(p, need)
                        }
                      }
                      const nextS: Record<string, string> = {}
                      for (const [k, v] of Object.entries(next)) nextS[k] = String(v)
                      setOutAlloc(nextS)
                    }}>自动分配(按品)</button>
                  <button type="button" className="text-xs text-slate-400 hover:underline"
                    onClick={() => setOutAlloc({})}>清空</button>
                  <span className="ml-auto text-slate-500">
                    关联合计 <b className={`font-mono ${Math.abs(allocTotal - itemsTotal) < 1e-6 ? 'text-emerald-700' : 'text-red-600'}`}>{allocTotal}</b>
                    <span className="mx-1 text-slate-300">/</span>
                    开票总量 <b className="font-mono text-slate-800">{itemsTotal}</b>
                    {Math.abs(allocTotal - itemsTotal) > 1e-6 && <span className="ml-2 text-red-600 text-xs">不一致</span>}
                  </span>
                </div>
              </>
            )}
          </CardContent>
        </Card>

        {/* 托盘汇总（整单层只填一个数字） */}
        <Card className="border-none shadow-md">
          <CardHeader className="pb-3">
            <CardTitle className="text-base">托盘数量 <span className="text-xs font-normal text-slate-500 ml-2">（可选，PL 底部会显示 "Total N CTNs on M PLTs"）</span></CardTitle>
          </CardHeader>
          <CardContent>
            <div className="max-w-xs">
              <Label className="text-xs text-slate-500">托盘总数 (PLTs)</Label>
              <Input type="number" step="1" min="0"
                value={palletCount}
                onChange={e => setPalletCount(e.target.value)}
                placeholder="0" />
            </div>
          </CardContent>
        </Card>

        {/* 备注 */}
        <Card className="border-none shadow-md">
          <CardHeader className="pb-3"><CardTitle className="text-base">备注</CardTitle></CardHeader>
          <CardContent>
            <Textarea rows={2} value={remark} onChange={e => setRemark(e.target.value)} placeholder="整张出货单的备注（PDF 底部 REMARKS 栏）" />
          </CardContent>
        </Card>

        {submitError && (
          <div className="p-3 bg-red-50 border border-red-200 rounded-md text-red-700 text-sm space-y-2">
            <div className="flex items-center gap-2"><AlertCircle className="h-4 w-4 shrink-0" /> {submitError}</div>
            {submitError.includes('疑似重复') && (
              <Button variant="outline" size="sm" disabled={submitting}
                className="border-red-300 text-red-700 hover:bg-red-100"
                onClick={() => handleSubmit(true)}>
                我确认要再开一张相同的（允许重复）
              </Button>
            )}
          </div>
        )}

        <div className="flex justify-end gap-2 pb-12">
          <Button variant="outline" onClick={() => router.push('/erp')}>取消</Button>
          <Button onClick={() => handleSubmit()} disabled={submitting || loadingMeta || sellerRead.status !== 'ready' || customerRead.status !== 'ready' || !outboundReady || items.length === 0} className="min-w-36 bg-indigo-600 hover:bg-indigo-700">
            {submitting
              ? (<><Loader2 className="h-4 w-4 mr-2 animate-spin" /> 生成中...</>)
              : (<><FileText className="h-4 w-4 mr-2" /> 生成 INVOICE + PL</>)}
          </Button>
        </div>
      </div>

      {/* 订单选择弹窗 */}
      <Dialog open={pickerOpen} onOpenChange={setPickerOpen}>
        <DialogContent className="max-w-3xl max-h-[85vh] flex flex-col">
          <DialogHeader>
            <DialogTitle>
              选择出货明细 {currentCustomer ? <span className="text-slate-400 font-normal text-sm ml-2">客户：{currentCustomer.name}</span> : null}
            </DialogTitle>
          </DialogHeader>
          <div className="flex items-center gap-2">
            <div className="inline-flex rounded-md border p-0.5 bg-slate-50">
              <button onClick={() => setPickerMode('batch')} className={`px-3 py-1 text-sm rounded ${pickerMode === 'batch' ? 'bg-white shadow-sm text-indigo-700 font-medium' : 'text-slate-500'}`}>按交付批次</button>
              <button onClick={() => setPickerMode('order')} className={`px-3 py-1 text-sm rounded ${pickerMode === 'order' ? 'bg-white shadow-sm text-indigo-700 font-medium' : 'text-slate-500'}`}>按订单</button>
            </div>
            <div className="relative flex-1">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
              <Input placeholder={pickerMode === 'batch' ? '搜索订单号 / 料号 / 品名' : '搜索订单号 / 料号 / 备注'} value={pickerQuery}
                onChange={e => setPickerQuery(e.target.value)} className="pl-9" />
            </div>
          </div>
          <ScrollArea className="flex-1 border rounded-md">
            {customerRead.status !== 'ready' ? (
              <CandidateReadStatus label="客户" state={customerRead} retry={loadCustomers} />
            ) : !currentCustomer ? (
              <div role="alert" className="p-3 text-sm text-red-700">所选客户已不在当前候选中，请关闭弹窗重新选择客户。</div>
            ) : pickerRead.status !== 'ready' ? (
              <CandidateReadStatus label={pickerMode === 'batch' ? '交付批次' : '订单'} state={pickerRead} retry={pickerMode === 'batch' ? loadBatches : loadOrders} />
            ) : pickerMode === 'batch' ? (
              filteredBatches.length === 0 ? (
                <div className="text-center py-10 text-slate-400 text-sm">{batches.length === 0 ? '暂无待交付批次' : '无匹配的待交付批次'}</div>
              ) : (
                <div className="divide-y">
                  {filteredBatches.map(b => {
                    const checked = pickerSelected.has(b.batch_record_id)
                    return (
                      <label key={b.batch_record_id}
                        className={`flex items-start gap-3 p-3 cursor-pointer hover:bg-slate-50 ${checked ? 'bg-indigo-50/50' : ''} ${b.is_plan_batch ? 'pl-8 bg-blue-50/30' : ''}`}>
                        <Checkbox checked={checked} onCheckedChange={() => togglePick(b.batch_record_id)} className="mt-0.5" />
                        <div className="flex-1 min-w-0">
                          <div className="flex items-center gap-2 flex-wrap">
                            {b.is_plan_batch
                              ? <Badge className="text-[10px] bg-blue-100 text-blue-700">↳ 计划批次{b.batch_no ? ' ' + b.batch_no : ''}</Badge>
                              : <Badge variant="outline" className="text-[10px] text-slate-500">订单项</Badge>}
                            <span className="font-medium text-slate-800 font-mono">{b.order_no}</span>
                            <span className="text-xs text-slate-400">项次{b.line_no}</span>
                            <Badge className={`text-[10px] ${b.status === '部分交付' ? 'bg-blue-100 text-blue-700' : 'bg-slate-100 text-slate-600'}`}>{b.status}</Badge>
                            {!b.linked_order && <Badge variant="outline" className="text-[10px] text-amber-600">未关联订单</Badge>}
                            <span className="ml-auto text-xs text-slate-500">可出 <span className="font-mono font-medium text-slate-700">{b.qty_remain}</span></span>
                          </div>
                          <div className="text-xs text-slate-500 mt-1 space-x-3">
                            <span className="font-mono">{b.part_no}</span>
                            {b.product_name && <span className="text-slate-700 font-medium">· {b.product_name}</span>}
                            {b.product_desc && b.product_desc !== b.product_name && (
                              <span className="text-slate-400" title="交付计划里的料品说明(可能是旧名,仅供参考)">（{b.product_desc}）</span>
                            )}
                            {b.is_plan_batch && b.plan_date_ms && (
                              <span className="text-blue-600">· 计划 {fmtDate(b.plan_date_ms)} 交 {b.plan_qty}</span>
                            )}
                          </div>
                        </div>
                      </label>
                    )
                  })}
                </div>
              )
            ) : filteredOrders.length === 0 ? (
              <div className="text-center py-10 text-slate-400 text-sm">
                {orders.length === 0 ? '暂无订单' : '无匹配的未完结订单'}
              </div>
            ) : (
              <div className="divide-y">
                {filteredOrders.map(o => {
                  const checked = pickerSelected.has(o.record_id)
                  const quantitiesKnown = hasKnownShippingQuantities(o)
                  return (
                    <label key={o.record_id}
                      className={`flex items-start gap-3 p-3 ${quantitiesKnown ? 'cursor-pointer hover:bg-slate-50' : 'cursor-not-allowed bg-amber-50/40'} ${checked ? 'bg-indigo-50/50' : ''}`}>
                      <Checkbox checked={checked} disabled={!quantitiesKnown} onCheckedChange={() => togglePick(o.record_id)} className="mt-0.5" />
                      <div className="flex-1 min-w-0">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="font-medium text-slate-800 font-mono">{o.order_no}</span>
                          {o.finished === '订单完结' ? (
                            <Badge variant="secondary" className="text-[10px]">已完结</Badge>
                          ) : (
                            <Badge className="bg-blue-100 text-blue-700 hover:bg-blue-100 text-[10px]">未完结</Badge>
                          )}
                          <span className="ml-auto text-xs text-slate-500">
                            剩余 <span className="font-mono font-medium text-slate-700">{quantitiesKnown ? o.qty_remain : '待核'}</span>
                            <span className="text-slate-400"> / {o.qty_total}</span>
                          </span>
                        </div>
                        {!quantitiesKnown && <p className="mt-1 text-xs text-amber-700">请先核对已出数量，核定后再开票。</p>}
                        <div className="text-xs text-slate-500 mt-1 space-x-3">
                          {o.part_no && <span>料号: {o.part_no}</span>}
                          {o.unit_price && <span>· 单价: ¥{o.unit_price}</span>}
                          {o.order_date && <span>· 下单: {o.order_date}</span>}
                        </div>
                      </div>
                    </label>
                  )
                })}
              </div>
            )}
          </ScrollArea>
          {submitError && <p role="alert" className="text-sm text-red-700">{submitError}</p>}
          <DialogFooter className="flex items-center justify-between sm:justify-between">
            <div className="text-sm text-slate-500">已选 <b className="text-slate-700">{pickerSelected.size}</b> 条</div>
            <div className="flex gap-2">
              <Button variant="outline" onClick={() => setPickerOpen(false)}>取消</Button>
              <Button onClick={confirmPick} disabled={customerRead.status !== 'ready' || !currentCustomer || pickerRead.status !== 'ready'} className="bg-indigo-600 hover:bg-indigo-700">确认</Button>
            </div>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
