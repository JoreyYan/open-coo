'use client'

import { useEffect, useState } from 'react'
import { useParams } from 'next/navigation'
import Link from 'next/link'
import { ArrowLeft, ClipboardList, FileText, Loader2 } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { CustomerOrder, orderItemName, orderKindLabel, orderPartNoLabel, orderUnitLabel } from '@/lib/orderMetadata'
import { useWwApi } from '@/lib/ww-kitting'
import { fmtCNDate } from '@/lib/time'

function formatDate(value: number | null) {
  return value ? fmtCNDate(value) : '—'
}

export default function OrderDetailPage() {
  const { id } = useParams<{ id: string }>()
  const { authenticatedFetch } = useWwApi()
  const [order, setOrder] = useState<CustomerOrder | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [uploading, setUploading] = useState(false)
  const [uploadMessage, setUploadMessage] = useState('')

  useEffect(() => {
    let active = true
    setLoading(true); setError('')
    fetch(`/api/erp/orders/${encodeURIComponent(id)}`)
      .then(async response => {
        const data = await response.json()
        if (!response.ok || !data.success) throw new Error(data.error || '订单读取失败')
        if (active) setOrder(data.order)
      })
      .catch(reason => { if (active) setError(reason instanceof Error ? reason.message : '订单读取失败') })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [id])

  async function uploadOriginals(input: HTMLInputElement) {
    const files = Array.from(input.files || [])
    if (files.length === 0 || uploading) return
    setUploading(true); setUploadMessage('')
    let message = '上传结果未确认，请核对下面的原件列表后再重试。'
    try {
      const body = new FormData()
      files.forEach(file => body.append('files', file))
      const response = await authenticatedFetch(`/api/erp/orders/${encodeURIComponent(id)}/attachment`, { method: 'POST', body })
      const data = await response.json()
      if (!response.ok || !data.success) throw new Error(data.error || '附件上传结果未确认')
      message = `已补传 ${data.uploaded?.length ?? files.length} 个订单原件。`
    } catch (reason) {
      message = `${reason instanceof Error ? reason.message : '上传结果未确认'}。请核对下面的原件列表后再重试，勿重复建单。`
    }
    try {
      const response = await fetch(`/api/erp/orders/${encodeURIComponent(id)}`)
      const data = await response.json()
      if (!response.ok || !data.success) throw new Error('原件列表刷新失败')
      setOrder(data.order)
    } catch {
      message += ' 原件列表未能刷新，请刷新本页后核对。'
    } finally {
      input.value = ''
      setUploadMessage(message); setUploading(false)
    }
  }

  return (
    <div className="min-h-screen bg-slate-50 py-8 px-4">
      <div className="max-w-5xl mx-auto space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <Link href={order ? `/erp/orders?q=${encodeURIComponent(order.order_no)}` : '/erp/orders'}>
              <Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回订单列表</Button>
            </Link>
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2"><ClipboardList className="h-6 w-6 text-blue-600" />订单详情</h1>
            {order && <Button asChild variant="outline" size="sm" className="ml-auto">
              <Link href={`/erp/orders/${encodeURIComponent(order.record_id)}/edit`}>修改订单</Link>
            </Button>}
          </div>
          <Link href="/erp/delivery"><Button variant="outline">查看交付计划</Button></Link>
        </div>

        {loading ? <div className="py-12 text-center text-slate-500"><Loader2 className="h-5 w-5 animate-spin mx-auto mb-2" />加载中…</div>
          : error || !order ? <p role="alert" className="rounded-md border border-red-200 bg-red-50 p-4 text-red-700">{error || '订单不存在'}</p>
            : <>
              <Card>
                <CardHeader>
                  <div className="flex flex-wrap items-center gap-3">
                    <CardTitle className="font-mono text-blue-700">{order.order_no || '—'}</CardTitle>
                    <Badge variant="outline">{orderKindLabel(order.order_kind, order.item_metadata_status)}</Badge>
                    <Badge variant={order.finished === '订单完结' ? 'secondary' : 'default'}>{order.finished === '订单完结' ? '已完结' : order.status || '—'}</Badge>
                  </div>
                  <p className="pt-2 whitespace-pre-wrap font-medium text-slate-800">{orderItemName(order)}</p>
                </CardHeader>
                <CardContent>
                  {order.finished === '订单完结' && <p className="mb-5 rounded-md bg-slate-100 px-3 py-2 text-sm text-slate-600">历史订单已完结，原始订购数量与订单原件继续保留。</p>}
                  {order.item_metadata_status === 'needs_review' && <p role="alert" className="mb-5 rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-800">订单资料待核：{order.item_metadata_error || '请核对订单原件。'}</p>}
                  <dl className="grid grid-cols-1 gap-x-8 gap-y-5 sm:grid-cols-2">
                    <div><dt className="text-xs text-slate-500">客户</dt><dd className="mt-1 text-sm">{order.customer || '—'}</dd></div>
                    <div><dt className="text-xs text-slate-500">客户项次</dt><dd className="mt-1 text-sm font-mono">{order.customer_line_no || '—'}</dd></div>
                    <div className="sm:col-span-2"><dt className="text-xs text-slate-500">PO原文品名</dt><dd className="mt-1 text-sm whitespace-pre-wrap">{order.item_description || '尚未登记，见订单原件'}</dd></div>
                    <div><dt className="text-xs text-slate-500">关联产品</dt><dd className="mt-1 text-sm">{order.order_kind === 'tooling' ? '模具独立登记，不关联成品' : order.product || '尚未关联正式产品'}</dd></div>
                    <div><dt className="text-xs text-slate-500">内部料号</dt><dd className="mt-1 text-sm font-mono">{orderPartNoLabel(order)}</dd></div>
                    <div><dt className="text-xs text-slate-500">订单数量</dt><dd className="mt-1 text-xl font-semibold font-mono">{order.qty_total.toLocaleString()} <span className="text-sm font-normal text-slate-500">{orderUnitLabel(order.unit)}</span></dd></div>
                    <div><dt className="text-xs text-slate-500">单价（RMB / {orderUnitLabel(order.unit)}）</dt><dd className="mt-1 text-sm font-mono">¥ {order.unit_price.toLocaleString(undefined, { maximumFractionDigits: 10 })}</dd></div>
                    <div><dt className="text-xs text-slate-500">订单金额（RMB）</dt><dd className="mt-1 text-xl font-semibold font-mono text-blue-700">¥ {(order.amount ?? order.qty_total * order.unit_price).toLocaleString(undefined, { maximumFractionDigits: 2 })}</dd></div>
                    <div><dt className="text-xs text-slate-500">下单日期</dt><dd className="mt-1 text-sm">{order.order_date || '—'}</dd></div>
                    <div><dt className="text-xs text-slate-500">约定交期</dt><dd className="mt-1 text-sm">{formatDate(order.promise_date)}</dd></div>
                    <div><dt className="text-xs text-slate-500">付款条件</dt><dd className="mt-1 text-sm">{order.payment_terms || '—'}</dd></div>
                  </dl>
                  {order.remark && <div className="mt-6 border-t pt-4"><h2 className="text-xs text-slate-500">备注</h2><p className="mt-2 text-sm whitespace-pre-wrap break-words">{order.remark}</p></div>}
                </CardContent>
              </Card>

              <Card>
                <CardHeader><CardTitle className="text-base flex items-center gap-2"><FileText className="h-4 w-4" />订单原件</CardTitle></CardHeader>
                <CardContent>
                  <label className="mb-4 block text-sm text-slate-600">
                    {uploading ? '正在补传原件…' : '补传订单原件（保留已有附件）'}
                    <input type="file" multiple disabled={uploading} className="mt-2 block w-full text-sm" onChange={event => { void uploadOriginals(event.currentTarget) }} />
                  </label>
                  {uploadMessage && <p role="status" className="mb-4 rounded-md bg-slate-50 p-3 text-sm text-slate-700">{uploadMessage}</p>}
                  {(order.attachments || []).length === 0 ? <p className="text-sm text-slate-500">尚未附订单原件。</p>
                    : <ul className="space-y-3">{order.attachments.map((attachment, index) => <li key={attachment.file_token || index}>
                      {attachment.file_token ? <a className="text-sm text-blue-700 hover:underline break-all" href={`/api/erp/orders/download-attachment?file_token=${encodeURIComponent(attachment.file_token)}`} target="_blank" rel="noopener noreferrer">{attachment.name || `订单原件 ${index + 1}`}</a>
                        : <span className="text-sm text-slate-500">{attachment.name || `订单原件 ${index + 1}`}（暂不可下载）</span>}
                    </li>)}</ul>}
                </CardContent>
              </Card>
            </>}
      </div>
    </div>
  )
}
