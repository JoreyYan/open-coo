'use client'

import { useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { ArrowLeft, ArrowRight, CheckCircle2, Clock3, FileSearch, RefreshCw, Search, Users } from 'lucide-react'
import { getApiUrl } from '@/lib/api-config'
import { useWwApi } from '@/lib/ww-kitting'
import { fmtCNFull } from '@/lib/time'
import { importedReports, messageRecord, readMatterResponse, sourceLink, verificationLabel } from './model'
import type { Evidence, MatterDetail, MatterItem, MatterList, Party } from './model'

const STATUS: Record<string, string> = { proposed: '建议待采纳', open: '进行中', done: '已登记完成', dropped: '已取消', blocked: '受阻', pending: '待处理' }
const ROLE: Record<string, string> = { owner: '负责人', requester: '提出人', participant: '参与人', reviewer: '审核人', supplier: '供应商', customer: '客户' }
const KIND: Record<string, string> = { employee: '员工', customer: '客户', supplier: '供应商', organization: '组织', service: '服务账号' }
const CHANNEL: Record<string, string> = { erp: 'ERP', record: '业务记录', task: '关联事项', feishu: '飞书', wecom: '企业微信', email: '邮件', inquiry: '问询', system: '系统' }
const EVENT: Record<string, string> = { message_received: '原始消息内容归档', imported_progress: '历史进展导入', legacy_note: '历史记录（非验收证据）', plan_saved: '验收计划登记', verification: '证据核验', trusted_observation: '业务事实读取', source_linked: '原始来源关联', progress: '进展登记', task_progress: '进展登记', commitment: '交期 / 承诺' }
const tone = { good: 'bg-emerald-50 text-emerald-800 border-emerald-200', warn: 'bg-amber-50 text-amber-800 border-amber-200', neutral: 'bg-slate-100 text-slate-600 border-slate-200' }

function Badge({ item }: { item: MatterItem }) {
  const value = verificationLabel(item)
  return <span className={`inline-flex rounded-full border px-2 py-1 text-xs ${tone[value.tone]}`}>{value.label}</span>
}

function Person({ person, directory = [] }: { person: Party; directory?: Party[] }) {
  const organization = directory.find(p => p.id === person.profile?.organization_id)
  return <div className="space-y-2"><p className="font-medium">{person.display_name}<span className="ml-2 text-xs font-normal text-slate-500">{KIND[person.kind] || person.kind}</span></p>
    {person.kind === 'employee' && <div className="text-xs text-slate-500 space-y-1"><p>岗位：{person.profile?.job_title || '未登记'}</p><p className="whitespace-pre-wrap">职责：{person.profile?.responsibilities || '未登记'}</p><p>所属组织：{organization?.display_name || (person.profile?.organization_id ? '组织资料未读到' : '未登记')}</p></div>}
    {!!person.profile?.roles?.length && <p className="text-xs text-slate-500">系统角色：{person.profile.roles.join('、')}</p>}
    {person.identities?.length ? person.identities.map((i, n) => <p key={n} className="text-xs text-slate-500 break-all"><span className="text-slate-700">{CHANNEL[i.channel] || i.channel}</span> · {i.external_id}<span className="block text-slate-400">身份核实：{fmtCNFull(i.verified_at)}</span></p>) : <p className="text-xs text-slate-400">暂无已核实的渠道身份</p>}</div>
}

function EvidenceCard({ event, onPerson }: { event: Evidence; onPerson: (id: string) => void }) {
  const href = sourceLink(event.source.uri)
  const message = messageRecord(event)
  const text = ['quote', 'relationship', 'note', 'summary', 'text', 'description', 'answer'].map(k => event.payload[k]).filter((v): v is string => typeof v === 'string' && !!v && v !== message.text)
  return <article id={`evidence-${event.id}`} className="rounded-xl border border-slate-200 p-4 space-y-3 scroll-mt-6">
    <div className="flex flex-wrap justify-between gap-2 text-sm"><strong>{EVENT[event.kind] || event.kind}</strong><span className="text-slate-500">{CHANNEL[event.source.channel] || event.source.channel}</span></div>
    <div className="grid sm:grid-cols-2 gap-2 text-xs text-slate-500">{event.kind === 'message_received' ? <><p>原消息发送：<span className="text-slate-800">{fmtCNFull(message.sentAt)}</span></p><p>此内容版本登记：<span className="text-slate-800">{fmtCNFull(message.capturedAt)}</span></p><p className="sm:col-span-2">此版本产生时间：{event.occurred_at ? fmtCNFull(event.occurred_at) : '未获取，不用原发送时间代替编辑时间'}</p></> : <><p>证据发生：<span className="text-slate-800">{event.occurred_at ? fmtCNFull(event.occurred_at) : '未提供发生时间'}</span></p><p>台账登记：<span className="text-slate-800">{fmtCNFull(event.recorded_at)}</span></p></>}</div>
    {message.text && <div className="rounded-lg bg-slate-50 p-3"><p className="text-xs text-slate-500 mb-2">原始消息正文</p><p className="text-sm whitespace-pre-wrap break-words">{message.text}</p></div>}
    {text.map((t, i) => <p key={i} className="text-sm whitespace-pre-wrap break-words">{t}</p>)}
    {importedReports(event).map((report, i) => <div key={i} className="border-l-2 border-slate-200 pl-3 space-y-2"><p className="text-sm whitespace-pre-wrap break-words">{report.text}</p>{report.waiting && <p className="text-sm text-amber-800">等待：{report.waiting}</p>}<p className="text-xs text-slate-500">原登记时间：{fmtCNFull(report.recordedAt)} · 原登记人：{report.actor}</p></div>)}
    <div className="text-xs text-slate-500 space-y-2">{event.source_person && <div className="rounded-lg bg-slate-50 p-3">{event.source_person.verified && event.source_person.party_id ? <p>原始发言人：<button onClick={() => onPerson(event.source_person!.party_id!)} className="text-blue-700 font-medium hover:underline">{event.source_person.display_name}</button> · {CHANNEL[event.source_person.channel]}已核身份</p> : <div><p>原始发送者：{event.source_person.external_id || '未记录发送者标识'}（未核验）</p>{event.source_person.candidate_display_name && <p className="mt-1">地址对应：{event.source_person.candidate_display_name} 的已登记邮箱；发件身份仍未核验。</p>}<p className="mt-1">{event.source_person.reason}</p></div>}</div>}<p>台账登记者：{event.actor?.name || event.actor?.email || event.actor?.principal_id || '未记录'}</p>{event.source.actor_id && <p>来源身份编号：{event.source.actor_id}</p>}<p className="break-all">原始来源编号：{event.source.source_id}</p>{href && <a href={href} target="_blank" rel="noopener noreferrer" className="inline-block text-blue-700 hover:underline">打开原始证据 ↗</a>}</div>
    <details className="text-xs"><summary className="cursor-pointer text-slate-500">完整证据字段</summary><pre className="mt-2 p-3 rounded-lg bg-slate-50 whitespace-pre-wrap break-all max-h-96 overflow-auto">{JSON.stringify(event.payload, null, 2)}</pre></details>
  </article>
}

function Detail({ value, offset, onOffset, directory, onPerson }: { value: MatterDetail; offset: number; onOffset: (offset: number) => void; directory: Party[]; onPerson: (id: string) => void }) {
  const plan = value.matter.plan || {}
  const last = value.latest_verification
  const evidenceById = new Set(value.events.map(e => e.id))
  return <div className="space-y-5">
    <section className="rounded-2xl bg-white border border-slate-200 p-5 space-y-4">
      <div className="flex flex-wrap items-center gap-2"><span className="font-mono text-xs text-slate-500">{value.task.task_no}</span><Badge item={value} /></div><h2 className="text-xl font-semibold">{value.task.title}</h2>
      <div className="grid sm:grid-cols-3 gap-3 text-sm"><div><span className="block text-xs text-slate-400 mb-1">ERP 原任务状态</span>{STATUS[value.task.status] || value.task.status}</div><div><span className="block text-xs text-slate-400 mb-1">原任务负责人</span>{value.task.owner || '待指定'}</div><div><span className="block text-xs text-slate-400 mb-1">原截止日期</span>{value.task.due_date?.slice(0, 10) || '未填写'}</div></div>
      {value.task.detail && <div className="rounded-lg bg-slate-50 p-3"><h3 className="text-xs text-slate-500 mb-2">原任务说明</h3><p className="text-sm whitespace-pre-wrap break-words">{value.task.detail}</p></div>}
      {value.task.done_note && <p className="text-sm whitespace-pre-wrap"><span className="text-slate-500">ERP 完成登记：</span>{value.task.done_note}</p>}
    </section>
    <section className="rounded-2xl bg-white border border-slate-200 p-5 space-y-4"><h3 className="font-semibold">目标、范围与完成条件</h3>
      <div className="grid sm:grid-cols-2 gap-4 text-sm"><div><p className="text-xs text-slate-500 mb-1">目标</p><p className="whitespace-pre-wrap">{plan.goal || '尚未建立核验计划'}</p></div><div><p className="text-xs text-slate-500 mb-1">范围</p><p className="whitespace-pre-wrap">{plan.scope || '尚未登记原事项范围'}</p></div></div>
      {!!plan.objects?.length && <div className="space-y-2"><h4 className="text-xs text-slate-500">关联业务对象</h4>{plan.objects.map(o => <details key={o.id} className="rounded-lg border px-3 py-2 text-sm"><summary className="cursor-pointer">{o.label} <span className="text-xs text-slate-400">{CHANNEL[o.kind] || o.kind}</span></summary><pre className="pt-2 text-xs whitespace-pre-wrap break-all text-slate-500">{JSON.stringify(o.locator, null, 2)}</pre></details>)}</div>}
      {!plan.criteria?.length && <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">没有完成条件与可核验证据，不能据此判定事项完成。</p>}
      {plan.criteria?.map(c => { const result = last?.current ? last.results.find(r => r.criterion_id === c.id) : undefined; const met = result?.result === 'met' && !!result.source_event_ids.length; return <div key={c.id} className="border-t pt-4 space-y-2"><div className="flex justify-between gap-3 text-sm"><p className="font-medium">{c.description}</p><span className={`shrink-0 ${met ? 'text-emerald-700' : 'text-amber-700'}`}>{met ? '已满足' : result?.result === 'not_met' ? '未满足' : '待核验'}</span></div><p className="text-xs text-slate-500">原任务依据：{c.scope_quote}</p>{result?.note && <p className="text-sm whitespace-pre-wrap">{result.note}</p>}{result?.source_event_ids.map(id => evidenceById.has(id) ? <a key={id} href={`#evidence-${id}`} className="inline-block mr-3 text-xs text-blue-700 hover:underline">查看证据</a> : <span key={id} className="inline-block mr-3 text-xs text-slate-500">证据在其他历史页 · {id.slice(0, 8)}</span>)}</div> })}
      {!!value.verification.unmet_criteria.length && <div className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900"><p className="font-medium mb-2">当前核验缺口</p>{value.verification.unmet_criteria.map(c => <p key={c.id} className="mt-1">• {c.reason}</p>)}</div>}
      <p className="text-xs text-slate-500">计划版本 {value.matter.revision} · 最近有效核验：{fmtCNFull(value.verification.checked_at)}</p>{last && <div className="text-sm border-t pt-3"><p className="text-xs text-slate-500 mb-1">{last.current ? '最近核验说明' : '历史核验（已过期，不能作为当前完成依据）'} · {fmtCNFull(last.recorded_at)}</p><p className="whitespace-pre-wrap">{last.summary}</p></div>}
    </section>
    <section className="rounded-2xl bg-white border border-slate-200 p-5 space-y-4"><h3 className="font-semibold">参与人员与事项职责</h3>{plan.roles?.length ? <div className="grid sm:grid-cols-2 gap-3">{plan.roles.map((r, i) => { const p = value.parties.find(p => p.id === r.party_id); return <div key={i} className="border rounded-lg p-3"><p className="text-xs font-medium text-blue-700 mb-2">{ROLE[r.role] || r.role}</p>{p ? <Person person={p} directory={directory} /> : <p className="text-sm text-slate-500">身份资料未读到 · {r.party_id}</p>}</div> })}</div> : <p className="text-sm text-slate-500">尚未登记事项角色。原任务负责人：{value.task.owner || '待指定'}。</p>}
      {!!value.interaction_party_ids?.length && <div className="border-t pt-3"><h4 className="text-sm font-medium">已有真实互动的人员</h4><p className="text-xs text-slate-500 mt-1">依据原始发送者的可信渠道身份关联；互动参与不改变原负责人和验收条件。</p><div className="flex flex-wrap gap-2 mt-3">{value.interaction_party_ids.map(id => <button key={id} onClick={() => onPerson(id)} className="rounded-full bg-blue-50 border border-blue-200 text-blue-800 text-xs px-3 py-1.5">{value.parties.find(p => p.id === id)?.display_name || directory.find(p => p.id === id)?.display_name || '已核身份'} · 查看关联事项</button>)}</div></div>}
      {!!plan.commitments?.length && <div className="border-t pt-3 space-y-2"><h4 className="text-sm font-medium">承诺与等待事项</h4>{plan.commitments.map(c => <div key={c.id} className="text-sm"><p>{c.description}</p><p className="text-xs text-slate-500">{value.parties.find(p => p.id === c.party_id)?.display_name || '身份待核实'} · {c.state === 'fulfilled' ? '已兑现' : c.state === 'cancelled' ? '已取消' : '待兑现'} · {fmtCNFull(c.due_at)}</p></div>)}</div>}
      {!!plan.dependencies?.length && <p className="text-xs text-slate-500">依赖事项：{plan.dependencies.join('、')}</p>}
    </section>
    <section className="rounded-2xl bg-white border border-slate-200 p-5 space-y-3"><div className="flex flex-wrap justify-between gap-2"><h3 className="font-semibold">证据与处理履历</h3><span className="text-xs text-slate-500">共 {value.event_total} 条 · 北京时间</span></div><p className="text-xs text-slate-500">发生时间取自证据；登记时间反映写入台账的时间。供应商承诺不等于实际到货。</p>{value.events.length ? value.events.map(e => <EvidenceCard key={e.id} event={e} onPerson={onPerson} />) : <p className="py-6 text-sm text-slate-500">暂无已登记证据，不能据此判断已完成。</p>}<div className="flex justify-between gap-2 pt-2"><button disabled={!offset} onClick={() => onOffset(Math.max(0, offset - 50))} className="border rounded-lg px-3 py-2 text-sm disabled:opacity-40">上一页</button><span className="text-xs text-slate-500 self-center">{value.event_total ? `${offset + 1}–${offset + value.events.length} / ${value.event_total}` : '0 条记录'}</span><button disabled={value.next_event_offset == null} onClick={() => onOffset(value.next_event_offset!)} className="border rounded-lg px-3 py-2 text-sm disabled:opacity-40">下一页</button></div></section>
  </div>
}

export default function MattersPage() {
  const { authenticatedFetch } = useWwApi()
  const fetchRef = useRef(authenticatedFetch)
  fetchRef.current = authenticatedFetch
  const [draft, setDraft] = useState(''), [query, setQuery] = useState(''), [person, setPerson] = useState('')
  const [refresh, setRefresh] = useState(0), [loading, setLoading] = useState(true), [error, setError] = useState('')
  const [list, setList] = useState<MatterList | null>(null), [selected, setSelected] = useState(''), [offset, setOffset] = useState(0)
  const [people, setPeople] = useState<Party[]>([])
  const [detail, setDetail] = useState<MatterDetail | null>(null), [detailError, setDetailError] = useState(''), [detailLoading, setDetailLoading] = useState(false)
  const [detailKey, setDetailKey] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    let active = true
    setLoading(true); setError(''); setList(null)
    const params = new URLSearchParams({ q: query, person })
    void fetchRef.current(getApiUrl(`/api/erp/coo/matters?${params}`), { cache: 'no-store', signal: controller.signal }).then(r => readMatterResponse(r, false)).then(value => {
      if (!active) return
      const data = value as MatterList
      setList(data); setPeople(data.people); setSelected(current => data.items.some(i => i.task.task_no === current) ? current : data.items[0]?.task.task_no || ''); setOffset(0)
    }).catch(e => { if (active) setError(e instanceof Error ? e.message : '台账读取失败') }).finally(() => { if (active) setLoading(false) })
    return () => { active = false; controller.abort() }
  }, [query, person, refresh])
  useEffect(() => {
    setDetail(null); setDetailError('')
    if (!selected || !list?.items.some(i => i.task.task_no === selected)) { setDetailLoading(false); return }
    const controller = new AbortController()
    let active = true
    setDetailLoading(true)
    void fetchRef.current(getApiUrl(`/api/erp/coo/matters/${encodeURIComponent(selected)}?offset=${offset}`), { cache: 'no-store', signal: controller.signal }).then(r => readMatterResponse(r, true)).then(value => {
      if (!active) return
      const data = value as MatterDetail
      if (data.task.task_no !== selected) throw new Error('事项编号与读取结果不一致，请重新选择')
      setDetail(data); setDetailKey(`${selected}:${offset}`)
    }).catch(e => { if (active) setDetailError(e instanceof Error ? e.message : '详情读取失败') }).finally(() => { if (active) setDetailLoading(false) })
    return () => { active = false; controller.abort() }
  }, [selected, offset, list])
  const selectedPerson = list?.people.find(p => p.id === person)
  const good = list?.items.filter(i => verificationLabel(i).tone === 'good').length || 0
  const selectPerson = (id: string) => { setPerson(id); setQuery(''); setDraft(''); setOffset(0) }
  return <main className="max-w-[1600px] mx-auto p-4 md:p-8 space-y-5 text-slate-900">
    <header className="flex flex-wrap justify-between gap-4"><div><Link href="/erp/coo/tasks" className="inline-flex items-center gap-1 text-sm text-blue-700 mb-3"><ArrowLeft size={15} /> 返回事项看板</Link><h1 className="text-3xl font-semibold tracking-tight">人员与事项台账</h1><p className="text-sm text-slate-500 mt-2">按人看责任，按事核范围。每条完成结论都能回到原始业务证据。</p></div><div className="text-right space-y-2"><p className="text-xs text-slate-500">只读 · 管理员可见</p><p className="text-sm">{list?.viewer.name || list?.viewer.email || '正在核对登录身份'}</p><button onClick={() => setRefresh(v => v + 1)} disabled={loading} className="inline-flex items-center gap-2 border rounded-lg bg-white px-4 py-2 text-sm disabled:opacity-50"><RefreshCw size={15} className={loading ? 'animate-spin' : ''} />刷新台账</button></div></header>
    <div className="grid sm:grid-cols-3 gap-3">{[[Users, '人员 / 合作方', list?.people.length], [FileSearch, '当前筛选事项', list?.items.length], [CheckCircle2, '完成条件已核实', list ? good : undefined]].map(([Icon, label, count], i) => { const Graphic = Icon as typeof Users; return <div key={i} className="rounded-xl border bg-white p-4 flex items-center gap-4"><Graphic size={22} className="text-blue-700" /><div><p className="text-xs text-slate-500">{label as string}</p><p className="text-2xl font-semibold mt-1">{count == null ? '—' : count as number}</p></div></div> })}</div>
    <form onSubmit={e => { e.preventDefault(); setQuery(draft.trim()) }} className="flex flex-wrap gap-3 rounded-xl border bg-white p-4"><label className="relative flex-1 min-w-52"><Search size={17} className="absolute left-3 top-3 text-slate-400" /><input aria-label="搜索人员与事项" placeholder="搜索任务编号、标题、负责人、原任务说明" maxLength={200} value={draft} onChange={e => setDraft(e.target.value)} className="w-full border rounded-lg pl-9 pr-3 py-2 text-sm" /></label><select aria-label="按人员筛选" value={person} onChange={e => { setPerson(e.target.value); setSelected(''); setOffset(0) }} className="border rounded-lg px-3 py-2 text-sm min-w-40"><option value="">全部人员 / 合作方</option>{people.map(p => <option key={p.id} value={p.id}>{p.display_name}</option>)}</select><button className="bg-blue-700 text-white rounded-lg px-5 py-2 text-sm">查询</button></form>
    {error && <div role="alert" className="rounded-xl border border-red-200 bg-red-50 text-red-800 p-4">{error}。未将读取失败当作没有事项。</div>}
    {selectedPerson && <section className="rounded-xl border bg-blue-50/40 p-4"><Person person={selectedPerson} directory={people} /></section>}
    {loading ? <p role="status" className="p-8 text-center text-slate-500">正在读取人员身份和事项记录…</p> : list && <div className="grid lg:grid-cols-[360px_minmax(0,1fr)] gap-5 items-start">
      <aside className="rounded-2xl border bg-white overflow-hidden lg:sticky lg:top-4"><div className="px-4 py-3 border-b bg-slate-50 text-sm font-medium">事项索引 · {list.items.length} 件</div><div className="divide-y lg:max-h-[78vh] overflow-auto">{list.items.length ? list.items.map(i => <button key={i.task.task_no} onClick={() => { setSelected(i.task.task_no); setOffset(0) }} className={`w-full text-left p-4 space-y-3 ${selected === i.task.task_no ? 'bg-blue-50 border-l-4 border-l-blue-600' : 'hover:bg-slate-50 border-l-4 border-l-transparent'}`} aria-current={selected === i.task.task_no ? 'true' : undefined}><div className="flex justify-between text-xs gap-2"><span className="font-mono text-slate-500">{i.task.task_no}</span><ArrowRight size={14} className="text-slate-400" /></div><p className="font-medium text-sm leading-6">{i.task.title}</p><p className="text-xs text-slate-500">{i.task.owner || '待指定负责人'} · ERP：{STATUS[i.task.status] || i.task.status}</p><Badge item={i} /></button>) : <p className="p-6 text-sm text-slate-500">当前筛选没有匹配事项。</p>}</div></aside>
      <div>{detailLoading ? <p role="status" className="rounded-xl border bg-white p-8 text-slate-500 flex gap-2"><Clock3 size={18} />正在读取该事项的证据与核验记录…</p> : detailError ? <div role="alert" className="rounded-xl bg-red-50 border border-red-200 p-5 text-red-800">{detailError}<button onClick={() => setRefresh(v => v + 1)} className="block mt-3 underline">重新读取</button></div> : detail && detailKey === `${selected}:${offset}` && detail.task.task_no === selected ? <Detail value={detail} offset={offset} onOffset={setOffset} directory={people} onPerson={selectPerson} /> : <p className="p-8 text-slate-500">选择一个事项，查看责任与证据。</p>}</div>
    </div>}
  </main>
}
