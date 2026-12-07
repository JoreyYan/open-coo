'use client'

/* 项目枢纽:一个料号,四块信息一页看全——
   阶段门禁 / 技术文档 / 研发进度(含卡点) / 技术规范 + 品质议题。
   数据来自 /api/erp/project/<id>/hub 一次聚合。 */

import { useEffect, useState, useCallback } from 'react'
import Link from 'next/link'
import { useParams } from 'next/navigation'
import { Button } from '@/components/ui/button'
import {
  ArrowLeft, Loader2, RefreshCw, FolderKanban, FileText, GitBranch,
  AlertTriangle, BookOpen, ShieldAlert, ExternalLink,
} from 'lucide-react'

interface DocRef { title?: string; rev?: string; doc_type?: string; url?: string }
interface GateItem { name: string; ok: boolean; hint: string; doc?: DocRef | null }
interface Gate { ok: boolean; items: GateItem[] }
interface Doc {
  doc_type: string; title: string; rev: string | null; status: string
  link_url: string | null; file_url: string | null; note: string | null; created_at: string
}
interface Prog {
  id: string; occurred_at: string; reporter: string; reporter_role: string | null
  summary: string; detail: string | null; category: string | null; kind: string
  status: string; blocked_by: string | null; next_step: string | null
  dfmea_refs: string[] | null; spec_refs: string[] | null; source: string
}
interface Spec { owner_key: string; title: string; rev: string; link_url: string; referenced: number }
interface Issue {
  issue_no: string; severity: string; status: string
  description: string | null; created_at: string
}
interface LocalFile { name: string; path: string; size: number | null; holder: string }
interface Hub {
  project: {
    id: string; product_name: string; part_no: string; stage: string; owner: string
    customer_part_no?: string
    stage_history: { from: string | null; to: string; by: string; at: string; note: string }[]
  }
  gates: { dvt: Gate; mp: Gate }
  documents: Doc[]
  local_files: LocalFile[]
  progress: Prog[]
  blockers: Prog[]
  specs: Spec[]
  quality_issues: Issue[]
}

const STAGE_CLS: Record<string, string> = {
  '立项研发': 'bg-blue-100 text-blue-700',
  'DVT': 'bg-amber-100 text-amber-700',
  '量产': 'bg-emerald-100 text-emerald-700',
  '停产': 'bg-slate-200 text-slate-500',
}
const ST_CLS: Record<string, string> = {
  '已完成': 'bg-emerald-100 text-emerald-700',
  '已阻塞': 'bg-red-100 text-red-700',
  '等待': 'bg-amber-100 text-amber-700',
  '已取消': 'bg-slate-100 text-slate-400',
  '进行中': 'bg-blue-50 text-blue-600',
}
const fmtT = (ts?: string) => (ts ? String(ts).slice(0, 16).replace('T', ' ') : '')

function Sect({ icon, title, extra, children }:
  { icon: React.ReactNode; title: string; extra?: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="bg-white border border-slate-200 rounded-md">
      <div className="px-3 py-2 border-b border-slate-200 bg-slate-50 flex items-center gap-2">
        {icon}<span className="text-sm font-semibold text-slate-800">{title}</span>
        <div className="ml-auto">{extra}</div>
      </div>
      <div className="p-3">{children}</div>
    </div>
  )
}

export default function ProjectHubPage() {
  const { id } = useParams<{ id: string }>()
  const [hub, setHub] = useState<Hub | null>(null)
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')

  const load = useCallback(async () => {
    setLoading(true); setErr('')
    try {
      const d = await fetch(`/api/erp/project/${id}/hub`).then(r => r.json())
      if (!d.success) throw new Error(d.error || '加载失败')
      setHub(d)
    } catch (e) { setErr(String(e instanceof Error ? e.message : e)) }
    finally { setLoading(false) }
  }, [id])
  useEffect(() => { load() }, [load])

  if (loading) return <div className="min-h-screen bg-slate-100 flex items-center justify-center"><Loader2 className="h-6 w-6 animate-spin text-slate-400" /></div>
  if (err || !hub) return (
    <div className="min-h-screen bg-slate-100 py-10 px-4 text-center">
      <p className="text-red-600 text-sm mb-4">{err || '无数据'}</p>
      <Link href="/erp/project"><Button variant="outline" size="sm">返回项目列表</Button></Link>
    </div>
  )

  const p = hub.project
  const nextGate = p.stage === '立项研发' ? { name: 'DVT 门禁', g: hub.gates.dvt }
    : p.stage === 'DVT' ? { name: '量产门禁', g: hub.gates.mp } : null
  const docsValid = hub.documents.filter(d => d.status === '有效')
  const docsOld = hub.documents.filter(d => d.status !== '有效')

  return (
    <div className="min-h-screen bg-slate-100 py-6 px-4">
      <div className="max-w-[1200px] mx-auto space-y-4">
        <div className="flex items-center gap-3 flex-wrap">
          <Link href="/erp/project"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />项目列表</Button></Link>
          <div className="flex-1 min-w-[280px]">
            <h1 className="text-xl font-bold text-slate-900 flex items-center gap-2">
              <FolderKanban className="h-5 w-5 text-teal-600" />
              {p.product_name}
              <span className={`text-xs px-2 py-0.5 rounded ${STAGE_CLS[p.stage] || 'bg-slate-100'}`}>{p.stage}</span>
            </h1>
            <p className="text-xs text-slate-500 font-mono">
              {p.part_no}{p.customer_part_no ? ` · 客户料号 ${p.customer_part_no}` : ''}{p.owner ? ` · 负责 ${p.owner}` : ''}
            </p>
          </div>
          <Button onClick={load} size="sm" variant="outline" className="gap-1"><RefreshCw className="h-4 w-4" />刷新</Button>
        </div>

        {/* 卡点置顶:这是全页最该先看的东西 */}
        {hub.blockers.length > 0 && (
          <div className="bg-red-50 border border-red-200 rounded-md p-3">
            <div className="flex items-center gap-2 text-red-700 text-sm font-semibold mb-1.5">
              <AlertTriangle className="h-4 w-4" />当前卡点 {hub.blockers.length} 个
            </div>
            {hub.blockers.map(b => (
              <div key={b.id} className="text-xs text-red-800 py-0.5">
                <b>{b.reporter}</b>：{b.summary}
                {b.blocked_by && <span className="text-red-600"> —— 卡在：{b.blocked_by}</span>}
              </div>
            ))}
          </div>
        )}

        <div className="grid md:grid-cols-2 gap-4">
          {/* 门禁 */}
          <Sect icon={<GitBranch className="h-4 w-4 text-teal-600" />}
            title={nextGate ? `下一步：${nextGate.name}` : '阶段'}
            extra={nextGate && <span className={`text-xs px-2 py-0.5 rounded ${nextGate.g.ok ? 'bg-emerald-100 text-emerald-700' : 'bg-amber-100 text-amber-700'}`}>{nextGate.g.ok ? '已达成' : '未达成'}</span>}>
            {nextGate ? nextGate.g.items.map(it => (
              <div key={it.name} className="flex items-start gap-2 py-1 text-sm">
                <span className={it.ok ? 'text-emerald-600' : 'text-red-500'}>{it.ok ? '✓' : '✗'}</span>
                {/* 已交的文件直接点开,不用再跑去文档中心翻 */}
                {it.doc?.url ? (
                  <a href={it.doc.url} target="_blank" rel="noreferrer"
                    title={`点开：${it.doc.title || it.name}${it.doc.rev ? ` (${it.doc.rev})` : ''}`}
                    className="text-teal-700 hover:text-teal-900 underline decoration-dotted inline-flex items-center gap-1">
                    {it.name}<ExternalLink className="h-3 w-3" />
                  </a>
                ) : (
                  <span className="text-slate-800">{it.name}</span>
                )}
                {it.doc?.url ? (
                  <span className="text-xs text-slate-400 ml-auto text-right max-w-[55%] truncate" title={it.doc.title}>
                    {it.doc.title || it.name}{it.doc.rev ? ` · ${it.doc.rev}` : ''}
                  </span>
                ) : it.hint && (
                  <span className={`text-xs ml-auto text-right max-w-[55%] ${it.ok ? 'text-slate-400' : 'text-slate-500'}`}>{it.hint}</span>
                )}
              </div>
            )) : <p className="text-sm text-slate-500">已是{p.stage}阶段,无待过门禁。</p>}
            {p.stage_history?.length > 0 && (
              <div className="mt-2 pt-2 border-t border-slate-100">
                {p.stage_history.slice(-4).reverse().map((h, i) => (
                  <div key={i} className="text-[11px] text-slate-400 py-0.5">
                    {fmtT(h.at)} · {h.from ? `${h.from} → ` : ''}{h.to}{h.by ? ` · ${h.by}` : ''}
                  </div>
                ))}
              </div>
            )}
          </Sect>

          {/* 技术文档 */}
          <Sect icon={<FileText className="h-4 w-4 text-teal-600" />} title={`技术文档 ${docsValid.length} 份有效`}
            extra={<Link href="/erp/tech-docs" className="text-xs text-teal-600 hover:underline">文档中心</Link>}>
            {docsValid.length === 0 && <p className="text-sm text-slate-400">还没有产品级文档</p>}
            {docsValid.map((d, i) => (
              <div key={i} className="flex items-center gap-2 py-1 text-sm border-b border-slate-50 last:border-0">
                <span className="text-xs px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 whitespace-nowrap">{d.doc_type}</span>
                <span className="text-slate-800 truncate flex-1" title={d.title}>{d.title}</span>
                <span className="font-mono text-xs text-slate-400">{d.rev || ''}</span>
                {(d.link_url || d.file_url) && (
                  <a href={d.link_url || d.file_url || '#'} target="_blank" rel="noreferrer"
                    className="text-teal-600 hover:text-teal-800"><ExternalLink className="h-3.5 w-3.5" /></a>
                )}
              </div>
            ))}
            {docsOld.length > 0 && <p className="text-[11px] text-slate-400 mt-1.5">另有 {docsOld.length} 份历史版本(已作废,可在文档中心追溯)</p>}
            {(hub.local_files?.length || 0) > 0 && (
              <div className="mt-2 pt-2 border-t border-slate-100">
                <p className="text-xs font-medium text-amber-700 mb-1">
                  同事本地资料 {hub.local_files.length} 项（仅元数据——文件本体还在同事电脑上，未上传，不计入门禁）
                </p>
                <div className="max-h-44 overflow-y-auto">
                  {hub.local_files.map((f, i) => (
                    <div key={i} className="flex items-center gap-2 py-0.5 text-xs text-slate-500">
                      <span className="truncate flex-1" title={f.path}>{f.name}</span>
                      <span className="text-slate-300 whitespace-nowrap">{f.size ? `${Math.round(f.size / 1024)}KB` : ''} · {f.holder}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </Sect>
        </div>

        {/* 研发进度 */}
        <Sect icon={<GitBranch className="h-4 w-4 text-teal-600" />} title={`研发进度 ${hub.progress.length} 条`}>
          {hub.progress.length === 0 && (
            <p className="text-sm text-slate-400">还没有进度记录——同事的 Codex 汇报进来后会按料号自动归到这里。</p>
          )}
          <div className="space-y-1.5">
            {hub.progress.map(r => (
              <div key={r.id} className="flex items-start gap-2 text-sm py-1 border-b border-slate-50 last:border-0">
                <span className="font-mono text-[11px] text-slate-400 whitespace-nowrap pt-0.5">{fmtT(r.occurred_at)}</span>
                <span className={`text-[10px] px-1.5 py-0.5 rounded whitespace-nowrap ${ST_CLS[r.status] || 'bg-slate-100'}`}>{r.status}</span>
                <div className="min-w-0">
                  <span className="text-slate-800">{r.summary}</span>
                  <span className="text-xs text-slate-400"> · {r.reporter}</span>
                  {r.blocked_by && <div className="text-xs text-red-600">卡在：{r.blocked_by}</div>}
                  {((r.dfmea_refs?.length || 0) > 0 || (r.spec_refs?.length || 0) > 0) && (
                    <div className="text-[11px] text-slate-400">
                      {r.dfmea_refs?.length ? `DFMEA: ${r.dfmea_refs.join(', ')}　` : ''}
                      {r.spec_refs?.length ? `规范: ${r.spec_refs.join(', ')}` : ''}
                    </div>
                  )}
                </div>
              </div>
            ))}
          </div>
        </Sect>

        <div className="grid md:grid-cols-2 gap-4">
          {/* 技术规范 */}
          <Sect icon={<BookOpen className="h-4 w-4 text-teal-600" />} title="技术规范">
            {hub.specs.map(s => (
              <div key={s.owner_key} className="flex items-center gap-2 py-1 text-sm border-b border-slate-50 last:border-0">
                <a href={s.link_url} target="_blank" rel="noreferrer" className="text-teal-700 hover:underline truncate flex-1" title={s.title}>{s.title}</a>
                <span className="font-mono text-xs text-slate-400">{s.rev}</span>
                {s.referenced > 0 && <span className="text-[10px] px-1.5 py-0.5 rounded bg-teal-50 text-teal-700 whitespace-nowrap">本项目引用 {s.referenced} 次</span>}
              </div>
            ))}
          </Sect>

          {/* 品质议题 */}
          <Sect icon={<ShieldAlert className="h-4 w-4 text-teal-600" />} title={`相关品质议题 ${hub.quality_issues.length} 张`}
            extra={<Link href="/erp/quality-issues" className="text-xs text-teal-600 hover:underline">全部议题</Link>}>
            {hub.quality_issues.length === 0 && <p className="text-sm text-slate-400">没有匹配到本料号的议题</p>}
            {hub.quality_issues.map(q => (
              <div key={q.issue_no} className="flex items-start gap-2 py-1 text-sm border-b border-slate-50 last:border-0">
                <span className="font-mono text-xs text-slate-500 whitespace-nowrap">{q.issue_no}</span>
                <span className={`text-[10px] px-1.5 py-0.5 rounded whitespace-nowrap ${q.status === '关闭' ? 'bg-slate-100 text-slate-500' : 'bg-red-100 text-red-700'}`}>{q.status}</span>
                <span className="text-slate-700 text-xs truncate" title={q.description || ''}>{(q.description || '').slice(0, 60)}</span>
              </div>
            ))}
          </Sect>
        </div>
      </div>
    </div>
  )
}
