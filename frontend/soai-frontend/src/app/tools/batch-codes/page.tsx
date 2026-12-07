'use client'

import { useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Download, Hash, AlertCircle, Loader2, Search } from 'lucide-react'
import { getApiUrl } from '@/lib/api-config'
import { makeCode, downloadBatch } from '@/lib/serialCode'

// 一张委外单 = 从一张组合加工单(发给代工厂的采购单)拆出来的一批成品条码
interface WwRow {
  id: string
  ww_no: string
  po_no: string | null
  po_line_no: number | null
  supplier_name: string | null
  item_name: string | null
  zb_code: string | null
  service_project: string | null
  year: string
  gen: string
  seq_start: number
  qty: number
  url_prefix: string
  status: string
  first_code: string
  last_code: string
  note: string | null
  created_by: string | null
  created_at: string
}

export default function BatchCodesPage() {
  // 按负责人决定不要求登录(2026-10-22)。代工厂请用供应商门户 /supplier 的「委外单序号下载」,
  // 那里只列它自己的委外单
  const [items, setItems] = useState<WwRow[]>([])
  const [fetching, setFetching] = useState(false)
  const [err, setErr] = useState('')
  const [q, setQ] = useState('')

  useEffect(() => {
    setFetching(true)
    fetch(getApiUrl('/api/erp/ww/list'))
      .then(r => r.json())
      .then(d => {
        if (d.success) { setItems(d.items || []); setErr('') }
        else setErr(d.error || '读取失败')
      })
      .catch(() => setErr('网络错误'))
      .finally(() => setFetching(false))
  }, [])

  const shown = useMemo(() => {
    const k = q.trim().toLowerCase()
    if (!k) return items
    return items.filter(r =>
      [r.ww_no, r.po_no, r.supplier_name, r.item_name, r.zb_code, r.service_project, r.first_code, r.last_code]
        .some(v => (v || '').toLowerCase().includes(k)))
  }, [items, q])

  return (
    <div className="min-h-screen bg-slate-50 py-16 px-4">
      <div className="max-w-3xl mx-auto space-y-6">
        <div className="space-y-2">
          <div className="flex items-center gap-3">
            <div className="p-2 rounded-lg bg-teal-50 text-teal-600">
              <Hash className="w-5 h-5" />
            </div>
            <h1 className="text-2xl font-semibold text-slate-900">批次条码下载</h1>
          </div>
          <p className="text-slate-600 text-sm">
            一张委外单是一批成品条码,由发给代工厂的组合加工单按批拆出(ERP「采购系统 → 开委外生成单」)。
            二维码里装的是网址加序号本身,明码刻在旁边,镭射后扫一下比对末 9 位即可核对。
          </p>
        </div>

        <div className="relative">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
          <Input className="pl-9" placeholder="搜委外单号 / 组合加工单号 / 代工厂 / 标的 / 项目 / 序号"
            value={q} onChange={e => setQ(e.target.value)} />
        </div>

        {err && (
          <Alert variant="destructive">
            <AlertCircle className="h-4 w-4" />
            <AlertTitle>读取委外单失败</AlertTitle>
            <AlertDescription>{err}</AlertDescription>
          </Alert>
        )}

        {fetching ? (
          <div className="flex items-center gap-2 text-sm text-slate-500"><Loader2 className="h-4 w-4 animate-spin" />读取中…</div>
        ) : !err && shown.length === 0 ? (
          <Card>
            <CardContent className="py-10 text-center text-sm text-slate-500 space-y-3">
              <p>{items.length === 0 ? '还没有委外单。' : '没有匹配的委外单。'}</p>
              {items.length === 0 && (
                <Button asChild variant="outline">
                  <Link href="/erp/procurement/ww-new">去开委外生成单</Link>
                </Button>
              )}
            </CardContent>
          </Card>
        ) : (
          shown.map(r => {
            // 自检:前端自己算的首末号必须和后端给的一致。两边算法哪天有人只改了一边,
            // 这里会拦下下载——宁可发不出去,也不能把算错的号送去镭射
            const mineFirst = makeCode(r.year, r.gen, r.seq_start)
            const mineLast = makeCode(r.year, r.gen, r.seq_start + r.qty - 1)
            const consistent = mineFirst === r.first_code && mineLast === r.last_code
            const voided = r.status === '作废'
            const canDownload = consistent && !voided
            return (
              <Card key={r.id}>
                <CardHeader className="pb-3">
                  <div className="flex items-center justify-between gap-3 flex-wrap">
                    <CardTitle className="text-lg font-mono">{r.ww_no}</CardTitle>
                    <div className="flex items-center gap-2">
                      <Badge variant="secondary">{r.qty} 个</Badge>
                      {voided && <Badge variant="destructive">作废</Badge>}
                    </div>
                  </div>
                  <CardDescription>
                    组合加工单 <span className="font-mono">{r.po_no || '-'}</span>
                    {r.po_line_no && r.po_line_no > 1 ? ` 第 ${r.po_line_no} 行` : ''}
                    {r.supplier_name ? ` · ${r.supplier_name}` : ''}
                    {r.item_name ? ` · ${r.item_name}` : ''}
                    {r.zb_code ? ` (${r.zb_code})` : ''}
                    {r.service_project ? ` · 项目 ${r.service_project}` : ''}
                  </CardDescription>
                </CardHeader>
                <CardContent className="space-y-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge variant="outline" className="font-mono">首 {r.first_code}</Badge>
                    <Badge variant="outline" className="font-mono">末 {r.last_code}</Badge>
                    <span className="text-xs text-slate-400">
                      {String(r.created_at || '').slice(0, 10)}{r.created_by ? ` · ${r.created_by}` : ''}
                    </span>
                  </div>
                  {r.note && <p className="text-xs text-slate-500">备注:{r.note}</p>}
                  {!consistent && (
                    <p className="text-xs text-red-600">
                      前后端号码算法不一致(页面算出 {mineFirst} / {mineLast}),已暂停下载,请联系管理员。
                    </p>
                  )}
                  <div className="flex flex-wrap gap-2">
                    <Button size="sm" disabled={!canDownload} onClick={() => downloadBatch(r, 'csv')}>
                      <Download className="w-4 h-4 mr-1" />CSV(网址 + 序号)
                    </Button>
                    <Button size="sm" variant="outline" disabled={!canDownload} onClick={() => downloadBatch(r, 'url')}>
                      <Download className="w-4 h-4 mr-1" />TXT 只要网址
                    </Button>
                    <Button size="sm" variant="outline" disabled={!canDownload} onClick={() => downloadBatch(r, 'code')}>
                      <Download className="w-4 h-4 mr-1" />TXT 只要序号
                    </Button>
                  </div>
                  <p className="text-[11px] text-slate-400">交接单核对首号、末号、数量三项,能挡住整批拿错文件这一类错。</p>
                </CardContent>
              </Card>
            )
          })
        )}
      </div>
    </div>
  )
}
