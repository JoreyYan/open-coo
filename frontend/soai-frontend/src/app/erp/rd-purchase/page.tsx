'use client'

import { useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Loader2, Search, FlaskConical } from 'lucide-react'

interface Proj {
  id: string; product_name: string; part_no: string; customer_part_no?: string
  stage: string; owner?: string
  rd_subitem_count: number; req_count: number; req_open: number; last_activity?: string
}

const STAGE_CLS: Record<string, string> = {
  '立项研发': 'bg-blue-100 text-blue-700',
  'DVT': 'bg-amber-100 text-amber-700',
  '量产': 'bg-emerald-100 text-emerald-700',
  '停产': 'bg-slate-200 text-slate-500',
}

export default function RdPurchasePage() {
  const [items, setItems] = useState<Proj[]>([])
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')
  const [q, setQ] = useState('')

  useEffect(() => {
    fetch('/api/erp/rd/projects').then(r => r.json()).then(d => {
      if (d.success) setItems(d.items || [])
      else setErr(d.error || '读取失败')
    }).catch(() => setErr('网络错误')).finally(() => setLoading(false))
  }, [])

  const view = useMemo(() => {
    const s = q.trim().toLowerCase()
    if (!s) return items
    return items.filter(p => [p.part_no, p.product_name, p.customer_part_no]
      .some(x => (x || '').toLowerCase().includes(s)))
  }, [items, q])

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-5xl mx-auto space-y-4">
        <div className="flex items-center gap-3 flex-wrap">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
          <div className="flex-1">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
              <FlaskConical className="h-6 w-6 text-teal-600" />研发物料采购
            </h1>
            <p className="text-sm text-slate-500">
              选一个项目料号 → 建研发子件（ZBR 序列，提交即批准）→ 填首次购买数量 → 直接进请购审批 → 采购单和交期都记在这个料号下
            </p>
          </div>
        </div>

        <div className="relative max-w-md">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
          <Input placeholder="搜 料号 / 项目名 / 客户料号" value={q} onChange={e => setQ(e.target.value)} className="pl-9 h-9 bg-white" />
        </div>

        {err && <div className="p-3 rounded-md bg-red-50 border border-red-200 text-sm text-red-700">{err}</div>}

        {loading ? <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
          : view.length === 0 ? <div className="text-center py-16 text-slate-400 text-sm">没有匹配的项目</div>
          : (
            <div className="grid sm:grid-cols-2 gap-3">
              {view.map(p => (
                <Link key={p.id} href={`/erp/rd-purchase/${p.id}`}
                  className="block bg-white rounded-xl shadow-sm border border-slate-100 hover:border-teal-300 hover:shadow-md transition-all p-4">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="font-mono text-lg font-bold text-teal-700">{p.part_no || '无料号'}</span>
                    <Badge className={`text-[10px] ${STAGE_CLS[p.stage] || ''}`}>{p.stage}</Badge>
                  </div>
                  <div className="text-sm text-slate-800 mt-0.5">{p.product_name}</div>
                  {p.customer_part_no && <div className="text-[11px] text-slate-400 font-mono">客户料号 {p.customer_part_no}</div>}
                  <div className="flex gap-3 mt-2 text-[11px]">
                    <span className="text-slate-500">研发子件 <b className="text-slate-800">{p.rd_subitem_count}</b></span>
                    <span className="text-slate-500">请购 <b className="text-slate-800">{p.req_count}</b></span>
                    {p.req_open > 0 && <span className="px-1.5 py-0.5 rounded bg-amber-100 text-amber-700">待审批 {p.req_open}</span>}
                  </div>
                </Link>
              ))}
            </div>
          )}
      </div>
    </div>
  )
}
