'use client'

// 财务中心 · 总览
// 钱的事原来散在订单系统(应收)、供应商管理(应付)、MRP(委外对账)三处,财务看账要来回跳。
// 这一页只做入口和汇总:数字全部来自现有的两个 overview 接口,不新建口径,
// 所以它和「往来对账」页永远对得上——那两页才是明细,这里只回答"现在欠多少、被欠多少"。
//
// 有一件事必须写在页面上:系统里没有实收实付登记,所以这里全是「应」不是「实」。
// 不写出来,看数的人会以为这是现金流。

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { Card } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import ReceiptConfirm, { type ReceiptTarget } from '@/components/erp/ReceiptConfirm'
import { Loader2, ArrowRight, AlertTriangle, CheckCircle2 } from 'lucide-react'

interface PayRow {
  name: string; code?: string; due_amount?: number; entries?: number
  payment_method?: string; monthly_days?: number; unconfirmed_shipments?: number
  aging?: { due_total?: number; not_due?: number; max_overdue?: number; d90p?: number }
}
interface RecvRow {
  customer: string; invoiced?: number; due?: number; not_due?: number
  count?: number; max_overdue_days?: number
  aging?: { due_total?: number; not_due?: number; max_overdue?: number; d90p?: number }
}

interface Inv {
  invoice_no: string; customer: string; amount: number
  ship_date?: string; settle_date?: string | null; status?: string; overdue_days?: number
}
const money = (n?: number) =>
  (n || 0).toLocaleString('zh-CN', { maximumFractionDigits: 0 })

export default function FinancePage() {
  const [pay, setPay] = useState<PayRow[]>([])
  const [recv, setRecv] = useState<RecvRow[]>([])
  const [note, setNote] = useState('')
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')
  // 回款:发票明细 + 已回款汇总
  const [invs, setInvs] = useState<Inv[]>([])
  const [got, setGot] = useState<Record<string, { received: number; count: number; last_date: string }>>({})
  const [target, setTarget] = useState<ReceiptTarget | null>(null)

  async function loadAR() {
    const [a, b] = await Promise.all([
      fetch('/api/erp/customer-recon/invoices').then(r => r.json()).catch(() => ({})),
      fetch('/api/erp/ar/summary').then(r => r.json()).catch(() => ({})),
    ])
    if (a?.success) setInvs(a.items || [])
    if (b?.success) setGot(b.items || {})
  }

  useEffect(() => {
    let alive = true
    Promise.all([
      fetch('/api/erp/recon/overview').then(r => r.json()).catch(() => ({})),
      fetch('/api/erp/customer-recon/overview').then(r => r.json()).catch(() => ({})),
    ]).then(([p, c]) => {
      if (!alive) return
      if (p?.success) setPay(p.items || [])
      if (c?.success) { setRecv(c.items || []); setNote(c.note || '') }
      if (!p?.success && !c?.success) setErr('两个对账接口都没取到数据')
      setLoading(false)
    })
    loadAR()
    return () => { alive = false }
  }, [])

  const payDue = pay.reduce((s, r) => s + (r.aging?.due_total ?? r.due_amount ?? 0), 0)
  const payNotDue = pay.reduce((s, r) => s + (r.aging?.not_due || 0), 0)
  const payOverdue = Math.max(0, ...pay.map(r => r.aging?.max_overdue || 0))
  const recvDue = recv.reduce((s, r) => s + (r.due || 0), 0)
  const recvNotDue = recv.reduce((s, r) => s + (r.not_due || 0), 0)
  const recvOverdue = Math.max(0, ...recv.map(r => r.max_overdue_days || 0))
  const unconfirmed = pay.reduce((s, r) => s + (r.unconfirmed_shipments || 0), 0)

  const Stat = ({ label, value, sub, tone }: { label: string; value: string; sub?: string; tone?: string }) => (
    <div className="flex-1 min-w-[140px]">
      <div className="text-[11px] text-slate-500">{label}</div>
      <div className={`text-2xl font-bold tabular-nums ${tone || 'text-slate-800'}`}>{value}</div>
      {sub && <div className="text-[11px] text-slate-400 mt-0.5">{sub}</div>}
    </div>
  )

  return (
    <div className="p-4 md:p-6 max-w-7xl mx-auto space-y-4">
      <div>
        <h1 className="text-xl font-bold text-slate-800">财务中心</h1>
        <p className="text-xs text-slate-500 mt-1">应收、应付、对账与开票的统一入口。明细在各自的对账页,这里只回答「现在欠多少、被欠多少」。</p>
      </div>

      <div className="flex items-start gap-2 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
        <AlertTriangle className="h-4 w-4 text-amber-600 shrink-0 mt-0.5" />
        <div className="text-xs text-amber-800">
          <b>这里全是「应收应付」,不是「实收实付」。</b>系统暂无收款与付款登记,所以账龄只按开票/收货加账期推算,不含已收未收。
          {note && <span className="text-amber-700"> · {note}</span>}
        </div>
      </div>

      {loading ? (
        <div className="flex items-center gap-2 text-slate-400 text-sm py-10 justify-center">
          <Loader2 className="h-4 w-4 animate-spin" />读取对账数据…
        </div>
      ) : err ? (
        <div className="text-sm text-red-500 py-10 text-center">{err}</div>
      ) : (
        <>
          <div className="grid md:grid-cols-2 gap-4">
            <Card className="p-4">
              <div className="flex items-center justify-between mb-3">
                <h2 className="font-bold text-slate-800">应收（客户）</h2>
                <Link href="/erp/recon?tab=ar" className="text-xs text-indigo-600 hover:underline inline-flex items-center gap-1">
                  明细<ArrowRight className="h-3 w-3" />
                </Link>
              </div>
              <div className="flex gap-4 flex-wrap">
                <Stat label="已到期未收" value={money(recvDue)} tone="text-red-600" sub={`${recv.length} 个客户`} />
                <Stat label="未到期" value={money(recvNotDue)} />
                <Stat label="最长逾期" value={`${recvOverdue} 天`} tone={recvOverdue > 60 ? 'text-red-600' : 'text-slate-800'} />
              </div>
              <div className="mt-3 border-t pt-2 space-y-1">
                {recv.map(r => (
                  <div key={r.customer} className="flex items-center justify-between text-xs">
                    <span className="text-slate-600">{r.customer}</span>
                    <span className="text-slate-400">
                      到期 <b className="text-red-600 tabular-nums">{money(r.due)}</b>
                      　未到期 <span className="tabular-nums">{money(r.not_due)}</span>
                      {(r.max_overdue_days || 0) > 0 && <span className="text-red-500">　逾期 {r.max_overdue_days} 天</span>}
                    </span>
                  </div>
                ))}
              </div>
            </Card>

            <Card className="p-4">
              <div className="flex items-center justify-between mb-3">
                <h2 className="font-bold text-slate-800">应付（供应商）</h2>
                <Link href="/erp/recon" className="text-xs text-indigo-600 hover:underline inline-flex items-center gap-1">
                  明细<ArrowRight className="h-3 w-3" />
                </Link>
              </div>
              <div className="flex gap-4 flex-wrap">
                <Stat label="已到期未付" value={money(payDue)} tone="text-amber-700" sub={`${pay.length} 家供应商`} />
                <Stat label="未到期" value={money(payNotDue)} />
                <Stat label="最长逾期" value={`${payOverdue} 天`} tone={payOverdue > 60 ? 'text-red-600' : 'text-slate-800'} />
              </div>
              {unconfirmed > 0 && (
                <div className="mt-2 text-[11px] text-slate-500">
                  另有 <b className="text-slate-700">{unconfirmed}</b> 笔发料供应商还没确认收到,确认后才进应付。
                </div>
              )}
              <div className="mt-3 border-t pt-2 space-y-1 max-h-56 overflow-y-auto">
                {[...pay]
                  .sort((a, b) => (b.aging?.due_total ?? b.due_amount ?? 0) - (a.aging?.due_total ?? a.due_amount ?? 0))
                  .map(r => (
                    <div key={r.name} className="flex items-center justify-between text-xs">
                      <span className="text-slate-600 truncate mr-2">{r.name}</span>
                      <span className="text-slate-400 shrink-0">
                        到期 <b className="text-amber-700 tabular-nums">{money(r.aging?.due_total ?? r.due_amount)}</b>
                        {r.payment_method && <span className="ml-2">{r.payment_method}{r.monthly_days ? ` ${r.monthly_days}天` : ''}</span>}
                      </span>
                    </div>
                  ))}
              </div>
            </Card>
          </div>

          {/* 回款确认:财务催账、确认到账。全额还是部分,部分少了多少、为什么 */}
          <Card className="p-4">
            <div className="flex items-center justify-between mb-1">
              <h2 className="font-bold text-slate-800">回款确认</h2>
              <span className="text-[11px] text-slate-400">
                已回 <b className="text-emerald-600 tabular-nums">
                  {money(Object.values(got).reduce((s, g) => s + (g.received || 0), 0))}
                </b>　共 {Object.keys(got).length} 张单有回款
              </span>
            </div>
            <p className="text-[11px] text-slate-500 mb-2">由财务催账并确认到账。一张单可以分多次回款,部分回款必须写原因。</p>
            <div className="border rounded-lg divide-y max-h-[420px] overflow-y-auto">
              {invs.length === 0 && <div className="text-xs text-slate-400 py-6 text-center">没有发票数据</div>}
              {invs.map(v => {
                const g = got[v.invoice_no]
                const rec = g?.received || 0
                const rest = Math.round(((v.amount || 0) - rec) * 100) / 100
                const done = rest <= 0.01
                return (
                  <div key={v.invoice_no} className="flex items-center gap-2 px-2 py-1.5 text-xs hover:bg-slate-50">
                    <span className="font-mono font-medium text-slate-700 w-28 shrink-0">{v.invoice_no}</span>
                    <span className="text-slate-500 w-20 shrink-0 truncate">{v.customer}</span>
                    <span className="tabular-nums text-slate-600 w-24 text-right shrink-0">{money(v.amount)}</span>
                    <span className="tabular-nums text-emerald-600 w-24 text-right shrink-0">{rec ? money(rec) : '—'}</span>
                    <span className={`tabular-nums w-24 text-right shrink-0 ${done ? 'text-slate-300' : 'text-red-600 font-medium'}`}>
                      {done ? '已结清' : money(rest)}
                    </span>
                    <span className="text-slate-400 w-20 shrink-0 text-right">
                      {(v.overdue_days || 0) > 0 && !done ? `逾期${v.overdue_days}天` : (v.settle_date || '')}
                    </span>
                    <div className="ml-auto shrink-0">
                      {done ? (
                        <span className="inline-flex items-center gap-1 text-emerald-600"><CheckCircle2 className="h-3.5 w-3.5" />结清</span>
                      ) : (
                        <Button size="sm" variant="outline" className="h-6 text-[11px] px-2"
                          onClick={() => setTarget({ invoice_no: v.invoice_no, customer: v.customer, amount: v.amount, received: rec })}>确认回款</Button>
                      )}
                    </div>
                  </div>
                )
              })}
            </div>
            <div className="flex gap-4 text-[11px] text-slate-400 mt-1 px-2">
              <span className="w-28">INVOICE</span><span className="w-20">客户</span>
              <span className="w-24 text-right">应收</span><span className="w-24 text-right">已回</span>
              <span className="w-24 text-right">未回</span>
            </div>
          </Card>

          <Card className="p-4">
            <h2 className="font-bold text-slate-800 mb-3">去各处</h2>
            <div className="grid sm:grid-cols-2 lg:grid-cols-4 gap-2">
              {[
                { t: '往来对账 · 应收', d: '按客户、按 INVOICE 的应收明细与账龄', h: '/erp/recon?tab=ar' },
                { t: '往来对账 · 应付', d: '按供应商的应付明细、结算日与账龄', h: '/erp/recon' },
                { t: '委外对账', d: '发给代工厂的料与回厂的账', h: '/erp/subcontract' },
                { t: '出货单 INVOICE / PL', d: '开票记录与装箱单', h: '/erp/invoice' },
                { t: '供应商列表', d: '付款方式、月结天数等账期主数据', h: '/erp/suppliers' },
                { t: '到货预告', d: '供应商门户申报的在途与到货', h: '/erp/asn' },
              ].map(x => (
                <Link key={x.h} href={x.h}
                  className="block rounded-lg border border-slate-200 px-3 py-2 hover:border-indigo-300 hover:bg-indigo-50/40 transition">
                  <div className="text-sm font-medium text-slate-800">{x.t}</div>
                  <div className="text-[11px] text-slate-500 mt-0.5">{x.d}</div>
                </Link>
              ))}
            </div>
          </Card>

          <Card className="p-4">
            <h2 className="font-bold text-slate-800 mb-2">还没有的</h2>
            <ul className="text-xs text-slate-600 space-y-1 list-disc pl-4">
              <li><b>回款登记</b> —— 客户什么时候把钱打过来、打了多少,系统里没有,所以应收只有「应」没有「实」。</li>
              <li><b>付款登记</b> —— 付给供应商的金额与日期没有留痕,`payment_status` 只有一个状态字段。</li>
              <li><b>发票（进项）登记</b> —— 收到的供应商发票没有台账。</li>
            </ul>
            <p className="text-[11px] text-slate-400 mt-2">这三笔补齐,账龄才准、现金流才谈得上。数据来源(银行流水导入还是人工登记)定了就能做。</p>
          </Card>
        </>
      )}

      {target && (
        <ReceiptConfirm target={target}
          onClose={() => setTarget(null)}
          onDone={() => loadAR()} />
      )}
    </div>
  )
}
