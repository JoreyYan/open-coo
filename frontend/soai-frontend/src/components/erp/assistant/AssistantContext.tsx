'use client'

/**
 * soai 助手的状态。挂在 /erp 的 layout 上,所以 /erp 内部切页不会把会话弄丢。
 *
 * 刻意不走 SWR / React Query(仓库没有这两个依赖,惯例是 useState + fetch),
 * 也刻意不抄 NewMainLayout.tsx —— 那个文件 250KB,只为了聊天面板抄进来会拖垮 /erp 的包体。
 *
 * 流式用 fetch + response.body.getReader() 手工解 SSE 帧:
 * EventSource **不能带 Authorization 头**,只能把 token 塞 query string ——
 * 那会进 Vercel/Railway 的访问日志,等于把登录态写到日志里。
 *
 * **所有请求走 `authenticatedFetch`(wwAuthFetch),不许自己拼 Authorization 头。**
 * 原来这里用的是 `session.access_token` 这份**内存里的副本**:它只在挂载时和 50 分钟
 * 一次的 setInterval 里更新,既不看 localStorage,也不认 401。于是多标签页下另一页
 * 转发了 token、或者上一步刷新正好失败,这一页就攥着一枚过期 token 一路 401,
 * 用户看到的是一句「开不了会话:登录已过期,请重新登录」—— 而他刚刚才打开这个页面,
 * 甚至上一秒还在别的 /erp 页面里好好的。wwAuthFetch 每次现读 localStorage,401 时
 * 调 AuthContext.refreshToken() 再重放一次,这三条路都自己长回来了。
 */
import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react'
import { useAuth } from '@/contexts/AuthContext'
import { useWwApi } from '@/lib/ww-kitting'
import { productionPageContext } from '@/lib/production-context'

export type AssistantMessage = {
  role: 'user' | 'assistant'
  content: string
  tools?: string[]
  at?: string
  streaming?: boolean
  error?: boolean
}

export type AssistantSession = {
  id: string
  session_id: string
  title: string
  updated_at: string
}

/** 跨人问询。/api/erp/assistant/inquiries 的返回行。 */
export type Inquiry = {
  thread_no: string
  from_name?: string
  from_email: string
  to_name?: string
  to_email: string
  question: string
  answer?: string
  status: 'open' | 'answered' | 'closed' | 'declined'
  context_ref?: string
  created_at: string
}

type Ctx = {
  open: boolean
  setOpen: (v: boolean) => void
  sessions: AssistantSession[]
  currentId: string | null
  messages: AssistantMessage[]
  busy: boolean
  loadingSessions: boolean
  migrationRequired: boolean
  inboxOpen: number
  inquiries: Inquiry[]
  loadingInquiries: boolean
  reloadInquiries: (box?: 'inbox' | 'outbox') => Promise<void>
  me: { name?: string; email?: string; roles?: string[]; financial?: boolean } | null
  newSession: () => void
  pickSession: (id: string) => Promise<void>
  removeSession: (id: string) => Promise<void>
  send: (text: string) => Promise<void>
  stop: () => void
  reloadSessions: () => Promise<void>
}

const AssistantCtx = createContext<Ctx | null>(null)

export function useAssistant() {
  const c = useContext(AssistantCtx)
  if (!c) throw new Error('useAssistant 必须在 AssistantProvider 内使用')
  return c
}

const API = '/api/erp/assistant'

/** 只写 Content-Type。**token 不在这里拼** —— 由 authenticatedFetch 现读 localStorage 补上。 */
const JSON_HEADERS = { 'Content-Type': 'application/json' }

export function AssistantProvider({ children }: { children: React.ReactNode }) {
  const { session } = useAuth()
  // 带 Bearer + 401 自动刷新重试。它内部读的是 localStorage 里**当前**那份 session,
  // 所以 refreshToken 在别的标签页转发过 token 时,这里也不用重新登录(见文件头)。
  const { authenticatedFetch } = useWwApi()
  // 只用来判断"登录了没有"(没登录就别发请求),不参与拼头。
  const loggedIn = !!session?.access_token
  const [open, setOpen] = useState(false)
  const [sessions, setSessions] = useState<AssistantSession[]>([])
  const [currentId, setCurrentId] = useState<string | null>(null)
  const [messages, setMessages] = useState<AssistantMessage[]>([])
  const [busy, setBusy] = useState(false)
  const [loadingSessions, setLoadingSessions] = useState(false)
  const [migrationRequired, setMigrationRequired] = useState(false)
  const [inboxOpen, setInboxOpen] = useState(0)
  const [inquiries, setInquiries] = useState<Inquiry[]>([])
  const [loadingInquiries, setLoadingInquiries] = useState(false)
  const [me, setMe] = useState<Ctx['me']>(null)
  const abortRef = useRef<AbortController | null>(null)
  // "屏幕上该显示哪条会话"的代次。读会话内容是异步的,而用户完全可能在结果回来之前
  // 就切走 / 新建 / 直接发消息。每个改变显示目标的动作都 ++,在途的旧加载回来时对不上
  // 代次就丢弃 —— 否则 A 的历史会盖掉刚发出去的消息,流式正文还会被追加到 B 的旧消息上
  // (patchLast 是"改最后一条 assistant",它不认识是哪条会话的)。
  const genRef = useRef(0)

  const reloadSessions = useCallback(async () => {
    if (!loggedIn) return
    setLoadingSessions(true)
    try {
      const r = await authenticatedFetch(`${API}/sessions`, { headers: JSON_HEADERS })
      const d = await r.json()
      if (d.migration_required) setMigrationRequired(true)
      if (d.success) {
        setSessions(d.sessions || [])
        setMe(d.me || null)
      }
    } catch {
      /* 拉不到会话列表不该弹错:用户点开面板还能新建 */
    } finally {
      setLoadingSessions(false)
    }
  }, [loggedIn, authenticatedFetch])

  useEffect(() => {
    if (loggedIn) reloadSessions()
  }, [loggedIn, reloadSessions])

  const reloadInquiries = useCallback(
    async (box: 'inbox' | 'outbox' = 'inbox') => {
      if (!loggedIn) return
      setLoadingInquiries(true)
      try {
        const r = await authenticatedFetch(`${API}/inquiries?box=${box}`, { headers: JSON_HEADERS })
        const d = await r.json()
        if (d.success) {
          setInquiries(d.items || [])
          if (box === 'inbox') setInboxOpen(d.counts?.inbox_open || 0)
        }
      } catch {
        /* 问询拉不到不影响对话 */
      } finally {
        setLoadingInquiries(false)
      }
    },
    [loggedIn, authenticatedFetch]
  )

  // 未答问询角标:轮询 30s。只在面板关着的时候轮,开着的时候用户在看内容,不需要角标。
  useEffect(() => {
    if (!loggedIn || open) return
    let alive = true
    const tick = async () => {
      try {
        const r = await authenticatedFetch(`${API}/inquiries?box=inbox`, { headers: JSON_HEADERS })
        const d = await r.json()
        if (alive && d.success) setInboxOpen(d.counts?.inbox_open || 0)
      } catch {
        /* 角标不是关键路径 */
      }
    }
    tick()
    const t = setInterval(tick, 30000)
    return () => {
      alive = false
      clearInterval(t)
    }
  }, [loggedIn, open, authenticatedFetch])

  // 卸载时(离开 /erp,或退出登录后 layout 的早返回把整个 Provider 摘掉)掐掉在途的流:
  // 否则请求继续跑到底,在已经卸载的树上写状态,后端那边也白占一个 gthread 线程整轮。
  useEffect(
    () => () => {
      genRef.current++
      abortRef.current?.abort()
    },
    []
  )

  const newSession = useCallback(() => {
    genRef.current++ // 作废在途的会话加载,否则它的结果会把刚清空的列表又填回旧会话
    abortRef.current?.abort()
    setCurrentId(null)
    setMessages([])
    setBusy(false)
    setOpen(true)
  }, [])

  const pickSession = useCallback(
    async (id: string) => {
      if (!loggedIn) return
      const g = ++genRef.current
      abortRef.current?.abort()
      setCurrentId(id)
      setBusy(false)
      // 先清空再拉。留着上一条会话的消息不但是错的,而且在这段窗口里发消息会
      // 把新问题追加到**别人**的历史下面。
      setMessages([])
      try {
        const r = await authenticatedFetch(`${API}/sessions/${id}`, { headers: JSON_HEADERS })
        const d = await r.json()
        if (genRef.current !== g) return // 期间已经切走 / 新建 / 发消息了,这次结果作废
        if (!d.success) {
          setMessages([{ role: 'assistant', content: `读不到这条会话:${d.error || r.status}`, error: true }])
          return
        }
        setMessages(
          (d.messages || []).map((m: any) => ({
            role: m.role === 'user' ? 'user' : 'assistant',
            content: m.content || '',
            tools: m.card_data?.tools || undefined,
          }))
        )
      } catch (e: any) {
        if (genRef.current !== g) return
        setMessages([{ role: 'assistant', content: `读不到这条会话:${e?.message || e}`, error: true }])
      }
    },
    [loggedIn, authenticatedFetch]
  )

  const removeSession = useCallback(
    async (id: string) => {
      if (!loggedIn) return
      try {
        await authenticatedFetch(`${API}/sessions/${id}`, { method: 'DELETE', headers: JSON_HEADERS })
      } catch {
        /* 删不掉就让它留在列表里,下次刷新还在 */
      }
      if (currentId === id) {
        setCurrentId(null)
        setMessages([])
      }
      await reloadSessions()
    },
    [loggedIn, currentId, reloadSessions, authenticatedFetch]
  )

  const stop = useCallback(() => {
    abortRef.current?.abort()
    abortRef.current = null
    setBusy(false)
  }, [])

  const send = useCallback(
    async (text: string) => {
      const q = text.trim()
      if (!q || !loggedIn || busy) return
      setOpen(true)
      // 这一轮回答属于哪条会话,此刻就定死。用户之后切走了的话,下面每个写入都要作废。
      const g = ++genRef.current
      // 还没有会话就现开一条。session_id 由前端给(和 /ai 一样),uuid 用来做归属。
      let cs = currentId
      if (!cs) {
        const sid =
          typeof crypto !== 'undefined' && 'randomUUID' in crypto
            ? crypto.randomUUID()
            : `${Date.now()}-${Math.random().toString(16).slice(2)}`
        // 401 时 wwAuthFetch 会先刷 token 再重放。这里重放是安全的:鉴权在 handler 之前
        // 就被拒了,第一次并没有真建出会话来。
        const r = await authenticatedFetch(`${API}/sessions`, {
          method: 'POST',
          headers: JSON_HEADERS,
          body: JSON.stringify({ session_id: sid, title: q.slice(0, 24) }),
        })
        const d = await r.json()
        if (!d.success) {
          setMessages((m) => [
            ...m,
            { role: 'user', content: q },
            {
              role: 'assistant',
              error: true,
              content: d.migration_required
                ? '会话表还没升级(kind 列):请在 Supabase 执行 backend/sql/assistant_session_kind.sql'
                : `开不了会话:${d.error || r.status}`,
            },
          ])
          return
        }
        cs = d.session.id
        setCurrentId(cs)
      }

      setMessages((m) => [...m, { role: 'user', content: q }, { role: 'assistant', content: '', streaming: true }])
      setBusy(true)
      const ac = new AbortController()
      abortRef.current = ac

      const patchLast = (fn: (m: AssistantMessage) => AssistantMessage) =>
        setMessages((all) => {
          if (genRef.current !== g) return all // 已经切到别的会话了,别再往这上面写
          const out = [...all]
          for (let i = out.length - 1; i >= 0; i--) {
            if (out[i].role === 'assistant') {
              out[i] = fn(out[i])
              break
            }
          }
          return out
        })

      try {
        // 走 authenticatedFetch 也一样:401 发生在 SSE 开始之前,重放不会把已经吐出来的
        // 半截正文再吐一遍(刷新后重成立即返回 200 或非 401 的错)。
        const res = await authenticatedFetch(`${API}/chat/stream`, {
          method: 'POST',
          headers: JSON_HEADERS,
          body: JSON.stringify({ text: q, chat_session_id: cs, page_context: productionPageContext() }),
          signal: ac.signal,
        })
        if (!res.ok || !res.body) {
          const body = await res.text().catch(() => '')
          let msg = `请求失败 ${res.status}`
          try {
            const j = JSON.parse(body)
            if (j.migration_required) setMigrationRequired(true) // 别只丢个气泡,顶部横幅也要亮
            msg = j.error || msg
          } catch {
            /* 非 JSON 就把状态码亮出来 */
          }
          patchLast((m) => ({ ...m, streaming: false, error: true, content: msg }))
          return
        }
        const reader = res.body.getReader()
        const dec = new TextDecoder()
        let buf = ''
        let ev = ''
        let data = ''
        for (;;) {
          const { done, value } = await reader.read()
          if (done) break
          buf += dec.decode(value, { stream: true })
          // SSE 帧以空行分隔。半截帧留在 buf 里等下一块,别硬切。
          let idx: number
          while ((idx = buf.indexOf('\n')) >= 0) {
            const line = buf.slice(0, idx).replace(/\r$/, '')
            buf = buf.slice(idx + 1)
            if (line === '') {
              if (data) {
                let j: any = {}
                try {
                  j = JSON.parse(data)
                } catch {
                  j = {}
                }
                if (ev === 'delta' && j.text) {
                  const chunk = j.text
                  patchLast((m) => ({ ...m, content: m.content + chunk }))
                } else if (ev === 'tool') {
                  patchLast((m) => ({ ...m, tools: [...(m.tools || []), j.name] }))
                } else if (ev === 'error') {
                  patchLast((m) => ({ ...m, streaming: false, error: true, content: j.message || m.content }))
                }
              }
              ev = ''
              data = ''
              continue
            }
            if (line.startsWith('event:')) ev = line.slice(6).trim()
            else if (line.startsWith('data:')) data += line.slice(5).trim()
          }
        }
        patchLast((m) => ({
          ...m,
          streaming: false,
          content: m.content || '（这一轮没有内容）',
        }))
      } catch (e: any) {
        if (e?.name === 'AbortError') patchLast((m) => ({ ...m, streaming: false }))
        else patchLast((m) => ({ ...m, streaming: false, error: true, content: `出错了:${e?.message || e}` }))
      } finally {
        setBusy(false)
        abortRef.current = null
        reloadSessions()
      }
    },
    [loggedIn, busy, currentId, reloadSessions, authenticatedFetch]
  )

  const value: Ctx = {
    open,
    setOpen,
    sessions,
    currentId,
    messages,
    busy,
    loadingSessions,
    migrationRequired,
    inboxOpen,
    inquiries,
    loadingInquiries,
    reloadInquiries,
    me,
    newSession,
    pickSession,
    removeSession,
    send,
    stop,
    reloadSessions,
  }
  return <AssistantCtx.Provider value={value}>{children}</AssistantCtx.Provider>
}
