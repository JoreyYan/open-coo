'use client'

import { useCallback, useEffect, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { getApiUrl } from '@/lib/api-config'
import { useWwApi } from '@/lib/ww-kitting'
import { fmtCN } from '@/lib/time'
import {
  ArrowLeft, Loader2, RefreshCw, Sparkles, AlertTriangle, ShieldAlert,
  MessageSquare, Users, ChevronDown, ChevronRight,
} from 'lucide-react'

interface Obj { no: string; state: string; text: string }
interface Msg {
  message_id?: string; text?: string; msg_time?: string
  chat_id?: string; chat_name?: string | null; _p2p?: boolean; _hit?: boolean
}
interface DM { row: Record<string, any>; priv: Msg[]; hits: Msg[]; other: Msg[]; objective: Obj[]; kinds: Record<string, number> }
interface Point { say: string; quote: string; from?: string; at?: string }
interface Judge { points: Point[]; unclear?: boolean; omitted?: number }
interface Person {
  key: string; name: string; email: string; open_id: string; p2p_known: boolean
  dms: DM[]; priv: Msg[]; hits: Msg[]; other_n: number; judge?: Judge | null
}
interface Data {
  success: boolean; error?: string
  date?: string; window_hours?: number; p2p_map?: number
  unreachable?: { name: string; why: string }[]
  people?: Person[]
}

const KIND_LABEL: [string, string][] = [
  ['task', '名下登记'], ['issue', '名下登记'], ['proposed', '等你一句话'], ['rule', '本部门待盯'],
]

export default function CooReceiptPage() {
  const [data, setData] = useState<Data | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [denied, setDenied] = useState(false)
  // 走 authenticatedFetch(带 Bearer + 401 自动刷新),不能用裸 fetch ——
  // 这个后端口有 @require_auth,裸 fetch 拿不到 token,只会稳定 401。
  const { authenticatedFetch } = useWwApi()

  // judge=0 是默认:页面读的是 17:30 那趟已经判过、存在库里的结果,不每次看都调模型。
  // 「重读一次」才传 force=1 —— 那会真的花模型钱、也真的慢。
  const load = useCallback((mode: 'cache' | 'reread') => {
    const q = mode === 'reread' ? '?judge=1&force=1' : '?judge=0'
    setBusy(true); setErr('')
    authenticatedFetch(getApiUrl(`/api/erp/coo/receipt${q}`), { cache: 'no-store' }).then(async r => {
      const d: Data = await r.json().catch(() => ({ success: false, error: `HTTP ${r.status}` }))
      if (r.status === 403) { setDenied(true); setErr(d.error || '仅管理员可见'); return }
      if (d.success) setData(d)
      else setErr(d.error || '读取失败')
    }).catch(() => setErr('网络错误')).finally(() => { setBusy(false); setLoading(false) })
  }, [authenticatedFetch])

  useEffect(() => { load('cache') }, [load])

  const people = data?.people || []

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-6xl mx-auto space-y-4">
        <div className="flex items-start gap-3 flex-wrap">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
          <div className="flex-1 min-w-[260px]">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
              <Users className="h-6 w-6 text-indigo-600" />AI 私聊回执
            </h1>
            <p className="text-sm text-slate-500">
              近 {data?.window_hours ?? 24} 小时机器人<b>私下</b>发出去的话 —— 他说了什么、对方回了没有、
              回了什么、以及他名下的事在 ERP 里<b>还开着没有</b>
            </p>
          </div>
          <div className="flex gap-2">
            <Link href="/erp/coo/tasks"><Button variant="outline" size="sm">COO 任务看板</Button></Link>
            <Button variant="outline" size="sm" disabled={busy} onClick={() => load('cache')} className="gap-1">
              {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}刷新
            </Button>
            <Button variant="outline" size="sm" disabled={busy || denied}
              onClick={() => load('reread')} className="gap-1 text-amber-700 border-amber-300 hover:bg-amber-50">
              <Sparkles className="h-4 w-4" />重读一次
            </Button>
          </div>
        </div>

        <div className="flex items-start gap-2 p-3 rounded-md bg-sky-50 border border-sky-200 text-[12px] text-sky-900">
          <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
          <span>
            <b>这一页只读,不会给任何人发消息。</b>
            左栏是 ERP 的登记状态,右栏是模型从回复里读出来的判断 —— <b>待核实,不是 ERP 事实</b>,一律以引用的原文为准。
            刷新读的是 17:30 那趟存在库里的判断;「重读一次」会重新调模型(慢、且花钱)。
          </span>
        </div>

        {denied
          ? <div className="text-center py-16 text-slate-500 text-sm flex flex-col items-center gap-2">
              <ShieldAlert className="h-8 w-8 text-amber-500" />
              <div className="font-medium text-slate-700">仅管理员可见</div>
              <div>这一页是「某个人被私下说了什么」,不对所有人开放。需要看请联系管理员。</div>
            </div>
          : err
            ? <div className="p-3 rounded-md bg-red-50 border border-red-200 text-sm text-red-700">{err}</div>
            : loading
              ? <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
              : people.length === 0
                ? <div className="text-center py-16 text-slate-400 text-sm">这段时间机器人一条私聊都没发出去</div>
                : (
                  <>
                    <div className="flex items-center gap-3 flex-wrap text-[12px]">
                      <Badge className="bg-slate-800 text-white text-[11px]">发了 {people.length} 人</Badge>
                      <span className="text-slate-500">
                        有人搭话 <b className="text-slate-800">{people.filter(p => p.priv.length || p.hits.length).length}</b> 人 ·
                        一句话没回 <b className="text-slate-800">{people.filter(p => !p.priv.length && !p.hits.length).length}</b> 人
                      </span>
                      {(data?.p2p_map ?? 0) === 0 && (
                        <span className="px-2 py-0.5 rounded bg-amber-100 text-amber-800">
                          还没有任何人给机器人发过私聊 → 「私聊回复」这一栏结构性为空,<b>不是「没人理」</b>
                        </span>
                      )}
                    </div>

                    {!!(data?.unreachable || []).length && (
                      <div className="flex items-start gap-2 p-3 rounded-md bg-amber-50 border border-amber-200 text-[12px] text-amber-900">
                        <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                        <span>
                          <b>{data!.unreachable!.length} 人的私聊没发出去</b>(台账里留着,不静默缺席):
                          {data!.unreachable!.map(u => `${u.name}(${u.why})`).join('、')}
                        </span>
                      </div>
                    )}

                    <div className="space-y-4">
                      {people.map(p => <PersonCard key={p.key} p={p} />)}
                    </div>
                  </>
                )}

        <div className="text-[11px] text-slate-500 space-y-1 pt-2 border-t border-slate-200">
          <div>① 左栏是 ERP 的登记状态,「还开着」= <b>没登记关闭,不等于没做</b>;查不到只说明它不在未关闭的任务里(可能已完成,也可能已作废,以 ERP 为准)。</div>
          <div>② 回执按 <b>open_id</b> 关联回复,绝不按姓名 —— 同名的人不会串。</div>
          <div>③ 右栏是 AI 从回复里读出来的,<b>待核实,不是 ERP 事实</b>;每条结论都必须带一字不改的原文引用,给不出引用的会被丢掉。</div>
          <div>④ 群里的话:点到本条 T-编号的贴原文,其余默认折起来,点「群里的其他发言」可全部展开。</div>
        </div>
      </div>
    </div>
  )
}

function PersonCard({ p }: { p: Person }) {
  const answered = p.priv.length + p.hits.length > 0
  const otherAll: Msg[] = p.dms.flatMap(d => d.other)
  const [openOther, setOpenOther] = useState(false)
  // 「我发出去的」默认展开:这是老板问的第一件事("你给别人发了什么")。
  // 正文框限高可滚,所以展开也不会把页面撑爆。
  const [openSent, setOpenSent] = useState(true)
  // 三个数**分开印,永不合成一个** —— 本部门那批在 ERP 里只有单号、没写经办人,
  // 合成一个会被读成「他一个人有 30 件私事」,那不是事实。
  const ks = p.dms.reduce((a, d) => {
    for (const k of ['task', 'issue', 'proposed', 'rule']) a[k] = (a[k] || 0) + (d.kinds?.[k] || 0)
    return a
  }, {} as Record<string, number>)

  return (
    <div className="bg-white rounded-xl shadow-sm border border-slate-100 overflow-hidden">
      <div className="flex items-center gap-2 flex-wrap px-4 py-3 border-b border-slate-100 bg-slate-50/60">
        <span className="font-semibold text-slate-900">{p.name || p.email || '?'}</span>
        <span className="text-[11px] text-slate-400">{fmtCN(p.dms[0]?.row?.created_at)} 私聊</span>
        {KIND_LABEL.map(([k, label]) => ks[k] ? (
          <Badge key={k} className="text-[10px] bg-slate-200 text-slate-700">{label} {ks[k]} 件</Badge>
        ) : null)}
        {answered
          ? <Badge className="text-[10px] bg-emerald-100 text-emerald-700">回了 私聊 {p.priv.length} / 群 {p.hits.length}</Badge>
          : p.open_id
            ? <Badge className="text-[10px] bg-rose-100 text-rose-700">窗口内没回</Badge>
            : <Badge className="text-[10px] bg-rose-100 text-rose-700">没发出去</Badge>}
      </div>

      <div className="p-4 space-y-3">
        {!!ks.rule && (
          <div className="text-[11px] text-slate-500">
            ⓘ 本部门那批在 ERP 里只有单号、没写经办人,按部门负责人落到他名下 —— <b>不是他一个人的活</b>
          </div>
        )}

        <div>
          <button onClick={() => setOpenSent(v => !v)}
            className="flex items-center gap-1 text-[12px] font-medium text-slate-600 hover:text-slate-900">
            {openSent ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
            我发出去的 (共 {p.dms.length} 条)
          </button>
          {openSent && (
            <div className="mt-1 space-y-2">
              {p.dms.map((d, i) => (
                <div key={d.row?.id ?? i}>
                  <div className="text-[11px] text-slate-400">
                    {fmtCN(d.row?.created_at)}{d.row?.kind === 'evening' ? ' 收工提醒' : d.row?.kind === 'morning' ? ' 早派工' : ` ${d.row?.kind || ''}`}
                  </div>
                  <pre className="mt-0.5 max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-md bg-slate-50 border border-slate-200 p-2 text-[11.5px] leading-relaxed text-slate-700 font-sans">
                    {d.row?.text || '(没有正文)'}
                  </pre>
                  {d.row?.error && (
                    <div className="mt-1 text-[11px] text-rose-600">没发出去:{d.row.error}</div>
                  )}
                  {!d.row?.message_id && !d.row?.error && (
                    <div className="mt-1 text-[11px] text-rose-600">台账里没有 message_id —— 这条多半没有真的发出去</div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="grid md:grid-cols-2 gap-3">
          {/* 左栏:ERP 客观事实。措辞写死在文案里,不写"没做/未完成" */}
          <div className="rounded-lg border border-slate-200 p-3">
            <div className="text-[12px] font-semibold text-slate-700 mb-1.5">ERP 事实(登记状态)</div>
            <ObjList p={p} />
          </div>

          {/* 右栏:模型判断,视觉上必须一眼看出"这不是事实" */}
          <div className="rounded-lg border border-amber-300 bg-amber-50/40 p-3">
            <div className="text-[12px] font-semibold text-amber-800 mb-1.5 flex items-center gap-1">
              <Sparkles className="h-3.5 w-3.5" />AI 读的(待核实)
            </div>
            <div className="text-[10.5px] text-amber-700 mb-2">
              以下是模型从回复里读出来的,不是 ERP 事实,以引用的原文为准。
            </div>
            <JudgeList p={p} />
          </div>
        </div>

        {/* 他回的原文 */}
        <div className="rounded-lg border border-slate-200 p-3">
          <div className="text-[12px] font-semibold text-slate-700 mb-1.5 flex items-center gap-1">
            <MessageSquare className="h-3.5 w-3.5" />他回的原文
          </div>
          <Replies p={p} />
          {(otherAll.length > 0 || p.other_n > 0) && (
            <div className="mt-2">
              <button onClick={() => setOpenOther(v => !v)}
                className="flex items-center gap-1 text-[11px] text-slate-500 hover:text-slate-800">
                {openOther ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
                群里的其他发言 {otherAll.length || p.other_n} 条(与本条无直接关联,默认折起来)
              </button>
              {openOther && (
                <div className="mt-1 space-y-1">
                  {otherAll.map((m, i) => (
                    <div key={m.message_id || i} className="text-[11.5px] text-slate-600">
                      <span className="text-slate-400">{m.chat_name || m.chat_id || '群'} {fmtCN(m.msg_time)}</span>{' '}
                      {m.text}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

function ObjList({ p }: { p: Person }) {
  const seen = new Set<string>()
  const objs: Obj[] = []
  for (const d of p.dms) for (const o of d.objective || []) {
    if (seen.has(o.no)) continue
    seen.add(o.no)
    objs.push(o)
  }
  if (!objs.length) {
    return <div className="text-[11.5px] text-slate-400">这条私聊里没有点到具体任务单号 —— 没有可比对的登记状态</div>
  }
  return (
    <ul className="space-y-1.5">
      {objs.map(o => (
        <li key={o.no} className="text-[11.5px] flex items-start gap-1.5">
          <Badge className={`text-[9.5px] shrink-0 mt-0.5 ${o.state === 'open' ? 'bg-amber-100 text-amber-800' : 'bg-slate-200 text-slate-600'}`}>
            {o.state === 'open' ? '还开着' : '未关闭里没有'}
          </Badge>
          <span className="text-slate-700 font-mono">{o.text}</span>
        </li>
      ))}
    </ul>
  )
}

function JudgeList({ p }: { p: Person }) {
  const j = p.judge
  if (!j) {
    return <div className="text-[11.5px] text-amber-700/80">
      这一条还没有读过(页面默认只读缓存,不每次看都调模型)。要现在读,点右上角「重读一次」。
    </div>
  }
  const pts = j.points || []
  if (!pts.length) {
    return <div className="text-[11.5px] text-amber-700/80">
      回复里没有可读的信息(也可能根本没回复)。<b>「没提到」不等于「没做」</b> —— 见左栏 ERP 的登记状态。
    </div>
  }
  return (
    <div className="space-y-2">
      {pts.map((pt, i) => (
        <div key={i} className="text-[11.5px]">
          <div className="text-slate-800">{pt.say} <span className="text-amber-700">(待核实,不是事实)</span></div>
          <div className="mt-0.5 pl-2 border-l-2 border-amber-300 text-slate-600">
            引自「{pt.quote}」
            {(pt.from || pt.at) && <span className="text-slate-400"> [{pt.from} {pt.at}]</span>}
          </div>
        </div>
      ))}
      {!!j.omitted && <div className="text-[10.5px] text-amber-700/80">另有 {j.omitted} 条没送进模型(超出上限)</div>}
    </div>
  )
}

function Replies({ p }: { p: Person }) {
  if (p.priv.length || p.hits.length) {
    return (
      <div className="space-y-1.5">
        {p.priv.map((m, i) => (
          <div key={m.message_id || i} className="text-[11.5px] text-slate-700">
            <Badge className="text-[9.5px] bg-indigo-100 text-indigo-700 mr-1">私聊</Badge>
            <span className="text-slate-400">{fmtCN(m.msg_time)}</span> {m.text}
          </div>
        ))}
        {p.hits.map((m, i) => (
          <div key={m.message_id || i} className="text-[11.5px] text-slate-700">
            <Badge className="text-[9.5px] bg-slate-200 text-slate-600 mr-1">{m.chat_name || m.chat_id || '群'}</Badge>
            <span className="text-slate-400">{fmtCN(m.msg_time)}</span> {m.text}
          </div>
        ))}
      </div>
    )
  }
  if (!p.open_id) {
    return <div className="text-[11.5px] text-slate-500">
      这条<b>没能发出去</b>,所以没有可关联的回复。台账里留着它 —— 失败的发送不静默缺席。
    </div>
  }
  // 这两句话必须分开说:要查的地方完全不同(一个查他,一个查通讯录权限/机器人能不能收私聊事件)。
  return p.p2p_known
    ? <div className="text-[11.5px] text-slate-500">窗口内没有收到回复(私聊通道是通的,他确实没说话)</div>
    : <div className="text-[11.5px] text-slate-500">
        暂无记录 —— 还没建立私聊映射(他从没在私聊里跟机器人说过话,所以认不出哪条私聊消息是他的)。
        <b>这不是「没回复」</b>。
      </div>
}
