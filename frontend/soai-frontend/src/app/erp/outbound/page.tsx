'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import {
  ArrowLeft, Plus, RefreshCw, FileText, Download, Trash2, Search, Loader2, PackageMinus,
} from 'lucide-react'

interface OutboundOrder {
  master_record_id: string
  order_no: string
  date_ms: number | null
  purpose: string
  customer: string
  supplier: string
  party: string
  receiver: string
  tracking_no: string
  related_order: string
  remark: string
  detail_count: number
  total_qty: number
  invoiced_qty: number
  uninvoiced_qty: number
  invoice_status: string
  invoices?: { invoice_no: string; qty: number; date_ms: number | null; inv_pdf: string; pl_pdf: string }[]
  items?: { name: string; material_no: string; batch_code: string; batch_number?: string; service: string; qty: number }[]
  has_pdf: boolean
  pdf_file_token: string
  is_revoked: boolean
}

function fmtDate(ms: number | null) {
  if (!ms) return '—'
  const d = new Date(ms)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

export default function OutboundListPage() {
  const [orders, setOrders] = useState<OutboundOrder[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [query, setQuery] = useState('')
  const [busyId, setBusyId] = useState<string>('') // 正在处理的 master_record_id
  const [busyAction, setBusyAction] = useState<'pdf' | 'revoke' | ''>('')
  const [revokeTarget, setRevokeTarget] = useState<OutboundOrder | null>(null)
  const [toast, setToast] = useState<string>('')

  async function fetchList() {
    setLoading(true)
    setError('')
    try {
      const res = await fetch('/api/erp/outbound/list')
      const data = await res.json()
      if (data.success) setOrders(data.orders || [])
      else setError(data.error || '加载失败')
    } catch (e) {
      setError('网络请求失败')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { fetchList() }, [])

  // 支持 /erp/outbound?q=OUT-xxx 直达（从 INV 列表点关联出库单跳过来）
  useEffect(() => {
    if (typeof window === 'undefined') return
    const q = new URLSearchParams(window.location.search).get('q')
    if (q) setQuery(q)
  }, [])

  const filtered = orders.filter(o => {
    const q = query.trim().toLowerCase()
    if (!q) return true
    return (
      o.order_no.toLowerCase().includes(q) ||
      o.party.toLowerCase().includes(q) ||
      o.purpose.toLowerCase().includes(q) ||
      o.receiver.toLowerCase().includes(q)
    )
  })

  async function handleGeneratePdf(o: OutboundOrder) {
    setBusyId(o.master_record_id)
    setBusyAction('pdf')
    try {
      const res = await fetch('/api/erp/outbound/generate-pdf', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ master_record_id: o.master_record_id }),
      })
      const data = await res.json()
      if (data.success) {
        setToast(`✅ ${o.order_no} PDF 已生成并上传飞书`)
        await fetchList()
      } else {
        setToast(`❌ ${data.error || 'PDF 生成失败'}`)
      }
    } catch (e) {
      setToast('❌ 网络请求失败')
    } finally {
      setBusyId('')
      setBusyAction('')
      setTimeout(() => setToast(''), 3500)
    }
  }

  async function handleRevoke(o: OutboundOrder) {
    setBusyId(o.master_record_id)
    setBusyAction('revoke')
    try {
      const res = await fetch('/api/erp/outbound/revoke', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ master_record_id: o.master_record_id }),
      })
      const data = await res.json()
      if (data.success) {
        setToast(`✅ ${o.order_no} 已标记为撤销（${data.marked_details} 条明细）`)
        await fetchList()
      } else {
        setToast(`❌ ${data.error || '撤销失败'}`)
      }
    } catch (e) {
      setToast('❌ 网络请求失败')
    } finally {
      setBusyId('')
      setBusyAction('')
      setRevokeTarget(null)
      setTimeout(() => setToast(''), 3500)
    }
  }

  function purposeBadgeClass(p: string) {
    if (p === '出货') return 'bg-emerald-100 text-emerald-700'
    if (p === '生产') return 'bg-blue-100 text-blue-700'
    if (p === '实验' || p === '验证') return 'bg-purple-100 text-purple-700'
    if (p === '借出') return 'bg-amber-100 text-amber-700'
    return 'bg-slate-100 text-slate-700'
  }

  return (
    <div className="min-h-screen bg-slate-50 py-8 px-4">
      <div className="max-w-6xl mx-auto space-y-6">
        {/* 顶部 */}
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-3">
            <Link href="/erp">
              <Button variant="ghost" size="sm" className="gap-1">
                <ArrowLeft className="h-4 w-4" /> 返回 ERP
              </Button>
            </Link>
            <div>
              <h1 className="text-2xl font-bold text-slate-900">出库记录</h1>
              <p className="text-sm text-slate-500">
                共 {orders.length} 单 · 已筛选 {filtered.length} 单 · 已撤销 {orders.filter(o => o.is_revoked).length} 单
              </p>
            </div>
          </div>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={fetchList} disabled={loading}>
              <RefreshCw className={`h-4 w-4 mr-1 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </Button>
            <Link href="/erp/outbound/apply">
              <Button size="sm" className="bg-rose-600 hover:bg-rose-700">
                <Plus className="h-4 w-4 mr-1" /> 新建出库申请
              </Button>
            </Link>
          </div>
        </div>

        {/* 搜索 */}
        <div className="relative max-w-md">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
          <Input
            placeholder="搜索出库单号 / 客户 / 供应商 / 用途 / 收货人"
            value={query}
            onChange={e => setQuery(e.target.value)}
            className="pl-9"
          />
        </div>

        {error && (
          <div className="p-3 bg-red-50 border border-red-200 rounded-md text-red-700 text-sm">
            {error}
          </div>
        )}

        {toast && (
          <div className="fixed top-4 right-4 z-50 bg-slate-900 text-white text-sm px-4 py-2 rounded-md shadow-lg">
            {toast}
          </div>
        )}

        {loading ? (
          <Card className="border-none shadow-md">
            <CardContent className="text-center py-20 text-slate-400 text-sm">
              <Loader2 className="h-6 w-6 mx-auto mb-2 animate-spin" />
              加载中...
            </CardContent>
          </Card>
        ) : filtered.length === 0 ? (
          <Card className="border-none shadow-md">
            <CardContent className="text-center py-20 text-slate-400 text-sm">
              <PackageMinus className="h-8 w-8 mx-auto mb-2 opacity-40" />
              {orders.length === 0 ? (
                <>
                  暂无出库记录，
                  <Link href="/erp/outbound/apply" className="text-rose-600 hover:underline ml-1">
                    立即新建
                  </Link>
                </>
              ) : (
                '无匹配结果'
              )}
            </CardContent>
          </Card>
        ) : (
          <Card className="border-none shadow-md">
            <CardContent className="p-0">
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b bg-slate-50 text-slate-600">
                      <th className="text-left px-4 py-3 font-medium">出库单号</th>
                      <th className="text-left px-4 py-3 font-medium">日期</th>
                      <th className="text-left px-4 py-3 font-medium">用途</th>
                      <th className="text-left px-4 py-3 font-medium">客户 / 供应商</th>
                      <th className="text-left px-4 py-3 font-medium">收货人</th>
                      <th className="text-left px-4 py-3 font-medium">出库物料（物料 × 数量）</th>
                      <th className="text-right px-4 py-3 font-medium">总数量</th>
                      <th className="text-center px-4 py-3 font-medium w-32">开票 / INV</th>
                      <th className="text-center px-4 py-3 font-medium">PDF</th>
                      <th className="text-right px-4 py-3 font-medium">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filtered.map(o => {
                      const busy = busyId === o.master_record_id
                      const rowCls = o.is_revoked
                        ? 'border-b bg-slate-50/40 text-slate-400'
                        : 'border-b hover:bg-slate-50/60'
                      return (
                        <tr key={o.master_record_id} className={rowCls}>
                          <td className="px-4 py-3">
                            <div className="flex items-center gap-2">
                              <div className={`font-mono font-medium ${o.is_revoked ? 'text-slate-400 line-through' : 'text-rose-700'}`}>
                                {o.order_no}
                              </div>
                              {o.is_revoked && (
                                <Badge className="bg-slate-200 text-slate-600 hover:bg-slate-200 text-[10px]">已撤销</Badge>
                              )}
                            </div>
                            {o.related_order && (
                              <div className="text-[10px] text-slate-400">关联单：{o.related_order}</div>
                            )}
                          </td>
                          <td className="px-4 py-3 text-slate-600">{fmtDate(o.date_ms)}</td>
                          <td className="px-4 py-3">
                            <Badge className={`${purposeBadgeClass(o.purpose)} hover:${purposeBadgeClass(o.purpose)} ${o.is_revoked ? 'opacity-50' : ''}`}>
                              {o.purpose || '—'}
                            </Badge>
                          </td>
                          <td className="px-4 py-3">
                            <div>{o.party || '—'}</div>
                            {o.tracking_no && (
                              <div className="text-[10px] text-slate-400">物流：{o.tracking_no}</div>
                            )}
                          </td>
                          <td className="px-4 py-3">{o.receiver || '—'}</td>
                          <td className="px-4 py-3 align-top">
                            {o.items && o.items.length > 0 ? (
                              <div className="space-y-0.5 max-w-[300px]">
                                {o.items.map((it, idx) => (
                                  <div key={idx} className="text-xs flex items-baseline gap-1.5">
                                    <span className={`truncate ${o.is_revoked ? 'text-slate-400' : 'text-slate-700'}`} title={[it.material_no, it.batch_code, it.batch_number, it.service].filter(Boolean).join(' · ')}>
                                      {it.name || it.service || '—'}
                                    </span>
                                    {it.material_no && <span className="text-[10px] text-slate-400 shrink-0">{it.material_no}</span>}
                                    {it.batch_number && <span className="text-[10px] text-blue-600 shrink-0">批号 {it.batch_number}</span>}
                                    <span className="font-mono text-slate-500 shrink-0 ml-auto">×{it.qty}</span>
                                  </div>
                                ))}
                              </div>
                            ) : (
                              <span className="text-slate-400 text-xs">{o.detail_count} 条</span>
                            )}
                          </td>
                          <td className="px-4 py-3 text-right font-mono">{o.total_qty}</td>
                          <td className="px-4 py-3 text-center whitespace-nowrap">
                            {o.purpose !== '出货' ? (
                              <span className="text-slate-300 text-xs">—</span>
                            ) : (
                              <div className="flex flex-col items-center gap-0.5">
                                <Badge className={
                                  o.invoice_status === '已开票' ? 'bg-green-100 text-green-700 hover:bg-green-100 text-[10px]'
                                  : o.invoice_status === '部分开票' ? 'bg-blue-100 text-blue-700 hover:bg-blue-100 text-[10px]'
                                  : 'bg-amber-100 text-amber-700 hover:bg-amber-100 text-[10px]'}>
                                  {o.invoice_status}
                                </Badge>
                                {o.uninvoiced_qty > 0 && (
                                  <span className="text-[10px] text-amber-600 font-mono" title="已出库但还没开票的数量">
                                    待开 {o.uninvoiced_qty}
                                  </span>
                                )}
                                {/* 被哪几张 INV 开掉了 */}
                                {(o.invoices || []).map(iv => (
                                  <div key={iv.invoice_no} className="text-[10px] whitespace-nowrap leading-tight">
                                    {iv.inv_pdf
                                      ? <a href={`/api/erp/invoice/download-pdf?file_token=${iv.inv_pdf}&kind=invoice`}
                                           target="_blank" rel="noopener noreferrer"
                                           className="text-indigo-600 hover:underline font-mono"
                                           title={`${iv.invoice_no} 开了 ${iv.qty}`}>{iv.invoice_no}</a>
                                      : <span className="font-mono text-slate-500">{iv.invoice_no}</span>}
                                    <span className="text-slate-400 ml-0.5">×{iv.qty}</span>
                                  </div>
                                ))}
                              </div>
                            )}
                          </td>
                          <td className="px-4 py-3 text-center">
                            {o.has_pdf ? (
                              <Badge className="bg-green-100 text-green-700 hover:bg-green-100 text-[10px]">已生成</Badge>
                            ) : (
                              <Badge variant="outline" className="text-[10px] text-slate-400">未生成</Badge>
                            )}
                          </td>
                          <td className="px-4 py-3">
                            <div className="flex gap-1 justify-end">
                              <Button
                                variant="ghost"
                                size="sm"
                                title={o.is_revoked ? '已撤销，无法生成' : (o.has_pdf ? '重新生成 PDF' : '生成 PDF')}
                                onClick={() => handleGeneratePdf(o)}
                                disabled={busy || o.is_revoked}
                                className="h-8 w-8 p-0"
                              >
                                {busy && busyAction === 'pdf' ? (
                                  <Loader2 className="h-4 w-4 animate-spin" />
                                ) : (
                                  <FileText className={`h-4 w-4 ${o.is_revoked ? 'text-slate-300' : 'text-blue-600'}`} />
                                )}
                              </Button>
                              {o.has_pdf && o.pdf_file_token && (
                                <a
                                  href={`/api/erp/outbound/download-pdf?file_token=${o.pdf_file_token}`}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                >
                                  <Button variant="ghost" size="sm" title="下载 PDF" className="h-8 w-8 p-0">
                                    <Download className="h-4 w-4 text-slate-500" />
                                  </Button>
                                </a>
                              )}
                              <Button
                                variant="ghost"
                                size="sm"
                                title={o.is_revoked ? '已撤销' : '撤销出库单'}
                                onClick={() => setRevokeTarget(o)}
                                disabled={busy || o.is_revoked}
                                className="h-8 w-8 p-0"
                              >
                                {busy && busyAction === 'revoke' ? (
                                  <Loader2 className="h-4 w-4 animate-spin" />
                                ) : (
                                  <Trash2 className={`h-4 w-4 ${o.is_revoked ? 'text-slate-300' : 'text-red-500'}`} />
                                )}
                              </Button>
                            </div>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            </CardContent>
          </Card>
        )}
      </div>

      {/* 撤销确认对话框 */}
      <Dialog open={!!revokeTarget} onOpenChange={(v) => !v && setRevokeTarget(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>确认撤销此出库单？</DialogTitle>
            <DialogDescription>
              {revokeTarget && (
                <>
                  将删除出库单
                  <span className="font-mono font-bold text-rose-700 mx-1">
                    {revokeTarget.order_no}
                  </span>
                  及其 <b>{revokeTarget.detail_count}</b> 条明细，此操作不可恢复。
                </>
              )}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRevokeTarget(null)} disabled={!!busyId}>
              取消
            </Button>
            <Button
              className="bg-red-600 hover:bg-red-700"
              onClick={() => revokeTarget && handleRevoke(revokeTarget)}
              disabled={!!busyId}
            >
              {busyId ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <Trash2 className="h-4 w-4 mr-2" />}
              确认撤销
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
