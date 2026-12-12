'use client'

/**
 * ERP 里每个人自己的 AI 侧边栏。
 *
 * 挂载点见 app/erp/layout.tsx —— 必须放在 `if (loading || !user)` 早返回**之后**:
 * 那正好实现"未登录不给用",而且 Provider 也不会在未登录状态就去打接口。
 *
 * 样式跟着 /erp 的惯例走(slate 中性 + bg-blue-600 主色)。
 * **不要用 bg-bg-primary / text-fg-primary / text-mkaccent** —— 那些只在 .marketing-root 下生效。
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { Bot, Plus, Send, Square, Trash2, MessageSquare, Loader2, Inbox } from 'lucide-react'
import { Sheet, SheetContent } from '@/components/ui/sheet'
import MarkdownLite from './MarkdownLite'
import { useAssistant, type Inquiry } from './AssistantContext'
import { ASSISTANT_NAME } from '@/lib/site'
import { useLocale } from '@/lib/i18n'

const DOCK_TEXT = {
  zh: {
    noInquiries: '没有问询',
    statusOpen: '待答复',
    statusAnswered: '已答复',
    contextRef: (ref: string) => `依据 ${ref}`,
    reply: '回复',
    noRole: '未分配角色',
    noFinancial: ' · 不含金额/财务',
    assistantTitle: (name: string) => `${name} 助手`,
    inboxTitle: '问我的',
    sessionsTitle: '历史会话',
    newSessionTitle: '新会话',
    migrationBanner: '会话表还没升级(kind 列):请在 Supabase 执行 backend/sql/assistant_session_kind.sql',
    loading: '加载中…',
    noSessions: '还没有会话',
    untitledSession: '新会话',
    deleteTitle: '删除',
    replyPrefix: (threadNo: string) => `答复 ${threadNo}: `,
    emptyLine1: '问我交付、采购、品质、库存、测试数据。',
    emptyLine2: '我可以替你问别人一件事,也可以约个时间到点自动给你拉数据。',
    emptyLine3: '对话只有你自己看得到。',
    thinking: '想一下…',
    inputPlaceholder: '问点什么…(Enter 发送,Shift+Enter 换行)',
    stopTitle: '停止',
    sendTitle: '发送',
  },
  en: {
    noInquiries: 'No inquiries',
    statusOpen: 'Pending',
    statusAnswered: 'Answered',
    contextRef: (ref: string) => `Ref ${ref}`,
    reply: 'Reply',
    noRole: 'No role assigned',
    noFinancial: ' · Financial data excluded',
    assistantTitle: (name: string) => `${name} Assistant`,
    inboxTitle: 'Inquiries to me',
    sessionsTitle: 'Chat history',
    newSessionTitle: 'New chat',
    migrationBanner: 'Sessions table needs migration (kind column): run backend/sql/assistant_session_kind.sql in Supabase',
    loading: 'Loading…',
    noSessions: 'No conversations yet',
    untitledSession: 'New chat',
    deleteTitle: 'Delete',
    replyPrefix: (threadNo: string) => `Reply ${threadNo}: `,
    emptyLine1: 'Ask me about delivery, procurement, quality, inventory, or test data.',
    emptyLine2: 'I can follow up with teammates or schedule recurring data pulls for you.',
    emptyLine3: 'Conversations are private to you.',
    thinking: 'Thinking…',
    inputPlaceholder: 'Ask anything… (Enter to send, Shift+Enter for newline)',
    stopTitle: 'Stop',
    sendTitle: 'Send',
  },
} as const

function ToolChips({ tools }: { tools?: string[] }) {
  if (!tools || !tools.length) return null
  return (
    <div className="mt-1 flex flex-wrap gap-1">
      {tools.map((t, i) => (
        <span key={i} className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-500">
          {t}
        </span>
      ))}
    </div>
  )
}

/** 问我 / 我问的 两个页签共用的渲染。答复走对话(让 AI 落库、带上审计),不在前端直写表。
 *  `onAnswer` 可选:收件箱才给"回复"按钮 —— 我发出去的问询上挂个回复按钮是死的。 */
function InquiryList({
  items,
  box = 'inbox',
  onAnswer,
  t,
}: {
  items: Inquiry[]
  box?: 'inbox' | 'outbox'
  onAnswer?: (t: string) => void
  t: (typeof DOCK_TEXT)['zh'] | (typeof DOCK_TEXT)['en']
}) {
  if (!items.length) return <div className="px-4 py-3 text-xs text-slate-400">{t.noInquiries}</div>
  return (
    <div className="divide-y divide-slate-100">
      {items.map((q) => (
        <div key={q.thread_no} className="px-4 py-2 text-xs">
          <div className="flex items-center gap-2 text-[11px] text-slate-400">
            <span className="font-mono">{q.thread_no}</span>
            <span
              className={
                q.status === 'open'
                  ? 'rounded bg-amber-100 px-1 text-amber-700'
                  : q.status === 'answered'
                  ? 'rounded bg-emerald-100 px-1 text-emerald-700'
                  : 'rounded bg-slate-100 px-1 text-slate-500'
              }
            >
              {q.status === 'open' ? t.statusOpen : q.status === 'answered' ? t.statusAnswered : q.status}
            </span>
            {/* 收件箱看"谁问的",发件箱看"我问的谁" —— 发件箱显示自己名字没有意义 */}
            <span className="truncate">
              {box === 'outbox' ? q.to_name || q.to_email : q.from_name || q.from_email}
            </span>
          </div>
          <div className="mt-1 whitespace-pre-wrap break-words text-slate-700">{q.question}</div>
          {q.answer && (
            <div className="mt-1 rounded bg-slate-50 px-2 py-1 text-slate-600">→ {q.answer}</div>
          )}
          <div className="mt-1 flex items-center gap-2">
            {q.context_ref && <span className="text-[10px] text-slate-400">{t.contextRef(q.context_ref)}</span>}
            {q.status === 'open' && onAnswer && (
              <button onClick={() => onAnswer(q.thread_no)} className="text-[11px] text-blue-600 hover:underline">
                {t.reply}
              </button>
            )}
          </div>
        </div>
      ))}
    </div>
  )
}

export default function AssistantDock() {
  const a = useAssistant()
  const [locale] = useLocale()
  const t = DOCK_TEXT[locale]
  const [draft, setDraft] = useState('')
  const [pane, setPane] = useState<'sessions' | 'inbox' | 'outbox' | null>(null)
  const bodyRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (bodyRef.current) bodyRef.current.scrollTop = bodyRef.current.scrollHeight
  }, [a.messages, a.open])

  const me = a.me
  const scopeHint = useMemo(() => {
    if (!me) return ''
    const r = (me.roles || []).join('/') || t.noRole
    return `${me.name || me.email} · ${r}${me.financial ? '' : t.noFinancial}`
  }, [me, t])

  const submit = () => {
    const t = draft.trim()
    // 先判 busy 再清草稿。反过来的话,回复中途按 Enter 会走进 send 的 busy 守卫直接 return,
    // 而草稿已经被清掉了 —— 用户打的字凭空消失,还没有任何提示。带工具循环时这个窗口能开 150 秒。
    if (!t || a.busy) return
    setDraft('')
    a.send(t)
  }

  const openPane = (k: 'sessions' | 'inbox' | 'outbox') => {
    setPane((cur) => (cur === k ? null : k))
    if (k !== 'sessions') a.reloadInquiries(k === 'outbox' ? 'outbox' : 'inbox')
  }

  return (
    <>
      {/* 悬浮入口。z-[60]:压住 ErpNav 的下拉(z-50)。 */}
      {!a.open && (
        <button
          onClick={() => a.setOpen(true)}
          className="fixed bottom-5 right-5 z-[60] flex items-center gap-2 rounded-full bg-blue-600 px-4 py-3 text-sm font-medium text-white shadow-lg hover:bg-blue-700"
          title={t.assistantTitle(ASSISTANT_NAME)}
        >
          <Bot className="h-5 w-5" />
          <span className="hidden sm:inline">{ASSISTANT_NAME}</span>
          {a.inboxOpen > 0 && (
            <span className="ml-0.5 inline-flex h-5 min-w-[20px] items-center justify-center rounded-full bg-red-500 px-1 text-[11px] font-semibold">
              {a.inboxOpen}
            </span>
          )}
        </button>
      )}

      <Sheet open={a.open} onOpenChange={a.setOpen}>
        {/* 遮罩必须和内容一起抬 z-index,否则面板看着在上面、点上去被遮罩吃掉 */}
        <SheetContent
          side="right"
          overlayClassName="z-[60]"
          className="z-[60] flex w-full flex-col gap-0 p-0 sm:max-w-md"
        >
          <div className="flex items-center gap-1.5 border-b border-slate-200 px-4 py-3 pr-10">
            <Bot className="h-4 w-4 shrink-0 text-blue-600" />
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm font-semibold text-slate-800">{t.assistantTitle(ASSISTANT_NAME)}</div>
              <div className="truncate text-[11px] text-slate-400">{scopeHint}</div>
            </div>
            <button
              onClick={() => openPane('inbox')}
              className={`relative rounded p-1.5 hover:bg-slate-100 ${pane === 'inbox' ? 'text-blue-600' : 'text-slate-500'}`}
              title={t.inboxTitle}
            >
              <Inbox className="h-4 w-4" />
              {a.inboxOpen > 0 && (
                <span className="absolute -right-0.5 -top-0.5 inline-flex h-3.5 min-w-[14px] items-center justify-center rounded-full bg-red-500 px-0.5 text-[9px] font-semibold text-white">
                  {a.inboxOpen}
                </span>
              )}
            </button>
            <button
              onClick={() => openPane('sessions')}
              className={`rounded p-1.5 hover:bg-slate-100 ${pane === 'sessions' ? 'text-blue-600' : 'text-slate-500'}`}
              title={t.sessionsTitle}
            >
              <MessageSquare className="h-4 w-4" />
            </button>
            <button onClick={a.newSession} className="rounded p-1.5 text-slate-500 hover:bg-slate-100" title={t.newSessionTitle}>
              <Plus className="h-4 w-4" />
            </button>
          </div>

          {a.migrationRequired && (
            <div className="border-b border-amber-200 bg-amber-50 px-4 py-2 text-[11px] text-amber-800">
              {t.migrationBanner}
            </div>
          )}

          {pane && (
            <div className="max-h-72 overflow-y-auto border-b border-slate-200 bg-white">
              {pane === 'sessions' && (
                <>
                  {a.loadingSessions && <div className="px-4 py-3 text-xs text-slate-400">{t.loading}</div>}
                  {!a.loadingSessions && !a.sessions.length && (
                    <div className="px-4 py-3 text-xs text-slate-400">{t.noSessions}</div>
                  )}
                  {a.sessions.map((s) => (
                    <div
                      key={s.id}
                      className={`group flex items-center gap-2 px-4 py-2 text-xs hover:bg-slate-50 ${
                        s.id === a.currentId ? 'font-medium text-blue-700' : 'text-slate-600'
                      }`}
                    >
                      <button
                        className="min-w-0 flex-1 truncate text-left"
                        onClick={() => {
                          a.pickSession(s.id)
                          setPane(null)
                        }}
                      >
                        {s.title || t.untitledSession}
                      </button>
                      <button
                        onClick={() => a.removeSession(s.id)}
                        className="opacity-0 transition-opacity group-hover:opacity-100"
                        title={t.deleteTitle}
                      >
                        <Trash2 className="h-3.5 w-3.5 text-slate-400 hover:text-red-500" />
                      </button>
                    </div>
                  ))}
                </>
              )}
              {pane === 'inbox' &&
                (a.loadingInquiries ? (
                  <div className="px-4 py-3 text-xs text-slate-400">{t.loading}</div>
                ) : (
                  <InquiryList
                    items={a.inquiries}
                    t={t}
                    onAnswer={(threadNo) => {
                      // 预填草稿,不要直接发 —— 直接发出去的是"答复 Q-xxx:"(冒号后空着),
                      // 模型只会回一句"请告诉我答复内容",真正的答复变成第二轮。
                      setPane(null)
                      setDraft(t.replyPrefix(threadNo))
                    }}
                  />
                ))}
              {pane === 'outbox' &&
                (a.loadingInquiries ? (
                  <div className="px-4 py-3 text-xs text-slate-400">{t.loading}</div>
                ) : (
                  <InquiryList items={a.inquiries} box="outbox" t={t} />
                ))}
            </div>
          )}

          <div ref={bodyRef} className="flex-1 overflow-y-auto bg-slate-50 px-4 py-3">
            {!a.messages.length && (
              <div className="mt-6 space-y-2 text-center text-xs leading-relaxed text-slate-400">
                <Inbox className="mx-auto h-6 w-6 text-slate-300" />
                <p>{t.emptyLine1}</p>
                <p>{t.emptyLine2}</p>
                <p className="text-[11px]">{t.emptyLine3}</p>
              </div>
            )}
            <div className="space-y-3">
              {a.messages.map((m, i) => (
                <div key={i} className={m.role === 'user' ? 'flex justify-end' : 'flex justify-start'}>
                  <div
                    className={
                      m.role === 'user'
                        ? 'max-w-[85%] rounded-lg bg-blue-600 px-3 py-2 text-sm text-white'
                        : `max-w-[92%] rounded-lg border px-3 py-2 text-sm ${
                            m.error ? 'border-red-200 bg-red-50 text-red-700' : 'border-slate-200 bg-white text-slate-800'
                          }`
                    }
                  >
                    {m.role === 'user' ? (
                      <div className="whitespace-pre-wrap break-words">{m.content}</div>
                    ) : (
                      <>
                        {m.content ? <MarkdownLite text={m.content} /> : null}
                        {m.streaming && !m.content && (
                          <span className="inline-flex items-center gap-1 text-xs text-slate-400">
                            <Loader2 className="h-3 w-3 animate-spin" /> {t.thinking}
                          </span>
                        )}
                        <ToolChips tools={m.tools} />
                      </>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>

          <div className="border-t border-slate-200 bg-white px-3 py-2">
            <div className="flex items-end gap-2">
              <textarea
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault()
                    submit()
                  }
                }}
                rows={2}
                placeholder={t.inputPlaceholder}
                className="max-h-32 min-h-[44px] flex-1 resize-y rounded-md border border-slate-300 px-3 py-2 text-sm outline-none focus:border-blue-500"
              />
              {a.busy ? (
                <button
                  onClick={a.stop}
                  className="flex h-9 w-9 items-center justify-center rounded-md bg-slate-200 text-slate-600 hover:bg-slate-300"
                  title={t.stopTitle}
                >
                  <Square className="h-4 w-4" />
                </button>
              ) : (
                <button
                  onClick={submit}
                  disabled={!draft.trim()}
                  className="flex h-9 w-9 items-center justify-center rounded-md bg-blue-600 text-white hover:bg-blue-700 disabled:cursor-not-allowed disabled:bg-slate-300"
                  title={t.sendTitle}
                >
                  <Send className="h-4 w-4" />
                </button>
              )}
            </div>
          </div>
        </SheetContent>
      </Sheet>
    </>
  )
}
