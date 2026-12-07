'use client'

import { useEffect, useMemo, useState } from 'react'
import { useRouter } from 'next/navigation'
import Link from 'next/link'
import { Card, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { ArrowLeft, Plus, RefreshCw, Search, Loader2, Download, Trash2, AlertCircle, ShieldCheck } from 'lucide-react'

interface QcItem {
  qc_no: string
  check_qty: number
  defect_qty: number
  action: string
  status: string
}

interface Batch {
  batch_record_id: string
  batch_code: string
  batch_number?: string
  order_no: string
  purchase_order_id: string
  material: string
  supplier: string
  receive_date_ms: number | null
  qty_in: number
  qty_out: number
  qty_stock: number
  batch_remark: string
  remark: string
  is_revoked: boolean
  pdf_file_token: string
  qc_list: QcItem[]
}

interface NativeIqc {
  id: string
  iqc_no?: string
  status: string
  evidence_gaps?: string[]
  receiving_context?: {
    warehouse_batch_record_id?: string
    last_receipt?: { response?: { batch_record_id?: string } }
  }
}

function fmtDate(ms: number | null) {
  if (!ms) return '—'
  const d = new Date(ms)
  return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`
}

// 备注里的强制IQC标记: "[IQC N件] url1 url2..."(入库时上传/从IQC入库自动带入)
function parseIqcMark(b: Batch): { n: number; urls: string[]; result: string } | null {
  const m = ((b.remark || '') + ' ' + (b.batch_remark || '')).match(/\[IQC\s*(\d+)件\]\s*([^\[]*)/)
  if (!m) return null
  const urls = (m[2] || '').trim().split(/\s+/).filter(u => u.startsWith('http'))
  const rm = (b.batch_remark || '').match(/IQC:(\S+?)(\s|$)/)
  return { n: parseInt(m[1]) || urls.length, urls, result: rm ? rm[1] : '' }
}

export default function InboundListPage() {
  const router = useRouter()
  const [batches, setBatches] = useState<Batch[]>([])
  const [loading, setLoading] = useState(true)
  const [query, setQuery] = useState('')
  const [revokeTarget, setRevokeTarget] = useState<Batch | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [toast, setToast] = useState('')
  const [nativeIqc, setNativeIqc] = useState<NativeIqc[]>([])
  const [iqcError, setIqcError] = useState(false)

  async function fetchList() {
    setLoading(true)
    try {
      const r = await fetch('/api/erp/inbound/list').then(r => r.json())
      if (r.success) setBatches(r.batches || [])
      try {
        const q = await fetch('/api/erp/iqc/list').then(r => r.json())
        if (!q.success) throw new Error('IQC读取失败')
        setNativeIqc(q.items || []); setIqcError(false)
      } catch { setNativeIqc([]); setIqcError(true) }
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { fetchList() }, [])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return batches
    return batches.filter(b =>
      b.batch_code.toLowerCase().includes(q) || (b.batch_number || '').toLowerCase().includes(q) ||
      b.order_no.toLowerCase().includes(q) ||
      b.material.toLowerCase().includes(q) ||
      b.supplier.toLowerCase().includes(q)
    )
  }, [batches, query])

  async function handleRevoke() {
    if (!revokeTarget) return
    const t = revokeTarget
    setRevokeTarget(null)
    setBusyId(t.batch_record_id)
    try {
      const r = await fetch('/api/erp/inbound/revoke', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ batch_record_id: t.batch_record_id }),
      })
      const d = await r.json()
      if (d.success) {
        setToast(`✅ ${t.batch_code} 已撤销 · 采购单到货状态已回退`)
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
      <div className="max-w-[1400px] mx-auto space-y-6">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-3">
            <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" /> 返回 ERP</Button></Link>
            <div>
              <h1 className="text-2xl font-bold text-slate-900">入库记录</h1>
              <p className="text-sm text-slate-500">
                共 {batches.length} 批次 · 已筛选 {filtered.length} · 已撤销 {batches.filter(b => b.is_revoked).length}
              </p>
            </div>
          </div>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={fetchList} disabled={loading}>
              <RefreshCw className={`h-4 w-4 mr-1 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </Button>
            <Button size="sm" className="bg-emerald-600 hover:bg-emerald-700" onClick={() => router.push('/erp/inbound/apply')}>
              <Plus className="h-4 w-4 mr-1" /> 新建入库
            </Button>
          </div>
        </div>

        <div className="relative max-w-md">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
          <Input placeholder="搜索 库存编码 / 订单号 / 物料 / 供应商" value={query}
            onChange={e => setQuery(e.target.value)} className="pl-9" />
        </div>

        {toast && <div className="p-3 bg-slate-800 text-white rounded-md text-sm">{toast}</div>}
        {iqcError && <div className="text-sm text-amber-700">IQC 关联暂未读取成功，请刷新后核对。</div>}

        <Card className="border-none shadow-md">
          <CardContent className="p-0">
            {loading ? (
              <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 mx-auto animate-spin" /></div>
            ) : filtered.length === 0 ? (
              <div className="text-center py-16 text-slate-400 text-sm">
                {batches.length === 0 ? '暂无入库记录' : '无匹配结果'}
              </div>
            ) : (
              <div className="overflow-x-auto">
                {/* table-fixed + 定宽：否则长供应商名会被压成一字一行的竖排 */}
                <table className="w-full text-sm table-fixed min-w-[1040px]">
                  <colgroup>
                    <col className="w-[120px]" />{/* 库存编码 */}
                    <col className="w-[96px]" /> {/* 入库日期 */}
                    <col className="w-[116px]" />{/* 采购单 */}
                    <col />                      {/* 物料/供应商 自适应 */}
                    <col className="w-[76px]" /> {/* 入库 */}
                    <col className="w-[76px]" /> {/* 已出 */}
                    <col className="w-[76px]" /> {/* 在库 */}
                    <col className="w-[88px]" /> {/* QC */}
                    <col className="w-[76px]" /> {/* PDF */}
                    <col className="w-[56px]" /> {/* 操作 */}
                  </colgroup>
                  <thead>
                    <tr className="border-b bg-slate-50 text-slate-500">
                      <th className="text-left px-3 py-2.5 font-medium whitespace-nowrap">库存编码</th>
                      <th className="text-left px-3 py-2.5 font-medium whitespace-nowrap">入库日期</th>
                      <th className="text-left px-3 py-2.5 font-medium whitespace-nowrap">采购单</th>
                      <th className="text-left px-3 py-2.5 font-medium whitespace-nowrap">物料 / 供应商</th>
                      <th className="text-right px-3 py-2.5 font-medium whitespace-nowrap">入库</th>
                      <th className="text-right px-3 py-2.5 font-medium whitespace-nowrap">已出</th>
                      <th className="text-right px-3 py-2.5 font-medium whitespace-nowrap">在库</th>
                      <th className="text-center px-3 py-2.5 font-medium whitespace-nowrap">QC</th>
                      <th className="text-center px-3 py-2.5 font-medium whitespace-nowrap">PDF</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {filtered.map(b => {
                      const busy = busyId === b.batch_record_id
                      const rowCls = b.is_revoked ? 'border-b bg-slate-50/40 text-slate-400' : 'border-b hover:bg-slate-50/60'
                      const hasQc = b.qc_list && b.qc_list.length > 0
                      const qcHasDefect = hasQc && b.qc_list.some(q => q.defect_qty > 0)
                      return (
                        <tr key={b.batch_record_id} className={rowCls}>
                          <td className="px-3 py-2 align-middle">
                            <div className="flex items-center gap-1.5 whitespace-nowrap">
                              <span className={`font-mono text-xs font-medium ${b.is_revoked ? 'text-slate-400 line-through' : 'text-emerald-700'}`}>
                                {b.batch_code}{b.batch_number && <div className="text-xs text-slate-500">入库批号：{b.batch_number}</div>}
                              </span>
                              {b.is_revoked && <Badge className="bg-slate-200 text-slate-600 hover:bg-slate-200 text-[10px] px-1">撤销</Badge>}
                            </div>
                          </td>
                          <td className="px-3 py-2 align-middle text-xs whitespace-nowrap">{fmtDate(b.receive_date_ms)}</td>
                          <td className="px-3 py-2 align-middle font-mono text-xs truncate" title={b.order_no}>{b.order_no || '—'}</td>
                          {/* 物料 + 供应商合并一格：上行物料，下行供应商灰字，避免长厂名把列压成竖排 */}
                          <td className="px-3 py-2 align-middle">
                            <div className="truncate" title={b.material}>{b.material || '—'}</div>
                            <div className="truncate text-xs text-slate-400" title={b.supplier}>{b.supplier || '—'}</div>
                          </td>
                          <td className="px-3 py-2 align-middle text-right font-mono">{b.qty_in}</td>
                          <td className="px-3 py-2 align-middle text-right font-mono text-orange-600">{b.qty_out || '—'}</td>
                          <td className="px-3 py-2 align-middle text-right font-mono font-bold">{b.qty_stock}</td>
                          <td className="px-3 py-2 align-middle text-center">
                            {(() => {
                              const linked = nativeIqc.filter(q =>
                                q.receiving_context?.warehouse_batch_record_id === b.batch_record_id ||
                                q.receiving_context?.last_receipt?.response?.batch_record_id === b.batch_record_id)
                              if (linked.length) return <div className="space-y-1">{linked.map(q => (
                                <Link key={q.id} href={`/erp/iqc/inspect/${q.id}`}>
                                  <Badge className={`${q.evidence_gaps?.length || q.status === '待检' ? 'bg-amber-100 text-amber-700' : 'bg-slate-100 text-slate-700'} text-[10px] whitespace-nowrap px-1.5`}
                                    title={`${q.iqc_no || 'IQC'} · ${q.status}${q.evidence_gaps?.length ? ' · 待补：' + q.evidence_gaps.join('、') : ''}`}>
                                    {q.evidence_gaps?.length ? 'IQC待补' : q.status === '待检' ? 'IQC待检' : '查看IQC'}
                                  </Badge>
                                </Link>
                              ))}</div>
                              const iqc = parseIqcMark(b)
                              if (!hasQc && iqc) {
                                const bad = iqc.result && iqc.result !== '完全合格'
                                const badge = (
                                  <Badge className={`${bad ? 'bg-amber-100 text-amber-700 hover:bg-amber-100' : 'bg-emerald-100 text-emerald-700 hover:bg-emerald-100'} text-[10px] whitespace-nowrap px-1.5 cursor-pointer`}
                                    title={`IQC资料${iqc.n}件${iqc.result ? ' · ' + iqc.result : ''}(点击打开)`}>
                                    <ShieldCheck className="h-3 w-3 mr-0.5" /> IQC{iqc.n}件
                                  </Badge>
                                )
                                return iqc.urls[0]
                                  ? <a href={iqc.urls[0]} target="_blank" rel="noopener noreferrer">{badge}</a>
                                  : badge
                              }
                              return null
                            })() || (!hasQc ? (
                              <span className="text-slate-300 text-xs">—</span>
                            ) : qcHasDefect ? (
                              <Badge className="bg-amber-100 text-amber-700 hover:bg-amber-100 text-[10px] whitespace-nowrap px-1.5">
                                <ShieldCheck className="h-3 w-3 mr-0.5" /> 不良
                              </Badge>
                            ) : (
                              <Badge className="bg-emerald-100 text-emerald-700 hover:bg-emerald-100 text-[10px] whitespace-nowrap px-1.5">
                                <ShieldCheck className="h-3 w-3 mr-0.5" /> 已检
                              </Badge>
                            ))}
                          </td>
                          <td className="px-3 py-2 align-middle text-center">
                            {b.pdf_file_token ? (
                              <a href={`/api/erp/inbound/download-pdf?file_token=${b.pdf_file_token}`}
                                target="_blank" rel="noopener noreferrer">
                                <Badge className="bg-blue-100 text-blue-700 hover:bg-blue-200 text-[10px] cursor-pointer whitespace-nowrap">
                                  <Download className="h-3 w-3 mr-0.5" /> PDF
                                </Badge>
                              </a>
                            ) : <span className="text-slate-300 text-xs">—</span>}
                          </td>
                          <td className="px-2 py-2 align-middle text-right">
                            <Button variant="ghost" size="sm" title={b.is_revoked ? '已撤销' : '撤销入库'}
                              onClick={() => setRevokeTarget(b)} disabled={busy || b.is_revoked} className="h-8 w-8 p-0">
                              {busy
                                ? <Loader2 className="h-4 w-4 animate-spin" />
                                : <Trash2 className={`h-4 w-4 ${b.is_revoked ? 'text-slate-300' : 'text-red-500'}`} />}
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

      <Dialog open={!!revokeTarget} onOpenChange={o => !o && setRevokeTarget(null)}>
        <DialogContent>
          <DialogHeader><DialogTitle>确认撤销 {revokeTarget?.batch_code}？</DialogTitle></DialogHeader>
          <div className="text-sm text-slate-600 space-y-2">
            <div className="flex items-start gap-2 p-3 bg-amber-50 border border-amber-200 rounded-md">
              <AlertCircle className="h-4 w-4 text-amber-600 mt-0.5 shrink-0" />
              <div>撤销后：
                <ul className="list-disc ml-5 mt-1 space-y-0.5 text-xs">
                  <li>飞书仓库批次会打上 <b>[已撤销]</b> 标记（不会真删）</li>
                  <li>相关的来料检验记录也会标记撤销</li>
                  <li>采购单「是否到货」会根据剩余未撤销批次自动回退</li>
                </ul>
              </div>
            </div>
            <div className="text-slate-500">
              订单: <b>{revokeTarget?.order_no}</b> · 入库 <b>{revokeTarget?.qty_in}</b> · 已出 <b>{revokeTarget?.qty_out}</b>
            </div>
            {revokeTarget && revokeTarget.qty_out > 0 && (
              <div className="text-xs text-red-600 bg-red-50 rounded p-2">
                ⚠️ 注意：此批次已出库 {revokeTarget.qty_out} 件，撤销后库存会有负数，请谨慎操作
              </div>
            )}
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
