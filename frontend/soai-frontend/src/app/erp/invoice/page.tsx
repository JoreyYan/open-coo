'use client'

import { useEffect, useMemo, useState } from 'react'
import { useRouter } from 'next/navigation'
import Link from 'next/link'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import InvoiceClaims from '@/components/erp/InvoiceClaims'
import {
  ArrowLeft, Plus, RefreshCw, Search, Loader2, Download, Trash2, FileText, AlertCircle,
} from 'lucide-react'

interface Invoice {
  master_record_id: string
  invoice_no: string
  date_ms: number | null
  customer: string
  seller: string
  product_cat: string
  stage: string
  shipping: string
  terms: string
  detail_count: number
  total_qty: number
  inv_pdf_token: string
  pl_pdf_token: string
  is_revoked: boolean
  outbounds?: { outbound_no: string; qty: number }[]
  unlinked_count?: number
  unlinked_qty?: number
  remark: string
}

interface UnlinkedDetail {
  invoice_detail_record_id: string
  order_no: string
  product: string
  part_no: string
  qty: number
}

interface OutboundOrder {
  outbound_master_record_id: string
  outbound_no: string
  date_ms: number | null
  customer: string
  total_qty: number
  invoiced_qty: number
  qty_remain: number
  materials?: string
}

function fmtDate(ms: number | null) {
  if (!ms) return '—'
  const d = new Date(ms)
  return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`
}

export default function InvoiceListPage() {
  const router = useRouter()
  const [invoices, setInvoices] = useState<Invoice[]>([])
  const [loading, setLoading] = useState(true)
  const [query, setQuery] = useState('')
  const [revokeTarget, setRevokeTarget] = useState<Invoice | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [toast, setToast] = useState('')
  const [claimSource, setClaimSource] = useState<Invoice | null>(null)

  // 历史 INV 补关联出库：按品操作——同一产品的几行合成一个组,拿组合计去对出库单
  const [linkTarget, setLinkTarget] = useState<Invoice | null>(null)
  const [linkDetails, setLinkDetails] = useState<UnlinkedDetail[]>([])
  const [obOrders, setObOrders] = useState<OutboundOrder[]>([])
  const [pickedGroup, setPickedGroup] = useState('')          // 当前操作的品(产品名)
  const [pickedObs, setPickedObs] = useState<string[]>([])    // 选中的出库单
  const [linkLoading, setLinkLoading] = useState(false)
  const [linkSubmitting, setLinkSubmitting] = useState(false)

  // 按产品分组
  const groups = useMemo(() => {
    const g: Record<string, UnlinkedDetail[]> = {}
    for (const d of linkDetails) {
      const k = d.product || d.part_no || '(未名)'
      ;(g[k] = g[k] || []).push(d)
    }
    return g
  }, [linkDetails])
  const groupRows = pickedGroup ? (groups[pickedGroup] || []) : []
  const groupTotal = groupRows.reduce((s, d) => s + d.qty, 0)
  const pickedRemain = obOrders
    .filter(o => pickedObs.includes(o.outbound_master_record_id))
    .reduce((s, o) => s + o.qty_remain, 0)

  async function loadLinkData(masterId: string) {
    const [d1, d2] = await Promise.all([
      fetch(`/api/erp/invoice/unlinked-details?master_id=${masterId}`).then(r => r.json()),
      fetch('/api/erp/invoice/outbound-orders').then(r => r.json()),
    ])
    const dets: UnlinkedDetail[] = d1.success ? (d1.items || []) : []
    const orders: OutboundOrder[] = d2.success
      ? (d2.items || []).filter((o: OutboundOrder) => o.qty_remain > 0)
      : []
    setLinkDetails(dets)
    setObOrders(orders)
    return dets
  }

  async function openLinkDialog(inv: Invoice) {
    setLinkTarget(inv)
    setLinkLoading(true)
    setLinkDetails([]); setObOrders([]); setPickedObs([]); setPickedGroup('')
    try {
      const dets = await loadLinkData(inv.master_record_id)
      // 默认选中第一个品
      const first = dets[0]
      if (first) setPickedGroup(first.product || first.part_no || '(未名)')
    } finally {
      setLinkLoading(false)
    }
  }

  // 换品时清空出库勾选,并自动预选装着该品且量够的出库单
  function selectGroup(k: string) {
    setPickedGroup(k)
    const rows = groups[k] || []
    const need = rows.reduce((s, d) => s + d.qty, 0)
    const key = rows[0]?.part_no || k
    const hit = obOrders.find(o => o.qty_remain >= need &&
      (o.materials || '').includes(key.slice(0, 4)))
      || obOrders.find(o => o.qty_remain >= need)
    setPickedObs(hit ? [hit.outbound_master_record_id] : [])
  }

  async function submitLinks() {
    if (!pickedGroup || groupRows.length === 0) return
    if (pickedObs.length === 0) { setToast('❌ 至少勾选一张出库单'); setTimeout(() => setToast(''), 4000); return }
    setLinkSubmitting(true)
    try {
      const r = await fetch('/api/erp/invoice/link-outbound', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          invoice_master_id: linkTarget?.master_record_id,
          outbound_master_ids: pickedObs,
          invoice_detail_record_ids: groupRows.map(d => d.invoice_detail_record_id),
        }),
      })
      const d = await r.json()
      if (d.success) {
        setToast(`✅ ${linkTarget?.invoice_no} · ${pickedGroup} 已关联 ${d.qty} pcs`)
        // 弹窗留着,刷新数据继续对下一个品
        const dets = await loadLinkData(linkTarget!.master_record_id)
        setPickedObs([])
        if (dets.length === 0) {
          setLinkTarget(null)
          await fetchList()
        } else {
          const first = dets[0]
          setPickedGroup(first.product || first.part_no || '(未名)')
          fetchList()
        }
      } else {
        setToast(`❌ ${d.error || '补关联失败'}`)
      }
    } catch {
      setToast('❌ 网络错误')
    } finally {
      setLinkSubmitting(false)
      setTimeout(() => setToast(''), 6000)
    }
  }

  async function fetchList() {
    setLoading(true)
    try {
      const r = await fetch('/api/erp/invoice/list')
      const d = await r.json()
      if (d.success) setInvoices(d.invoices || [])
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { fetchList() }, [])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return invoices
    return invoices.filter(i =>
      i.invoice_no.toLowerCase().includes(q) ||
      (i.customer || '').toLowerCase().includes(q) ||
      (i.seller || '').toLowerCase().includes(q)
    )
  }, [invoices, query])

  async function handleRevoke() {
    if (!revokeTarget) return
    const t = revokeTarget
    setRevokeTarget(null)
    setBusyId(t.master_record_id)
    try {
      const r = await fetch('/api/erp/invoice/revoke', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ master_record_id: t.master_record_id }),
      })
      const d = await r.json()
      if (d.success) {
        setToast(`✅ ${t.invoice_no} 已撤销 · ${d.marked_details} 条明细 · 已回退 ${d.reversed_order_count} 张订单的已出数量`)
        await fetchList()
      } else {
        setToast(`❌ ${d.error || '撤销失败'}`)
      }
    } catch (e) {
      setToast('❌ 网络错误')
    } finally {
      setBusyId(null)
      setTimeout(() => setToast(''), 5000)
    }
  }

  return (
    <div className="min-h-screen bg-slate-50 py-8 px-4">
      <div className="max-w-6xl mx-auto space-y-6">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-3">
            <Link href="/erp">
              <Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" /> 返回 ERP</Button>
            </Link>
            <div>
              <h1 className="text-2xl font-bold text-slate-900">出货单（INVOICE）</h1>
              <p className="text-sm text-slate-500">
                共 {invoices.length} 单 · 已筛选 {filtered.length} · 已撤销 {invoices.filter(i => i.is_revoked).length}
              </p>
            </div>
          </div>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={fetchList} disabled={loading}>
              <RefreshCw className={`h-4 w-4 mr-1 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </Button>
            <Button size="sm" className="bg-indigo-600 hover:bg-indigo-700" onClick={() => router.push('/erp/invoice/new')}>
              <Plus className="h-4 w-4 mr-1" /> 新建出货单
            </Button>
          </div>
        </div>

        <div className="relative max-w-md">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
          <Input placeholder="搜索 INVOICE 号 / 客户 / 主体" value={query}
            onChange={e => setQuery(e.target.value)} className="pl-9" />
        </div>

        {toast && (
          <div className="p-3 bg-slate-800 text-white rounded-md text-sm flex items-center gap-2">
            {toast}
          </div>
        )}

        <InvoiceClaims source={claimSource} onClose={() => setClaimSource(null)} />
        <Card className="border-none shadow-md">
          <CardContent className="p-0">
            {loading ? (
              <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 mx-auto animate-spin" /></div>
            ) : filtered.length === 0 ? (
              <div className="text-center py-16 text-slate-400 text-sm">
                {invoices.length === 0 ? '暂无出货单，点击右上角新建' : '无匹配结果'}
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b bg-slate-50 text-slate-500">
                      <th className="text-left px-4 py-3 font-medium">INVOICE 号</th>
                      <th className="text-left px-4 py-3 font-medium">出货日期</th>
                      <th className="text-left px-4 py-3 font-medium">客户</th>
                      <th className="text-left px-4 py-3 font-medium">主体</th>
                      <th className="text-left px-4 py-3 font-medium">类别 / 阶段</th>
                      <th className="text-left px-4 py-3 font-medium">运输 / 条款</th>
                      <th className="text-right px-4 py-3 font-medium">明细</th>
                      <th className="text-right px-4 py-3 font-medium">总量</th>
                      <th className="text-left px-4 py-3 font-medium w-36">关联出库单</th>
                      <th className="text-center px-4 py-3 font-medium w-40">PDF</th>
                      <th className="w-24" />
                    </tr>
                  </thead>
                  <tbody>
                    {filtered.map(i => {
                      const busy = busyId === i.master_record_id
                      const rowCls = i.is_revoked ? 'border-b bg-slate-50/40 text-slate-400' : 'border-b hover:bg-slate-50/60'
                      return (
                        <tr key={i.master_record_id} className={rowCls}>
                          <td className="px-4 py-3">
                            <div className="flex items-center gap-2">
                              <span className={`font-mono font-medium ${i.is_revoked ? 'text-slate-400 line-through' : 'text-indigo-700'}`}>
                                {i.invoice_no}
                              </span>
                              {i.is_revoked && <Badge className="bg-slate-200 text-slate-600 hover:bg-slate-200 text-[10px]">已撤销</Badge>}
                            </div>
                          </td>
                          <td className="px-4 py-3">{fmtDate(i.date_ms)}</td>
                          <td className="px-4 py-3">{i.customer || '—'}</td>
                          <td className="px-4 py-3 text-xs">{i.seller || '—'}</td>
                          <td className="px-4 py-3 text-xs">
                            {i.product_cat}{i.stage && ' · ' + i.stage}
                          </td>
                          <td className="px-4 py-3 text-xs">
                            {i.shipping}{i.terms && ' · ' + i.terms}
                          </td>
                          <td className="px-4 py-3 text-right font-mono">{i.detail_count}</td>
                          <td className="px-4 py-3 text-right font-mono">{i.total_qty}</td>
                          <td className="px-4 py-3">
                            <div className="space-y-0.5">
                              {(i.outbounds || []).map(ob => (
                                <div key={ob.outbound_no} className="text-[10px] whitespace-nowrap leading-tight">
                                  <Link href={`/erp/outbound?q=${encodeURIComponent(ob.outbound_no)}`}
                                    className="font-mono text-emerald-700 hover:underline" title="跳转到出库记录">
                                    {ob.outbound_no}
                                  </Link>
                                  <span className="text-slate-400 ml-0.5">×{ob.qty}</span>
                                </div>
                              ))}
                              {!i.is_revoked && (i.unlinked_count ?? 0) > 0 && (
                                <button
                                  className="text-[10px] px-1.5 py-0.5 rounded border border-amber-300 bg-amber-50 text-amber-700 hover:bg-amber-100 cursor-pointer"
                                  title={`${i.unlinked_count} 行明细(共${i.unlinked_qty})还没关联出库,点击补录`}
                                  onClick={() => openLinkDialog(i)}>
                                  补关联 {i.unlinked_count} 行
                                </button>
                              )}
                              {(i.outbounds || []).length === 0 && (i.unlinked_count ?? 0) === 0 && (
                                <Badge variant="outline" className="text-[10px] text-slate-400">无明细</Badge>
                              )}
                            </div>
                          </td>
                          <td className="px-4 py-3 text-center">
                            <div className="flex gap-1 justify-center flex-wrap">
                              {i.inv_pdf_token ? (
                                <a href={`/api/erp/invoice/download-pdf?file_token=${i.inv_pdf_token}&kind=invoice`}
                                   target="_blank" rel="noopener noreferrer">
                                  <Badge className="bg-blue-100 text-blue-700 hover:bg-blue-200 text-[10px] cursor-pointer">
                                    <Download className="h-3 w-3 mr-1" /> INV
                                  </Badge>
                                </a>
                              ) : <Badge variant="outline" className="text-[10px] text-slate-400">INV 无</Badge>}
                              {i.pl_pdf_token ? (
                                <a href={`/api/erp/invoice/download-pdf?file_token=${i.pl_pdf_token}&kind=pl`}
                                   target="_blank" rel="noopener noreferrer">
                                  <Badge className="bg-emerald-100 text-emerald-700 hover:bg-emerald-200 text-[10px] cursor-pointer">
                                    <Download className="h-3 w-3 mr-1" /> PL
                                  </Badge>
                                </a>
                              ) : <Badge variant="outline" className="text-[10px] text-slate-400">PL 无</Badge>}
                              <a href={`/api/erp/invoice/customs-excel?master_record_id=${i.master_record_id}`}
                                 target="_blank" rel="noopener noreferrer"
                                 onClick={e => { if (i.is_revoked) e.preventDefault() }}
                                 className={i.is_revoked ? 'pointer-events-none opacity-40' : ''}>
                                <Badge className="bg-amber-100 text-amber-800 hover:bg-amber-200 text-[10px] cursor-pointer">
                                  <Download className="h-3 w-3 mr-1" /> 报关
                                </Badge>
                              </a>
                            </div>
                          </td>
                          <td className="px-4 py-3 text-right">
                            <Button variant="outline" size="sm" disabled={busy || i.is_revoked} onClick={() => setClaimSource(i)}>重开请款 INV</Button>
                            <Button variant="ghost" size="sm" title={i.is_revoked ? '已撤销' : '撤销出货单'}
                              onClick={() => setRevokeTarget(i)} disabled={busy || i.is_revoked} className="h-8 w-8 p-0">
                              {busy
                                ? <Loader2 className="h-4 w-4 animate-spin" />
                                : <Trash2 className={`h-4 w-4 ${i.is_revoked ? 'text-slate-300' : 'text-red-500'}`} />}
                            </Button>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </CardContent>
        </Card>
      </div>

      {/* 历史 INV 补关联出库 */}
      <Dialog open={!!linkTarget} onOpenChange={o => !o && setLinkTarget(null)}>
        <DialogContent className="max-w-3xl">
          <DialogHeader>
            <DialogTitle>补关联出库 · {linkTarget?.invoice_no}</DialogTitle>
          </DialogHeader>
          {linkLoading ? (
            <div className="py-10 text-center text-slate-400"><Loader2 className="h-5 w-5 mx-auto animate-spin" /></div>
          ) : linkDetails.length === 0 ? (
            <div className="py-8 text-center text-sm text-slate-400">这张 INV 的明细都已关联出库</div>
          ) : (
            <div className="space-y-3 max-h-[58vh] overflow-y-auto">
              {/* 第1步:选品 */}
              <div>
                <div className="text-xs font-medium text-slate-700 mb-1.5">① 选要对的品（一次对一个品，对完自动到下一个）</div>
                <div className="flex gap-1.5 flex-wrap">
                  {Object.entries(groups).map(([k, rows]) => {
                    const t = rows.reduce((s, d) => s + d.qty, 0)
                    const act = pickedGroup === k
                    return (
                      <button key={k} onClick={() => selectGroup(k)}
                        className={`text-xs px-2.5 py-1.5 rounded-md border ${act ? 'border-indigo-400 bg-indigo-50 text-indigo-700 font-medium' : 'text-slate-600 hover:bg-slate-50'}`}>
                        {k} · {rows.length}行 ×<b>{t}</b>
                      </button>
                    )
                  })}
                </div>
                {groupRows.length > 0 && (
                  <div className="mt-1.5 text-[11px] text-slate-400">
                    {groupRows.map(d => `订单${d.order_no || '—'}×${d.qty}`).join(' + ')} = <b className="text-slate-600">{groupTotal}</b> pcs
                  </div>
                )}
              </div>

              {/* 第2步:勾出库单 */}
              <div>
                <div className="text-xs font-medium text-slate-700 mb-1.5">
                  ② 勾选装着这批 {pickedGroup} 的出库单（可多张凑成 {groupTotal}）
                </div>
                <div className="space-y-1.5">
                  {obOrders.map(o => {
                    const checked = pickedObs.includes(o.outbound_master_record_id)
                    return (
                      <label key={o.outbound_master_record_id}
                        className={`flex items-center gap-2.5 border rounded-md p-2.5 text-xs cursor-pointer ${checked ? 'border-amber-400 bg-amber-50' : 'hover:bg-slate-50'}`}>
                        <input type="checkbox" checked={checked}
                          onChange={e => setPickedObs(p => e.target.checked
                            ? [...p, o.outbound_master_record_id]
                            : p.filter(x => x !== o.outbound_master_record_id))} />
                        <div className="flex-1 min-w-0">
                          <div className="flex items-center gap-2">
                            <span className="font-mono font-medium text-slate-800">{o.outbound_no}</span>
                            <span className="text-slate-400">{fmtDate(o.date_ms)}</span>
                            <span className="text-slate-500">{o.customer}</span>
                            <span className="ml-auto text-slate-500 whitespace-nowrap">
                              出库 <b className="text-slate-700">{o.total_qty}</b>
                              {o.invoiced_qty > 0 && <> · 已占 {o.invoiced_qty}</>}
                              {' '}· 可关联 <b className="text-emerald-700">{o.qty_remain}</b>
                            </span>
                          </div>
                          {o.materials && (
                            <div className="text-[10px] text-slate-400 truncate mt-0.5" title={o.materials}>{o.materials}</div>
                          )}
                        </div>
                      </label>
                    )
                  })}
                  {obOrders.length === 0 && (
                    <div className="text-xs text-slate-400 py-4 text-center">
                      没有可关联的出库单——先去出库页把当时的实物出库补录了再回来
                    </div>
                  )}
                </div>
              </div>
              <div className={`text-xs ${pickedRemain >= groupTotal && groupTotal > 0 ? 'text-emerald-600' : 'text-red-600'}`}>
                已选出库单可关联合计 {pickedRemain} / 本品需要 {groupTotal}
                {pickedRemain < groupTotal && '（不够，再勾一张或先补录出库）'}
              </div>
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setLinkTarget(null)}>关闭</Button>
            <Button onClick={submitLinks}
              disabled={linkSubmitting || linkLoading || groupRows.length === 0 || pickedRemain < groupTotal}
              className="bg-amber-600 hover:bg-amber-700">
              {linkSubmitting ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : null}
              关联本品 {pickedGroup && `(${pickedGroup} ×${groupTotal})`}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 撤销确认 */}
      <Dialog open={!!revokeTarget} onOpenChange={o => !o && setRevokeTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>确认撤销 {revokeTarget?.invoice_no}？</DialogTitle>
          </DialogHeader>
          <div className="text-sm text-slate-600 space-y-2">
            <div className="flex items-start gap-2 p-3 bg-amber-50 border border-amber-200 rounded-md">
              <AlertCircle className="h-4 w-4 text-amber-600 mt-0.5 shrink-0" />
              <div>撤销后：
                <ul className="list-disc ml-5 mt-1 space-y-0.5 text-xs">
                  <li>飞书主表 + 所有明细会打上 <b>[已撤销]</b> 标记（不会真删）</li>
                  <li>相关订单的「已出数量」会自动回退</li>
                  <li>撤销后<b>无法恢复</b>（如需重新开单请重新走流程）</li>
                </ul>
              </div>
            </div>
            <div className="text-slate-500">
              客户: <b>{revokeTarget?.customer}</b> · 明细 <b>{revokeTarget?.detail_count}</b> 条 · 总量 <b>{revokeTarget?.total_qty}</b>
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRevokeTarget(null)}>取消</Button>
            <Button onClick={handleRevoke} className="bg-red-600 hover:bg-red-700">
              <Trash2 className="h-4 w-4 mr-1" /> 确认撤销
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
