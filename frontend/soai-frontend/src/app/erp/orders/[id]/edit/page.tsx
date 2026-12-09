'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { useParams } from 'next/navigation'
import { Button } from '@/components/ui/button'
import OrderForm, { EditableOrder } from '../../OrderForm'

export default function EditOrderPage() {
  const { id } = useParams<{ id: string }>()
  const detailUrl = `/erp/orders/${encodeURIComponent(id)}`
  const [order, setOrder] = useState<EditableOrder | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    fetch(`/api${detailUrl}`, { signal: controller.signal, cache: 'no-store' })
      .then(async response => {
        const data = await response.json()
        if (!response.ok || !data.success || !data.order) throw new Error(data.error || '读取订单失败')
        if (!controller.signal.aborted) setOrder(data.order)
      })
      .catch(err => {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : '读取订单失败')
      })
    return () => controller.abort()
  }, [detailUrl])

  if (order?.record_id === id) return <OrderForm key={id} original={order} />
  return (
    <div className="max-w-3xl mx-auto py-8 px-4 space-y-3">
      <Button asChild variant="outline"><Link href={detailUrl}>返回订单详情</Link></Button>
      <p role={error ? 'alert' : 'status'}>{error || '正在加载订单…'}</p>
    </div>
  )
}
