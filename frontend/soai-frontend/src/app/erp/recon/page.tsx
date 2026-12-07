'use client'

import { useEffect, useState, useCallback } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import ReceiptConfirm, { type ReceiptTarget } from '@/components/erp/ReceiptConfirm'
import { ArrowLeft, Loader2, RefreshCw, Scale, ChevronLeft, ChevronDown, ChevronRight, CheckCircle2 } from 'lucide-react'

/* ---------- 类型 ---------- */
interface Aging {
  not_due: number; d0_30: number; d31_60: number; d61_90: number; d90p: number
  due_total: number; max_overdue: number
  settled?: number; no_terms?: number
}
interface ApRow {
  feishu_record_id: string; name: string; code: string
  payment_method: string; monthly_days: number | null
  total_amount: number; due_amount: number; next_due: string | null
  shipments: number; unconfirmed_shipments: number
  entries: number; unpriced: number; last_date: string | null
  aging: Aging
}
interface ArRow {
  customer: string; invoiced: number; due: number; not_due: number
  prepay: number; no_terms: number; count: number
  max_overdue_days: number; unpriced_lines: number
  last_date?: string | null; aging: Aging
}
interface FcInvoice {
  claim_invoice_no?: string | null
  claim_date?: string | null
  invoice_no: string; customer: string; ship_date: string | null
  settle_date: string | null; due_date: string | null; amount: number
  orders: string[]; products: string[]; overdue_days: number
}
interface Forecast {
  month: string; amount: number; count: number; overdue: boolean
  by_customer: { customer: string; amount: number }[]
  invoices: FcInvoice[]
}
interface ApLine {
  date: string | null; batch_code: string; order_no: string
  zb_code: string; material: string; product: string; part_no: string
  qty: number; unit_price: number | null; amount: number | null
  priced: boolean; price_src: string; balance: number
}
interface ArLine {
  claim_invoice_no?: string | null
  claim_date?: string | null
  claim_adjustment?: number
  invoice_no: string; ship_date: string | null; amount: number; qty: number
  orders: string[]; products: string[]
  terms_raw: string; terms_kind: string; settle_date: string | null
  due_date: string | null; status: string; overdue_days: number
  unpriced_lines: number; balance: number; due_month: string | null
}

/* ---------- 格式 ---------- */
const money = (n?: number | null, blankZero = true) =>
  n === null || n === undefined ? '' :
    (n === 0 && blankZero) ? '' :
      n.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const qtyFmt = (n?: number | null) =>
  n === null || n === undefined ? '' : n.toLocaleString('zh-CN', { maximumFractionDigits: 3 })

const TH = 'px-2.5 py-2 font-medium text-slate-600 whitespace-nowrap'
const TD = 'px-2.5 py-1.5 border-b border-slate-100 whitespace-nowrap'
const NUM = 'text-right tabular-nums font-mono'

export default function ReconPage() {
  const [tab, setTab] = useState<'ap' | 'ar'>('ap')
  const [ap, setAp] = useState<ApRow[] | null>(null)
  const [ar, setAr] = useState<ArRow[] | null>(null)
  const [fc, setFc] = useState<Forecast[]>([])
  const [noDue, setNoDue] = useState<{ amount: number; count: number }>({ amount: 0, count: 0 })
  const [openFc, setOpenFc] = useState<Set<string>>(new Set())
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')
  // 明细账
  // 回款:已回款汇总 + 当前正在确认的那张 INVOICE
  const [got, setGot] = useState<Record<string, { received: number; count: number; last_date: string }>>({})
  const [rcTarget, setRcTarget] = useState<ReceiptTarget | null>(null)
  const loadGot = useCallback(() => {
    fetch('/api/erp/ar/summary').then(r => r.json())
      .then(d => { if (d.success) setGot(d.items || {}) }).catch(() => {})
  }, [])
  useEffect(() => { loadGot() }, [loadGot])

  const [detail, setDetail] = useState<{ kind: 'ap' | 'ar'; id: string; name: string } | null>(null)
  const [dLoading, setDLoading] = useState(false)
  const [apLines, setApLines] = useState<ApLine[]>([])
  const [arLines, setArLines] = useState<ArLine[]>([])
  const [dMeta, setDMeta] = useState<Record<string, unknown>>({})

  const load = useCallback(async (which: 'ap' | 'ar', force = false) => {
    if (which === 'ap' && ap && !force) return
    if (which === 'ar' && ar && !force) return
    setLoading(true); setErr('')
    try {
      const url = which === 'ap' ? '/api/erp/recon/overview' : '/api/erp/customer-recon/overview'
      const d = await fetch(url).then(r => r.json())
      if (!d.success) throw new Error(d.error || '加载失败')
      if (which === 'ap') setAp(d.items || [])
      else { setAr(d.items || []); setFc(d.forecast || []); setNoDue(d.no_due_date || { amount: 0, count: 0 }) }
    } catch (e) { setErr(String(e instanceof Error ? e.message : e)) }
    finally { setLoading(false) }
  }, [ap, ar])

  // 支持 /erp/recon?tab=ar 直达应收(用 location 而非 useSearchParams,免 Suspense 包装)
  useEffect(() => {
    if (typeof window !== 'undefined' &&
        new URLSearchParams(window.location.search).get('tab') === 'ar') setTab('ar')
  }, [])

  useEffect(() => { load(tab) }, [tab, load])

  async function openDetail(kind: 'ap' | 'ar', id: string, name: string) {
    setDetail({ kind, id, name }); setDLoading(true); setApLines([]); setArLines([]); setDMeta({})
    try {
      if (kind === 'ap') {
        const d = await fetch(`/api/erp/recon/statement?sid=${encodeURIComponent(id)}`).then(r => r.json())
        if (d.success) { setApLines(d.lines || []); setDMeta(d) }
      } else {
        const d = await fetch(`/api/erp/customer-recon/invoices?customer=${encodeURIComponent(id)}`).then(r => r.json())
        if (d.success) { setArLines(d.items || []); setDMeta(d) }
      }
    } finally { setDLoading(false) }
  }

  const payTerm = (r: ApRow) => r.payment_method === '月结' ? `月结${r.monthly_days}天` : (r.payment_method || '未设置')

  /* 合计 */
  const sum = <T,>(rows: T[], f: (x: T) => number) => rows.reduce((a, b) => a + (f(b) || 0), 0)

  /* ---------- 明细账 ---------- */
  if (detail) {
    const isAp = detail.kind === 'ap'
    return (
      <div className="min-h-screen bg-slate-100 py-6 px-4">
        <div className="max-w-[1400px] mx-auto">
          <div className="flex items-center gap-3 mb-4">
            <Button variant="ghost" size="sm" className="gap-1" onClick={() => setDetail(null)}>
              <ChevronLeft className="h-4 w-4" />返回总账
            </Button>
            <div>
              <h1 className="text-lg font-bold text-slate-900">
                {isAp ? '应付账款明细账' : '应收账款明细账'} · {detail.name}
              </h1>
              <p className="text-xs text-slate-500">
                {isAp
                  ? `付款条件 ${dMeta.payment_method || '—'}${dMeta.monthly_days ? ` ${dMeta.monthly_days}天` : ''} · 以我方确认收货(入库)为记账依据`
                  : '以出货 INVOICE 为记账依据 · 暂无回款记录,余额=累计已开票'}
              </p>
            </div>
          </div>

          <div className="bg-white border border-slate-200 rounded-md overflow-x-auto">
            {dLoading ? <div className="py-16 text-center text-slate-400"><Loader2 className="h-5 w-5 animate-spin mx-auto" /></div>
              : isAp ? (
                <table className="w-full text-[13px]">
                  <thead className="bg-slate-100 border-b border-slate-300">
                    <tr>
                      <th className={`${TH} text-left`}>日期</th>
                      <th className={`${TH} text-left`}>入库批次</th>
                      <th className={`${TH} text-left`}>采购单号</th>
                      <th className={`${TH} text-left`}>摘要(物料/服务)</th>
                      <th className={`${TH} text-left`}>料号</th>
                      <th className={`${TH} text-right`}>数量</th>
                      <th className={`${TH} text-right`}>单价</th>
                      <th className={`${TH} text-right`}>应付发生额</th>
                      <th className={`${TH} text-right`}>已付</th>
                      <th className={`${TH} text-right`}>余额</th>
                    </tr>
                  </thead>
                  <tbody>
                    {apLines.map((l, i) => (
                      <tr key={i} className="hover:bg-amber-50/40">
                        <td className={`${TD} font-mono text-slate-600`}>{l.date || '—'}</td>
                        <td className={`${TD} font-mono text-xs text-slate-500`}>{l.batch_code || '—'}</td>
                        <td className={`${TD} font-mono text-xs text-slate-500`}>{l.order_no || '—'}</td>
                        <td className={`${TD} max-w-[280px] truncate`} title={l.product || l.material}>{l.product || l.material || '—'}</td>
                        <td className={`${TD} font-mono text-xs text-slate-400`}>{l.part_no || l.zb_code || ''}</td>
                        <td className={`${TD} ${NUM}`}>{qtyFmt(l.qty)}</td>
                        <td className={`${TD} ${NUM} ${l.price_src === '采购单' ? 'text-amber-600' : 'text-slate-600'}`}>
                          {l.unit_price === null ? <span className="text-red-500">无价</span> : money(l.unit_price, false)}
                        </td>
                        <td className={`${TD} ${NUM} text-slate-900`}>{money(l.amount)}</td>
                        <td className={`${TD} ${NUM} text-slate-300`}>—</td>
                        <td className={`${TD} ${NUM} font-semibold text-slate-800`}>{money(l.balance)}</td>
                      </tr>
                    ))}
                    {apLines.length === 0 && <tr><td colSpan={10} className="py-12 text-center text-slate-400 text-sm">无往来记录</td></tr>}
                  </tbody>
                  {apLines.length > 0 && (
                    <tfoot className="bg-slate-50 border-t-2 border-slate-300 font-semibold">
                      <tr>
                        <td className="px-2.5 py-2" colSpan={5}>本期合计 · {apLines.length} 笔</td>
                        <td className={`px-2.5 py-2 ${NUM}`}>{qtyFmt(sum(apLines, l => l.qty))}</td>
                        <td />
                        <td className={`px-2.5 py-2 ${NUM}`}>{money(sum(apLines, l => l.amount || 0))}</td>
                        <td className={`px-2.5 py-2 ${NUM} text-slate-300`}>—</td>
                        <td className={`px-2.5 py-2 ${NUM}`}>{money(apLines[apLines.length - 1]?.balance)}</td>
                      </tr>
                    </tfoot>
                  )}
                </table>
              ) : (
                <table className="w-full text-[13px]">
                  <thead className="bg-slate-100 border-b border-slate-300">
                    <tr>
                      <th className={`${TH} text-left`}>出货日期</th>
                      <th className={`${TH} text-left`}>INVOICE 号</th>
                      <th className={`${TH} text-left`}>客户订单号</th>
                      <th className={`${TH} text-left`}>摘要(品名)</th>
                      <th className={`${TH} text-right`}>数量</th>
                      <th className={`${TH} text-right`}>应收发生额</th>
                      <th className={`${TH} text-left`}>付款条件</th>
                      <th className={`${TH} text-left`}>结帐日</th>
                      <th className={`${TH} text-left`}>到期日</th>
                      <th className={`${TH} text-right`}>逾期</th>
                      <th className={`${TH} text-right`}>余额</th>
                    </tr>
                  </thead>
                  <tbody>
                    {arLines.map((l, i) => (
                      <tr key={i} className="hover:bg-amber-50/40">
                        <td className={`${TD} font-mono text-slate-600`}>{l.ship_date || '—'}</td>
                        <td className={`${TD} font-mono text-xs`}>{l.claim_invoice_no || l.invoice_no || '—'}{l.claim_invoice_no && <div className="text-slate-400">原INV：{l.invoice_no} · 重开日 {l.claim_date}</div>}</td>
                        <td className={`${TD} font-mono text-xs text-slate-500 max-w-[140px] truncate`} title={l.orders.join(', ')}>{l.orders.join(', ') || '—'}</td>
                        <td className={`${TD} max-w-[260px] truncate`} title={l.products.join(', ')}>{l.products.join(', ') || '—'}</td>
                        <td className={`${TD} ${NUM}`}>{qtyFmt(l.qty)}</td>
                        <td className={`${TD} ${NUM} text-slate-900`}>{money(l.amount)}</td>
                        <td className={`${TD} text-xs text-slate-500 max-w-[150px] truncate`} title={l.terms_raw}>{l.terms_raw || '未设置'}</td>
                        <td className={`${TD} font-mono text-xs text-slate-500`}>{l.settle_date || '—'}</td>
                        <td className={`${TD} font-mono text-xs ${l.status === '已到期' ? 'text-red-600 font-semibold' : 'text-slate-600'}`}>{l.due_date || '—'}</td>
                        <td className={`${TD} ${NUM} ${l.overdue_days > 0 ? 'text-red-600 font-semibold' : 'text-slate-300'}`}>{l.overdue_days > 0 ? `${l.overdue_days}天` : '—'}</td>
                        <td className={`${TD} ${NUM} font-semibold text-slate-800`}>{money(l.balance)}</td>
                      </tr>
                    ))}
                    {arLines.length === 0 && <tr><td colSpan={11} className="py-12 text-center text-slate-400 text-sm">无往来记录</td></tr>}
                  </tbody>
                  {arLines.length > 0 && (
                    <tfoot className="bg-slate-50 border-t-2 border-slate-300 font-semibold">
                      <tr>
                        <td className="px-2.5 py-2" colSpan={4}>本期合计 · {arLines.length} 张</td>
                        <td className={`px-2.5 py-2 ${NUM}`}>{qtyFmt(sum(arLines, l => l.qty))}</td>
                        <td className={`px-2.5 py-2 ${NUM}`}>{money(sum(arLines, l => l.amount))}</td>
                        <td colSpan={4} />
                        <td className={`px-2.5 py-2 ${NUM}`}>{money(arLines[arLines.length - 1]?.balance)}</td>
                      </tr>
                    </tfoot>
                  )}
                </table>
              )}
          </div>
        </div>
      </div>
    )
  }

  /* ---------- 总账 ---------- */
  const rowsAp = ap || []
  const rowsAr = ar || []
  const agingCols = ['未到期', '逾期 ≤30天', '31-60天', '61-90天', '90天以上']

  return (
    <div className="min-h-screen bg-slate-100 py-6 px-4">
      <div className="max-w-[1500px] mx-auto space-y-4">
        <div className="flex items-center gap-3">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
          <div className="flex-1">
            <h1 className="text-xl font-bold text-slate-900 flex items-center gap-2">
              <Scale className="h-5 w-5 text-teal-600" />往来对账 · 总账
            </h1>
            <p className="text-xs text-slate-500">
              {tab === 'ap'
                ? '应付：以我方确认收货(入库)×采购单价记账，月结按收货当月月底+N天定应结日'
                : '应收：以出货 INVOICE 记账 · 当月25日结帐当月货，账期按月数往后推、月底打款（如 7/15 的 INV → 7/25 结帐 → 9/30 到款）· 系统暂无回款数据，只列已开票/已到期/逾期'}
            </p>
          </div>
          <Button onClick={() => load(tab, true)} size="sm" variant="outline" disabled={loading} className="gap-1">
            <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} />刷新
          </Button>
        </div>

        {/* 科目切换 */}
        <div className="flex gap-1 border-b border-slate-300">
          {([['ap', '应付账款（供应商）'], ['ar', '应收账款（客户）']] as const).map(([k, label]) => (
            <button key={k} onClick={() => setTab(k)}
              className={`px-4 py-2 text-sm font-medium -mb-px border-b-2 transition-colors ${tab === k
                ? 'border-teal-600 text-teal-700 bg-white rounded-t' : 'border-transparent text-slate-500 hover:text-slate-700'}`}>
              {label}
            </button>
          ))}
        </div>

        {err && <div className="bg-red-50 border border-red-200 text-red-700 text-sm rounded px-3 py-2">{err}</div>}

        {/* 回款预测:按打款月看每月能收到多少 */}
        {tab === 'ar' && !loading && fc.length > 0 && (() => {
          const peak = Math.max(...fc.map(f => f.amount), 1)
          const future = fc.filter(f => !f.overdue)
          const past = fc.filter(f => f.overdue)
          return (
            <div className="bg-white border border-slate-200 rounded-md">
              <div className="px-3 py-2 border-b border-slate-200 bg-slate-50 flex items-baseline gap-3 flex-wrap">
                <span className="text-sm font-semibold text-slate-800">预计回款（按打款月）</span>
                <span className="text-xs text-slate-500">未来待收 <b className="font-mono text-emerald-700">
                  {money(future.reduce((a, b) => a + b.amount, 0), false)}</b></span>
                {past.length > 0 && <span className="text-xs text-slate-500">已过打款月未收 <b className="font-mono text-red-600">
                  {money(past.reduce((a, b) => a + b.amount, 0), false)}</b></span>}
                {noDue.count > 0 && <span className="text-xs text-slate-400">另有 {noDue.count} 张无账期 {money(noDue.amount, false)}</span>}
              </div>
              <table className="w-full text-[13px]">
                <thead className="bg-white border-b border-slate-200">
                  <tr>
                    <th className={`${TH} text-left w-28`}>打款月</th>
                    <th className={`${TH} text-right w-36`}>预计回款</th>
                    <th className={`${TH} text-right w-16`}>张数</th>
                    <th className={`${TH} text-left`}>构成</th>
                  </tr>
                </thead>
                <tbody>
                  {fc.map(f => {
                    const isOpen = openFc.has(f.month)
                    return (
                      <FcRows key={f.month} f={f} isOpen={isOpen} peak={peak} got={got}
                        onConfirm={v => setRcTarget({
                          invoice_no: v.claim_invoice_no || v.invoice_no, customer: v.customer,
                          amount: v.amount, received: got[v.invoice_no]?.received || 0,
                        })}
                        onToggle={() => setOpenFc(p => {
                          const n = new Set(p); n.has(f.month) ? n.delete(f.month) : n.add(f.month); return n
                        })} />
                    )
                  })}
                </tbody>
                <tfoot className="bg-slate-50 border-t-2 border-slate-300 font-semibold">
                  <tr>
                    <td className="px-2.5 py-2">合计</td>
                    <td className={`px-2.5 py-2 ${NUM}`}>{money(fc.reduce((a, b) => a + b.amount, 0))}</td>
                    <td className={`px-2.5 py-2 ${NUM}`}>{fc.reduce((a, b) => a + b.count, 0)}</td>
                    <td />
                  </tr>
                </tfoot>
              </table>
            </div>
          )
        })()}

        {loading ? <div className="py-20 text-center text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
          : (
            <div className="bg-white border border-slate-200 rounded-md overflow-x-auto">
              {tab === 'ap' ? (
                <table className="w-full text-[13px]">
                  <thead className="bg-slate-100 border-b border-slate-300">
                    <tr>
                      <th className={`${TH} text-left`}>往来单位</th>
                      <th className={`${TH} text-left`}>编码</th>
                      <th className={`${TH} text-left`}>付款条件</th>
                      <th className={`${TH} text-right`}>笔数</th>
                      <th className={`${TH} text-left`}>最近发生</th>
                      <th className={`${TH} text-right border-l border-slate-200`}>累计发生额</th>
                      {agingCols.map(c => <th key={c} className={`${TH} text-right`}>{c}</th>)}
                      <th className={`${TH} text-right border-l border-slate-200`}>已到期未结</th>
                      <th className={`${TH} text-right`}>预付/已结清</th>
                      <th className={`${TH} text-left`}>下一结算</th>
                      <th className={`${TH} text-left`}>待确认发料</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rowsAp.map(r => (
                      <tr key={r.feishu_record_id} className="hover:bg-amber-50/40 cursor-pointer"
                        onClick={() => openDetail('ap', r.feishu_record_id, r.name)}>
                        <td className={`${TD} font-medium text-slate-900`}>{r.name}</td>
                        <td className={`${TD} font-mono text-xs text-slate-400`}>{r.code || ''}</td>
                        <td className={`${TD} text-xs text-slate-500`}>{payTerm(r)}</td>
                        <td className={`${TD} ${NUM} text-slate-500`}>{r.entries || ''}
                          {r.unpriced > 0 && <span className="text-amber-600 text-xs"> ({r.unpriced}无价)</span>}</td>
                        <td className={`${TD} font-mono text-xs text-slate-500`}>{r.last_date || '—'}</td>
                        <td className={`${TD} ${NUM} border-l border-slate-100 text-slate-900 font-medium`}>{money(r.total_amount)}</td>
                        <td className={`${TD} ${NUM} text-slate-600`}>{money(r.aging?.not_due)}</td>
                        <td className={`${TD} ${NUM} text-amber-700`}>{money(r.aging?.d0_30)}</td>
                        <td className={`${TD} ${NUM} text-orange-700`}>{money(r.aging?.d31_60)}</td>
                        <td className={`${TD} ${NUM} text-red-600`}>{money(r.aging?.d61_90)}</td>
                        <td className={`${TD} ${NUM} text-red-700 font-semibold`}>{money(r.aging?.d90p)}</td>
                        <td className={`${TD} ${NUM} border-l border-slate-100 ${r.due_amount > 0 ? 'text-red-600 font-semibold' : 'text-slate-300'}`}>
                          {r.due_amount > 0 ? money(r.due_amount) : '—'}</td>
                        <td className={`${TD} ${NUM} text-slate-400 text-xs`}
                          title={`发货前已结清 ${money(r.aging?.settled, false)} · 条款未设置 ${money(r.aging?.no_terms, false)}`}>
                          {money((r.aging?.settled || 0) + (r.aging?.no_terms || 0))}</td>
                        <td className={`${TD} font-mono text-xs text-slate-500`}>{r.next_due || '—'}</td>
                        <td className={`${TD} text-xs`}>
                          {r.unconfirmed_shipments > 0
                            ? <span className="text-amber-700">{r.unconfirmed_shipments} / {r.shipments} 笔</span>
                            : <span className="text-slate-300">—</span>}
                        </td>
                      </tr>
                    ))}
                    {rowsAp.length === 0 && <tr><td colSpan={15} className="py-12 text-center text-slate-400 text-sm">无往来单位</td></tr>}
                  </tbody>
                  {rowsAp.length > 0 && (
                    <tfoot className="bg-slate-50 border-t-2 border-slate-300 font-semibold">
                      <tr>
                        <td className="px-2.5 py-2" colSpan={5}>合计 · {rowsAp.length} 家</td>
                        <td className={`px-2.5 py-2 ${NUM} border-l border-slate-200`}>{money(sum(rowsAp, r => r.total_amount))}</td>
                        <td className={`px-2.5 py-2 ${NUM}`}>{money(sum(rowsAp, r => r.aging?.not_due || 0))}</td>
                        <td className={`px-2.5 py-2 ${NUM} text-amber-700`}>{money(sum(rowsAp, r => r.aging?.d0_30 || 0))}</td>
                        <td className={`px-2.5 py-2 ${NUM} text-orange-700`}>{money(sum(rowsAp, r => r.aging?.d31_60 || 0))}</td>
                        <td className={`px-2.5 py-2 ${NUM} text-red-600`}>{money(sum(rowsAp, r => r.aging?.d61_90 || 0))}</td>
                        <td className={`px-2.5 py-2 ${NUM} text-red-700`}>{money(sum(rowsAp, r => r.aging?.d90p || 0))}</td>
                        <td className={`px-2.5 py-2 ${NUM} border-l border-slate-200 text-red-600`}>{money(sum(rowsAp, r => r.due_amount))}</td>
                        <td className={`px-2.5 py-2 ${NUM} text-slate-400`}>{money(sum(rowsAp, r => (r.aging?.settled || 0) + (r.aging?.no_terms || 0)))}</td>
                        <td colSpan={2} />
                      </tr>
                    </tfoot>
                  )}
                </table>
              ) : (
                <table className="w-full text-[13px]">
                  <thead className="bg-slate-100 border-b border-slate-300">
                    <tr>
                      <th className={`${TH} text-left`}>往来单位</th>
                      <th className={`${TH} text-right`}>单据数</th>
                      <th className={`${TH} text-left`}>最近出货</th>
                      <th className={`${TH} text-right border-l border-slate-200`}>累计已开票</th>
                      {agingCols.map(c => <th key={c} className={`${TH} text-right`}>{c}</th>)}
                      <th className={`${TH} text-right border-l border-slate-200`}>已到期未结</th>
                      <th className={`${TH} text-right`}>最长逾期</th>
                      <th className={`${TH} text-right`}>预付/无账期</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rowsAr.map(r => (
                      <tr key={r.customer} className="hover:bg-amber-50/40 cursor-pointer"
                        onClick={() => openDetail('ar', r.customer, r.customer)}>
                        <td className={`${TD} font-medium text-slate-900`}>{r.customer}</td>
                        <td className={`${TD} ${NUM} text-slate-500`}>{r.count || ''}
                          {r.unpriced_lines > 0 && <span className="text-amber-600 text-xs"> ({r.unpriced_lines}无价)</span>}</td>
                        <td className={`${TD} font-mono text-xs text-slate-500`}>{r.last_date || '—'}</td>
                        <td className={`${TD} ${NUM} border-l border-slate-100 text-slate-900 font-medium`}>{money(r.invoiced)}</td>
                        <td className={`${TD} ${NUM} text-slate-600`}>{money(r.aging?.not_due)}</td>
                        <td className={`${TD} ${NUM} text-amber-700`}>{money(r.aging?.d0_30)}</td>
                        <td className={`${TD} ${NUM} text-orange-700`}>{money(r.aging?.d31_60)}</td>
                        <td className={`${TD} ${NUM} text-red-600`}>{money(r.aging?.d61_90)}</td>
                        <td className={`${TD} ${NUM} text-red-700 font-semibold`}>{money(r.aging?.d90p)}</td>
                        <td className={`${TD} ${NUM} border-l border-slate-100 ${r.due > 0 ? 'text-red-600 font-semibold' : 'text-slate-300'}`}>
                          {r.due > 0 ? money(r.due) : '—'}</td>
                        <td className={`${TD} ${NUM} ${r.max_overdue_days > 0 ? 'text-red-600' : 'text-slate-300'}`}>
                          {r.max_overdue_days > 0 ? `${r.max_overdue_days}天` : '—'}</td>
                        <td className={`${TD} ${NUM} text-slate-400 text-xs`}>{money((r.prepay || 0) + (r.no_terms || 0))}</td>
                      </tr>
                    ))}
                    {rowsAr.length === 0 && <tr><td colSpan={12} className="py-12 text-center text-slate-400 text-sm">无往来单位</td></tr>}
                  </tbody>
                  {rowsAr.length > 0 && (
                    <tfoot className="bg-slate-50 border-t-2 border-slate-300 font-semibold">
                      <tr>
                        <td className="px-2.5 py-2" colSpan={3}>合计 · {rowsAr.length} 家</td>
                        <td className={`px-2.5 py-2 ${NUM} border-l border-slate-200`}>{money(sum(rowsAr, r => r.invoiced))}</td>
                        <td className={`px-2.5 py-2 ${NUM}`}>{money(sum(rowsAr, r => r.aging?.not_due || 0))}</td>
                        <td className={`px-2.5 py-2 ${NUM} text-amber-700`}>{money(sum(rowsAr, r => r.aging?.d0_30 || 0))}</td>
                        <td className={`px-2.5 py-2 ${NUM} text-orange-700`}>{money(sum(rowsAr, r => r.aging?.d31_60 || 0))}</td>
                        <td className={`px-2.5 py-2 ${NUM} text-red-600`}>{money(sum(rowsAr, r => r.aging?.d61_90 || 0))}</td>
                        <td className={`px-2.5 py-2 ${NUM} text-red-700`}>{money(sum(rowsAr, r => r.aging?.d90p || 0))}</td>
                        <td className={`px-2.5 py-2 ${NUM} border-l border-slate-200 text-red-600`}>{money(sum(rowsAr, r => r.due))}</td>
                        <td />
                        <td className={`px-2.5 py-2 ${NUM} text-slate-400`}>{money(sum(rowsAr, r => (r.prepay || 0) + (r.no_terms || 0)))}</td>
                      </tr>
                    </tfoot>
                  )}
                </table>
              )}
            </div>
          )}
        <p className="text-xs text-slate-400">点任一行进入该单位的明细账 · 金额单位：元</p>
      </div>

      {rcTarget && (
        <ReceiptConfirm target={rcTarget}
          onClose={() => setRcTarget(null)}
          onDone={() => { loadGot(); load('ar', true) }} />
      )}
    </div>
  )
}

/* 回款预测的一个月:一行汇总 + 展开后逐张 INV(每笔钱是哪几张单带来的) */
function FcRows({ f, isOpen, peak, onToggle, got, onConfirm }: {
  f: Forecast; isOpen: boolean; peak: number; onToggle: () => void
  got: Record<string, { received: number; count: number; last_date: string }>
  onConfirm: (v: FcInvoice) => void
}) {
  return (
    <>
      <tr className={`${f.overdue ? 'bg-red-50/40' : ''} cursor-pointer hover:bg-amber-50/40`} onClick={onToggle}>
        <td className={`${TD} font-mono ${f.overdue ? 'text-red-700 font-semibold' : 'text-slate-700'}`}>
          <span className="inline-flex items-center gap-1">
            {isOpen ? <ChevronDown className="h-3.5 w-3.5 text-slate-400" />
              : <ChevronRight className="h-3.5 w-3.5 text-slate-400" />}
            {f.month}
          </span>
          {f.overdue && <span className="ml-1 text-[10px] font-sans">未收</span>}
        </td>
        <td className={`${TD} ${NUM} ${f.overdue ? 'text-red-600 font-semibold' : 'text-slate-900 font-medium'}`}>
          {money(f.amount)}
        </td>
        <td className={`${TD} ${NUM} text-slate-500`}>{f.count}</td>
        <td className={`${TD} w-full`}>
          <div className="flex items-center gap-2">
            <div className="h-2.5 rounded-sm bg-slate-100 flex-1 max-w-[420px] overflow-hidden">
              <div className={`h-full ${f.overdue ? 'bg-red-400' : 'bg-teal-500'}`}
                style={{ width: `${Math.max(2, (f.amount / peak) * 100)}%` }} />
            </div>
            <span className="text-xs text-slate-500 truncate">
              {f.by_customer.map(c => `${c.customer} ${money(c.amount, false)}`).join(' · ')}
            </span>
          </div>
        </td>
      </tr>
      {isOpen && (
        <tr className="bg-slate-50/70">
          <td colSpan={4} className="px-2.5 py-2 border-b border-slate-200">
            <div className="text-[11px] text-slate-500 mb-1">
              这 {money(f.amount, false)} 由以下 {f.invoices.length} 张 INVOICE 构成
            </div>
            <table className="w-full text-[12px] bg-white border border-slate-200 rounded">
              <thead className="bg-slate-100 text-slate-500">
                <tr>
                  <th className="text-left px-2 py-1 font-medium">INVOICE 号</th>
                  <th className="text-left px-2 py-1 font-medium">客户</th>
                  <th className="text-left px-2 py-1 font-medium">出货日</th>
                  <th className="text-left px-2 py-1 font-medium">结帐日</th>
                  <th className="text-left px-2 py-1 font-medium">打款日</th>
                  <th className="text-right px-2 py-1 font-medium">金额</th>
                  <th className="text-right px-2 py-1 font-medium">已回</th>
                  <th className="text-right px-2 py-1 font-medium">未回</th>
                  <th className="px-2 py-1 font-medium"></th>
                  <th className="text-left px-2 py-1 font-medium">客户订单号 / 品名</th>
                </tr>
              </thead>
              <tbody>
                {f.invoices.map(v => {
                  const rec = got[v.invoice_no]?.received || 0
                  const rest = Math.round(((v.amount || 0) - rec) * 100) / 100
                  const settled = rest <= 0.01
                  return (
                  <tr key={v.invoice_no} className="border-t border-slate-100">
                    <td className="px-2 py-1 font-mono">{v.claim_invoice_no || v.invoice_no}{v.claim_invoice_no && <div className="text-slate-400">原INV：{v.invoice_no}</div>}</td>
                    <td className="px-2 py-1">{v.customer}</td>
                    <td className="px-2 py-1 font-mono text-slate-500">{v.ship_date || '—'}</td>
                    <td className="px-2 py-1 font-mono text-slate-500">{v.settle_date || '—'}</td>
                    <td className={`px-2 py-1 font-mono ${v.overdue_days > 0 ? 'text-red-600 font-semibold' : 'text-slate-600'}`}>
                      {v.due_date || '—'}{v.overdue_days > 0 && ` (逾期${v.overdue_days}天)`}
                    </td>
                    <td className={`px-2 py-1 ${NUM} font-medium`}>{money(v.amount)}</td>
                    <td className={`px-2 py-1 ${NUM} text-emerald-600`}>{rec ? money(rec) : '—'}</td>
                    <td className={`px-2 py-1 ${NUM} ${settled ? 'text-slate-300' : 'text-red-600 font-medium'}`}>
                      {settled ? '已结清' : money(rest)}
                    </td>
                    <td className="px-2 py-1 whitespace-nowrap">
                      {settled ? (
                        <span className="inline-flex items-center gap-1 text-emerald-600 text-[11px]">
                          <CheckCircle2 className="h-3.5 w-3.5" />结清
                        </span>
                      ) : (
                        <button className="text-[11px] px-1.5 py-0.5 rounded border border-emerald-300 text-emerald-700 hover:bg-emerald-50"
                          onClick={e => { e.stopPropagation(); onConfirm(v) }}>确认回款</button>
                      )}
                    </td>
                    <td className="px-2 py-1 text-slate-500 max-w-[320px] truncate"
                      title={`${v.orders.join(', ')} | ${v.products.join(', ')}`}>
                      {[v.orders.join(', '), v.products.join(', ')].filter(Boolean).join(' · ') || '—'}
                    </td>
                  </tr>
                  )
                })}
              </tbody>
            </table>
          </td>
        </tr>
      )}
    </>
  )
}
