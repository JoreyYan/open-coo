'use client'

import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { useAuth } from '@/contexts/AuthContext'
import { API_BASE_URL } from '@/lib/api-config'
import { fmtCNFull } from '@/lib/time'
import { Sheet, SheetContent } from '@/components/ui/sheet'
import { PdTestDetail, type PdTestRun as Run } from '@/components/erp/PdTestDetail'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ArrowLeft, ChevronDown, ChevronRight, Download, Loader2, RefreshCw, Search } from 'lucide-react'

// 按产品序号汇总:最终判定以最后一次测试为准,runs 是这台的全部测试(新的在前)
type Unit = { serial: string; product_code: string | null; final_judgment: string; last_tested_at: string; first_tested_at: string; latest: Run; tests: number; pass_count: number; fail_count: number; unknown_count: number; passed_then_failed: boolean; failed_then_passed: boolean; runs: Run[] }
type Summary = { units: number; runs: number; final_pass: number; final_fail: number; final_unknown: number; passed_then_failed: number; failed_then_passed: number }
type Listing = { items: Unit[]; total: number; page: number; limit: number; has_more: boolean; summary?: Summary; truncated?: boolean }
const statuses: Record<string, string> = { complete: '已完成', stopped: '已中止', error: '测试异常', stop_unknown: '停止状态未确认', interrupted: '未完整结束' }
const number = (v: number | null | undefined, digits = 2) => v == null || !Number.isFinite(v) ? '—' : v.toFixed(digits)

function Badge({ value }: { value: string }) {
  const cls = value === 'PASS' ? 'bg-emerald-50 text-emerald-700' : value === 'FAIL' ? 'bg-red-50 text-red-700' : 'bg-slate-100 text-slate-600'
  return <span className={`rounded-full px-2.5 py-1 text-xs font-medium ${cls}`}>{value === 'UNKNOWN' ? '未形成合格判定' : value}</span>
}

export default function PDTestPage() {
  const { session } = useAuth()
  const [data, setData] = useState<Listing>({ items: [], total: 0, page: 0, limit: 50, has_more: false })
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const toggle = (serial: string) => setExpanded(prev => {
    const next = new Set(prev)
    if (next.has(serial)) next.delete(serial); else next.add(serial)
    return next
  })
  const [query, setQuery] = useState(''), [filter, setFilter] = useState(''), [days, setDays] = useState('30')
  const [demo, setDemo] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState('')
  const [selected, setSelected] = useState<Run | null>(null), [detailBusy, setDetailBusy] = useState(false)
  const listSequence = useRef(0), detailSequence = useRef(0)
  const token = session?.access_token
  const get = useCallback(async (path: string) => {
    const response = await fetch(`${API_BASE_URL}/api/erp/pdtest/${path}`, { headers: { Authorization: `Bearer ${token || ''}` } })
    const result = await response.json()
    if (!response.ok || !result.ok) throw new Error(result.error || `ERP HTTP ${response.status}`)
    return result
  }, [token])
  const load = useCallback(async (page = 0) => {
    if (!token) return
    const seq = ++listSequence.current; setBusy(true); setError('')
    try {
      const p = new URLSearchParams({ q: filter, days, demo: demo ? '1' : '0', page: String(page), limit: '50' })
      const result: Listing = await get(`units?${p}`)
      if (seq === listSequence.current) {
        setData(result)
        // 只查到一台时直接展开它的全部测试
        setExpanded(result.items.length === 1 ? new Set([result.items[0].serial]) : new Set())
      }
    } catch (e) { if (seq === listSequence.current) setError(e instanceof Error ? e.message : String(e)) }
    finally { if (seq === listSequence.current) setBusy(false) }
  }, [token, filter, days, demo, get])
  const openRun = useCallback(async (id: string) => {
    const seq = ++detailSequence.current; setDetailBusy(true); setError('')
    try {
      const result = await get('run/' + encodeURIComponent(id))
      if (seq === detailSequence.current) {
        setSelected(result.run)
        window.history.replaceState(null, '', `/erp/pdtest?run=${id}${result.run.demo ? '&demo=1' : ''}`)
      }
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { if (seq === detailSequence.current) setDetailBusy(false) }
  }, [get])
  useEffect(() => { load(0) }, [load])
  useEffect(() => {
    if (!token) return
    const p = new URLSearchParams(window.location.search)
    if (p.get('demo') === '1') setDemo(true)
    if (p.get('run')) openRun(p.get('run')!)
  }, [token, openRun])
  const th = 'px-3 py-2 text-left text-xs font-medium text-slate-500 whitespace-nowrap'
  const td = 'px-3 py-3 text-xs whitespace-nowrap'
  return <main className="min-h-screen bg-slate-50 px-4 py-6 md:px-8 text-slate-800">
    <div className="mx-auto max-w-[1500px] space-y-5">
      <header className="flex flex-wrap items-center justify-between gap-3"><div><Link href="/erp" className="flex items-center gap-1 text-xs text-slate-500"><ArrowLeft size={13} /> ERP</Link><h1 className="mt-3 text-2xl font-bold">PD 局部放电测试</h1><p className="mt-2 text-xs text-slate-500">逐件查看曲线、Method / Stage 参数、仪器判定与运行事件</p></div><div className="flex gap-2"><Button asChild><Link href="/erp/pdtest/recipes">线上配方配置</Link></Button><Button asChild variant="outline"><Link href="/erp/software?software=pdtest"><Download size={14} className="mr-2" />下载 PD 软件</Link></Button><Button variant="outline" onClick={() => load(data.page)} disabled={busy}><RefreshCw size={14} className={busy ? 'mr-2 animate-spin' : 'mr-2'} />刷新</Button></div></header>
      {error && <div role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</div>}
      {demo && <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">当前仅显示演示 / 联调数据，不属于生产测试或产品合格证明。</div>}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">{([
        ['产品（序号）', data.summary?.units ?? data.total, ''], ['最终合格', data.summary?.final_pass ?? 0, 'text-emerald-700'],
        ['最终不合格', data.summary?.final_fail ?? 0, 'text-red-700'], ['曾合格→最后不合格', data.summary?.passed_then_failed ?? 0, 'text-red-700'],
        ['未形成判定', data.summary?.final_unknown ?? 0, 'text-slate-600'],
      ] as [string, number, string][]).map(([label, value, cls]) => <div key={label} className="rounded-xl border bg-white p-4"><p className="text-xs text-slate-500">{label}</p><p className={`mt-2 text-2xl font-semibold ${cls}`}>{value}</p></div>)}</div>
      <p className="text-xs text-slate-500">按产品序号汇总，每台的最终判定以最后一次测试为准；点开一行可看这台的全部测试{data.summary ? `（当前筛选共 ${data.summary.runs} 次测试${data.summary.failed_then_passed ? `，其中 ${data.summary.failed_then_passed} 台不合格后复测合格` : ''}）` : ''}。{data.truncated ? ' 记录过多，只统计了最近 20000 次，请缩小日期范围。' : ''}</p>
      <section className="rounded-xl border bg-white p-4"><form onSubmit={e => { e.preventDefault(); setFilter(query.trim()) }} className="flex flex-wrap items-center gap-3">
        <Input aria-label="搜索产品序号" placeholder="搜索产品序号" value={query} onChange={e => setQuery(e.target.value)} className="max-w-xs" />
        <select aria-label="日期范围" value={days} onChange={e => setDays(e.target.value)} className="rounded-md border p-2 text-sm"><option value="1">近1天</option><option value="7">近7天</option><option value="30">近30天</option><option value="all">全部时间</option></select>
        <Button variant="outline" type="submit"><Search size={14} className="mr-1" />查询</Button>
        <label className="ml-auto flex items-center gap-2 text-xs text-slate-500"><input type="checkbox" checked={demo} onChange={e => setDemo(e.target.checked)} />仅查看演示数据</label>
      </form></section>
      <section className="overflow-hidden rounded-xl border bg-white"><div className="overflow-x-auto"><table className="w-full"><thead className="bg-slate-50"><tr>{['', '产品序号', '最终判定（以最后一次为准）', '最后测试时间', '工位', '最后一次 PD Max', '测试次数'].map((s, i) => <th key={i} className={th}>{s}</th>)}</tr></thead>
        <tbody className="divide-y">{data.items.map(u => <Fragment key={u.serial}>
          <tr className="cursor-pointer hover:bg-slate-50" onClick={() => toggle(u.serial)}>
            <td className={`${td} w-8 text-slate-400`}>{expanded.has(u.serial) ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</td>
            <td className={`${td} font-mono font-medium`}>{u.serial}{u.latest.demo && <span className="ml-2 text-amber-600">演示</span>}<p className="mt-1 text-[10px] text-slate-400">{u.product_code || '—'}</p></td>
            <td className={td}><div className="flex flex-wrap items-center gap-1.5"><Badge value={u.final_judgment} />
              {u.passed_then_failed && <span className="rounded-full border border-red-300 px-2 py-0.5 text-[10px] text-red-700">曾合格→不合格</span>}
              {u.failed_then_passed && <span className="rounded-full border border-amber-300 px-2 py-0.5 text-[10px] text-amber-700">不合格后复测合格</span>}</div></td>
            <td className={td}>{fmtCNFull(u.last_tested_at)}</td>
            <td className={td}>{[u.latest.company, u.latest.line, u.latest.station].filter(Boolean).join(' / ') || u.latest.deployment_id || '—'}</td>
            <td className={`${td} font-mono`}>{number(u.latest.pd_max_pc, 3)} pC</td>
            <td className={td}>{u.tests} 次{u.tests > 1 && <span className="text-slate-400">（合格 {u.pass_count} · 不合格 {u.fail_count}{u.unknown_count ? ` · 无判定 ${u.unknown_count}` : ''}）</span>}</td>
          </tr>
          {expanded.has(u.serial) && <tr className="bg-slate-50/60"><td colSpan={7} className="px-3 pb-3 pt-1">
            <table className="w-full rounded-lg border bg-white"><thead><tr>{['测试时间', '工位', 'Method', '流程状态', '仪器判定', 'PD Max', '采样点', ''].map((s, i) => <th key={i} className={th}>{s}</th>)}</tr></thead>
              <tbody className="divide-y">{u.runs.map((r, i) => <tr key={r.run_id}>
                <td className={td}>{fmtCNFull(r.started_at)}{i === 0 && <span className="ml-2 text-[10px] text-slate-400">最后一次</span>}</td>
                <td className={td}>{[r.company, r.line, r.station].filter(Boolean).join(' / ') || r.deployment_id || '—'}</td>
                <td className={td}>{r.method}</td><td className={td}>{statuses[r.status] || r.status}</td>
                <td className={td}><Badge value={r.judgment} /></td><td className={`${td} font-mono`}>{number(r.pd_max_pc, 3)} pC</td>
                <td className={td}>{r.sample_count.toLocaleString()}</td>
                <td className={td}><Button variant="outline" size="sm" disabled={detailBusy} onClick={e => { e.stopPropagation(); openRun(r.run_id) }}>查看详情</Button></td>
              </tr>)}</tbody></table>
          </td></tr>}
        </Fragment>)}
          {!data.items.length && <tr><td colSpan={7} className="py-16 text-center text-sm text-slate-400">{busy ? '正在读取 PD 记录…' : demo ? '暂无演示记录' : '暂无生产 PD 测试记录；产线测完并上传后自动出现在这里。'}</td></tr>}</tbody></table></div>
        <div className="flex items-center justify-between border-t p-3 text-xs text-slate-500"><span>共 {data.total} 台，每页 {data.limit} 台；第 {data.page + 1} 页</span><div className="flex gap-2"><Button variant="outline" size="sm" disabled={busy || !data.page} onClick={() => load(data.page - 1)}>上一页</Button><Button variant="outline" size="sm" disabled={busy || !data.has_more} onClick={() => load(data.page + 1)}>下一页</Button></div></div>
      </section>
    </div>
    {detailBusy && <div className="fixed bottom-5 right-5 flex items-center gap-2 rounded-lg border bg-white p-3 shadow"><Loader2 size={16} className="animate-spin" />读取曲线与报告…</div>}
    <Sheet open={!!selected} onOpenChange={open => { if (!open) { ++detailSequence.current; setSelected(null) } }}><SheetContent side="right" className="w-full overflow-y-auto sm:max-w-[1180px]">
      {selected && <PdTestDetail run={selected} />}
    </SheetContent></Sheet>
  </main>
}
