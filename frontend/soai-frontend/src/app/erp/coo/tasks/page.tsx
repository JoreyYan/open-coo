'use client'

import { SITE } from '@/lib/site'
import { useCallback, useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { getApiUrl } from '@/lib/api-config'
import { useWwApi } from '@/lib/ww-kitting'
import { fmtCN, fmtCNFull, parseUTC } from '@/lib/time'
import CreateTask from './CreateTask'
import { RefreshCw, Search, ChevronDown, ClipboardList, AlertCircle } from 'lucide-react'

type Status = 'open' | 'promised' | 'waiting' | 'proposed' | 'answered' | 'review' | 'done' | 'verified' | 'dropped'
type Source = 'erp' | 'legacy' | 'dsh' | 'inquiry'
interface History { at?: string; kind?: string; state?: string; text?: string; note?: string; evidence?: string; due_at?: string; source_ref?: string; waiting_on?: string }
interface ProgressEvidence {
  id: string; text: string; at: string; reported_at: string; occurred_at: string | null; by: string; waiting_on: string
  source: { channel: 'feishu' | 'wecom' | 'email' | 'inquiry'; source_id: string; chat_id?: string; mail_ref?: string; actor_id?: string; actor_name?: string; occurred_at?: string }
}
interface Item {
  scope_kind?: 'product' | 'new_product' | 'system' | 'unassigned'; product_codes?: string[]; customer_code?: string; scope_basis?: string
  matter_key: string; category: string; category_inferred: boolean
  id: string; sources: Source[]; ref?: string; related_ref?: string; title?: string; owner?: string; owner_email?: string
  status: Status; source_state: string; overdue: boolean; due_at?: string; next_nudge_at?: string
  last_nudge_at?: string; nudge_count?: number; updated_at?: string; detail?: string; answer?: string
  evidence?: string; history: History[]; supplier?: string; project?: string
  aliases?: { ref: string; status: Status; due_at?: string; reason: string }[]
  communications?: Item[]; unmatched_topics?: string[]; linked_refs?: string[]
  progress_evidence?: ProgressEvidence[]
}
interface Board { products?: { code: string; name: string; stage?: string; customer_codes?: string[] }[]; products_ok?: boolean; scope_warning?: string; read_at: string; partial: boolean; directory_ok: boolean; people: { id: string; name: string }[]; sources: { id: Source; ok: boolean; count: number | null; error?: string }[]; items: Item[]; unassigned_communications?: Item[] }
const CATEGORY: Record<string, string> = { purchase: '采购供应', quality: '品质改善', rd: '研发技术', delivery: '计划交付', sales: '业务客户', production: '生产工艺', finance: '财务结算', operations: '运营与系统', other: '待分类' }
const SOURCE: Record<Source, string> = { erp: 'ERP 任务', legacy: 'COO 跟进台账', dsh: 'dsh 长期事项', inquiry: '同事问询' }
const STATUS: Record<Status, string> = { open: '进行中', promised: '已有承诺', waiting: '等待结果', proposed: '建议待采纳', answered: '已回复·待验收', review: '待核实', done: 'ERP 登记完成', verified: '已核实解决', dropped: '已取消' }
const COMPLETE: Status[] = ['done', 'verified']
const CLOSED: Status[] = [...COMPLETE, 'dropped']
const HISTORY: Record<string, string> = { open: '登记事项', close: '台账关闭', reopen: '重新跟进', progress: '进展汇报', waiting: '等待事项' }
const CHANNEL: Record<ProgressEvidence['source']['channel'], string> = { feishu: '飞书', wecom: '企业微信', email: '邮件', inquiry: '同事问询答复' }
const ownerOf = (i: Item) => i.owner || i.owner_email || '待指定'
const isProductScope = (i: Item) => i.scope_kind === 'product' || i.scope_kind === 'new_product'
const scopeKey = (i: Item) => isProductScope(i) && i.product_codes?.length ? [...i.product_codes].sort().join(' / ') : i.scope_kind === 'system' ? 'system' : 'unassigned'
const inScope = (i: Item, scope: string) => scope === 'all' || (isProductScope(i) ? i.product_codes?.includes(scope) : scopeKey(i) === scope)
const formatProductCode = (code: string, products: Board['products']) => {
  if (code.startsWith('NEW:')) return `[新品/客户型号] ${code.slice(4)}`
  const prod = products?.find(p => p.code === code)
  const stageTag = prod?.stage && prod.stage !== '量产' ? `（${prod.stage}）` : ''
  return `${code} · ${prod?.name || '产品事项'}${stageTag}`
}
const scopeName = (key: string, products: Board['products']) => key === 'system' ? '系统 · 不属于具体产品料号' : key === 'unassigned' ? '待确认归属' : key.split(' / ').map(code => formatProductCode(code, products)).join(' / ')
const closed = (rows: Item[]) => rows.every(i => CLOSED.includes(i.status))
function groupBy(items: Item[], person = false) {
  const groups = new Map<string, { key: string; name: string; category: string; rows: Item[] }>()
  for (const item of items) {
    const key = person ? ownerOf(item) : item.matter_key
    const group = groups.get(key)
    if (group) group.rows.push(item)
    else groups.set(key, { key, name: person ? ownerOf(item) : `${item.ref ? item.ref + ' · ' : ''}${item.title || '未填写事项'}`, category: item.category, rows: [item] })
  }
  return [...groups.values()].map(group => {
    const primary = group.rows.find(i => i.matter_key === `ref:${i.ref}` && !i.ref?.startsWith('T-')) || group.rows[0]
    return person ? group : { ...group, category: primary.category, name: `${primary.ref ? primary.ref + ' · ' : ''}${primary.title || '未填写事项'}` }
  })
}
const communicationOf = (rows: Item[]) => [...new Map(rows.flatMap(i => i.communications || []).map(i => [i.id, i])).values()]
const progressEvidenceOf = (rows: Item[]) => [...new Map(rows.flatMap(i => i.progress_evidence || []).map(i => [i.id, i])).values()]
function latestProgress(rows: Item[]) {
  let latest: { item: Item; entry: History; timestamp: number } | null = null
  for (const item of rows) for (const entry of item.history) {
    if (entry.kind !== 'progress' || (!entry.text?.trim() && !entry.waiting_on?.trim())) continue
    const timestamp = parseUTC(entry.at)?.getTime() ?? Number.NEGATIVE_INFINITY
    if (!latest || timestamp >= latest.timestamp) latest = { item, entry, timestamp }
  }
  return latest
}
function LatestProgress({ rows }: { rows: Item[] }) {
  const latest = latestProgress(rows)
  if (!latest) return null
  return <div className="mt-3 rounded-lg border border-blue-100 bg-blue-50/70 p-3 text-sm">
    <p className="text-xs font-medium text-blue-800">最新进展 · {latest.entry.at ? fmtCNFull(latest.entry.at) : '日期未记录'}{rows.length > 1 && latest.item.ref ? ` · ${latest.item.ref}` : ''}</p>
    {latest.entry.text && <p className="mt-1 whitespace-pre-wrap break-words text-slate-700">{latest.entry.text}</p>}
    {latest.entry.waiting_on && <p className="mt-1 whitespace-pre-wrap break-words text-xs text-amber-800">等待事项：{latest.entry.waiting_on}</p>}
  </div>
}
function ProgressEvidenceRecord({ evidence }: { evidence: ProgressEvidence }) {
  const occurred = evidence.occurred_at || evidence.source.occurred_at
  return <div className="rounded-lg border border-blue-100 bg-white p-4 text-sm">
    <p className="text-xs text-slate-500">登记时间：{fmtCNFull(evidence.reported_at || evidence.at)} · 来源时间：{occurred ? fmtCNFull(occurred) : '未记录'}</p>
    <p className="mt-2 break-all text-xs text-blue-800">来源：{CHANNEL[evidence.source.channel]} · {evidence.source.source_id}</p>
    {(evidence.source.actor_name || evidence.by) && <p className="mt-1 text-xs text-slate-500">{evidence.source.actor_name ? `来源人：${evidence.source.actor_name}` : ''}{evidence.source.actor_name && evidence.by ? ' · ' : ''}{evidence.by ? `登记人：${evidence.by}` : ''}</p>}
    <p className="mt-2 whitespace-pre-wrap break-words">{evidence.text}</p>
    {evidence.waiting_on && <p className="mt-2 whitespace-pre-wrap text-xs text-amber-800">等待事项：{evidence.waiting_on}</p>}
  </div>
}
function Communication({ item }: { item: Item }) {
  return <details className="rounded-lg border border-slate-200 bg-white p-4">
    <summary className="cursor-pointer text-sm"><span className="font-mono">{item.ref}</span> · 问询对象：{ownerOf(item)} · {STATUS[item.status]}</summary>
    <p className="text-sm whitespace-pre-wrap mt-3">{item.title}</p>
    {item.answer && <div className="mt-3 rounded-lg bg-blue-50 p-3 text-sm whitespace-pre-wrap"><p className="font-medium mb-1">对方回复 · {time(item.updated_at)}</p>{item.answer}</div>}
    {item.unmatched_topics && <p className="text-xs text-amber-800 mt-3">尚未唯一定位：{item.unmatched_topics.join('、') || '未填写事项关联'}{item.linked_refs?.length ? `；已关联 ${item.linked_refs.join('、')}` : ''}</p>}
    <p className="text-xs text-slate-500 mt-3">问询记录不新增事项、不改变负责人；收到答复后仍需核对工作结果。</p>
  </details>
}
function time(value?: string) { return value ? (value.length === 10 ? value : fmtCN(value)) : '未设置' }
function badge(status: Status) {
  if (COMPLETE.includes(status)) return 'bg-emerald-50 text-emerald-700 border-emerald-200'
  if (status === 'review' || status === 'answered') return 'bg-amber-50 text-amber-800 border-amber-200'
  if (status === 'dropped') return 'bg-slate-100 text-slate-500 border-slate-200'
  return 'bg-blue-50 text-blue-700 border-blue-200'
}

export default function CooTaskBoard() {
  const { authenticatedFetch } = useWwApi()
  const [board, setBoard] = useState<Board | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [query, setQuery] = useState('')
  const [owner, setOwner] = useState('all')
  const [filter, setFilter] = useState('active')
  const [source, setSource] = useState('all')
  const [category, setCategory] = useState('all')
  const [view, setView] = useState('matters')
  const [scope, setScope] = useState('all')
  const [creating, setCreating] = useState(false)
  const [notice, setNotice] = useState('')
  const load = useCallback(async () => {
    setLoading(true); setError('')
    try {
      const response = await authenticatedFetch(getApiUrl('/api/erp/coo/tasks'), { cache: 'no-store' })
      const data = await response.json()
      if (!response.ok || !data.success) throw new Error(data.error || '读取失败')
      setBoard(data)
    } catch (e) { setError(e instanceof Error ? e.message : '读取失败') }
    finally { setLoading(false) }
  }, [authenticatedFetch])
  useEffect(() => {
    void load()
    const timer = setInterval(() => { if (!document.hidden) void load() }, 60000)
    return () => clearInterval(timer)
  }, [load])
  const items = board?.items || []
  const owners = useMemo(() => [...new Set(items.map(i => i.owner || i.owner_email || '待指定'))].sort(), [items])
  const matters = groupBy(items)
  const scopeMatters = matters.filter(m => m.rows.some(i => inScope(i, scope)))
  const scopeOptions = ['all', ...[...new Set(items.flatMap(i => i.product_codes || []))].sort(), 'system', 'unassigned']
  const counts = {
    all: scopeMatters.length,
    active: scopeMatters.filter(m => m.rows.some(i => !CLOSED.includes(i.status) && i.status !== 'proposed')).length,
    proposed: scopeMatters.filter(m => m.rows.every(i => i.status === 'proposed')).length,
    overdue: scopeMatters.filter(m => m.rows.some(i => i.overdue)).length,
    review: scopeMatters.filter(m => m.rows.some(i => ['answered', 'review'].includes(i.status))).length,
    done: scopeMatters.filter(m => closed(m.rows) && m.rows.some(i => COMPLETE.includes(i.status))).length,
  }
  const scoped = scopeMatters.filter(m => {
    if (!m.rows.some(i => (owner === 'all' || ownerOf(i) === owner) && (source === 'all' || i.sources.includes(source as Source) || (source === 'inquiry' && i.communications?.length)))) return false
    if (filter === 'active' && !m.rows.some(i => !CLOSED.includes(i.status) && i.status !== 'proposed')) return false
    if (filter === 'proposed' && !m.rows.every(i => i.status === 'proposed')) return false
    if (filter === 'overdue' && !m.rows.some(i => i.overdue)) return false
    if (filter === 'review' && !m.rows.some(i => ['answered', 'review'].includes(i.status))) return false
    if (filter === 'done' && (!closed(m.rows) || !m.rows.some(i => COMPLETE.includes(i.status)))) return false
    return m.rows.some(i => [i.ref, i.related_ref, i.title, i.owner, i.owner_email, i.detail, i.answer, ...(i.product_codes || []), ...(i.aliases || []).map(a => a.ref), ...(i.communications || []).flatMap(c => [c.ref, c.title, c.owner, c.answer])].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
  })
  const visible = scoped.filter(m => category === 'all' || m.category === category)
  const groups = view === 'matters' ? visible : groupBy(visible.flatMap(m => m.rows).filter(i => owner === 'all' || ownerOf(i) === owner), true)
  const sections = new Map<string, Map<string, typeof groups>>()
  for (const group of groups) {
    const key = view === 'matters' ? scopeKey(group.rows[0]) : ''
    const buckets = sections.get(key) || new Map<string, typeof groups>()
    const business = view === 'matters' ? group.category : ''
    buckets.set(business, [...(buckets.get(business) || []), group])
    sections.set(key, buckets)
  }
  const pendingCommunications = (board?.unassigned_communications || []).filter(i =>
    (owner === 'all' || ownerOf(i) === owner) && [i.ref, i.title, i.owner, i.answer, i.related_ref].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
  return <main className="max-w-7xl mx-auto p-4 md:p-8 space-y-6 text-slate-900">
    <header className="flex flex-wrap items-start justify-between gap-4">
      <div><div className="flex items-center gap-2 text-sm text-blue-700 mb-2"><ClipboardList size={18} /> {SITE.COMPANY_SHORT || 'open-coo'} COO</div>
        <h1 className="text-3xl font-semibold tracking-tight">事项看板</h1>
        <p className="text-sm text-slate-500 mt-2">按产品料号看全部事情：谁负责、进展如何，以及解决的依据。</p>
      </div>
      <div className="flex items-center gap-4 text-sm"><Link href="/erp/coo/matters" className="text-blue-700 hover:underline">人员与事项台账</Link><Link href="/erp/coo" className="text-blue-700 hover:underline">查看私聊回执</Link>
        <button onClick={() => void load()} disabled={loading} className="flex items-center gap-2 rounded-lg border bg-white px-4 py-2 disabled:opacity-50"><RefreshCw size={15} className={loading ? 'animate-spin' : ''} />{loading ? '正在读取' : '刷新进展'}</button>
        <button disabled={!board?.directory_ok} onClick={() => setCreating(true)} className="rounded-lg bg-blue-600 text-white px-4 py-2 disabled:opacity-50">＋ 新增任务</button>
      </div>
    </header>
    {notice && <p role="status" className="p-3 rounded-lg bg-emerald-50 text-emerald-800">{notice}</p>}
    {board?.scope_warning && <p role="alert" className="p-3 rounded-lg bg-amber-50 text-amber-800">{board.scope_warning}</p>}
    <section aria-label="产品料号与系统事项" className="space-y-3">
      <div><h2 className="font-semibold">产品料号 / 系统</h2><p className="text-xs text-slate-500 mt-1">先选事项归属，再看采购、品质、研发、交付等工作。多料号事项在总数中只计一件。</p></div>
      <div className="grid sm:grid-cols-2 xl:grid-cols-3 gap-2">{scopeOptions.map(key => <button key={key} onClick={() => { setScope(key); setCategory('all') }} className={`text-left rounded-xl border p-3 ${scope === key ? 'border-blue-500 bg-blue-50 text-blue-800' : 'bg-white text-slate-600'}`}>
        <span className="block text-sm font-medium break-words">{key === 'all' ? '全部产品与系统' : scopeName(key, board?.products)}</span>
        <span className="block text-xs mt-1">{board ? matters.filter(m => m.rows.some(i => inScope(i, key))).length : '—'} 件事</span>
      </button>)}</div>
    </section>
    {error && <div role="alert" className="p-4 rounded-xl bg-red-50 border border-red-200 text-red-800 flex gap-2"><AlertCircle size={20} /><span>{error}{board ? '。下方保留上次读取结果，可能已过时。' : ''}</span></div>}
    {board?.partial && <div role="alert" className="rounded-xl border border-amber-300 bg-amber-50 p-4 text-amber-900">部分来源读取失败：{board.sources.filter(s => !s.ok).map(s => SOURCE[s.id]).join('、')}。数量只反映已读到的记录，不能据此判断全部完成。</div>}
    {board && !board.directory_ok && <p className="text-sm text-amber-800">飞书通讯录暂不可用，已暂停新增任务。</p>}
    <section className="grid grid-cols-2 lg:grid-cols-6 gap-3" aria-label="事项统计">
      {([['all', '全部事项', counts.all], ['active', '正在跟进', counts.active], ['overdue', '原截止已过', counts.overdue], ['review', '待验收 / 核实', counts.review], ['proposed', '建议待采纳', counts.proposed], ['done', '登记完成 / 已核实', counts.done]] as const).map(([key, label, value]) =>
        <button key={key} onClick={() => setFilter(key)} className={`text-left p-5 rounded-xl border bg-white ${filter === key ? 'border-blue-500 ring-1 ring-blue-500' : 'border-slate-200'}`}><div className="text-sm text-slate-500">{label}</div><div className={`text-3xl font-semibold mt-2 ${key === 'overdue' && value ? 'text-red-600' : ''}`}>{board ? value : '—'}</div></button>)}
    </section>
    <section aria-label="业务分类" className="space-y-3">
      <div className="flex gap-2">{[['matters', '按产品料号'], ['people', '按人员']].map(([key, label]) => <button key={key} onClick={() => setView(key)} className={`rounded-lg px-4 py-2 border text-sm ${view === key ? 'bg-slate-900 text-white' : 'bg-white'}`}>{label}</button>)}</div>
      <div className="grid grid-cols-2 md:grid-cols-5 gap-2">{Object.entries({ all: '全部分类', ...CATEGORY }).map(([key, label]) => <button key={key} onClick={() => setCategory(key)} className={`text-left border rounded-lg p-3 text-sm ${category === key ? 'bg-blue-50 border-blue-500 text-blue-800' : 'bg-white'}`}>{label}<span className="float-right">{key === 'all' ? scoped.length : scoped.filter(m => m.category === key).length}</span></button>)}</div>
    </section>
    <section className="rounded-xl border border-slate-200 bg-white overflow-hidden">
      <div className="p-4 flex flex-wrap gap-3 border-b border-slate-100">
        <label className="relative flex-1 min-w-52"><Search size={16} className="absolute top-3 left-3 text-slate-400" /><input aria-label="搜索任务" placeholder="搜索任务、单号或负责人" value={query} onChange={e => setQuery(e.target.value)} className="w-full border rounded-lg pl-9 pr-3 py-2 text-sm" /></label>
        <select aria-label="负责人" value={owner} onChange={e => setOwner(e.target.value)} className="border rounded-lg px-3 py-2 text-sm"><option value="all">全部负责人</option>{owners.map(o => <option key={o}>{o}</option>)}</select>
        <select aria-label="任务状态" value={filter} onChange={e => setFilter(e.target.value)} className="border rounded-lg px-3 py-2 text-sm"><option value="active">正在跟进</option><option value="overdue">原截止已过</option><option value="review">待验收 / 核实</option><option value="proposed">建议待采纳</option><option value="done">登记完成 / 已核实</option><option value="all">全部（含已取消）</option></select>
        <select aria-label="任务来源" value={source} onChange={e => setSource(e.target.value)} className="border rounded-lg px-3 py-2 text-sm"><option value="all">全部来源</option>{Object.entries(SOURCE).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select>
      </div>
      <div className="px-4 py-3 text-xs text-slate-500 flex flex-wrap justify-between gap-2"><span>{visible.length} 件事 · {visible.reduce((n, m) => n + m.rows.length, 0)} 项责任记录 · 点击展开</span><span>每分钟刷新 · {board ? time(board.read_at) : '尚未读取'}（北京时间）</span></div>
      <div className="divide-y divide-slate-100">
        {[...sections].map(([key, buckets]) => <section key={key}>{key && <h2 className="px-5 py-4 bg-slate-900 text-white font-semibold text-sm">{scopeName(key, board?.products)} · {[...buckets.values()].reduce((n, bucket) => n + bucket.length, 0)} 件事</h2>}{[...buckets].map(([business, bucket]) => <div key={business}>{business && <h3 className="px-5 py-3 bg-slate-100 font-medium text-sm">{CATEGORY[business]} · {bucket.length} 件事</h3>}{bucket.map(group => <details key={group.key} className="border-b border-slate-200">
          <summary className="cursor-pointer list-none p-5 flex flex-wrap justify-between gap-3 hover:bg-slate-50"><div className="min-w-0 flex-1"><p className="font-medium break-words">{group.name}</p><p className="text-xs text-slate-500 mt-2">{view === 'matters' ? CATEGORY[group.category] : `${new Set(group.rows.map(i => i.matter_key)).size} 件事`} · {group.rows.length} 项责任记录 · {communicationOf(group.rows).length} 条关联问询{group.rows.some(i => i.progress_evidence) ? ` · ${progressEvidenceOf(group.rows).length} 条进展凭据` : ''}{group.rows.some(i => i.aliases?.length) ? ' · 已归并重复登记' : ''}{group.rows.some(i => i.category_inferred) ? ' · 分类按内容暂分' : ''}</p><LatestProgress rows={group.rows} /></div><div className="text-sm text-slate-500 space-y-1"><p>{view === 'matters' ? [...new Set(group.rows.map(ownerOf))].join('、') : ''}</p><p>{group.rows.filter(i => COMPLETE.includes(i.status)).length}/{group.rows.length} 项登记完成或已核实{group.rows.some(i => i.overdue) ? ' · 有原截止已过事项' : ''}</p></div><ChevronDown size={16} /></summary>
          <div className="border-t border-slate-100 bg-slate-50/50">{group.rows.map(item => <details key={item.id} className="group/item">
          <summary className="list-none cursor-pointer px-4 py-5 hover:bg-slate-50 grid md:grid-cols-[minmax(0,1fr)_120px_160px_160px] gap-4">
            <div className="flex gap-3 min-w-0"><ChevronDown size={16} className="mt-1 shrink-0 text-slate-400 -rotate-90 group-open/item:rotate-0" /><div className="min-w-0"><div className="flex flex-wrap items-center gap-2 mb-1"><span className="text-xs font-mono text-slate-500">{item.ref || '未关联单号'}</span><span className={`text-xs border px-2 py-0.5 rounded-full ${badge(item.status)}`}>{STATUS[item.status]}</span>{item.overdue && <span className="text-xs text-red-600 font-medium">原截止已过</span>}</div><div className="font-medium break-words whitespace-pre-wrap">{item.title || '未填写事项'}</div><div className="text-xs text-slate-400 mt-2">{item.sources.map(s => SOURCE[s]).join(' · ')}{item.related_ref ? ` · 关联 ${item.related_ref}` : ''}</div><LatestProgress rows={[item]} /></div></div>
            <div><div className="text-xs text-slate-400 mb-1">负责人</div><div className="text-sm">{item.owner || item.owner_email || '待指定'}</div></div>
            <div><div className="text-xs text-slate-400 mb-1">截止时间</div><div className={`text-sm ${item.overdue ? 'text-red-600' : ''}`}>{time(item.due_at)}</div></div>
            <div><div className="text-xs text-slate-400 mb-1">下次计划跟进</div><div className="text-sm">{CLOSED.includes(item.status) ? '已停止跟进' : time(item.next_nudge_at)}</div></div>
          </summary>
          <div className="px-6 md:pl-12 pb-6 space-y-4 bg-slate-50/70">
            <div className="grid md:grid-cols-3 gap-3 text-xs text-slate-500"><span>最近更新：{time(item.updated_at)}</span><span>上次提醒：{time(item.last_nudge_at)}</span><span>已提醒：{item.nudge_count == null ? '未统计' : `${item.nudge_count} 次`}</span></div>
            {item.detail && <p className="text-sm whitespace-pre-wrap">{item.detail}</p>}
            <p className="text-xs text-slate-500">事项归属：{scopeName(scopeKey(item), board?.products)}{item.customer_code ? ` · 客户料号/型号：${item.customer_code}` : ''} · {item.scope_basis || '待确认'}</p>
            {!!item.aliases?.length && <div className="rounded-lg border border-blue-200 bg-blue-50 p-4 text-sm"><h2 className="font-medium mb-2">重复登记已归并展示</h2><p>主编号：{item.ref}。原编号、历史和截止日期补充均保留，不重复计算事项。</p>{item.aliases.map(a => <p key={a.ref} className="mt-2">{a.ref} · {STATUS[a.status]} · 截止 {time(a.due_at)} · {a.reason}</p>)}</div>}
            {!!item.communications?.length && <div className="space-y-2"><h2 className="text-sm font-medium">关联问询 · {item.communications.length} 条</h2>{item.communications.map(c => <Communication key={c.id} item={c} />)}</div>}
            {!!item.progress_evidence?.length && <div className="space-y-2"><h2 className="text-sm font-medium">进展凭据 · {item.progress_evidence.length} 条</h2>{item.progress_evidence.map(e => <ProgressEvidenceRecord key={e.id} evidence={e} />)}</div>}
            <div className="rounded-lg border border-slate-200 bg-white p-4"><h2 className="text-sm font-medium mb-2">解决依据</h2><p className="text-sm whitespace-pre-wrap text-slate-600">{item.evidence || '尚无解决凭证。回复、承诺或台账关闭均不自动代表已核实解决。'}</p>{item.status === 'done' && <p className="text-xs text-amber-700 mt-2">当前为 ERP 登记完成；请结合完成说明核对实际结果。</p>}{item.status === 'answered' && <p className="text-xs text-amber-700 mt-2">已收到答复，工作是否解决仍需验收。</p>}</div>
            <div><h2 className="text-sm font-medium mb-3">进展记录</h2>{item.history.length ? <ol className="space-y-3 border-l-2 border-slate-200 pl-4">{item.history.map((h, n) => <li key={n} className="text-sm"><div className="text-xs text-slate-500">{time(h.at)} · {(h.kind ? HISTORY[h.kind] || h.kind : '') || (h.state ? STATUS[h.state as Status] || h.state : '跟进记录')}{h.source_ref ? ` · ${h.source_ref}` : ''}</div><p className="whitespace-pre-wrap mt-1">{h.text || h.note || h.evidence || (h.due_at ? `承诺时间：${time(h.due_at)}` : '状态已登记')}</p>{h.waiting_on && <p className="mt-1 whitespace-pre-wrap text-xs text-amber-800">等待事项：{h.waiting_on}</p>}</li>)}</ol> : <p className="text-sm text-slate-500">尚无详细进展记录</p>}</div>
          </div>
        </details>)}</div></details>)}</div>)}</section>)}
        {!visible.length && <div className="text-center py-16 text-slate-500">{loading ? '正在读取任务进展…' : !board ? '尚未取得任务数据' : '当前筛选没有任务记录'}</div>}
      </div>
    </section>
    {!!pendingCommunications.length && <section className="rounded-xl border border-amber-200 bg-amber-50 p-5 space-y-3"><h2 className="font-medium">全局待归属问询 · {pendingCommunications.length} 条</h2><p className="text-sm text-slate-600">尚未唯一对应到事情及产品，保留在这里供核对，不计为独立事项，不随料号筛选隐藏。</p>{pendingCommunications.map(i => <Communication key={i.id} item={i} />)}</section>}
    <footer className="text-xs text-slate-500 space-y-2"><p>管理员可见。查看和刷新只读取数据，不会催办或调用模型。新增任务登记到 ERP，进入现有 COO 派工跟进。未登记的群聊讨论不计入事项。</p><p>先按 ERP 产品料号或系统归属，再按业务分类展示。产品归属来自明确登记、原文准确料号或品质议题关联；依据不足或冲突保留待确认，不自动归为系统。多料号事项在各相关料号下可查，总数去重。</p><p>同一业务单号合并为一件事；重复登记保留主编号和历史。关联问询仅统计已登记的同事问询，不代表群聊、邮件等全部沟通，不另算事项或改变责任人。不同采购单分别计数，逾期只按已登记的截止时间统计。</p>{board && <p>{board.sources.map(s => `${SOURCE[s.id]}：${s.ok ? `${s.count} 条原始记录` : '读取失败'}`).join('　·　')}</p>}</footer>
    {creating && <CreateTask people={board?.people || []} products={board?.products || []} initialScope={scope} categories={CATEGORY} initialCategory={category === 'all' ? 'other' : category} onClose={() => setCreating(false)} onCreated={async text => { setNotice(text); setCreating(false); await load() }} />}
  </main>
}
