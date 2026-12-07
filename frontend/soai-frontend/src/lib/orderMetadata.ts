export type OrderKind = 'product' | 'sample' | 'tooling'
export type OrderMetadataStatus = 'legacy' | 'valid' | 'needs_review'

export const ORDER_KIND_LABELS: Record<OrderKind, string> = {
  product: '产品订单',
  sample: '样品订单',
  tooling: '模具订单',
}

export interface OrderAttachment {
  name: string
  file_token: string
}

export interface CustomerOrder {
  record_id: string
  order_no: string
  customer: string
  product_record_id: string
  product: string
  part_no: string
  order_kind: OrderKind
  item_description: string
  customer_line_no: string
  unit: string
  item_metadata_status: OrderMetadataStatus
  item_metadata_error: string
  qty_total: number
  unit_price: number
  amount: number
  order_date: string
  order_date_ms: number
  promise_date: number | null
  payment_terms: string
  status: string
  finished: string
  remark: string
  has_attachment: boolean
  attachments: OrderAttachment[]
}

export function isOrderKindKnown(kind: string | undefined): kind is OrderKind {
  return kind === 'product' || kind === 'sample' || kind === 'tooling'
}

export function orderKindLabel(kind: OrderKind | undefined, metadataStatus?: OrderMetadataStatus): string {
  return metadataStatus !== 'needs_review' && isOrderKindKnown(kind) ? ORDER_KIND_LABELS[kind] : '待核分类'
}

export function orderItemName(order: Pick<CustomerOrder, 'item_description' | 'product'>): string {
  return order.item_description?.trim() || order.product?.trim() || '品名待明确'
}

export function orderUnitLabel(unit: string | undefined): string {
  return unit?.trim() || '未标单位'
}

export function orderPartNoLabel(order: Pick<CustomerOrder, 'order_kind' | 'part_no'>): string {
  return order.order_kind === 'tooling' ? '不适用（模具订单）' : order.part_no || '待明确'
}

/** Keep product, sample and tooling quantities separate in their original units. */
export function summarizeOrderQuantities(orders: Pick<CustomerOrder, 'order_kind' | 'item_metadata_status' | 'unit' | 'qty_total'>[]) {
  const quantities = new Map<string, { key: string; unit: string; label: string; quantity: number }>()
  for (const order of orders) {
    const unit = order.unit?.trim() || ''
    const kind = order.item_metadata_status !== 'needs_review' && isOrderKindKnown(order.order_kind)
      ? order.order_kind : 'needs_review'
    const key = JSON.stringify([kind, unit])
    const label = `${orderKindLabel(order.order_kind, order.item_metadata_status)} · ${orderUnitLabel(unit)}`
    quantities.set(key, { key, unit, label, quantity: (quantities.get(key)?.quantity || 0) + order.qty_total })
  }
  return [...quantities.values()]
}
