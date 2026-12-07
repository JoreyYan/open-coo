'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Loader2, Link2, CheckCircle2 } from 'lucide-react'

interface Candidate {
  batch_record_id: string; line_no: string; batch_no: string; model_no: string
  plan_qty: number | null; order_qty: number | null; actual_qty: number | null
}
interface UnlinkedInv {
  detail_record_id: string; invoice_no: string; customer_order_no: string
  product: string; part_no: string; qty: number | null; candidates: Candidate[]
}

export default function ReconcileInvPage() {
  const [items, setItems] = useState<UnlinkedInv[]>([])
  const [loading, setLoading] = useState(true)
  const [picked, setPicked] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState('')

  async function load() {
    setLoading(true)
    try {
      const d = await fetch('/api/erp/delivery/unlinked-invoices').then(r => r.json())
      if (d.success) {
        setItems(d.items || [])
        // 默认预选：候选唯一时自动选中
        const pre: Record<string, string> = {}
        for (const it of (d.items || [])) {
          if (it.candidates.length === 1) pre[it.detail_record_id] = it.candidates[0].batch_record_id
        }
        setPicked(pre)
      }
    } catch {} finally { setLoading(false) }
  }
  useEffect(() => { load() }, [])

  async function linkOne(it: UnlinkedInv) {
    const bid = picked[it.detail_record_id]
    if (!bid) return
    setBusy(it.detail_record_id)
    try {
      const d = await fetch('/api/erp/delivery/link-invoice-detail', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ detail_record_id: it.detail_record_id, batch_record_id: bid }),
      }).then(r => r.json())
      if (d.success) setItems(prev => prev.filter(x => x.detail_record_id !== it.detail_record_id))
      else alert(d.error || '关联失败')
    } finally { setBusy('') }
  }

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-4xl mx-auto space-y-4">
        <div className="flex items-center gap-3">
          <Link href="/erp/delivery"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" /> 返回交付计划</Button></Link>
          <div>
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2"><Link2 className="h-6 w-6 text-violet-600" /> 历史 INV 关联交付批次</h1>
            <p className="text-sm text-slate-500">同订单有多个项次/批次、机器定不到的，在这里手动指定 INV 对应哪个批次</p>
          </div>
        </div>

        {loading ? (
          <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
        ) : items.length === 0 ? (
          <div className="text-center py-16 text-emerald-600 text-sm"><CheckCircle2 className="h-6 w-6 mx-auto mb-2" />全部历史 INV 都已关联，没有待处理的</div>
        ) : (
          <div className="space-y-3">
            <div className="text-xs text-slate-400">{items.length} 条待手动关联</div>
            {items.map(it => (
              <div key={it.detail_record_id} className="bg-white rounded-lg shadow-sm p-4">
                <div className="flex items-center gap-2 flex-wrap mb-3">
                  <Badge className="bg-indigo-100 text-indigo-700 font-mono text-[11px]">{it.invoice_no || '(无INV号)'}</Badge>
                  <span className="font-mono font-semibold text-violet-700">{it.customer_order_no}</span>
                  <span className="text-sm text-slate-600">{it.product || it.part_no}</span>
                  <span className="text-sm text-slate-500">出货 <b className="font-mono text-slate-800">{it.qty}</b></span>
                </div>
                <div className="text-xs text-slate-400 mb-1.5">这张 INV 出的是哪个批次？</div>
                <div className="flex flex-wrap gap-2">
                  {it.candidates.map(c => {
                    const sel = picked[it.detail_record_id] === c.batch_record_id
                    return (
                      <button key={c.batch_record_id}
                        onClick={() => setPicked(p => ({ ...p, [it.detail_record_id]: c.batch_record_id }))}
                        className={`text-left rounded-md border px-3 py-1.5 text-xs ${sel ? 'border-violet-400 bg-violet-50 ring-1 ring-violet-200' : 'border-slate-200 hover:border-violet-300'}`}>
                        <div className="font-medium text-slate-700">项次 {c.line_no || '—'}{c.batch_no ? ` · 批${c.batch_no}` : ''}</div>
                        <div className="text-slate-400">{c.model_no} · 计划{c.plan_qty ?? '—'} · 已实交{c.actual_qty ?? 0}</div>
                      </button>
                    )
                  })}
                </div>
                <div className="flex justify-end mt-3">
                  <Button size="sm" onClick={() => linkOne(it)} disabled={!picked[it.detail_record_id] || busy === it.detail_record_id}
                    className="bg-violet-600 hover:bg-violet-700 gap-1">
                    {busy === it.detail_record_id ? <Loader2 className="h-4 w-4 animate-spin" /> : <Link2 className="h-4 w-4" />}关联
                  </Button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
