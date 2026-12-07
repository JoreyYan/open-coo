'use client'

import { Fragment, useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { API_BASE_URL } from '@/lib/api-config'
import { Card, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import {
  ArrowLeft, RefreshCw, Loader2, Sparkles, TrendingUp, AlertTriangle,
  Package, Truck, ClipboardList, Factory,
} from 'lucide-react'

interface ProdStat { tested_records: number; units: number; qualified: number; failed: number; fpy_pct: number; yield_pct: number }
interface Summary {
  date: string
  generated_at: string
  production?: {
    today: Record<string, ProdStat>
    d3: Record<string, ProdStat>
    d7: Record<string, ProdStat>
    fail_units_7d: number
    top_defects_7d: { item: string; count: number }[]
    error?: string
  }
  orders?: { new_7d: number; new_7d_amount: number; open_count: number; total_amount: number; undelivered_amount: number }
  delivery?: {
    overdue_count: number; due_7d_count: number
    overdue: { order_no: string; line_no: string; model_no: string; gap: number; due: string | null; overdue_days?: number }[]
    due_7d: { order_no: string; line_no: string; model_no: string; gap: number; due: string | null; in_days?: number }[]
  }
  shipments_7d?: { count: number; qty: number; amount: number; items: { no: string; date: string; qty: number; amount: number }[] }
  erp_error?: string
}

const money = (n?: number) => '¥' + (n ?? 0).toLocaleString(undefined, { maximumFractionDigits: 0 })
const pct = (n?: number) => (n ?? 0).toFixed(1) + '%'

function Tile({ icon, label, value, sub, tone = 'slate' }: {
  icon: React.ReactNode; label: string; value: string | number; sub?: string; tone?: string
}) {
  const tones: Record<string, string> = {
    slate: 'text-slate-800', emerald: 'text-emerald-700', amber: 'text-amber-700',
    red: 'text-red-700', blue: 'text-blue-700', violet: 'text-violet-700',
  }
  return (
    <Card>
      <CardContent className="p-4">
        <div className="flex items-center gap-2 text-xs text-slate-500">{icon}{label}</div>
        <div className={`text-2xl font-bold mt-1 ${tones[tone]}`}>{value}</div>
        {sub && <div className="text-[11px] text-slate-400 mt-0.5">{sub}</div>}
      </CardContent>
    </Card>
  )
}

/** 良率颜色：>=95 绿, >=80 琥珀, 其余红 */
const yieldTone = (v: number) => (v >= 95 ? 'text-emerald-700' : v >= 80 ? 'text-amber-600' : 'text-red-600')

export default function DashboardView({ showBack = true }: { showBack?: boolean }) {
  const [s, setS] = useState<Summary | null>(null)
  const [loading, setLoading] = useState(true)
  const [ai, setAi] = useState<{ report?: string; generated_at?: string; error?: string } | null>(null)
  const [aiLoading, setAiLoading] = useState(false)
  const [sched, setSched] = useState<any>(null)

  async function load(force = false) {
    setLoading(true)
    try {
      const r = await fetch(`${API_BASE_URL}/api/erp/dashboard/summary${force ? '?force=1' : ''}`).then(r => r.json())
      if (r.success) setS(r.data)
    } catch (e) { console.error(e) } finally { setLoading(false) }
  }
  async function loadAi(force = false) {
    setAiLoading(true)
    try {
      const r = await fetch(`${API_BASE_URL}/api/erp/dashboard/ai-report`, { method: force ? 'POST' : 'GET' }).then(r => r.json())
      setAi(r.success ? { report: r.report, generated_at: r.generated_at } : { error: r.error })
    } catch (e: any) { setAi({ error: e?.message || '网络错误' }) } finally { setAiLoading(false) }
  }
  useEffect(() => {
    load()
    loadAi()
    fetch(`${API_BASE_URL}/api/erp/dashboard/scheduler-status`).then(r => r.json()).then(setSched).catch(() => {})
  }, [])

  const prods = useMemo(() => {
    const p = s?.production
    if (!p) return []
    const keys = new Set([...Object.keys(p.today || {}), ...Object.keys(p.d3 || {}), ...Object.keys(p.d7 || {})])
    return Array.from(keys).sort()
  }, [s])

  const todayTot = useMemo(() => {
    const t = s?.production?.today || {}
    const units = Object.values(t).reduce((a, b) => a + b.units, 0)
    const ok = Object.values(t).reduce((a, b) => a + b.qualified, 0)
    return { units, ok, pct: units ? (ok / units) * 100 : 0 }
  }, [s])

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-[1400px] mx-auto space-y-5">
        {/* header */}
        <div className="flex items-center justify-between flex-wrap gap-3">
          <div className="flex items-center gap-3">
            {showBack && <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" /> 返回 ERP</Button></Link>}
            <div>
              <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
                <TrendingUp className="h-6 w-6 text-violet-600" /> 每日看板
              </h1>
              <p className="text-sm text-slate-500">
                {s?.date} · 数据自动同步（每小时）· AI 日报每天 08:00 自动生成
              </p>
            </div>
          </div>
          <Button variant="outline" size="sm" onClick={() => { load(true); }} disabled={loading}>
            <RefreshCw className={`h-4 w-4 mr-1 ${loading ? 'animate-spin' : ''}`} /> 刷新数据
          </Button>
        </div>

        {/* AI 日报 */}
        <Card className="border-violet-200 bg-gradient-to-br from-violet-50/60 to-white">
          <CardContent className="p-4">
            <div className="flex items-center justify-between mb-2">
              <div className="flex items-center gap-2 font-semibold text-violet-800">
                <Sparkles className="h-4 w-4" /> AI 日报
                {ai?.generated_at && <span className="text-[11px] font-normal text-slate-400">生成于 {new Date(ai.generated_at).toLocaleString('zh-CN')}</span>}
              </div>
              <Button size="sm" variant="outline" onClick={() => loadAi(true)} disabled={aiLoading}
                className="border-violet-300 text-violet-700 hover:bg-violet-50">
                {aiLoading ? <Loader2 className="h-3.5 w-3.5 mr-1 animate-spin" /> : <Sparkles className="h-3.5 w-3.5 mr-1" />}
                重新生成
              </Button>
            </div>
            {aiLoading && !ai?.report ? (
              <div className="text-sm text-slate-400 py-6 text-center"><Loader2 className="h-5 w-5 animate-spin mx-auto mb-1" />AI 分析中…</div>
            ) : ai?.error ? (
              <div className="text-sm text-red-600">生成失败：{ai.error}</div>
            ) : ai?.report ? (
              <div className="text-sm text-slate-700">
                <ReactMarkdown
                  remarkPlugins={[remarkGfm]}
                  components={{
                    h1: ({ node, ...p }) => <h1 className="text-base font-bold text-violet-900 mt-3 mb-1.5 first:mt-0" {...p} />,
                    h2: ({ node, ...p }) => <h2 className="text-sm font-bold text-slate-800 mt-3 mb-1 pb-1 border-b border-violet-100" {...p} />,
                    h3: ({ node, ...p }) => <h3 className="text-sm font-semibold text-slate-700 mt-2 mb-1" {...p} />,
                    p: ({ node, ...p }) => <p className="my-1 leading-relaxed" {...p} />,
                    ul: ({ node, ...p }) => <ul className="list-disc pl-5 my-1 space-y-0.5" {...p} />,
                    ol: ({ node, ...p }) => <ol className="list-decimal pl-5 my-1 space-y-0.5" {...p} />,
                    li: ({ node, ...p }) => <li className="leading-relaxed" {...p} />,
                    strong: ({ node, ...p }) => <strong className="font-semibold text-slate-900" {...p} />,
                    code: ({ node, ...p }) => <code className="bg-violet-100/60 text-violet-800 px-1 py-0.5 rounded text-[11px] font-mono" {...p} />,
                    hr: () => <hr className="my-2 border-violet-100" />,
                    blockquote: ({ node, ...p }) => <blockquote className="border-l-2 border-violet-300 pl-3 text-slate-600 my-1.5" {...p} />,
                    table: ({ node, ...p }) => (
                      <div className="overflow-x-auto my-2">
                        <table className="w-full text-xs border-collapse" {...p} />
                      </div>
                    ),
                    th: ({ node, ...p }) => <th className="border border-violet-100 bg-violet-50/60 px-2 py-1 text-left font-semibold" {...p} />,
                    td: ({ node, ...p }) => <td className="border border-violet-100 px-2 py-1" {...p} />,
                  }}
                >
                  {ai.report}
                </ReactMarkdown>
              </div>
            ) : (
              <div className="text-sm text-slate-400">暂无日报</div>
            )}
          </CardContent>
        </Card>

        {/* 研发物料采购:大入口 */}
        <Link href="/erp/rd-purchase" className="block">
          <Card className="border-teal-200 bg-gradient-to-br from-teal-50/70 to-white hover:shadow-md transition-shadow">
            <CardContent className="p-4 flex items-center gap-3">
              <div className="flex-1">
                <div className="text-lg font-bold text-slate-900">研发物料采购</div>
                <div className="text-xs text-slate-500 mt-0.5">
                  按项目料号建研发子件（ZBR 序列，提交即批准）→ 填首次购买数量 → 直接进请购审批 → 采购单和交期都记在这个料号下
                </div>
              </div>
              <span className="text-teal-700 text-sm font-medium shrink-0">进入 →</span>
            </CardContent>
          </Card>
        </Link>

        {/* 顶部指标 */}
        <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-3">
          <Tile icon={<Factory className="h-3.5 w-3.5" />} label="今日产出(件)" value={todayTot.units}
            sub={`合格 ${todayTot.ok}`} tone="blue" />
          <Tile icon={<Factory className="h-3.5 w-3.5" />} label="今日良率" value={pct(todayTot.pct)}
            tone={todayTot.pct >= 95 ? 'emerald' : todayTot.pct >= 80 ? 'amber' : 'red'} />
          <Tile icon={<ClipboardList className="h-3.5 w-3.5" />} label="新增订单(7日)" value={s?.orders?.new_7d ?? 0}
            sub={money(s?.orders?.new_7d_amount)} tone="violet" />
          <Tile icon={<Package className="h-3.5 w-3.5" />} label="未交付金额" value={money(s?.orders?.undelivered_amount)}
            sub={`${s?.orders?.open_count ?? 0} 张未完结`} tone="amber" />
          <Tile icon={<AlertTriangle className="h-3.5 w-3.5" />} label="逾期项次" value={s?.delivery?.overdue_count ?? 0}
            sub={`7日内到期 ${s?.delivery?.due_7d_count ?? 0}`} tone={(s?.delivery?.overdue_count ?? 0) > 0 ? 'red' : 'slate'} />
          <Tile icon={<Truck className="h-3.5 w-3.5" />} label="出货(7日)" value={s?.shipments_7d?.count ?? 0}
            sub={`${(s?.shipments_7d?.qty ?? 0).toLocaleString()} 件 · ${money(s?.shipments_7d?.amount)}`} tone="emerald" />
        </div>

        {/* 产线良率 */}
        <Card>
          <CardContent className="p-0">
            <div className="px-4 py-3 border-b font-semibold text-slate-700 flex items-center gap-2">
              <Factory className="h-4 w-4 text-blue-600" /> 产线良率（按产品）
            </div>
            {s?.production?.error ? (
              <div className="p-4 text-sm text-red-600">产线数据读取失败：{s.production.error}</div>
            ) : prods.length === 0 ? (
              <div className="p-8 text-center text-sm text-slate-400">近 7 日无产线数据</div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="bg-slate-50 text-slate-500 text-xs">
                    <tr>
                      <th className="text-left px-4 py-2 font-medium">产品</th>
                      {['今日', '近3日', '近7日'].map(h => (
                        <th key={h} colSpan={3} className="text-center px-2 py-2 font-medium border-l">{h}</th>
                      ))}
                    </tr>
                    <tr className="text-[11px]">
                      <th />
                      {[0, 1, 2].map(i => (
                        <Fragment key={i}>
                          <th className="text-right px-2 py-1 font-normal border-l">件数</th>
                          <th className="text-right px-2 py-1 font-normal">合格</th>
                          <th className="text-right px-2 py-1 font-normal">良率</th>
                        </Fragment>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {prods.map(p => {
                      const cells = [s?.production?.today?.[p], s?.production?.d3?.[p], s?.production?.d7?.[p]]
                      return (
                        <tr key={p} className="border-t border-slate-100 hover:bg-slate-50/60">
                          <td className="px-4 py-2 font-mono text-xs font-medium text-slate-800">{p}</td>
                          {cells.map((c, i) => (
                            <Fragment key={i}>
                              <td className="text-right px-2 py-2 font-mono text-slate-600 border-l">{c?.units ?? '—'}</td>
                              <td className="text-right px-2 py-2 font-mono text-emerald-700">{c?.qualified ?? '—'}</td>
                              <td className={`text-right px-2 py-2 font-mono font-semibold ${c ? yieldTone(c.yield_pct) : 'text-slate-300'}`}>
                                {c ? pct(c.yield_pct) : '—'}
                              </td>
                            </Fragment>
                          ))}
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
            {(s?.production?.top_defects_7d?.length ?? 0) > 0 && (
              <div className="px-4 py-3 border-t bg-amber-50/40">
                <div className="text-xs font-semibold text-amber-800 mb-1">
                  不良分析 · 近7日始终 FAIL 的件：{s?.production?.fail_units_7d}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {s?.production?.top_defects_7d.map(d => (
                    <Badge key={d.item} variant="outline" className="text-[10px] border-amber-300 text-amber-700">
                      {d.item} × {d.count}
                    </Badge>
                  ))}
                </div>
                <div className="text-[10px] text-slate-400 mt-1">负值/数量级异常多为测试夹具问题，建议复测而非判废</div>
              </div>
            )}
          </CardContent>
        </Card>

        <div className="grid lg:grid-cols-2 gap-5">
          {/* 交付提醒 */}
          <Card>
            <CardContent className="p-0">
              <div className="px-4 py-3 border-b font-semibold text-slate-700 flex items-center gap-2">
                <AlertTriangle className="h-4 w-4 text-red-500" /> 交付提醒
              </div>
              <div className="p-3 space-y-3">
                <div>
                  <div className="text-xs font-semibold text-red-700 mb-1">逾期 {s?.delivery?.overdue_count ?? 0} 项</div>
                  {(s?.delivery?.overdue?.length ?? 0) === 0
                    ? <div className="text-xs text-slate-400 py-2">无逾期 ✓</div>
                    : s?.delivery?.overdue.map((d, i) => (
                      <div key={i} className="flex items-center gap-2 text-xs py-1 border-b border-slate-50 last:border-0">
                        <Badge className="bg-red-100 text-red-700 text-[10px]">逾期{d.overdue_days}天</Badge>
                        <Link href={`/erp/orders?q=${d.order_no}`} className="font-mono text-violet-700 hover:underline">{d.order_no}</Link>
                        <span className="text-slate-400">项{d.line_no}</span>
                        <span className="font-mono text-slate-500">{d.model_no}</span>
                        <span className="ml-auto font-mono text-amber-700">缺 {d.gap}</span>
                      </div>
                    ))}
                </div>
                <div>
                  <div className="text-xs font-semibold text-amber-700 mb-1">7日内到期 {s?.delivery?.due_7d_count ?? 0} 项</div>
                  {(s?.delivery?.due_7d?.length ?? 0) === 0
                    ? <div className="text-xs text-slate-400 py-2">无</div>
                    : s?.delivery?.due_7d.map((d, i) => (
                      <div key={i} className="flex items-center gap-2 text-xs py-1 border-b border-slate-50 last:border-0">
                        <Badge className="bg-amber-100 text-amber-700 text-[10px]">{d.in_days}天后</Badge>
                        <Link href={`/erp/orders?q=${d.order_no}`} className="font-mono text-violet-700 hover:underline">{d.order_no}</Link>
                        <span className="text-slate-400">项{d.line_no}</span>
                        <span className="ml-auto font-mono text-amber-700">缺 {d.gap}</span>
                      </div>
                    ))}
                </div>
              </div>
            </CardContent>
          </Card>

          {/* 近7天出货 */}
          <Card>
            <CardContent className="p-0">
              <div className="px-4 py-3 border-b font-semibold text-slate-700 flex items-center gap-2">
                <Truck className="h-4 w-4 text-emerald-600" /> 近 7 天出货
              </div>
              {(s?.shipments_7d?.items?.length ?? 0) === 0 ? (
                <div className="p-8 text-center text-sm text-slate-400">近 7 天无出货</div>
              ) : (
                <table className="w-full text-sm">
                  <thead className="bg-slate-50 text-slate-500 text-xs">
                    <tr>
                      <th className="text-left px-4 py-2 font-medium">INVOICE</th>
                      <th className="text-left px-2 py-2 font-medium">日期</th>
                      <th className="text-right px-2 py-2 font-medium">数量</th>
                      <th className="text-right px-4 py-2 font-medium">金额</th>
                    </tr>
                  </thead>
                  <tbody>
                    {s?.shipments_7d?.items.map(x => (
                      <tr key={x.no} className="border-t border-slate-100">
                        <td className="px-4 py-2 font-mono text-xs text-indigo-700">{x.no}</td>
                        <td className="px-2 py-2 text-xs text-slate-500">{x.date}</td>
                        <td className="px-2 py-2 text-right font-mono">{x.qty.toLocaleString()}</td>
                        <td className="px-4 py-2 text-right font-mono text-emerald-700">{money(x.amount)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </CardContent>
          </Card>
        </div>

        {/* 定时任务状态 */}
        {sched?.success && (
          <div className="text-[11px] text-slate-400 flex flex-wrap gap-3 px-1">
            <span>定时任务：{sched.running ? '运行中 ✓' : '未运行'}</span>
            {sched.jobs?.map((j: any) => <span key={j.id}>{j.id} → 下次 {j.next_run?.slice(0, 19)}</span>)}
            {Object.entries(sched.last || {}).map(([k, v]: any) => (
              <span key={k} className={v.ok ? '' : 'text-red-500'}>
                {k} 上次 {String(v.at).slice(5, 16)} {v.ok ? '✓' : '✗ ' + v.detail}
              </span>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
