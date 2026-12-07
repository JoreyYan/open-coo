'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { createClient } from '@supabase/supabase-js'
import type { RealtimeChannel } from '@supabase/supabase-js'
import {
  Activity,
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  Clock3,
  Download,
  FileText,
  Loader2,
  Radio,
  RefreshCw,
  Search,
} from 'lucide-react'
import { useAuth } from '@/contexts/AuthContext'
import { getApiUrl } from '@/lib/api-config'

interface ProgressEvent {
  id: string
  reporter?: string
  summary?: string
  status?: string
  kind?: string
  category?: string
  blocked_by?: string
  next_step?: string
  needed_help?: string
  event_detail?: {
    objective?: string
    observation?: string
    hypothesis?: string
    attempts?: string[]
    needed_help?: string
    next_step?: string
    event_class?: string
  } | string | null
  occurred_at?: string
  reported_at?: string
  project?: string
  project_id?: string
  artifacts?: RdArtifact[]
}

interface RdArtifact {
  id: string
  project_id?: string
  progress_id?: string
  uploaded_by?: string
  original_name: string
  version_label?: string
  size_bytes?: number
  sha256?: string
  ready_at?: string
  created_at?: string
}

interface PersonProject {
  project_id: string
  project: string
  project_name?: string
  stage?: string
  recent_event_count: number
  last_activity_at?: string | null
}

interface PersonProgress {
  reporter_id?: string | null
  reporter: string
  reporter_role?: string | null
  recent_event_count: number
  project_count: number
  recent_issue_count: number
  recent_blocker_event_count: number
  recent_waiting_event_count: number
  last_activity_at?: string | null
  latest_event?: ProgressEvent | null
  projects: PersonProject[]
  recent_activities: ProgressEvent[]
  recent_issues: ProgressEvent[]
}

interface ProjectProgress {
  project_id: string
  project: string
  project_name?: string
  stage?: string
  owner?: string
  last_activity_at?: string | null
  stale_days?: number | null
  is_stale: boolean
  recent_blocker_event_count: number
  recent_waiting_event_count: number
  recent_event_count: number
  latest_event?: ProgressEvent | null
  work_events?: ProgressEvent[]
  archive_event_count?: number
  baseline_event_count?: number
  baseline_event?: ProgressEvent | null
  last_archive_at?: string | null
  artifact_count?: number
  artifacts?: RdArtifact[]
}

interface ProjectDisplay extends ProjectProgress {
  display_work_events: ProgressEvent[]
  display_archive_event_count: number
  display_last_activity_at?: string | null
  display_is_stale: boolean
}

interface Overview {
  generated_at: string
  window_days: number
  blocker_window_days?: number
  stale_after_days: number
  active_projects: number
  total_projects?: number
  stale_projects: number
  recent_blocker_events: number
  active_people?: number
  recent_event_count?: number
  recent_blockers: ProgressEvent[]
  items: ProjectProgress[]
  people?: PersonProgress[]
}

type Filter = 'all' | 'stale' | 'blocker' | 'active'
type ViewMode = 'project' | 'people'
type LiveState = 'connecting' | 'live' | 'polling'

function dateTime(value?: string | null) {
  if (!value) return '从未记录'
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return String(value)
  return parsed.toLocaleString('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  })
}

function fileSize(value?: number) {
  if (value === undefined || value === null) return '大小未知'
  if (value < 1024) return `${value} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`
  return `${(value / (1024 * 1024)).toFixed(1)} MB`
}

function statusClass(status?: string) {
  if (status === '已阻塞') return 'bg-red-50 text-red-700 border-red-200'
  if (status === '等待') return 'bg-amber-50 text-amber-700 border-amber-200'
  if (status === '已完成') return 'bg-emerald-50 text-emerald-700 border-emerald-200'
  return 'bg-blue-50 text-blue-700 border-blue-200'
}

function requestedHelp(event?: ProgressEvent | null) {
  if (!event) return ''
  if (event.needed_help) return event.needed_help
  if (event.event_detail && typeof event.event_detail === 'object') {
    return event.event_detail.needed_help || ''
  }
  return ''
}

function eventTimestamp(event?: ProgressEvent | null) {
  if (!event) return 0
  const parsed = new Date(event.occurred_at || event.reported_at || '')
  return Number.isNaN(parsed.getTime()) ? 0 : parsed.getTime()
}

function isArchiveEvent(event?: ProgressEvent | null) {
  if (!event) return false
  const marker = [event.kind, event.category, event.summary]
    .filter(Boolean)
    .join(' ')
    .toLocaleLowerCase()
  return ['archive', 'archived', 'backfill', 'historical'].includes(String(event.kind || '').toLocaleLowerCase())
    || /历史资料|资料补录|资料归档|归档完成|补录完成|自动补录|新版补录/.test(marker)
}

export default function RdProgressPage() {
  const { session, refreshToken } = useAuth()
  const [overview, setOverview] = useState<Overview | null>(null)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState('')
  const [query, setQuery] = useState('')
  const [viewMode, setViewMode] = useState<ViewMode>('project')
  const [filter, setFilter] = useState<Filter>('all')
  const [projectFilter, setProjectFilter] = useState('all')
  const [statusFilter, setStatusFilter] = useState('all')
  const [expandedProjects, setExpandedProjects] = useState<Set<string>>(() => new Set())
  const [downloadingArtifacts, setDownloadingArtifacts] = useState<Set<string>>(() => new Set())
  const [liveState, setLiveState] = useState<LiveState>('connecting')
  const requestSequence = useRef(0)
  const activeRequest = useRef<AbortController | null>(null)
  const broadcastTimer = useRef<number | null>(null)
  const authRetry = useRef(false)

  const load = useCallback(async (quiet = false) => {
    if (!session?.access_token) {
      setLoading(false)
      setError('登录已失效，请重新登录')
      return
    }
    const sequence = ++requestSequence.current
    activeRequest.current?.abort()
    const controller = new AbortController()
    activeRequest.current = controller
    quiet ? setRefreshing(true) : setLoading(true)
    try {
      const response = await fetch(getApiUrl('api/erp/ai/progress/overview?days=30&stale_days=7'), {
        headers: { Authorization: `Bearer ${session.access_token}` },
        cache: 'no-store',
        signal: controller.signal,
      })
      const body = await response.json()
      if (response.status === 401) {
        if (!authRetry.current) {
          authRetry.current = true
          const refreshed = await refreshToken()
          if (refreshed) {
            setError('')
            return
          }
        }
        throw new Error('登录已过期，请重新登录')
      }
      if (!response.ok || !body.success) throw new Error(body.error || `HTTP ${response.status}`)
      if (sequence === requestSequence.current) {
        const rawItems = body.items || body.projects || []
        const items = rawItems.map((item: ProjectProgress & {
          latest_summary?: string
          latest_reporter?: string
          latest_status?: string
          latest_at?: string
        }) => ({
          ...item,
          last_activity_at: item.last_activity_at || item.latest_at || null,
          latest_event: item.latest_event || (item.latest_summary || item.latest_reporter || item.latest_status || item.latest_at
            ? {
                id: `${item.project_id}-latest`,
                summary: item.latest_summary,
                reporter: item.latest_reporter,
                status: item.latest_status,
                occurred_at: item.latest_at || item.last_activity_at || undefined,
              }
            : null),
        }))
        setOverview({ ...body, items })
        setError('')
        authRetry.current = false
      }
    } catch (reason) {
      if (reason instanceof DOMException && reason.name === 'AbortError') return
      if (sequence === requestSequence.current) {
        setError(reason instanceof Error ? reason.message : '研发进度加载失败')
      }
    } finally {
      if (sequence === requestSequence.current) {
        setLoading(false)
        setRefreshing(false)
      }
    }
  }, [refreshToken, session?.access_token])

  const downloadArtifact = useCallback(async (artifact: RdArtifact) => {
    if (!session?.access_token) {
      setError('登录已失效，请重新登录')
      return
    }
    setDownloadingArtifacts(current => new Set(current).add(artifact.id))
    try {
      const response = await fetch(getApiUrl(`api/erp/ai/artifacts/${encodeURIComponent(artifact.id)}/download`), {
        headers: { Authorization: `Bearer ${session.access_token}` },
        cache: 'no-store',
      })
      const body = await response.json()
      if (!response.ok || !body.success || !body.url) {
        throw new Error(body.error || `HTTP ${response.status}`)
      }
      const link = document.createElement('a')
      link.href = body.url
      link.target = '_blank'
      link.rel = 'noopener noreferrer'
      link.download = artifact.original_name
      document.body.appendChild(link)
      link.click()
      link.remove()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '关键文件下载失败')
    } finally {
      setDownloadingArtifacts(current => {
        const next = new Set(current)
        next.delete(artifact.id)
        return next
      })
    }
  }, [session?.access_token])

  useEffect(() => {
    void load()
    const timer = window.setInterval(() => void load(true), 30_000)
    const reload = () => void load(true)
    window.addEventListener('focus', reload)
    window.addEventListener('online', reload)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('focus', reload)
      window.removeEventListener('online', reload)
      requestSequence.current += 1
      activeRequest.current?.abort()
    }
  }, [load])

  useEffect(() => {
    const url = process.env.NEXT_PUBLIC_SUPABASE_URL
    const key = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY
    const token = session?.access_token
    if (!url || !key || !token) {
      setLiveState('polling')
      return
    }
    const supabase = createClient(url, key, {
      auth: { persistSession: false, autoRefreshToken: false },
    })
    let cancelled = false
    let channel: RealtimeChannel | null = null
    setLiveState('connecting')
    const refreshSoon = () => {
      if (broadcastTimer.current !== null) window.clearTimeout(broadcastTimer.current)
      broadcastTimer.current = window.setTimeout(() => void load(true), 300)
    }
    const connect = async () => {
      await supabase.realtime.setAuth(token)
      if (cancelled) return
      channel = supabase
        .channel('rd:all', { config: { private: true } })
        .on('broadcast', { event: 'progress' }, refreshSoon)
      channel.subscribe(status => {
        if (cancelled) return
        if (status === 'SUBSCRIBED') setLiveState('live')
        if (status === 'CHANNEL_ERROR' || status === 'TIMED_OUT' || status === 'CLOSED') {
          setLiveState('polling')
        }
      })
    }
    void connect().catch(() => {
      if (!cancelled) setLiveState('polling')
    })
    return () => {
      cancelled = true
      if (broadcastTimer.current !== null) {
        window.clearTimeout(broadcastTimer.current)
        broadcastTimer.current = null
      }
      if (channel) void supabase.removeChannel(channel)
      channel = null
    }
  }, [load, session?.access_token])

  const fallbackEventsByProject = useMemo(() => {
    const byProject = new Map<string, Map<string, ProgressEvent>>()
    for (const person of overview?.people || []) {
      for (const event of person.recent_activities || []) {
        const projectKey = event.project_id || event.project
        if (!projectKey) continue
        const events = byProject.get(projectKey) || new Map<string, ProgressEvent>()
        events.set(event.id, event)
        byProject.set(projectKey, events)
      }
    }
    return new Map(
      [...byProject].map(([projectKey, events]) => [
        projectKey,
        [...events.values()].sort((left, right) => eventTimestamp(right) - eventTimestamp(left)),
      ]),
    )
  }, [overview?.people])

  const items = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase()
    return (overview?.items || []).map<ProjectDisplay>(item => {
      const fallbackEvents = fallbackEventsByProject.get(item.project_id)
        || fallbackEventsByProject.get(item.project)
        || []
      const workEvents = (item.work_events === undefined
        ? fallbackEvents.filter(event => !isArchiveEvent(event))
        : item.work_events.filter(event => !isArchiveEvent(event)))
      const latestEvent = item.latest_event
      if (
        latestEvent
        && !isArchiveEvent(latestEvent)
        && !workEvents.some(event => event.id === latestEvent.id)
      ) {
        workEvents.push(latestEvent)
      }
      workEvents.sort((left, right) => eventTimestamp(right) - eventTimestamp(left))
      const archiveFallback = fallbackEvents.filter(isArchiveEvent).length
        || (isArchiveEvent(latestEvent) ? 1 : 0)
      const displayLastActivityAt = workEvents[0]?.occurred_at || workEvents[0]?.reported_at || null
      const lastActivity = displayLastActivityAt ? new Date(displayLastActivityAt) : null
      const staleDays = lastActivity && !Number.isNaN(lastActivity.getTime())
        ? Math.floor((Date.now() - lastActivity.getTime()) / 86_400_000)
        : null
      return {
        ...item,
        display_work_events: workEvents,
        display_archive_event_count: item.archive_event_count ?? archiveFallback,
        display_last_activity_at: displayLastActivityAt,
        display_is_stale: staleDays === null || staleDays >= (overview?.stale_after_days || 7),
      }
    }).filter(item => {
      const latestWork = item.display_work_events[0]
      const baseline = item.baseline_event
      const searchableEvents = [latestWork, baseline].filter(Boolean) as ProgressEvent[]
      const detailValues = searchableEvents.flatMap(event => {
        const detail = event.event_detail
        return detail && typeof detail === 'object'
          ? [detail.objective, detail.observation, detail.hypothesis, ...(detail.attempts || []), detail.needed_help, detail.next_step]
          : [detail]
      })
      const matchesQuery = !needle || [
        item.project, item.project_name, item.owner,
        ...(item.artifacts || []).flatMap(artifact => [artifact.original_name, artifact.version_label]),
        ...searchableEvents.flatMap(event => [event.reporter, event.summary, event.blocked_by, event.next_step]),
        ...detailValues,
      ].some(value => String(value || '').toLocaleLowerCase().includes(needle))
      if (!matchesQuery) return false
      if (projectFilter !== 'all' && item.project_id !== projectFilter) return false
      if (statusFilter !== 'all' && (latestWork || baseline)?.status !== statusFilter) return false
      if (filter === 'stale') return item.display_is_stale
      if (filter === 'blocker') {
        return item.display_work_events.some(event => (
          event.status === '已阻塞'
          || event.kind === 'blocker'
          || Boolean(event.blocked_by)
          || Boolean(requestedHelp(event))
        ))
      }
      if (filter === 'active') return !item.display_is_stale
      return true
    })
  }, [fallbackEventsByProject, filter, overview?.items, overview?.stale_after_days, projectFilter, query, statusFilter])

  const people = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase()
    return (overview?.people || []).filter(person => {
      const latest = person.latest_event || person.recent_activities?.[0]
      const matchesQuery = !needle || [
        person.reporter,
        person.reporter_role,
        latest?.summary,
        ...person.projects.flatMap(project => [project.project, project.project_name]),
        ...person.recent_issues.flatMap(issue => [
          issue.summary,
          issue.blocked_by,
          requestedHelp(issue),
        ]),
      ].some(value => String(value || '').toLocaleLowerCase().includes(needle))
      if (!matchesQuery) return false
      if (projectFilter !== 'all' && !person.projects.some(project => project.project_id === projectFilter)) {
        return false
      }
      if (statusFilter !== 'all' && latest?.status !== statusFilter) return false
      if (filter === 'blocker') return person.recent_issues.length > 0
      return true
    })
  }, [filter, overview?.people, projectFilter, query, statusFilter])

  const projectOptions = useMemo(
    () => [...(overview?.items || [])].sort((left, right) => left.project.localeCompare(right.project)),
    [overview?.items],
  )

  const windowDays = overview?.window_days || 30
  const blockerWindowDays = overview?.blocker_window_days || 7
  const activePeople = overview?.active_people ?? overview?.people?.length ?? 0
  const recentEventCount = overview?.recent_event_count
    ?? (overview?.people || []).reduce((total, person) => total + person.recent_event_count, 0)
  const filters: { key: Filter; label: string; count?: number }[] = [
    { key: 'all', label: '全部', count: overview?.total_projects ?? overview?.items?.length },
    { key: 'stale', label: '7天无活动', count: overview?.stale_projects },
    { key: 'blocker', label: `近${blockerWindowDays}天有阻塞` },
    { key: 'active', label: '近期活跃' },
  ]

  return (
    <main className="min-h-screen bg-slate-50 px-4 py-6">
      <div className="mx-auto max-w-[1400px] space-y-5">
        <header className="flex flex-wrap items-start gap-3">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <Activity className="h-6 w-6 text-violet-600" />
              <h1 className="text-2xl font-bold text-slate-900">研发进度</h1>
              <span className={`inline-flex items-center gap-1 rounded-full px-2 py-1 text-[11px] ${
                liveState === 'live' ? 'bg-emerald-50 text-emerald-700' : 'bg-slate-100 text-slate-500'
              }`}>
                <Radio className="h-3 w-3" />
                {liveState === 'live' ? '实时' : liveState === 'connecting' ? '连接中' : '30秒刷新'}
              </span>
            </div>
            <p className="mt-1 text-sm text-slate-500">
              从研发事件看成果、试错和卡点；修改次数是过程证据，不会单独被判成阻塞。
            </p>
          </div>
          <div className="flex items-center gap-2">
            <div className="inline-flex h-9 shrink-0 rounded-md bg-slate-100 p-1" aria-label="进度视角">
              <button
                type="button"
                onClick={() => {
                  setViewMode('project')
                  setFilter('all')
                }}
                className={`rounded px-3 text-xs font-medium transition-colors ${
                  viewMode === 'project' ? 'bg-white text-violet-700 shadow-sm' : 'text-slate-500 hover:text-slate-700'
                }`}
              >
                按项目
              </button>
              <button
                type="button"
                onClick={() => {
                  setViewMode('people')
                  setFilter('all')
                }}
                className={`rounded px-3 text-xs font-medium transition-colors ${
                  viewMode === 'people' ? 'bg-white text-violet-700 shadow-sm' : 'text-slate-500 hover:text-slate-700'
                }`}
              >
                按人员
              </button>
            </div>
            <button
              onClick={() => void load(true)}
              disabled={refreshing}
              className="inline-flex h-9 items-center gap-1.5 rounded-md border border-slate-200 bg-white px-3 text-sm text-slate-600 shadow-sm hover:bg-slate-50 disabled:opacity-50"
            >
              <RefreshCw className={`h-4 w-4 ${refreshing ? 'animate-spin' : ''}`} />刷新
            </button>
          </div>
        </header>

        {error && (
          <div className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
            {error}
            {error === '登录已过期，请重新登录' && (
              <a className="ml-2 font-medium underline" href="/login?returnUrl=%2Ferp%2Frd-progress">
                重新登录
              </a>
            )}
          </div>
        )}

        <section className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {viewMode === 'project' ? (
            <>
              <Metric label="活跃项目" value={overview?.active_projects ?? '—'} tone="violet" />
              <Metric label="7天无活动" value={overview?.stale_projects ?? '—'} tone="slate" />
            </>
          ) : (
            <>
              <Metric label={`近${windowDays}天有记录人员`} value={activePeople} tone="violet" />
              <Metric label={`近${windowDays}天研发事件`} value={recentEventCount} tone="slate" />
            </>
          )}
          <Metric label={`近${blockerWindowDays}天阻塞事件`} value={overview?.recent_blocker_events ?? '—'} tone="red" />
          <Metric label="数据更新时间" value={dateTime(overview?.generated_at)} tone="blue" small />
        </section>

        {viewMode === 'project' && (overview?.recent_blockers?.length || 0) > 0 && (
          <section className="rounded-xl border border-red-100 bg-white shadow-sm">
            <div className="flex items-center gap-2 border-b border-red-100 px-4 py-3">
              <AlertTriangle className="h-4 w-4 text-red-600" />
              <h2 className="font-semibold text-slate-900">近{blockerWindowDays}天需要协调的阻塞事件</h2>
              <span className="text-xs text-slate-400">历史事件，不等同于当前未解决数量</span>
            </div>
            <div className="divide-y divide-slate-100">
              {overview?.recent_blockers.slice(0, 6).map(event => (
                <div key={event.id} className="grid gap-1 px-4 py-3 text-sm md:grid-cols-[160px_110px_120px_1fr]">
                  <span className="font-mono text-xs text-slate-500">{event.project || '未归属项目'}</span>
                  <span className="text-slate-600">{event.reporter || '未知人员'}</span>
                  <span className="text-xs text-slate-400">{dateTime(event.occurred_at || event.reported_at)}</span>
                  <div>
                    <p className="font-medium text-slate-800">{event.summary || '未填写摘要'}</p>
                    {event.blocked_by && <p className="mt-0.5 text-xs text-red-700">卡点：{event.blocked_by}</p>}
                    {event.next_step && <p className="mt-0.5 text-xs text-slate-500">下一步/协助：{event.next_step}</p>}
                  </div>
                </div>
              ))}
            </div>
          </section>
        )}

        <section className="rounded-xl border border-slate-200 bg-white shadow-sm">
          <div className="flex flex-wrap items-center gap-2 border-b border-slate-200 p-3">
            <div className="relative min-w-[220px] flex-1">
              <Search className="absolute left-3 top-2.5 h-4 w-4 text-slate-400" />
              <input
                value={query}
                onChange={event => setQuery(event.target.value)}
                placeholder={viewMode === 'project'
                  ? '搜项目、负责人、汇报人或摘要'
                  : '搜人员、项目、事项或问题'}
                className="h-9 w-full rounded-md border border-slate-200 pl-9 pr-3 text-sm outline-none focus:border-violet-400"
              />
            </div>
            <div className="flex flex-wrap gap-1">
              <select
                value={projectFilter}
                onChange={event => setProjectFilter(event.target.value)}
                className="h-8 max-w-[220px] rounded-md border border-slate-200 bg-white px-2 text-xs text-slate-600"
                aria-label="按项目筛选"
              >
                <option value="all">全部项目</option>
                {projectOptions.map(item => (
                  <option key={item.project_id} value={item.project_id}>{item.project}</option>
                ))}
              </select>
              <select
                value={statusFilter}
                onChange={event => setStatusFilter(event.target.value)}
                className="h-8 rounded-md border border-slate-200 bg-white px-2 text-xs text-slate-600"
                aria-label="按最新状态筛选"
              >
                <option value="all">全部最新状态</option>
                <option value="进行中">进行中</option>
                <option value="已阻塞">已阻塞</option>
                <option value="等待">等待</option>
                <option value="已完成">已完成</option>
              </select>
              {viewMode === 'project' ? filters.map(item => (
                  <button
                    key={item.key}
                    onClick={() => setFilter(item.key)}
                    className={`rounded-md px-2.5 py-1.5 text-xs ${
                      filter === item.key ? 'bg-violet-600 text-white' : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                    }`}
                  >
                    {item.label}{item.count !== undefined ? ` ${item.count}` : ''}
                  </button>
                )) : (
                  <>
                    <button
                      onClick={() => setFilter('all')}
                      className={`rounded-md px-2.5 py-1.5 text-xs ${
                        filter === 'all' ? 'bg-violet-600 text-white' : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                      }`}
                    >
                      全部人员 {activePeople}
                    </button>
                    <button
                      onClick={() => setFilter('blocker')}
                      className={`rounded-md px-2.5 py-1.5 text-xs ${
                        filter === 'blocker' ? 'bg-violet-600 text-white' : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                      }`}
                    >
                      近{blockerWindowDays}天有问题
                    </button>
                  </>
                )}
            </div>
          </div>

          {loading ? (
            <div className="flex items-center justify-center py-20 text-slate-400">
              <Loader2 className="mr-2 h-5 w-5 animate-spin" />加载研发事件…
            </div>
          ) : viewMode === 'project' && items.length === 0 ? (
            <div className="py-20 text-center text-sm text-slate-400">没有符合当前筛选的项目</div>
          ) : viewMode === 'people' && people.length === 0 ? (
            <div className="py-20 text-center text-sm text-slate-400">没有符合当前筛选的人员记录</div>
          ) : viewMode === 'project' ? (
            <div className="divide-y divide-slate-100">
              {items.map(item => {
                const latestWork = item.display_work_events[0]
                const baseline = item.baseline_event || null
                const displayedEvent = latestWork || baseline
                const isExpanded = expandedProjects.has(item.project_id)
                const isArchiveOnly = !displayedEvent && item.display_archive_event_count > 0
                const baselineDetail = baseline?.event_detail && typeof baseline.event_detail === 'object'
                  ? baseline.event_detail
                  : null
                const windowStart = Date.now() - windowDays * 86_400_000
                const workEventCount = item.work_events === undefined
                  ? item.display_work_events.filter(event => eventTimestamp(event) >= windowStart).length
                  : item.recent_event_count
                return (
                  <article key={item.project_id} className="hover:bg-slate-50/70">
                    <div className="grid gap-3 px-4 py-4 lg:grid-cols-[220px_150px_minmax(0,1fr)_minmax(200px,280px)]">
                      <div>
                        <div className="flex items-center gap-2">
                          <span className="font-mono text-sm font-semibold text-slate-900">{item.project}</span>
                          {item.display_is_stale && <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-500">沉默</span>}
                        </div>
                        <p className="mt-0.5 truncate text-xs text-slate-500">{item.project_name || '—'} · {item.stage || '未分阶段'}</p>
                        <p className="mt-1 text-[11px] text-slate-400">负责人 {item.owner || '未设置'}</p>
                      </div>
                      <div className="text-xs text-slate-500">
                        <p className="font-medium text-slate-700">{displayedEvent?.reporter || '无人记录'}</p>
                        <p className="mt-1 inline-flex items-center gap-1">
                          <Clock3 className="h-3 w-3" />{baseline && !latestWork ? '基线整理 ' : ''}{dateTime(
                            latestWork
                              ? item.display_last_activity_at
                              : baseline?.occurred_at || baseline?.reported_at,
                          )}
                        </p>
                      </div>
                      <div className="min-w-0">
                        {latestWork ? (
                          <>
                            <div className="flex items-start gap-2">
                              {latestWork.status && (
                                <span className={`mt-0.5 shrink-0 rounded border px-1.5 py-0.5 text-[10px] ${statusClass(latestWork.status)}`}>
                                  {latestWork.status}
                                </span>
                              )}
                              <p className="break-words text-sm font-medium leading-5 text-slate-800">
                                {latestWork.summary || '未填写具体研发活动'}
                              </p>
                            </div>
                            {latestWork.blocked_by && (
                              <p className="mt-1 break-words text-xs text-red-700">卡点：{latestWork.blocked_by}</p>
                            )}
                          </>
                        ) : baseline ? (
                          <>
                            <div className="flex items-start gap-2">
                              <span className="mt-0.5 shrink-0 rounded border border-violet-200 bg-violet-50 px-1.5 py-0.5 text-[10px] text-violet-700">
                                阶段基线
                              </span>
                              <p className="break-words text-sm font-medium leading-5 text-slate-800">
                                已做/资料范围：{baselineDetail?.objective || baseline.summary || '未填写'}
                              </p>
                            </div>
                            {baselineDetail?.observation && (
                              <p className="mt-1 line-clamp-3 break-words text-xs text-slate-600">
                                结果/现状：{baselineDetail.observation}
                              </p>
                            )}
                            {(baseline.next_step || baselineDetail?.next_step) && (
                              <p className="mt-1 line-clamp-2 break-words text-xs text-violet-700">
                                下一步：{baseline.next_step || baselineDetail?.next_step}
                              </p>
                            )}
                          </>
                        ) : (
                          <p className="text-sm font-medium text-slate-500">
                            {isArchiveOnly
                              ? '仅有历史资料归档，尚无当前研发记录'
                              : '尚无当前研发记录'}
                          </p>
                        )}
                        {(item.baseline_event_count || 0) > 0 && (
                          <span className="mt-2 mr-2 inline-flex rounded bg-violet-50 px-2 py-1 text-[11px] text-violet-700">
                            已整理项目阶段基线
                          </span>
                        )}
                        {item.display_archive_event_count > 0 && (
                          <span className="mt-2 inline-flex rounded bg-slate-100 px-2 py-1 text-[11px] text-slate-500">
                            历史资料证据/补录 {item.display_archive_event_count} 条
                            {item.last_archive_at ? ` · 最近 ${dateTime(item.last_archive_at)}` : ''}
                          </span>
                        )}
                      </div>
                      <div className="flex flex-wrap items-start justify-end gap-2 text-[11px]">
                        {workEventCount > 0 && (
                          <span className="rounded bg-slate-100 px-2 py-1 text-slate-600">
                            近{windowDays}天研发活动 {workEventCount} 条
                          </span>
                        )}
                        {latestWork && workEventCount === 0 && (
                          <span className="rounded bg-slate-100 px-2 py-1 text-slate-500">最近一次（{windowDays}天前）</span>
                        )}
                        {(item.artifact_count || 0) > 0 && (
                          <span className="rounded bg-blue-50 px-2 py-1 text-blue-700">
                            关键文件 {item.artifact_count} 个
                          </span>
                        )}
                        {item.recent_blocker_event_count > 0 && <span className="rounded bg-red-50 px-2 py-1 text-red-700">近{blockerWindowDays}天阻塞 {item.recent_blocker_event_count}</span>}
                        {item.recent_waiting_event_count > 0 && <span className="rounded bg-amber-50 px-2 py-1 text-amber-700">近{blockerWindowDays}天等待 {item.recent_waiting_event_count}</span>}
                        {(item.display_work_events.length > 0 || baseline || (item.artifact_count || 0) > 0) && (
                          <button
                            type="button"
                            aria-expanded={isExpanded}
                            onClick={() => setExpandedProjects(current => {
                              const next = new Set(current)
                              if (next.has(item.project_id)) next.delete(item.project_id)
                              else next.add(item.project_id)
                              return next
                            })}
                            className="inline-flex items-center gap-1 rounded border border-violet-200 bg-white px-2 py-1 font-medium text-violet-700 hover:bg-violet-50"
                          >
                            {isExpanded ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
                            {isExpanded ? '收起' : '展开详情'}
                          </button>
                        )}
                      </div>
                    </div>
                    {isExpanded && (
                      <div className="border-t border-slate-100 bg-slate-50/70 px-4 py-4">
                        {baseline && (
                          <div className={item.display_work_events.length > 0 ? 'mb-5' : ''}>
                            <p className="mb-3 text-xs font-semibold text-violet-700">
                              项目阶段基线
                              <span className="ml-1 font-normal text-slate-400">（从已有研发资料整理，不等同于本日新活动）</span>
                            </p>
                            <ProjectTimelineEvent event={baseline} baseline />
                          </div>
                        )}
                        {item.display_work_events.length > 0 && (
                          <div>
                            <p className="mb-3 text-xs font-semibold text-slate-600">最近研发时间线</p>
                            <div className="space-y-3">
                              {item.display_work_events.map(event => <ProjectTimelineEvent key={event.id} event={event} />)}
                            </div>
                          </div>
                        )}
                        {(item.artifacts?.length || 0) > 0 && (
                          <div className={(baseline || item.display_work_events.length > 0) ? 'mt-5' : ''}>
                            <p className="mb-3 text-xs font-semibold text-blue-700">
                              阶段成果与关键证据
                              <span className="ml-1 font-normal text-slate-400">（私有文件，点击获取短时下载地址）</span>
                            </p>
                            <div className="grid gap-2 md:grid-cols-2">
                              {item.artifacts?.map(artifact => {
                                const downloading = downloadingArtifacts.has(artifact.id)
                                return (
                                  <button
                                    key={artifact.id}
                                    type="button"
                                    disabled={downloading}
                                    onClick={() => void downloadArtifact(artifact)}
                                    className="flex min-w-0 items-center gap-3 rounded-lg border border-blue-100 bg-white p-3 text-left hover:border-blue-300 hover:bg-blue-50/40 disabled:opacity-60"
                                  >
                                    <FileText className="h-5 w-5 shrink-0 text-blue-600" />
                                    <span className="min-w-0 flex-1">
                                      <span className="block truncate text-xs font-medium text-slate-800">
                                        {artifact.original_name}
                                      </span>
                                      <span className="mt-0.5 block truncate text-[11px] text-slate-400">
                                        {[artifact.version_label, fileSize(artifact.size_bytes), dateTime(artifact.ready_at || artifact.created_at)]
                                          .filter(Boolean).join(' · ')}
                                      </span>
                                    </span>
                                    {downloading
                                      ? <Loader2 className="h-4 w-4 shrink-0 animate-spin text-blue-600" />
                                      : <Download className="h-4 w-4 shrink-0 text-blue-600" />}
                                  </button>
                                )
                              })}
                            </div>
                            {(item.artifact_count || 0) > (item.artifacts?.length || 0) && (
                              <p className="mt-2 text-[11px] text-slate-400">
                                另有 {(item.artifact_count || 0) - (item.artifacts?.length || 0)} 个较早关键文件未在当前列表展开。
                              </p>
                            )}
                          </div>
                        )}
                      </div>
                    )}
                  </article>
                )
              })}
            </div>
          ) : (
            <div className="divide-y divide-slate-100">
              {people.map(person => {
                const latest = person.latest_event || person.recent_activities[0]
                const activities = person.recent_activities.length > 0
                  ? person.recent_activities.slice(0, 3)
                  : latest ? [latest] : []
                return (
                  <article
                    key={person.reporter_id || person.reporter}
                    className="grid gap-4 px-4 py-5 hover:bg-slate-50/70 lg:grid-cols-[180px_210px_minmax(260px,1fr)_minmax(280px,1fr)]"
                  >
                    <div>
                      <p className="text-base font-semibold text-slate-900">{person.reporter}</p>
                      <p className="mt-0.5 text-xs text-slate-500">{person.reporter_role || '未设置角色'}</p>
                      <p className="mt-2 inline-flex items-center gap-1 text-[11px] text-slate-400">
                        <Clock3 className="h-3 w-3" />最近记录 {dateTime(person.last_activity_at)}
                      </p>
                      <div className="mt-2 flex flex-wrap gap-1 text-[11px]">
                        <span className="rounded bg-violet-50 px-2 py-1 text-violet-700">
                          近{windowDays}天 {person.recent_event_count} 条
                        </span>
                        {person.recent_issue_count > 0 && (
                          <span className="rounded bg-red-50 px-2 py-1 text-red-700">
                            问题 {person.recent_issue_count}
                          </span>
                        )}
                      </div>
                    </div>

                    <div className="min-w-0">
                      <p className="text-[11px] font-medium uppercase tracking-wide text-slate-400">
                        参与项目 · {person.project_count}
                      </p>
                      <div className="mt-2 flex flex-wrap gap-1.5">
                        {person.projects.slice(0, 5).map(project => (
                          <span
                            key={project.project_id}
                            title={[project.project_name, project.stage].filter(Boolean).join(' · ')}
                            className="max-w-full truncate rounded bg-slate-100 px-2 py-1 font-mono text-[11px] text-slate-600"
                          >
                            {project.project}
                          </span>
                        ))}
                        {person.projects.length > 5 && (
                          <span className="rounded bg-slate-50 px-2 py-1 text-[11px] text-slate-400">
                            +{person.projects.length - 5}
                          </span>
                        )}
                      </div>
                    </div>

                    <div className="min-w-0">
                      <p className="text-[11px] font-medium uppercase tracking-wide text-slate-400">最近做了什么</p>
                      {activities.length === 0 ? (
                        <p className="mt-2 text-sm text-slate-400">近{windowDays}天暂无研发事件</p>
                      ) : (
                        <div className="mt-2 space-y-2">
                          {activities.map(activity => (
                            <div key={activity.id} className="min-w-0">
                              <div className="flex min-w-0 items-center gap-1.5">
                                {activity.status && (
                                  <span className={`shrink-0 rounded border px-1.5 py-0.5 text-[10px] ${statusClass(activity.status)}`}>
                                    {activity.status}
                                  </span>
                                )}
                                <p className="truncate text-sm font-medium text-slate-800">
                                  {activity.summary || '未填写摘要'}
                                </p>
                              </div>
                              <p className="mt-0.5 truncate text-[11px] text-slate-400">
                                {activity.project || '未归属项目'} · {dateTime(activity.occurred_at || activity.reported_at)}
                              </p>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>

                    <div className="min-w-0">
                      <p className="text-[11px] font-medium uppercase tracking-wide text-slate-400">
                        近{blockerWindowDays}天问题 / 需要协助
                      </p>
                      {person.recent_issues.length === 0 ? (
                        <p className="mt-2 text-sm text-slate-400">暂无阻塞或等待事件</p>
                      ) : (
                        <div className="mt-2 space-y-2">
                          {person.recent_issues.slice(0, 2).map(issue => {
                            const help = requestedHelp(issue)
                            return (
                              <div key={issue.id} className="rounded-md border border-red-100 bg-red-50/60 p-2">
                                <div className="flex items-center gap-1.5 text-[11px] text-red-600">
                                  <span>{issue.status || '有问题'}</span>
                                  <span>·</span>
                                  <span className="truncate font-mono">{issue.project || '未归属项目'}</span>
                                </div>
                                <p className="mt-1 line-clamp-2 text-xs font-medium text-slate-800">
                                  {issue.blocked_by || issue.summary || '未填写问题描述'}
                                </p>
                                {help && <p className="mt-1 line-clamp-2 text-[11px] text-violet-700">需要协助：{help}</p>}
                                {!help && issue.next_step && (
                                  <p className="mt-1 line-clamp-2 text-[11px] text-slate-500">下一步：{issue.next_step}</p>
                                )}
                              </div>
                            )
                          })}
                          {person.recent_issues.length > 2 && (
                            <p className="text-[11px] text-slate-400">另有 {person.recent_issues.length - 2} 条历史问题事件</p>
                          )}
                        </div>
                      )}
                    </div>
                  </article>
                )
              })}
            </div>
          )}
        </section>
      </div>
    </main>
  )
}

function ProjectTimelineEvent({ event, baseline = false }: { event: ProgressEvent; baseline?: boolean }) {
  const detail = event.event_detail && typeof event.event_detail === 'object'
    ? event.event_detail
    : null
  const legacyDetail = typeof event.event_detail === 'string' ? event.event_detail : ''
  const help = requestedHelp(event)
  return (
    <div className="grid gap-2 rounded-lg border border-slate-200 bg-white p-3 md:grid-cols-[150px_minmax(0,1fr)]">
      <div className="text-xs text-slate-500">
        <p className="font-medium text-slate-700">{event.reporter || '未知人员'}</p>
        <p className="mt-1">{dateTime(event.occurred_at || event.reported_at)}</p>
      </div>
      <div className="min-w-0 space-y-1.5 text-xs leading-5 text-slate-600">
        <div className="flex items-start gap-2">
          {event.status && (
            <span className={`mt-0.5 shrink-0 rounded border px-1.5 py-0.5 text-[10px] leading-4 ${statusClass(event.status)}`}>
              {event.status}
            </span>
          )}
          <p className="break-words text-sm font-semibold text-slate-900">
            {baseline ? '已做/资料范围' : '做了什么'}：{
              baseline ? detail?.objective || event.summary || '未填写' : event.summary || '未填写'
            }
          </p>
        </div>
        {!baseline && detail?.objective && <p className="break-words"><span className="font-medium text-slate-700">目标：</span>{detail.objective}</p>}
        {detail?.observation && <p className="break-words"><span className="font-medium text-slate-700">{baseline ? '结果/现状' : '结果/观察'}：</span>{detail.observation}</p>}
        {detail?.hypothesis && <p className="break-words"><span className="font-medium text-slate-700">判断：</span>{detail.hypothesis}</p>}
        {(detail?.attempts?.length || 0) > 0 && (
          <p className="break-words"><span className="font-medium text-slate-700">尝试：</span>{detail?.attempts?.join('；')}</p>
        )}
        {legacyDetail && <p className="whitespace-pre-wrap break-words"><span className="font-medium text-slate-700">详情：</span>{legacyDetail}</p>}
        {event.blocked_by && <p className="break-words text-red-700"><span className="font-medium">卡点：</span>{event.blocked_by}</p>}
        {help && <p className="break-words text-violet-700"><span className="font-medium">需要协助：</span>{help}</p>}
        {event.next_step && event.next_step !== help && (
          <p className="break-words"><span className="font-medium text-slate-700">下一步：</span>{event.next_step}</p>
        )}
      </div>
    </div>
  )
}

function Metric({ label, value, tone, small = false }: {
  label: string
  value: string | number
  tone: 'violet' | 'slate' | 'red' | 'blue'
  small?: boolean
}) {
  const colors = {
    violet: 'border-violet-100 bg-violet-50 text-violet-800',
    slate: 'border-slate-200 bg-white text-slate-800',
    red: 'border-red-100 bg-red-50 text-red-800',
    blue: 'border-blue-100 bg-blue-50 text-blue-800',
  }
  return (
    <div className={`rounded-xl border p-4 shadow-sm ${colors[tone]}`}>
      <p className="text-xs opacity-70">{label}</p>
      <p className={`mt-1 font-bold ${small ? 'text-base' : 'text-2xl'}`}>{value}</p>
    </div>
  )
}
