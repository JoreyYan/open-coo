'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { getApiUrl } from '@/lib/api-config'
import { useWwApi } from '@/lib/ww-kitting'
import {
  ArrowLeft, CheckCircle2, ExternalLink, Loader2, Mic, MicOff,
  Plus, RefreshCw, Sparkles, Square, Volume2, VolumeX,
  AlertTriangle, ShieldAlert, ChevronRight, Bot, Zap, Send, Radio, Link2,
} from 'lucide-react'

type ModelKey = 'gemini' | 'gemini_carbon' | 'claude' | 'deepseek'

/** Rulings a review meeting hands out, on keys 1–5 in room mode. */
const ROOM_VERDICTS = ['维持关闭', '补证据后维持', '重开', '并入主单', '作废'] as const

interface ModelInfo {
  available: boolean
  model: string
  label: string
}

interface HostStatus {
  models: Record<ModelKey, ModelInfo>
  tts: { doubao_available: boolean; gemini_hd_available?: boolean; browser_fallback: boolean }
  asr: { cloud_audio_asr?: boolean; browser_web_speech: boolean; caption_input: boolean }
}

interface Advice {
  verdict: 'pass' | 'follow_up' | 'escalate'
  verdict_reason: string
  host_speech: string
  follow_up_questions: string[]
  suggested_conclusion: string
  suggested_owner: string
  suggested_due_date: string
  suggested_task_status: 'open' | 'done'
  model_used?: string
  generated_at?: string
}

interface SuggestedNewItem {
  title: string
  owner?: string
  dept?: string
  due_date?: string
  cheat_sheet?: string
  opening_question?: string
}

interface LiveThought {
  kind: 'match_existing' | 'new_issue' | 'boss_answer' | 'info_only'
  matched_item_id?: string
  matched_item_label?: string
  urgency?: 'high' | 'normal'
  summary?: string
  erp_fact_check?: string
  host_speech?: string
  follow_up_questions?: string[]
  suggested_new_item?: SuggestedNewItem | null
}

interface LiveFeedEntry {
  id: string
  at: string
  utterance: string
  is_boss_question?: boolean
  model_used?: string
  thought: LiveThought
}

interface CheckItem {
  id: string
  index: number
  group: string
  task_no: string
  title: string
  owner: string
  due_date?: string
  priority?: number
  status: 'pending' | 'in_progress' | 'follow_up' | 'done' | 'skipped'
  cheat_sheet: string
  opening_question: string
  transcript?: string
  ai_advice?: Advice | null
  conclusion?: string
  new_owner?: string
  new_due_date?: string
  confirmed_at?: string | null
  confirmed_by?: string | null
  erp_sync?: { ok?: boolean; skipped?: boolean; reason?: string; changes?: string[] } | null
  doc_sync?: { ok?: boolean; detail?: string; reason?: string } | null
  erp_task?: {
    task_no: string
    owner?: string
    status?: string
    due_date?: string
    detail?: string
  }
}

interface SessionSummary {
  id: string
  title: string
  meeting_date: string
  theme: string
  doc_url: string
  total_items: number
  done_items: number
  created_at?: string
  updated_at?: string
}

interface SessionDetail {
  id: string
  title: string
  meeting_date: string
  theme: string
  doc_id?: string
  doc_url?: string
  fast_token?: string
  items: CheckItem[]
  live_feed?: LiveFeedEntry[]
}

export default function MeetingHostPage() {
  const { authenticatedFetch } = useWwApi()

  const [status, setStatus] = useState<HostStatus | null>(null)
  const [sessions, setSessions] = useState<SessionSummary[]>([])
  const [session, setSession] = useState<SessionDetail | null>(null)
  const [selectedId, setSelectedId] = useState<string>('')
  const [filter, setFilter] = useState<'all' | 'todo' | 'done'>('all')
  const [stageTab, setStageTab] = useState<'live' | 'check'>('live')

  const [loading, setLoading] = useState(true)
  const [generating, setGenerating] = useState(false)
  const [asking, setAsking] = useState(false)
  const [liveThinking, setLiveThinking] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [addingItemId, setAddingItemId] = useState('')
  const [err, setErr] = useState('')
  const [denied, setDenied] = useState(false)
  const [toast, setToast] = useState('')

  // Model switcher (default Gemini 4 Neon)
  const [model, setModel] = useState<ModelKey>('gemini')

  // Voice & live auto-think state
  const [autoSpeak, setAutoSpeak] = useState(true)
  const [voiceMode, setVoiceMode] = useState<'fast_local' | 'cloud_hd'>('fast_local')
  const [autoThink, setAutoThink] = useState(true)
  const [speaking, setSpeaking] = useState(false)
  const [ttsProviderLabel, setTtsProviderLabel] = useState('')
  const [listening, setListening] = useState(false)
  const [micLevel, setMicLevel] = useState(0)
  const [micStage, setMicStage] = useState<'idle' | 'listening' | 'speaking' | 'transcribing'>('idle')
  const [asrModeLabel, setAsrModeLabel] = useState('实时流式听写')
  const [interimText, setInterimText] = useState('')
  const [transcript, setTranscript] = useState('')
  const [liveDraft, setLiveDraft] = useState('')
  const [bossQuestion, setBossQuestion] = useState('')

  // Confirm form state
  const [conclusion, setConclusion] = useState('')
  const [newOwner, setNewOwner] = useState('')
  const [newDueDate, setNewDueDate] = useState('')
  const [markTaskDone, setMarkTaskDone] = useState(false)

  // Meeting-room mode: this screen is the room's projector PC. 大飞 reads each item as it comes up and the
  // keyboard (or a presentation clicker, which sends PageDown / PageUp) sets the pace.
  const [roomMode, setRoomMode] = useState(false)
  const roomModeRef = useRef(false)
  const roomGoRef = useRef<(direction: 1 | -1) => void>(() => {})

  const audioRef = useRef<HTMLAudioElement | null>(null)
  const recognitionRef = useRef<any>(null)
  const mediaStreamRef = useRef<MediaStream | null>(null)
  const audioCtxRef = useRef<AudioContext | null>(null)
  const vadTimerRef = useRef<any>(null)
  const stopSliceRef = useRef<((flush: boolean) => void) | null>(null)
  const listeningRef = useRef(false)
  const autoThinkRef = useRef(autoThink)
  const sessionIdRef = useRef('')
  const speakingRef = useRef(false)
  const lastSpokeEndedAtRef = useRef(0)
  const resumeMicTimerRef = useRef<any>(null)
  const recentSpokenRef = useRef<string[]>([])
  const turnSeqRef = useRef(0)
  const turnAbortRef = useRef<AbortController | null>(null)
  const speakSeqRef = useRef(0)
  const tabIdRef = useRef(`tab-${Math.random().toString(36).slice(2, 10)}`)
  const voiceChannelRef = useRef<BroadcastChannel | null>(null)
  const inFlightTranscribesRef = useRef(0)
  const autoThinkTimerRef = useRef<any>(null)
  const pendingChunkRef = useRef('')
  const liveThinkHandlerRef = useRef<(text: string, isBoss?: boolean) => void>(() => {})
  const seenFeedIdsRef = useRef<Set<string>>(new Set())

  useEffect(() => { autoThinkRef.current = autoThink }, [autoThink])
  useEffect(() => { sessionIdRef.current = session?.id || '' }, [session?.id])
  useEffect(() => { roomModeRef.current = roomMode }, [roomMode])
  // The room PC keeps the mode across reloads; `?room=1` turns it on from a bookmark.
  useEffect(() => {
    try {
      const fromUrl = new URLSearchParams(window.location.search).get('room')
      const on = fromUrl === '1' || (fromUrl === null && window.localStorage.getItem('soai-meeting-room-mode') === '1')
      if (on) { setRoomMode(true); setAutoThink(false); setStageTab('check') }
    } catch { /* storage unavailable: stay in the normal mode */ }
  }, [])

  const showToast = useCallback((msg: string) => {
    setToast(msg)
    setTimeout(() => setToast(prev => (prev === msg ? '' : prev)), 4000)
  }, [])

  const unlockAudioPlayback = useCallback(() => {
    if (typeof window === 'undefined') return
    try {
      const Ctx = (window as any).AudioContext || (window as any).webkitAudioContext
      if (Ctx) {
        if (!audioCtxRef.current || audioCtxRef.current.state === 'closed') {
          audioCtxRef.current = new Ctx()
        }
        if (audioCtxRef.current?.state === 'suspended') {
          void audioCtxRef.current.resume()
        }
      }
    } catch { /* noop */ }
  }, [])

  const sanitizeSpeechText = useCallback((raw: string) => {
    let s = String(raw || '').trim()
    if (!s) return ''
    if (s.startsWith('{') || s.includes('"kind"') || s.includes('"matched_item_id"') || s.includes('"host_speech"')) {
      const m = /"host_speech"\s*:\s*"((?:[^"\\]|\\.)*)/.exec(s)
      s = m ? m[1].replace(/\\"/g, '"').replace(/\\n/g, ' ').trim() : ''
    }
    return s.replace(/```[\s\S]*?```/g, '').trim()
  }, [])

  const isLikelySpeakerEcho = useCallback((candidate: string) => {
    const norm = (t: string) => t.replace(/[^\u4e00-\u9fa5a-zA-Z0-9]/g, '').toLowerCase()
    const c = norm(candidate)
    if (c.length < 5) return false
    for (const prev of recentSpokenRef.current) {
      const p = norm(prev)
      if (p.length < 5) continue
      if (p.includes(c) || c.includes(p.slice(0, Math.min(14, p.length)))) return true
      const pBigrams = new Set<string>()
      for (let i = 0; i < p.length - 1; i++) pBigrams.add(p.slice(i, i + 2))
      let hits = 0
      const total = Math.max(1, c.length - 1)
      for (let i = 0; i < c.length - 1; i++) {
        if (pBigrams.has(c.slice(i, i + 2))) hits++
      }
      if (hits / total >= 0.36) return true
    }
    return false
  }, [])

  const scheduleMicResume = useCallback(() => {
    if (resumeMicTimerRef.current) clearTimeout(resumeMicTimerRef.current)
    resumeMicTimerRef.current = setTimeout(() => {
      if (listeningRef.current && !speakingRef.current && recognitionRef.current) {
        try { recognitionRef.current.start() } catch { /* already started */ }
      }
    }, 650)
  }, [])

  const stopSpeaking = useCallback(() => {
    const wasSpeaking = speakingRef.current
    if (wasSpeaking) {
      lastSpokeEndedAtRef.current = Date.now()
    }
    speakingRef.current = false
    setSpeaking(false)
    if (audioRef.current) {
      audioRef.current.pause()
      audioRef.current.currentTime = 0
      audioRef.current = null
    }
    if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
      window.speechSynthesis.cancel()
    }
    if (wasSpeaking) scheduleMicResume()
  }, [scheduleMicResume])

  const pickMandarinVoice = useCallback((voices: SpeechSynthesisVoice[]) => {
    const isStrictMainlandMandarin = (v: SpeechSynthesisVoice) => {
      const lang = (v.lang || '').toLowerCase().replace('_', '-')
      const name = (v.name || '').toLowerCase()
      if (
        lang.includes('hk') || lang.includes('tw') || lang.includes('yue') || lang.includes('mo') ||
        name.includes('cantonese') || name.includes('hong kong') || name.includes('taiwan') ||
        name.includes('粤') || name.includes('粵') || name.includes('hiugaai') || name.includes('hiumaan') ||
        name.includes('wanlung') || name.includes('tracy') || name.includes('danny') ||
        name.includes('hsiao') || name.includes('yating')
      ) {
        return false
      }
      return lang === 'zh-cn' || lang.startsWith('zh-cn-') || lang === 'cmn-hans-cn' || name.includes('普通话') || name.includes('mainland')
    }
    const cnVoices = voices.filter(isStrictMainlandMandarin)
    return (
      cnVoices.find(v => /yunxi|yunjian|yunyang/i.test(v.name)) ||
      cnVoices.find(v => /xiaoxiao|xiaoyi/i.test(v.name)) ||
      cnVoices.find(v => /kangkang|huihui|yaoyao/i.test(v.name)) ||
      cnVoices.find(v => v.name.includes('普通话')) ||
      cnVoices[0] ||
      null
    )
  }, [])

  const speakText = useCallback(async (text: string) => {
    const clean = sanitizeSpeechText(text)
    if (!clean || !session) return
    unlockAudioPlayback()
    if (resumeMicTimerRef.current) clearTimeout(resumeMicTimerRef.current)
    if (autoThinkTimerRef.current) clearTimeout(autoThinkTimerRef.current)
    pendingChunkRef.current = ''
    setInterimText('')
    if (recognitionRef.current) {
      try { recognitionRef.current.abort() } catch { /* noop */ }
    }
    recentSpokenRef.current = [clean, ...recentSpokenRef.current].slice(0, 8)
    const speakId = ++speakSeqRef.current
    if (voiceChannelRef.current) {
      try { voiceChannelRef.current.postMessage({ type: 'claim_voice', tabId: tabIdRef.current }) } catch { /* noop */ }
    }
    stopSpeaking()
    speakingRef.current = true
    setSpeaking(true)

    const markDoneSpeaking = () => {
      if (speakSeqRef.current !== speakId) return
      lastSpokeEndedAtRef.current = Date.now()
      speakingRef.current = false
      setSpeaking(false)
      scheduleMicResume()
    }

    const fallbackBrowserSpeak = (content: string, reason?: string) => {
      if (typeof window === 'undefined' || !('speechSynthesis' in window)) {
        markDoneSpeaking()
        return
      }
      setTtsProviderLabel(reason ? '本地普通话（兜底）' : '本地普通话（0延迟）')
      setTimeout(() => {
        if (speakSeqRef.current !== speakId) return
        const utter = new SpeechSynthesisUtterance(content)
        utter.lang = 'zh-CN'
        utter.rate = 1.08
        const zhVoice = pickMandarinVoice(window.speechSynthesis.getVoices())
        if (zhVoice) utter.voice = zhVoice
        utter.onend = markDoneSpeaking
        utter.onerror = markDoneSpeaking
        window.speechSynthesis.speak(utter)
      }, 35)
    }

    if (voiceMode === 'fast_local') {
      fallbackBrowserSpeak(clean)
      return
    }

    try {
      const r = await authenticatedFetch(getApiUrl(`/api/erp/coo/meeting-host/sessions/${session.id}/tts`), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: clean }),
      })
      const ct = r.headers.get('content-type') || ''
      if (ct.includes('audio/')) {
        const provider = (r.headers.get('x-tts-provider') || '').toLowerCase()
        const blob = await r.blob()
        const url = URL.createObjectURL(blob)
        const audio = new Audio(url)
        audioRef.current = audio
        setTtsProviderLabel(provider === 'gemini-hd' ? 'Gemini 高清真人语音' : '豆包高清语音')
        audio.onended = () => {
          URL.revokeObjectURL(url)
          markDoneSpeaking()
        }
        audio.onerror = () => {
          URL.revokeObjectURL(url)
          fallbackBrowserSpeak(clean, 'audio_err')
        }
        try {
          await audio.play()
        } catch {
          URL.revokeObjectURL(url)
          fallbackBrowserSpeak(clean, 'autoplay_blocked')
        }
        return
      }
      const d = await r.json().catch(() => ({}))
      fallbackBrowserSpeak(clean, d?.fallback_reason)
    } catch {
      fallbackBrowserSpeak(clean, 'net_err')
    }
  }, [authenticatedFetch, pickMandarinVoice, sanitizeSpeechText, scheduleMicResume, session, stopSpeaking, unlockAudioPlayback, voiceMode])

  const createStreamingSpeaker = useCallback(() => {
    const speakId = ++speakSeqRef.current
    let started = false
    let finishedStream = false
    let pendingClauses = 0
    let fullCloudText = ''

    const checkAllDone = () => {
      if (speakSeqRef.current !== speakId) return
      if (finishedStream && pendingClauses <= 0) {
        lastSpokeEndedAtRef.current = Date.now()
        speakingRef.current = false
        setSpeaking(false)
        scheduleMicResume()
      }
    }

    const ensureStarted = () => {
      if (started) return
      started = true
      unlockAudioPlayback()
      if (resumeMicTimerRef.current) clearTimeout(resumeMicTimerRef.current)
      if (autoThinkTimerRef.current) clearTimeout(autoThinkTimerRef.current)
      pendingChunkRef.current = ''
      setInterimText('')
      if (recognitionRef.current) {
        try { recognitionRef.current.abort() } catch { /* noop */ }
      }
      if (voiceChannelRef.current) {
        try { voiceChannelRef.current.postMessage({ type: 'claim_voice', tabId: tabIdRef.current }) } catch { /* noop */ }
      }
      if (audioRef.current) {
        audioRef.current.pause()
        audioRef.current = null
      }
      if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
        window.speechSynthesis.cancel()
      }
      speakingRef.current = true
      setSpeaking(true)
    }

    return {
      pushClause(rawClause: string) {
        if (!autoSpeak || speakSeqRef.current !== speakId) return
        const clean = sanitizeSpeechText(rawClause)
        if (!clean) return
        recentSpokenRef.current = [clean, ...recentSpokenRef.current].slice(0, 10)
        if (voiceMode === 'cloud_hd') {
          fullCloudText += clean
          return
        }
        if (typeof window === 'undefined' || !('speechSynthesis' in window)) return
        const isFirst = !started
        ensureStarted()
        setTtsProviderLabel('本地普通话（流式秒播）')
        pendingClauses += 1
        const fire = () => {
          if (speakSeqRef.current !== speakId) {
            pendingClauses = Math.max(0, pendingClauses - 1)
            return
          }
          const utter = new SpeechSynthesisUtterance(clean)
          utter.lang = 'zh-CN'
          utter.rate = 1.08
          const zhVoice = pickMandarinVoice(window.speechSynthesis.getVoices())
          if (zhVoice) utter.voice = zhVoice
          const onClauseEnd = () => {
            pendingClauses = Math.max(0, pendingClauses - 1)
            checkAllDone()
          }
          utter.onend = onClauseEnd
          utter.onerror = onClauseEnd
          window.speechSynthesis.speak(utter)
        }
        if (isFirst) setTimeout(fire, 30)
        else fire()
      },
      finish() {
        finishedStream = true
        if (!autoSpeak || speakSeqRef.current !== speakId) return
        if (voiceMode === 'cloud_hd' && fullCloudText.trim()) {
          void speakText(fullCloudText.trim())
          return
        }
        if (started) checkAllDone()
      },
    }
  }, [autoSpeak, pickMandarinVoice, sanitizeSpeechText, scheduleMicResume, speakText, unlockAudioPlayback, voiceMode])

  const loadSessionDetail = useCallback(async (sid: string) => {
    setErr('')
    const r = await authenticatedFetch(getApiUrl(`/api/erp/coo/meeting-host/sessions/${sid}`), { cache: 'no-store' })
    const d = await r.json().catch(() => ({ success: false, error: `HTTP ${r.status}` }))
    if (r.status === 403) { setDenied(true); setErr(d.error || '仅管理员可见'); return }
    if (!d.success) { setErr(d.error || '加载例会失败'); return }
    setSession(d.session)
    seenFeedIdsRef.current = new Set((d.session.live_feed || []).map((e: LiveFeedEntry) => e.id))
    const firstOpen = (d.session.items || []).find((it: CheckItem) => it.status !== 'done') || (d.session.items || [])[0]
    if (firstOpen) {
      setSelectedId(firstOpen.id)
      setTranscript(firstOpen.transcript || '')
      setConclusion(firstOpen.conclusion || firstOpen.ai_advice?.suggested_conclusion || '')
      setNewOwner(firstOpen.new_owner || firstOpen.ai_advice?.suggested_owner || '')
      setNewDueDate(firstOpen.new_due_date || firstOpen.ai_advice?.suggested_due_date || '')
      setMarkTaskDone(firstOpen.ai_advice?.suggested_task_status === 'done')
    }
  }, [authenticatedFetch])

  const bootstrap = useCallback(async () => {
    setLoading(true); setErr('')
    try {
      const [rs, rl] = await Promise.all([
        authenticatedFetch(getApiUrl('/api/erp/coo/meeting-host/status'), { cache: 'no-store' }),
        authenticatedFetch(getApiUrl('/api/erp/coo/meeting-host/sessions'), { cache: 'no-store' }),
      ])
      if (rs.status === 403 || rl.status === 403) {
        setDenied(true); setErr('仅管理员可见'); return
      }
      const ds = await rs.json().catch(() => ({}))
      const dl = await rl.json().catch(() => ({}))
      if (ds.success) {
        setStatus(ds)
        if (ds.models?.gemini?.available) setModel('gemini')
        else if (ds.models?.claude?.available) setModel('claude')
        else setModel('deepseek')
      }
      if (dl.success) {
        setSessions(dl.sessions || [])
        if ((dl.sessions || []).length > 0) {
          await loadSessionDetail(dl.sessions[0].id)
        }
      }
    } catch {
      setErr('网络错误，请稍后重试')
    } finally {
      setLoading(false)
    }
  }, [authenticatedFetch, loadSessionDetail])

  const stopMicCapture = useCallback((flushCurrent = false) => {
    listeningRef.current = false
    if (vadTimerRef.current) {
      clearInterval(vadTimerRef.current)
      vadTimerRef.current = null
    }
    if (stopSliceRef.current) {
      try { stopSliceRef.current(flushCurrent) } catch { /* noop */ }
      stopSliceRef.current = null
    }
    if (mediaStreamRef.current) {
      mediaStreamRef.current.getTracks().forEach(t => { try { t.stop() } catch { /* noop */ } })
      mediaStreamRef.current = null
    }
    if (recognitionRef.current) {
      try { recognitionRef.current.stop() } catch { /* noop */ }
      recognitionRef.current = null
    }
    setListening(false)
    setMicLevel(0)
    if (inFlightTranscribesRef.current === 0) {
      setMicStage('idle')
      setInterimText('')
    }
  }, [])

  useEffect(() => { bootstrap() }, [bootstrap])

  // Pre-warm voices, probe direct Railway fast-path (<1.2s), and set up cross-tab BroadcastChannel mutex
  useEffect(() => {
    if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
      window.speechSynthesis.getVoices()
    }
    let ch: BroadcastChannel | null = null
    if (typeof window !== 'undefined' && 'BroadcastChannel' in window) {
      try {
        ch = new BroadcastChannel('soai-dafei-voice-v1')
        ch.onmessage = ev => {
          if (ev?.data?.type === 'claim_voice' && ev.data.tabId !== tabIdRef.current) {
            stopSpeaking()
            if (listeningRef.current) stopMicCapture(false)
          }
        }
        voiceChannelRef.current = ch
      } catch { /* noop */ }
    }

    return () => {
      if (ch) { try { ch.close() } catch { /* noop */ } }
    }
  }, [stopMicCapture, stopSpeaking])
  useEffect(() => () => {
    stopSpeaking()
    stopMicCapture(false)
    if (autoThinkTimerRef.current) clearTimeout(autoThinkTimerRef.current)
    if (audioCtxRef.current && audioCtxRef.current.state !== 'closed') {
      try { void audioCtxRef.current.close() } catch { /* noop */ }
    }
  }, [stopMicCapture, stopSpeaking])

  const activeItem = useMemo(
    () => (session?.items || []).find(it => it.id === selectedId) || null,
    [session, selectedId],
  )

  const selectItem = useCallback((it: CheckItem, switchToCheck = false, carryTranscript?: string) => {
    stopSpeaking()
    setSelectedId(it.id)
    setTranscript(carryTranscript ? (it.transcript ? `${it.transcript}\n${carryTranscript}` : carryTranscript) : (it.transcript || ''))
    setConclusion(it.conclusion || it.ai_advice?.suggested_conclusion || '')
    setNewOwner(it.new_owner || it.ai_advice?.suggested_owner || '')
    setNewDueDate(it.new_due_date || it.ai_advice?.suggested_due_date || '')
    setMarkTaskDone(it.ai_advice?.suggested_task_status === 'done')
    if (switchToCheck) setStageTab('check')
  }, [stopSpeaking])

  const fastSessionPost = useCallback(async (path: string, payload: unknown, signal?: AbortSignal) => {
    const fastTok = session?.fast_token
    if (fastTok) {
      return fetch(getApiUrl(path), {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-Meeting-Bridge-Token': fastTok,
          'X-Client-Origin': 'web-ui',
        },
        body: JSON.stringify(payload),
        signal,
      })
    }
    return authenticatedFetch(getApiUrl(path), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Client-Origin': 'web-ui' },
      body: JSON.stringify(payload),
      signal,
    })
  }, [authenticatedFetch, session?.fast_token])

  const handleLiveThink = useCallback(async (utteranceText: string, isBoss = false) => {
    const clean = utteranceText.trim()
    if (!session || !clean) return

    // Cancel any older in-flight turn so stale responses never overlap!
    if (turnAbortRef.current) {
      try { turnAbortRef.current.abort() } catch { /* noop */ }
    }
    const turnAbort = new AbortController()
    turnAbortRef.current = turnAbort
    const mySeq = ++turnSeqRef.current

    setLiveThinking(true); setErr('')
    if (!isBoss) setLiveDraft('')
    else setBossQuestion('')

    const entryId = `live-${Math.random().toString(36).slice(2, 10)}`
    seenFeedIdsRef.current.add(entryId)
    const nowTime = new Date().toTimeString().slice(0, 8)

    const allItems = session.items || []
    const clientItems = allItems.slice(0, 28).map(it => ({
      id: it.id,
      index: it.index,
      task_no: it.task_no || '',
      owner: it.owner || '待定',
      status: it.status,
      title: it.title,
      cheat_sheet: (it.cheat_sheet || '').slice(0, 140),
    }))

    // Build real chronological multi-turn dialogue history so DaFei converses naturally like a real human!
    const conversation: { role: 'user' | 'assistant'; content: string }[] = []
    for (const e of (session.live_feed || []).slice(0, 10).reverse()) {
      if (e.utterance) conversation.push({ role: 'user', content: e.utterance })
      const sp = sanitizeSpeechText(e.thought?.host_speech || '')
      if (sp) conversation.push({ role: 'assistant', content: sp })
    }

    const speaker = createStreamingSpeaker()
    let cardInserted = false
    let streamedSpeech = ''
    let unspokenBuf = ''

    const upsertStreamingCard = (speechSoFar: string, label = '💬 大飞正在回应...') => {
      if (!cardInserted) {
        cardInserted = true
        const newEntry: LiveFeedEntry = {
          id: entryId,
          at: nowTime,
          utterance: clean,
          is_boss_question: isBoss,
          model_used: label,
          thought: {
            kind: isBoss ? 'boss_answer' : 'match_existing',
            host_speech: speechSoFar,
          },
        }
        setSession(prev => prev ? {
          ...prev,
          live_feed: [newEntry, ...(prev.live_feed || []).filter(x => x.id !== entryId)].slice(0, 60),
        } : prev)
      } else {
        setSession(prev => prev ? {
          ...prev,
          live_feed: (prev.live_feed || []).map(x => x.id === entryId ? {
            ...x,
            model_used: label,
            thought: { ...x.thought, host_speech: speechSoFar },
          } : x),
        } : prev)
      }
    }

    const drainClauses = (forceAll = false) => {
      while (unspokenBuf.length > 0) {
        // Strong sentence boundary first; soft comma boundary once >= 14 chars accumulated
        const strongMatch = /[。！？；\n]/.exec(unspokenBuf)
        if (strongMatch && strongMatch.index !== undefined) {
          const cut = strongMatch.index + 1
          const clause = unspokenBuf.slice(0, cut).trim()
          unspokenBuf = unspokenBuf.slice(cut)
          if (clause) speaker.pushClause(clause)
          continue
        }
        if (unspokenBuf.length >= 16) {
          const commaMatch = /[，、]/.exec(unspokenBuf.slice(10))
          if (commaMatch && commaMatch.index !== undefined) {
            const cut = 10 + commaMatch.index + 1
            const clause = unspokenBuf.slice(0, cut).trim()
            unspokenBuf = unspokenBuf.slice(cut)
            if (clause) speaker.pushClause(clause)
            continue
          }
        }
        if (forceAll) {
          const tail = unspokenBuf.trim()
          unspokenBuf = ''
          if (tail) speaker.pushClause(tail)
        }
        break
      }
    }

    try {
      const rf = await fastSessionPost(
        `/api/erp/coo/meeting-host/sessions/${session.id}/converse`,
        {
          entry_id: entryId,
          utterance: clean,
          active_item_id: selectedId,
          is_boss_question: isBoss,
          client_items: clientItems,
          conversation,
        },
        turnAbort.signal,
      )
      if (!rf.ok || !rf.body) {
        setErr(`对话请求失败（HTTP ${rf.status}）`)
        return
      }
      const reader = rf.body.getReader()
      const decoder = new TextDecoder()
      let sseBuf = ''

      while (true) {
        const { value, done } = await reader.read()
        if (done) break
        if (mySeq !== turnSeqRef.current) return
        sseBuf += decoder.decode(value, { stream: true })
        const lines = sseBuf.split(/\r?\n/)
        sseBuf = lines.pop() || ''

        for (const rawLine of lines) {
          const line = rawLine.trim()
          if (!line.startsWith('data:')) continue
          const payloadStr = line.slice(5).trim()
          if (!payloadStr) continue
          let evt: any
          try { evt = JSON.parse(payloadStr) } catch { continue }

          if (evt.type === 'silent') {
            if (cardInserted) {
              setSession(prev => prev ? {
                ...prev,
                live_feed: (prev.live_feed || []).filter(x => x.id !== entryId),
              } : prev)
            }
            setLiveThinking(false)
            return
          }

          if (evt.type === 'speech_delta' && evt.delta) {
            streamedSpeech += String(evt.delta)
            unspokenBuf += String(evt.delta)
            upsertStreamingCard(streamedSpeech.trim())
            drainClauses(false)
          } else if (evt.type === 'done' && evt.entry) {
            drainClauses(true)
            speaker.finish()
            const finalEntry: LiveFeedEntry = evt.entry
            seenFeedIdsRef.current.add(finalEntry.id)
            const skipSet = new Set<string>(evt.skip_item_ids || [])
            const focusId = String(evt.focus_item_id || '').trim()
            const sugOwner = String(evt.suggested_owner || '').trim()
            const sugConc = String(evt.suggested_conclusion || '').trim()
            const resolvedId = String(evt.resolved_item_id || ((sugOwner || sugConc) && selectedId && focusId !== selectedId ? selectedId : focusId) || '').trim()

            setSession(prev => {
              if (!prev) return prev
              const nextItems = (prev.items || []).map(it => {
                if (skipSet.has(it.id) && it.status !== 'done') {
                  return { ...it, status: 'skipped' as const }
                }
                if (it.id === resolvedId && it.status !== 'done' && (sugOwner || sugConc)) {
                  return {
                    ...it,
                    ...(sugOwner ? { new_owner: sugOwner } : {}),
                    ...(sugConc ? { conclusion: sugConc } : {}),
                  }
                }
                return it
              })
              const nextFeed = cardInserted
                ? (prev.live_feed || []).map(x => x.id === entryId ? finalEntry : x)
                : [finalEntry, ...(prev.live_feed || [])].slice(0, 60)
              return { ...prev, items: nextItems, live_feed: nextFeed }
            })

            if (focusId && focusId !== selectedId) {
              const target = allItems.find(it => it.id === focusId)
              if (target) {
                setSelectedId(focusId)
                if (skipSet.size > 0) {
                  showToast(`⏭️ 已暂跳 ${skipSet.size} 项，切至 #${target.index} ${target.owner || ''}`)
                } else {
                  showToast(`↪ 已切至 #${target.index} ${target.owner || ''}`)
                }
              }
            } else {
              if (sugOwner) setNewOwner(sugOwner)
              if (sugConc) setConclusion(sugConc)
            }
          } else if (evt.type === 'error') {
            setErr(evt.error || '大飞对话异常')
          }
        }
      }
      drainClauses(true)
      speaker.finish()
    } catch (e: any) {
      if (e?.name === 'AbortError') return
      setErr('对话网络中断，请重试')
    } finally {
      if (mySeq === turnSeqRef.current) setLiveThinking(false)
    }
  }, [createStreamingSpeaker, fastSessionPost, sanitizeSpeechText, selectedId, session, showToast])

  useEffect(() => {
    liveThinkHandlerRef.current = handleLiveThink
  }, [handleLiveThink])

  // Auto-poll session live_feed every 3s so Chrome Feishu extension / Audio Bridge updates appear live & speak automatically
  useEffect(() => {
    if (!session?.id) return
    const timer = setInterval(async () => {
      try {
        const r = await authenticatedFetch(getApiUrl(`/api/erp/coo/meeting-host/sessions/${session.id}`), { cache: 'no-store' })
        if (!r.ok) return
        const d = await r.json().catch(() => ({}))
        if (!d.success || !d.session) return
        const incoming: Array<LiveFeedEntry & { from_bridge?: boolean }> = d.session.live_feed || []
        const bridgeNew = incoming.filter(e => e.from_bridge && !seenFeedIdsRef.current.has(e.id))
        if (bridgeNew.length > 0) {
          bridgeNew.forEach(e => seenFeedIdsRef.current.add(e.id))
          setSession(prev => prev ? { ...prev, live_feed: [...bridgeNew, ...(prev.live_feed || [])].slice(0, 60) } : prev)
          const top = bridgeNew[0]
          if (autoSpeak && top?.thought?.host_speech && (top.thought.kind !== 'info_only' || top.thought.urgency === 'high')) {
            void speakText(top.thought.host_speech)
          }
        }
      } catch { /* silent background poll */ }
    }, 3000)
    return () => clearInterval(timer)
  }, [authenticatedFetch, autoSpeak, session?.id, speakText])

  const handleCopyBridgeCode = useCallback(async () => {
    if (!session) return
    setErr('')
    try {
      const r = await authenticatedFetch(getApiUrl(`/api/erp/coo/meeting-host/sessions/${session.id}/bridge-token`), {
        method: 'POST',
      })
      const d = await r.json().catch(() => ({ success: false, error: `HTTP ${r.status}` }))
      if (!d.success || !d.bridge_code) { setErr(d.error || '生成连接码失败'); return }
      await navigator.clipboard.writeText(d.bridge_code)
      showToast('已复制飞书字幕/音频桥接连接码（12 小时有效），粘贴到 Chrome 插件或本机音频桥即可！')
    } catch {
      setErr('复制连接码失败，请检查剪贴板权限')
    }
  }, [authenticatedFetch, session, showToast])

  const startCloudMicFallback = useCallback(async () => {
    if (!sessionIdRef.current || typeof navigator === 'undefined' || !navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      setErr('当前环境无法启动云端听写兜底，请检查麦克风权限')
      return
    }
    try {
      setAsrModeLabel('云端语音听写（自动兜底）')
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      })
      mediaStreamRef.current = stream
      const Ctx = (window as any).AudioContext || (window as any).webkitAudioContext
      if (!audioCtxRef.current || audioCtxRef.current.state === 'closed') {
        audioCtxRef.current = new Ctx()
      }
      const ctx = audioCtxRef.current!
      if (ctx.state === 'suspended') await ctx.resume()
      const source = ctx.createMediaStreamSource(stream)
      const analyser = ctx.createAnalyser()
      analyser.fftSize = 1024
      source.connect(analyser)
      const pcmBuf = new Float32Array(analyser.fftSize)

      const mimeCandidates = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg']
      const chosenMime = mimeCandidates.find(m => {
        try { return MediaRecorder.isTypeSupported(m) } catch { return false }
      }) || ''

      const uploadAudioSlice = async (blob: Blob) => {
        const sid = sessionIdRef.current
        if (!sid || blob.size < 500) return
        inFlightTranscribesRef.current += 1
        setMicStage('transcribing')
        setInterimText('正在云端识别刚才的发言...')
        try {
          const form = new FormData()
          const ext = chosenMime.includes('mp4') ? 'm4a' : chosenMime.includes('ogg') ? 'ogg' : 'webm'
          form.append('audio', blob, `utterance.${ext}`)
          form.append('mime_type', chosenMime || 'audio/webm')
          const r = await authenticatedFetch(getApiUrl(`/api/erp/coo/meeting-host/sessions/${sid}/transcribe`), {
            method: 'POST',
            body: form,
          })
          const d = await r.json().catch(() => ({ success: false }))
          const text = String(d?.transcript || '').trim()
          if (text && !speakingRef.current) {
            setTranscript(prev => (prev ? `${prev}\n${text}` : text))
            setLiveDraft(prev => (prev ? `${prev} ${text}` : text))
            if (autoThinkRef.current) {
              pendingChunkRef.current = (pendingChunkRef.current + ' ' + text).trim()
              if (autoThinkTimerRef.current) clearTimeout(autoThinkTimerRef.current)
              autoThinkTimerRef.current = setTimeout(() => {
                const payload = pendingChunkRef.current.trim()
                pendingChunkRef.current = ''
                if (payload.length >= 1) liveThinkHandlerRef.current(payload, false)
              }, 150)
            }
          }
        } catch { /* ignore slice error */ } finally {
          inFlightTranscribesRef.current = Math.max(0, inFlightTranscribesRef.current - 1)
          if (inFlightTranscribesRef.current === 0) {
            setInterimText('')
            setMicStage(listeningRef.current ? 'listening' : 'idle')
          }
        }
      }

      let activeRec: MediaRecorder | null = null
      let sliceHasSpeech = false
      let sliceSpeechFrames = 0
      let sliceStartedAt = Date.now()
      let lastVoiceAt = 0
      let shouldUploadOnStop = false

      const startSlice = () => {
        if (!listeningRef.current) return
        const chunks: BlobPart[] = []
        sliceHasSpeech = false
        sliceSpeechFrames = 0
        sliceStartedAt = Date.now()
        lastVoiceAt = 0
        shouldUploadOnStop = false
        const rec = chosenMime ? new MediaRecorder(stream, { mimeType: chosenMime }) : new MediaRecorder(stream)
        rec.ondataavailable = ev => { if (ev.data && ev.data.size > 0) chunks.push(ev.data) }
        rec.onstop = () => {
          if (shouldUploadOnStop && chunks.length > 0) {
            void uploadAudioSlice(new Blob(chunks, { type: chosenMime || rec.mimeType || 'audio/webm' }))
          }
        }
        rec.start()
        activeRec = rec
      }

      const rotateSlice = (upload: boolean, restart: boolean) => {
        shouldUploadOnStop = upload && sliceHasSpeech
        const prev = activeRec
        activeRec = null
        if (prev && prev.state !== 'inactive') {
          try { prev.stop() } catch { /* noop */ }
        }
        if (restart && listeningRef.current) startSlice()
      }

      stopSliceRef.current = (flush: boolean) => rotateSlice(flush, false)
      startSlice()

      vadTimerRef.current = setInterval(() => {
        if (!listeningRef.current) return
        analyser.getFloatTimeDomainData(pcmBuf)
        let sumSq = 0
        for (let i = 0; i < pcmBuf.length; i++) sumSq += pcmBuf[i] * pcmBuf[i]
        const rms = Math.sqrt(sumSq / pcmBuf.length)
        const now = Date.now()
        if (speakingRef.current || now - lastSpokeEndedAtRef.current < 500) {
          setMicLevel(0)
          if (sliceHasSpeech || now - sliceStartedAt > 2000) rotateSlice(false, true)
          return
        }
        setMicLevel(Math.min(100, Math.round(rms * 900)))
        if (rms > 0.0035) {
          lastVoiceAt = now
          sliceSpeechFrames += 1
          if (sliceSpeechFrames >= 2 && !sliceHasSpeech) {
            sliceHasSpeech = true
            setMicStage('speaking')
            setInterimText('检测到发言，正在收音...')
          }
        }
        if (sliceHasSpeech && (now - lastVoiceAt >= 1050 || now - sliceStartedAt >= 15000)) {
          rotateSlice(true, true)
        } else if (sliceSpeechFrames === 0 && now - sliceStartedAt >= 5000) {
          rotateSlice(false, true)
        }
      }, 100)
    } catch (e: any) {
      stopMicCapture(false)
      setErr(`开启麦克风失败：${e?.message || '请检查浏览器麦克风权限'}`)
    }
  }, [authenticatedFetch, stopMicCapture])

  const toggleMic = useCallback(async () => {
    if (listeningRef.current || listening) {
      stopMicCapture(true)
      return
    }
    if (!session?.id) {
      setErr('请先等待例会会话加载完成再开启全场听写')
      return
    }
    unlockAudioPlayback()
    setErr('')
    sessionIdRef.current = session.id
    listeningRef.current = true
    setListening(true)
    setMicStage('listening')

    // Primary: Browser real-time streaming SpeechRecognition (0.1s live word-by-word display!)
    const SpeechRec = typeof window !== 'undefined'
      ? ((window as any).SpeechRecognition || (window as any).webkitSpeechRecognition)
      : null

    if (!SpeechRec) {
      await startCloudMicFallback()
      return
    }

    setAsrModeLabel('实时流式听写（0延迟）')
    let netFailures = 0
    let lastNetFailAt = 0
    let switchedToCloud = false
    let interimFlushTimer: any = null
    let latestInterim = ''

    const flushUtterance = (chunkText: string, waitMs: number) => {
      const cleanChunk = chunkText.trim()
      if (!cleanChunk || isLikelySpeakerEcho(cleanChunk)) return
      setTranscript(prev => (prev ? `${prev}\n${cleanChunk}` : cleanChunk))
      setLiveDraft(prev => (prev ? `${prev} ${cleanChunk}` : cleanChunk))
      if (autoThinkRef.current) {
        pendingChunkRef.current = (pendingChunkRef.current + ' ' + cleanChunk).trim()
        if (autoThinkTimerRef.current) clearTimeout(autoThinkTimerRef.current)
        autoThinkTimerRef.current = setTimeout(() => {
          const payload = pendingChunkRef.current.trim()
          pendingChunkRef.current = ''
          if (payload.length >= 1 && !speakingRef.current && !isLikelySpeakerEcho(payload)) {
            liveThinkHandlerRef.current(payload, false)
          }
        }, waitMs)
      }
    }

    const rec = new SpeechRec()
    rec.lang = 'zh-CN'
    rec.continuous = true
    rec.interimResults = true

    rec.onresult = (ev: any) => {
      if (speakingRef.current || Date.now() - lastSpokeEndedAtRef.current < 650) {
        setInterimText('')
        latestInterim = ''
        return
      }
      netFailures = 0
      let finalChunk = ''
      let interimChunk = ''
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const res = ev.results[i]
        if (res.isFinal) finalChunk += res[0].transcript
        else interimChunk += res[0].transcript
      }
      if (interimFlushTimer) clearTimeout(interimFlushTimer)
      if (finalChunk.trim()) {
        latestInterim = ''
        setMicStage('listening')
        flushUtterance(finalChunk, 520)
      }
      latestInterim = interimChunk.trim()
      if (latestInterim && isLikelySpeakerEcho(latestInterim)) {
        latestInterim = ''
      }
      setInterimText(latestInterim)
      if (latestInterim) {
        setMicStage('speaking')
        setMicLevel(65)
        // Delay pending autoThink while user is actively mid-sentence
        if (autoThinkTimerRef.current && pendingChunkRef.current) {
          clearTimeout(autoThinkTimerRef.current)
          autoThinkTimerRef.current = setTimeout(() => {
            const payload = pendingChunkRef.current.trim()
            pendingChunkRef.current = ''
            if (payload.length >= 1 && !speakingRef.current && !isLikelySpeakerEcho(payload)) {
              liveThinkHandlerRef.current(payload, false)
            }
          }, 700)
        }
        // Safety flush if Chrome holds short word like "hello" in interim without finalizing
        interimFlushTimer = setTimeout(() => {
          if (latestInterim && listeningRef.current && !speakingRef.current) {
            const stuck = latestInterim
            latestInterim = ''
            setInterimText('')
            setMicStage('listening')
            setMicLevel(10)
            flushUtterance(stuck, 150)
          }
        }, 1300)
      } else {
        setMicLevel(10)
      }
    }

    rec.onerror = (ev: any) => {
      const code = String(ev?.error || '')
      if (code === 'no-speech' || code === 'aborted') return
      if (code === 'not-allowed' || code === 'service-not-allowed') {
        stopMicCapture(false)
        setErr('麦克风权限未开启，请在浏览器地址栏左侧锁图标允许麦克风权限。')
        return
      }
      if (code === 'network') {
        const now = Date.now()
        netFailures = (now - lastNetFailAt < 10000) ? netFailures + 1 : 1
        lastNetFailAt = now
        if (netFailures >= 2 && listeningRef.current && !switchedToCloud) {
          switchedToCloud = true
          try { rec.stop() } catch { /* noop */ }
          recognitionRef.current = null
          showToast('浏览器原生听写网络波动，已自动无缝切换至云端语音识别！')
          void startCloudMicFallback()
        }
      }
    }

    rec.onend = () => {
      if (interimFlushTimer) clearTimeout(interimFlushTimer)
      // Do NOT restart mic while DaFei is speaking; scheduleMicResume() restarts it 650ms after speech ends
      if (speakingRef.current) return
      if (listeningRef.current && !switchedToCloud && recognitionRef.current === rec) {
        setTimeout(() => {
          if (listeningRef.current && !speakingRef.current && !switchedToCloud && recognitionRef.current === rec) {
            try { rec.start() } catch { /* noop */ }
          }
        }, 180)
      }
    }

    try {
      rec.start()
      recognitionRef.current = rec
    } catch {
      await startCloudMicFallback()
    }
  }, [isLikelySpeakerEcho, listening, session?.id, showToast, startCloudMicFallback, stopMicCapture, unlockAudioPlayback])

  const handleAddAdhocItem = useCallback(async (entryId: string, suggested: SuggestedNewItem, utterance: string) => {
    if (!session) return
    setAddingItemId(entryId); setErr('')
    try {
      const r = await authenticatedFetch(getApiUrl(`/api/erp/coo/meeting-host/sessions/${session.id}/items`), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          title: suggested.title,
          owner: suggested.owner || '待指定',
          dept: suggested.dept || 'other',
          due_date: suggested.due_date || '',
          cheat_sheet: suggested.cheat_sheet || '',
          opening_question: suggested.opening_question || '',
          transcript: utterance,
          create_erp_task: true,
        }),
      })
      const d = await r.json().catch(() => ({ success: false, error: `HTTP ${r.status}` }))
      if (!d.success) { setErr(d.error || '新增议题失败'); return }
      const newItem: CheckItem = d.item
      setSession(prev => prev ? { ...prev, items: [...prev.items, newItem] } : prev)
      selectItem(newItem, true)
      showToast(`已新增到本次清单 #${newItem.index}` + (newItem.task_no ? `，并同步建立 ERP 任务 ${newItem.task_no}` : ''))
    } catch {
      setErr('新增突发议题网络失败')
    } finally {
      setAddingItemId('')
    }
  }, [authenticatedFetch, selectItem, session, showToast])

  const handleGenerate = useCallback(async () => {
    setGenerating(true); setErr('')
    try {
      const r = await authenticatedFetch(getApiUrl('/api/erp/coo/meeting-host/sessions/generate'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ create_feishu_doc: true }),
      })
      const d = await r.json().catch(() => ({ success: false, error: `HTTP ${r.status}` }))
      if (!d.success) { setErr(d.error || '生成失败'); return }
      setSession(d.session)
      const first = (d.session.items || [])[0]
      if (first) selectItem(first)
      showToast('已生成新一期例会主持清单与飞书文档')
      const rl = await authenticatedFetch(getApiUrl('/api/erp/coo/meeting-host/sessions'), { cache: 'no-store' })
      const dl = await rl.json().catch(() => ({}))
      if (dl.success) setSessions(dl.sessions || [])
    } catch {
      setErr('生成例会网络失败')
    } finally {
      setGenerating(false)
    }
  }, [authenticatedFetch, selectItem, showToast])

  const handleAskDaFei = useCallback(async (mode: 'evaluate' | 'open_item' = 'evaluate') => {
    if (!session || !activeItem) return
    setAsking(true); setErr('')
    try {
      const r = await authenticatedFetch(getApiUrl(`/api/erp/coo/meeting-host/sessions/${session.id}/ask`), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          item_id: activeItem.id,
          transcript: transcript.trim(),
          model,
          mode,
        }),
      })
      const d = await r.json().catch(() => ({ success: false, error: `HTTP ${r.status}` }))
      if (!d.success) { setErr(d.error || '大飞研判失败'); return }
      const updatedItem: CheckItem = d.item
      setSession(prev => prev ? {
        ...prev,
        items: prev.items.map(it => it.id === updatedItem.id ? { ...it, ...updatedItem } : it),
      } : prev)
      if (d.advice?.suggested_conclusion) setConclusion(d.advice.suggested_conclusion)
      if (d.advice?.suggested_owner) setNewOwner(d.advice.suggested_owner)
      if (d.advice?.suggested_due_date) setNewDueDate(d.advice.suggested_due_date)
      setMarkTaskDone(d.advice?.suggested_task_status === 'done')

      if (autoSpeak && d.advice?.host_speech) {
        void speakText(d.advice.host_speech)
      }
    } catch {
      setErr('调用大飞主持大脑失败')
    } finally {
      setAsking(false)
    }
  }, [activeItem, autoSpeak, authenticatedFetch, model, session, speakText, transcript])

  const handleConfirm = useCallback(async () => {
    if (!session || !activeItem) return
    if (!conclusion.trim()) {
      setErr('请先填写或确认本条落账结论')
      return
    }
    setConfirming(true); setErr('')
    try {
      const r = await authenticatedFetch(getApiUrl(`/api/erp/coo/meeting-host/sessions/${session.id}/confirm`), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          item_id: activeItem.id,
          conclusion: conclusion.trim(),
          new_owner: newOwner.trim(),
          new_due_date: newDueDate.trim(),
          mark_task_done: markTaskDone,
        }),
      })
      const d = await r.json().catch(() => ({ success: false, error: `HTTP ${r.status}` }))
      if (!d.success) { setErr(d.error || '落账失败'); return }
      const updatedItem: CheckItem = d.item
      setSession(prev => prev ? {
        ...prev,
        items: prev.items.map(it => it.id === updatedItem.id ? { ...it, ...updatedItem } : it),
      } : prev)
      showToast(`第 ${updatedItem.index} 项已确认落账 ✅（飞书文档 + ERP 同步完成）`)
      // In the room, a settled item hands straight over to the next one; the pause lets the toast be seen.
      if (roomModeRef.current) setTimeout(() => roomGoRef.current(1), 900)
    } catch {
      setErr('确认落账网络失败')
    } finally {
      setConfirming(false)
    }
  }, [activeItem, authenticatedFetch, conclusion, markTaskDone, newDueDate, newOwner, session, showToast])

  const jumpNextPending = useCallback(() => {
    if (!session) return
    const items = session.items || []
    const curIdx = items.findIndex(it => it.id === selectedId)
    const next = items.slice(curIdx + 1).find(it => it.status !== 'done') || items.find(it => it.status !== 'done')
    if (next) selectItem(next, true)
  }, [selectItem, selectedId, session])

  const readItem = useCallback((it: CheckItem | null) => {
    if (!it) return
    void speakText(it.opening_question || `${it.owner}，请同步一下${it.title}的进展和准确日期。`)
  }, [speakText])

  /** Room mode: move to the next unsettled item (or back one) and have 大飞 read it out. */
  const roomGo = useCallback((direction: 1 | -1) => {
    if (!session) return
    const items = session.items || []
    const cur = items.findIndex(it => it.id === selectedId)
    const target = direction === 1
      ? items.slice(cur + 1).find(it => it.status !== 'done') || null
      : cur > 0 ? items[cur - 1] : null
    if (!target) {
      showToast(direction === 1 ? '后面没有待定的议题了' : '已经是第一条')
      return
    }
    selectItem(target, true)
    readItem(target)
  }, [readItem, selectItem, selectedId, session, showToast])
  useEffect(() => { roomGoRef.current = roomGo }, [roomGo])

  /** Put the ruling at the front of the conclusion; whatever was typed after it (owner, file, date) stays. */
  const applyVerdict = useCallback((verdict: string) => {
    setConclusion(prev => {
      const rest = prev.replace(/^裁定：[^；\n]*；?\s*/, '').trim()
      return `裁定：${verdict}${rest ? `；${rest}` : ''}`
    })
  }, [])

  const toggleRoomMode = useCallback(() => {
    unlockAudioPlayback()
    const next = !roomModeRef.current
    setRoomMode(next)
    try { window.localStorage.setItem('soai-meeting-room-mode', next ? '1' : '0') } catch { /* noop */ }
    if (next) {
      // 大飞 reads and waits: it does not cut in on its own while people are deciding.
      setAutoThink(false)
      setAutoSpeak(true)
      setStageTab('check')
    }
  }, [unlockAudioPlayback])

  useEffect(() => {
    if (!roomMode) return
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null
      const typing = !!el && (['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName) || el.isContentEditable)
      // Ctrl+Enter settles the item even while the cursor is still in the conclusion box.
      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); void handleConfirm(); return }
      if (typing || e.ctrlKey || e.metaKey || e.altKey) return
      const verdict = ROOM_VERDICTS[Number(e.key) - 1]
      if (e.key === 'ArrowRight' || e.key === 'PageDown') { e.preventDefault(); roomGo(1) }
      else if (e.key === 'ArrowLeft' || e.key === 'PageUp') { e.preventDefault(); roomGo(-1) }
      else if (e.key === ' ') {
        e.preventDefault()
        // A focused button would also fire on Space; the key belongs to 大飞 here.
        if (el?.tagName === 'BUTTON') el.blur()
        if (speaking) stopSpeaking()
        else if (activeItem) readItem(activeItem)
        else roomGo(1)
      }
      else if (e.key === 'Escape') stopSpeaking()
      else if (verdict && activeItem) { e.preventDefault(); applyVerdict(verdict) }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [activeItem, applyVerdict, handleConfirm, readItem, roomGo, roomMode, speaking, stopSpeaking])

  const filteredItems = useMemo(() => {
    const items = session?.items || []
    if (filter === 'todo') return items.filter(it => it.status !== 'done')
    if (filter === 'done') return items.filter(it => it.status === 'done')
    return items
  }, [filter, session])

  const doneCount = useMemo(
    () => (session?.items || []).filter(it => it.status === 'done').length,
    [session],
  )
  const totalCount = (session?.items || []).length
  const liveFeed = session?.live_feed || []

  if (loading) {
    return (
      <div className="min-h-screen bg-slate-50 flex items-center justify-center">
        <div className="flex items-center gap-2 text-slate-600"><Loader2 className="h-5 w-5 animate-spin" />正在加载大飞周会主持台...</div>
      </div>
    )
  }

  if (denied) {
    return (
      <div className="min-h-screen bg-slate-50 flex items-center justify-center p-6">
        <div className="bg-white border rounded-xl p-6 max-w-md text-center space-y-3">
          <ShieldAlert className="h-10 w-10 text-amber-500 mx-auto" />
          <h2 className="text-lg font-semibold text-slate-900">仅管理员可见</h2>
          <p className="text-sm text-slate-500">{err}</p>
          <Link href="/erp"><Button variant="outline" size="sm">返回 ERP</Button></Link>
        </div>
      </div>
    )
  }

  return (
    <div className="min-h-screen bg-slate-50 py-5 px-4">
      <div className="max-w-7xl mx-auto space-y-4">
        {/* Top Bar */}
        <div className="bg-white border border-slate-200 rounded-xl p-4 shadow-sm space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />ERP</Button></Link>
              <div>
                <h1 className="text-xl font-bold text-slate-900 flex items-center gap-2">
                  <Bot className="h-6 w-6 text-indigo-600" />大飞周会主持台
                  <Badge variant="outline" className="text-xs font-normal border-indigo-200 text-indigo-700 bg-indigo-50">
                    自由汇报即时思考 · 突发立项 · 一键落账
                  </Badge>
                </h1>
                <p className="text-xs text-slate-500 mt-0.5">
                  全程由大飞主持：支持自由汇报停顿自动思考、突发新情况秒查 ERP 追问并建任务、按清单确认落账写回飞书文档打 ✅
                </p>
              </div>
            </div>

            {/* Right Controls: Model Switcher + Voice + Mic */}
            <div className="flex flex-wrap items-center gap-2">
              <div className="flex items-center bg-slate-100 rounded-lg p-1 gap-1 border border-slate-200">
                <span className="text-xs text-slate-500 px-1.5">大飞大脑:</span>
                {(['gemini', 'gemini_carbon', 'claude', 'deepseek'] as ModelKey[]).map(k => {
                  const info = status?.models?.[k]
                  const active = model === k
                  const shortLabel =
                    k === 'gemini' ? 'Gemini Neon'
                    : k === 'gemini_carbon' ? 'Gemini Carbon'
                    : k === 'claude' ? 'Claude'
                    : 'DeepSeek'
                  return (
                    <button
                      key={k}
                      onClick={() => setModel(k)}
                      title={info?.available ? `${info.label} (${info.model})` : `未配置 ${shortLabel} API Key`}
                      className={`px-2.5 py-1 rounded-md text-xs font-medium transition flex items-center gap-1.5 ${
                        active
                          ? 'bg-indigo-600 text-white shadow-sm'
                          : 'text-slate-700 hover:bg-white'
                      }`}
                    >
                      <span className={`h-1.5 w-1.5 rounded-full ${info?.available ? 'bg-emerald-400' : 'bg-amber-400'}`} />
                      {shortLabel}
                    </button>
                  )
                })}
              </div>

              <button
                type="button"
                onClick={() => { void toggleMic() }}
                className={`px-3 py-1.5 rounded-lg text-xs font-semibold border transition flex items-center gap-1.5 ${
                  listening
                    ? 'bg-red-600 text-white border-red-600 shadow-sm hover:bg-red-700'
                    : 'bg-white text-slate-800 border-slate-300 hover:bg-slate-50'
                }`}
                title={listening ? '当前麦克风正在实时收音，点击即可关闭收音' : '当前麦克风未开启，点击开始收音'}
              >
                {listening ? <Mic className="h-3.5 w-3.5 animate-pulse" /> : <MicOff className="h-3.5 w-3.5 text-slate-400" />}
                {listening ? '🔴 麦克风：正在收音（点此关闭）' : '⚪ 麦克风：已关闭（点此开始）'}
              </button>

              {listening && (
                <div
                  className="flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-emerald-50 border border-emerald-200 text-xs text-emerald-900"
                  title="实时麦克风收音电平"
                >
                  <div className="w-10 h-1.5 bg-emerald-200 rounded-full overflow-hidden">
                    <div
                      className="h-full bg-emerald-600 transition-all duration-75"
                      style={{ width: `${Math.max(8, micLevel)}%` }}
                    />
                  </div>
                  <span className="text-[11px] font-medium">
                    {micStage === 'speaking' ? '正在听...' : micStage === 'transcribing' ? '识别中...' : '待命'}
                  </span>
                </div>
              )}

              <button
                type="button"
                onClick={toggleRoomMode}
                className={`px-2.5 py-1.5 rounded-lg text-xs font-medium border transition flex items-center gap-1.5 ${
                  roomMode
                    ? 'bg-indigo-600 text-white border-indigo-600 hover:bg-indigo-700'
                    : 'bg-slate-100 text-slate-500 border-slate-300 hover:bg-slate-200'
                }`}
                title="会议室投屏电脑用：翻到哪条大飞就念哪条，落账后自动进下一条。→ 或翻页笔下一条，← 上一条，空格 朗读/停，1–5 选裁定，Ctrl+Enter 落账"
              >
                <Radio className="h-3.5 w-3.5" />
                会议室模式：{roomMode ? '已开启' : '已关闭'}
              </button>

              <button
                type="button"
                onClick={() => setAutoThink(v => !v)}
                className={`px-2.5 py-1.5 rounded-lg text-xs font-medium border transition flex items-center gap-1.5 ${
                  autoThink
                    ? 'bg-emerald-50 text-emerald-900 border-emerald-300 hover:bg-emerald-100'
                    : 'bg-slate-100 text-slate-500 border-slate-300 hover:bg-slate-200'
                }`}
                title="点击切换开关：开启后说完停顿半秒大飞自动接话；关闭后需手动点按钮才思考"
              >
                <span className={`h-2 w-2 rounded-full ${autoThink ? 'bg-emerald-500' : 'bg-slate-400'}`} />
                自动接话：{autoThink ? '已开启' : '已关闭'}
              </button>

              <button
                type="button"
                onClick={() => { unlockAudioPlayback(); setAutoSpeak(v => !v) }}
                className={`px-2.5 py-1.5 rounded-lg text-xs font-medium border transition flex items-center gap-1.5 ${
                  autoSpeak
                    ? 'bg-emerald-50 text-emerald-900 border-emerald-300 hover:bg-emerald-100'
                    : 'bg-slate-100 text-slate-500 border-slate-300 hover:bg-slate-200'
                }`}
                title="点击切换开关：开启时大飞会直接发出声音说话；关闭时只显示文字不发声"
              >
                {autoSpeak ? <Volume2 className="h-3.5 w-3.5 text-emerald-600" /> : <VolumeX className="h-3.5 w-3.5 text-slate-400" />}
                语音外放：{autoSpeak ? '已开启' : '已静音'}
              </button>

              <button
                type="button"
                onClick={() => setVoiceMode(m => (m === 'fast_local' ? 'cloud_hd' : 'fast_local'))}
                className={`px-2.5 py-1.5 rounded-lg text-xs font-medium border transition flex items-center gap-1 ${
                  voiceMode === 'fast_local'
                    ? 'border-amber-300 text-amber-900 bg-amber-50 hover:bg-amber-100'
                    : 'border-indigo-300 text-indigo-900 bg-indigo-50 hover:bg-indigo-100'
                }`}
                title="点击切换音色：本地大陆普通话（0毫秒延迟最快） vs 云端真人男声（约1秒合成）"
              >
                {voiceMode === 'fast_local' ? '⚡ 音色：本地普通话(最快)' : '🎙️ 音色：云端真人男声'}
              </button>

              {session && (
                <Button
                  variant="outline"
                  size="sm"
                  disabled={speaking}
                  onClick={() => {
                    void speakText(`各位好，我是张大飞。现场普通话收音和播报已就绪，本周例会共 ${(session.items || []).length} 项清单，随时可以开始。`)
                  }}
                  className="gap-1 text-emerald-700 border-emerald-200 hover:bg-emerald-50"
                  title="点击试听一句大飞的声音"
                >
                  🔊 试听声音
                </Button>
              )}

              {speaking && (
                <Button variant="destructive" size="sm" onClick={stopSpeaking} className="gap-1 animate-pulse">
                  <Square className="h-3.5 w-3.5 fill-current" />打断大飞
                </Button>
              )}
            </div>
          </div>

          {/* Session selector & doc link */}
          <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-100">
            <div className="flex flex-wrap items-center gap-2">
              <select
                value={session?.id || ''}
                onChange={e => loadSessionDetail(e.target.value)}
                className="text-sm border border-slate-300 rounded-md px-2.5 py-1.5 bg-white text-slate-800 max-w-md"
              >
                {sessions.map(s => (
                  <option key={s.id} value={s.id}>
                    {s.title}（{s.done_items}/{s.total_items}）
                  </option>
                ))}
              </select>
              <Button variant="outline" size="sm" onClick={handleGenerate} disabled={generating} className="gap-1">
                {generating ? <Loader2 className="h-4 w-4 animate-spin" /> : <Plus className="h-4 w-4" />}
                生成新一期例会
              </Button>
              {session?.doc_url && (
                <a href={session.doc_url} target="_blank" rel="noreferrer">
                  <Button variant="outline" size="sm" className="gap-1 text-blue-700 border-blue-200 hover:bg-blue-50">
                    <ExternalLink className="h-3.5 w-3.5" />打开飞书例会文档
                  </Button>
                </a>
              )}
              {session && (
                <Button
                  variant="outline"
                  size="sm"
                  onClick={handleCopyBridgeCode}
                  className="gap-1 text-indigo-700 border-indigo-200 hover:bg-indigo-50"
                  title="复制 12 小时有效的单场连接码，供 Chrome 飞书字幕插件或本机音频桥接工具使用"
                >
                  <Link2 className="h-3.5 w-3.5" />复制飞书字幕/音频连接码
                </Button>
              )}
            </div>

            <div className="flex items-center gap-3 text-xs text-slate-500">
              <span>听写：{asrModeLabel}</span>
              <span>·</span>
              <span>
                语音：{
                  voiceMode === 'fast_local'
                    ? '⚡ Windows/浏览器极速本地音（0延迟）'
                    : (ttsProviderLabel || (status?.tts?.doubao_available ? '豆包高清语音' : 'Gemini 高清真人音'))
                }
              </span>
              {session && (
                <Button variant="ghost" size="sm" onClick={() => loadSessionDetail(session.id)} className="h-7 px-2 gap-1">
                  <RefreshCw className="h-3.5 w-3.5" />刷新 ERP 状态
                </Button>
              )}
            </div>
          </div>

          {session?.theme && (
            <div className="bg-indigo-50/70 border border-indigo-100 rounded-lg px-3 py-2 text-sm text-indigo-950">
              <span className="font-semibold text-indigo-700 mr-2">本次例会主题：</span>{session.theme}
            </div>
          )}
        </div>

        {err && (
          <div className="bg-red-50 border border-red-200 text-red-700 px-4 py-2.5 rounded-lg text-sm flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0" />{err}
          </div>
        )}
        {toast && (
          <div className="bg-emerald-50 border border-emerald-200 text-emerald-800 px-4 py-2.5 rounded-lg text-sm flex items-center gap-2">
            <CheckCircle2 className="h-4 w-4 shrink-0" />{toast}
          </div>
        )}

        {/* Main 2-column stage */}
        {!session ? (
          <div className="bg-white border rounded-xl p-10 text-center space-y-3">
            <p className="text-slate-600">还没有例会主持清单，点击上方「生成新一期例会」从 ERP 自动拉取。</p>
            <Button onClick={handleGenerate} disabled={generating}>立即生成本周例会</Button>
          </div>
        ) : (
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
            {/* Left: Check List */}
            <div className="lg:col-span-5 bg-white border border-slate-200 rounded-xl p-4 shadow-sm flex flex-col max-h-[80vh]">
              <div className="flex items-center justify-between mb-3">
                <div>
                  <h2 className="font-semibold text-slate-900">核对清单（{doneCount} / {totalCount} 已落账）</h2>
                  <div className="w-44 h-1.5 bg-slate-100 rounded-full mt-1 overflow-hidden">
                    <div
                      className="h-full bg-emerald-500 transition-all"
                      style={{ width: `${totalCount ? Math.round((doneCount / totalCount) * 100) : 0}%` }}
                    />
                  </div>
                </div>
                <div className="flex gap-1">
                  {(['all', 'todo', 'done'] as const).map(f => (
                    <button
                      key={f}
                      onClick={() => setFilter(f)}
                      className={`px-2 py-1 rounded text-xs ${
                        filter === f ? 'bg-slate-900 text-white' : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                      }`}
                    >
                      {f === 'all' ? '全部' : f === 'todo' ? '待过' : '已落账'}
                    </button>
                  ))}
                </div>
              </div>

              <div className="space-y-2 overflow-y-auto pr-1 flex-1">
                {filteredItems.map(it => {
                  const isSel = it.id === selectedId
                  const isDone = it.status === 'done'
                  return (
                    <button
                      key={it.id}
                      onClick={() => selectItem(it, true)}
                      className={`w-full text-left p-3 rounded-lg border transition ${
                        isSel
                          ? 'border-indigo-500 bg-indigo-50/60 ring-1 ring-indigo-300'
                          : isDone
                            ? 'border-emerald-200 bg-emerald-50/30 hover:bg-emerald-50/60'
                            : 'border-slate-200 bg-white hover:bg-slate-50'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2 mb-1">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          <span className="text-xs font-bold text-slate-500">#{it.index}</span>
                          <Badge variant="outline" className="text-[10px] py-0 px-1.5">{it.group}</Badge>
                          {it.task_no && <code className="text-[11px] text-indigo-700 bg-indigo-50 px-1 rounded">{it.task_no}</code>}
                        </div>
                        {isDone ? (
                          <span className="text-xs text-emerald-700 font-medium flex items-center gap-0.5">
                            <CheckCircle2 className="h-3.5 w-3.5" />已落账
                          </span>
                        ) : it.status === 'skipped' ? (
                          <span className="text-xs text-purple-700 bg-purple-50 px-1.5 py-0.5 rounded font-medium">⏭️ 已暂跳</span>
                        ) : it.status === 'follow_up' ? (
                          <span className="text-xs text-amber-700 font-medium">追问中</span>
                        ) : (
                          <span className="text-xs text-slate-400">待核对</span>
                        )}
                      </div>
                      <div className="text-sm font-medium text-slate-900 leading-snug">{it.title}</div>
                      <div className="text-xs text-slate-500 mt-1 flex items-center justify-between">
                        <span>负责人：<b className="text-slate-700">{it.owner || '待指定'}</b></span>
                        {it.due_date && <span>节点：{it.due_date}</span>}
                      </div>
                      {isDone && it.conclusion && (
                        <div className="mt-1.5 text-xs text-emerald-800 bg-emerald-100/70 rounded px-2 py-1 line-clamp-2">
                          ✅ {it.conclusion}
                        </div>
                      )}
                    </button>
                  )
                })}
              </div>
            </div>

            {/* Right: Dual-Mode Stage (Live Free-Form Thinking + Structured Item Check) */}
            <div className="lg:col-span-7 space-y-4">
              {/* Stage Mode Switcher */}
              <div className="bg-white border border-slate-200 rounded-xl p-1.5 flex items-center gap-1.5 shadow-sm">
                <button
                  onClick={() => setStageTab('live')}
                  className={`flex-1 py-2 px-3 rounded-lg text-sm font-medium transition flex items-center justify-center gap-2 ${
                    stageTab === 'live'
                      ? 'bg-indigo-600 text-white shadow-sm'
                      : 'text-slate-600 hover:bg-slate-100'
                  }`}
                >
                  <Radio className={`h-4 w-4 ${listening && stageTab === 'live' ? 'animate-pulse' : ''}`} />
                  自由汇报 / 大飞即时思考（应对计划外新信息）
                  {liveFeed.length > 0 && (
                    <span className={`text-xs px-1.5 py-0.5 rounded-full ${stageTab === 'live' ? 'bg-indigo-500 text-white' : 'bg-slate-200 text-slate-700'}`}>
                      {liveFeed.length}
                    </span>
                  )}
                </button>
                <button
                  onClick={() => setStageTab('check')}
                  className={`flex-1 py-2 px-3 rounded-lg text-sm font-medium transition flex items-center justify-center gap-2 ${
                    stageTab === 'check'
                      ? 'bg-emerald-600 text-white shadow-sm'
                      : 'text-slate-600 hover:bg-slate-100'
                  }`}
                >
                  <CheckCircle2 className="h-4 w-4" />
                  逐条核对 & 确认落账（#{activeItem?.index ?? '-'}）
                </button>
              </div>

              {stageTab === 'live' ? (
                <div className="space-y-4">
                  {/* Live Reporting Capture + Quick Boss Interjection */}
                  <div className="bg-white border border-slate-200 rounded-xl p-4 shadow-sm space-y-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h3 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
                        ⚡ 自由汇报实时监听区
                        {listening && <Badge className="bg-red-500 text-white text-[10px] animate-pulse">正在全场收音</Badge>}
                        {liveThinking && <Badge className="bg-indigo-600 text-white text-[10px]">大飞思考中...</Badge>}
                      </h3>
                      <Button
                        size="sm"
                        onClick={() => handleLiveThink(liveDraft, false)}
                        disabled={liveThinking || !liveDraft.trim()}
                        className="bg-indigo-600 hover:bg-indigo-700 gap-1.5"
                      >
                        {liveThinking ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
                        大飞立刻思考（{model === 'claude' ? 'Claude' : model === 'gemini' ? 'Gemini' : 'DeepSeek'}）
                      </Button>
                    </div>

                    <textarea
                      value={liveDraft}
                      onChange={e => setLiveDraft(e.target.value)}
                      rows={3}
                      placeholder="大家自由汇报时，开启顶部「全场听写」会自动捕获并停顿 2.5 秒自动触发大飞思考；也可直接粘贴飞书实时字幕或输入刚冒出来的新情况..."
                      className="w-full rounded-lg border border-slate-300 p-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
                    />
                    {interimText && (
                      <div className="text-xs text-indigo-600 italic">实时识别中：{interimText}</div>
                    )}

                    {/* Ad-hoc Boss Question / Live ERP Fact-Check Bar */}
                    <div className="flex items-center gap-2 pt-1 border-t border-slate-100">
                      <input
                        type="text"
                        value={bossQuestion}
                        onChange={e => setBossQuestion(e.target.value)}
                        onKeyDown={e => { if (e.key === 'Enter' && bossQuestion.trim() && !liveThinking) void handleLiveThink(bossQuestion, true) }}
                        placeholder="现场向大飞插话核数（回车即问，如：大飞，刚才他说的 22kW 缺口和 ERP 对得上吗？）"
                        className="flex-1 rounded-lg border border-slate-300 px-3 py-1.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
                      />
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={liveThinking || !bossQuestion.trim()}
                        onClick={() => handleLiveThink(bossQuestion, true)}
                        className="gap-1 shrink-0"
                      >
                        <Send className="h-3.5 w-3.5" />问大飞
                      </Button>
                    </div>
                  </div>

                  {/* Live Thinking Feed */}
                  <div className="space-y-3 max-h-[54vh] overflow-y-auto pr-1">
                    {liveFeed.length === 0 ? (
                      <div className="bg-white border border-dashed border-slate-300 rounded-xl p-8 text-center text-sm text-slate-500 space-y-1">
                        <p>大飞正在待命——开启顶部「开启全场听写」或在上方输入同事刚汇报的新情况。</p>
                        <p className="text-xs text-slate-400">无论是跨条目汇报还是计划外突发新问题，大飞都会立刻对照 ERP 给出追问与立项建议。</p>
                      </div>
                    ) : (
                      liveFeed.map(entry => {
                        const th = entry.thought || ({} as LiveThought)
                        const isNew = th.kind === 'new_issue'
                        const isBoss = th.kind === 'boss_answer' || entry.is_boss_question
                        const matched = th.matched_item_id ? (session.items || []).find(i => i.id === th.matched_item_id) : null
                        return (
                          <div
                            key={entry.id}
                            className={`rounded-xl border p-4 shadow-sm space-y-2.5 ${
                              isNew
                                ? 'bg-orange-50/70 border-orange-300'
                                : isBoss
                                  ? 'bg-indigo-50/70 border-indigo-200'
                                  : 'bg-white border-slate-200'
                            }`}
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex items-center gap-2 flex-wrap">
                                <span className="text-xs font-mono text-slate-500">{entry.at}</span>
                                {isNew ? (
                                  <Badge className="bg-orange-600 text-white">🆕 突发新议题</Badge>
                                ) : isBoss ? (
                                  <Badge className="bg-indigo-600 text-white">💡 大飞现场答复</Badge>
                                ) : th.kind === 'match_existing' ? (
                                  <Badge className="bg-emerald-600 text-white">🔗 命中清单 {th.matched_item_label || ''}</Badge>
                                ) : (
                                  <Badge variant="outline">📝 会议记录</Badge>
                                )}
                                {th.urgency === 'high' && <Badge className="bg-red-600 text-white">紧急</Badge>}
                              </div>
                              <span className="text-[11px] font-mono text-slate-400">{entry.model_used}</span>
                            </div>

                            <div className="text-xs text-slate-500 bg-white/70 rounded px-2.5 py-1.5 border border-slate-100">
                              <span className="font-semibold text-slate-600">{entry.is_boss_question ? '现场提问：' : '听到汇报：'}</span>
                              {entry.utterance}
                            </div>

                            {th.summary && (
                              <div className="text-sm font-medium text-slate-900">📌 {th.summary}</div>
                            )}

                            {th.erp_fact_check && (
                              <div className="text-xs bg-amber-50 border border-amber-200 text-amber-950 rounded-lg px-3 py-2">
                                <span className="font-semibold text-amber-800 mr-1">ERP 实时核数：</span>{th.erp_fact_check}
                              </div>
                            )}

                            {th.host_speech && (
                              <div className="bg-white border border-indigo-100 rounded-lg p-3 flex items-start justify-between gap-3">
                                <div className="text-sm text-slate-900 leading-relaxed">
                                  <span className="font-semibold text-indigo-700 mr-1">大飞即时回应：</span>
                                  {th.host_speech}
                                </div>
                                <Button size="sm" variant="outline" onClick={() => speakText(th.host_speech!)} className="shrink-0 gap-1">
                                  <Volume2 className="h-3.5 w-3.5" />朗读
                                </Button>
                              </div>
                            )}

                            {(th.follow_up_questions || []).length > 0 && (
                              <div className="space-y-1">
                                {th.follow_up_questions!.map((q, qi) => (
                                  <button
                                    key={qi}
                                    onClick={() => speakText(q)}
                                    className="w-full text-left text-xs bg-white hover:bg-slate-50 border border-slate-200 rounded px-2.5 py-1.5 text-slate-800 flex items-center justify-between gap-2"
                                  >
                                    <span>追问 {qi + 1}：{q}</span>
                                    <Volume2 className="h-3.5 w-3.5 text-indigo-500 shrink-0" />
                                  </button>
                                ))}
                              </div>
                            )}

                            <div className="flex flex-wrap items-center gap-2 pt-1">
                              {matched && (
                                <Button
                                  size="sm"
                                  variant="outline"
                                  onClick={() => selectItem(matched, true, entry.utterance)}
                                  className="gap-1 text-emerald-700 border-emerald-300 hover:bg-emerald-50"
                                >
                                  ↪ 跳到第 {matched.index} 项核对落账
                                </Button>
                              )}
                              {isNew && th.suggested_new_item?.title && (
                                <Button
                                  size="sm"
                                  disabled={addingItemId === entry.id}
                                  onClick={() => handleAddAdhocItem(entry.id, th.suggested_new_item!, entry.utterance)}
                                  className="bg-orange-600 hover:bg-orange-700 gap-1"
                                >
                                  {addingItemId === entry.id ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Plus className="h-3.5 w-3.5" />}
                                  加入本次清单并建 ERP 任务：「{th.suggested_new_item.title}」
                                </Button>
                              )}
                            </div>
                          </div>
                        )
                      })
                    )}
                  </div>
                </div>
              ) : !activeItem ? (
                <div className="bg-white border rounded-xl p-8 text-center text-slate-500">请从左侧选择一条议题开始主持</div>
              ) : (
                <>
                  {/* Item Detail + Cheat Sheet */}
                  <div className="bg-white border border-slate-200 rounded-xl p-4 shadow-sm space-y-3">
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div>
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="text-xs font-bold text-indigo-700 bg-indigo-50 px-2 py-0.5 rounded">第 {activeItem.index} 项 · {activeItem.group}</span>
                          {activeItem.task_no && <code className="text-xs bg-slate-100 px-2 py-0.5 rounded text-slate-700">{activeItem.task_no}</code>}
                          <span className="text-xs text-slate-500">当前负责人：<b className="text-slate-900">{activeItem.erp_task?.owner || activeItem.owner || '待指定'}</b></span>
                          {activeItem.erp_task?.status && (
                            <Badge variant="outline" className="text-[11px]">ERP: {activeItem.erp_task.status}</Badge>
                          )}
                        </div>
                        <h3 className="text-lg font-bold text-slate-900 mt-1.5">{activeItem.title}</h3>
                      </div>

                      <div className="flex gap-2">
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => speakText(activeItem.opening_question || `${activeItem.owner}，请同步一下${activeItem.title}的进展和准确日期。`)}
                          className="gap-1.5 text-indigo-700 border-indigo-200 hover:bg-indigo-50"
                        >
                          <Volume2 className="h-4 w-4" />大飞点名开问
                        </Button>
                        <Button size="sm" variant="ghost" onClick={jumpNextPending} className="gap-1">
                          下一条<ChevronRight className="h-4 w-4" />
                        </Button>
                      </div>
                    </div>

                    <div className="bg-amber-50 border border-amber-200 rounded-lg p-3 text-xs text-amber-950 space-y-1">
                      <div className="font-semibold text-amber-800">📌 大飞底牌卡（现状事实与必问硬指标）</div>
                      <p className="leading-relaxed whitespace-pre-wrap">{activeItem.cheat_sheet}</p>
                    </div>
                  </div>

                  {/* Item Transcript + Ask DaFei */}
                  <div className="bg-white border border-slate-200 rounded-xl p-4 shadow-sm space-y-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h4 className="text-sm font-semibold text-slate-900">🎙 本条汇报记录 / 字幕</h4>
                      <Button
                        size="sm"
                        onClick={() => handleAskDaFei('evaluate')}
                        disabled={asking}
                        className="gap-1.5 bg-indigo-600 hover:bg-indigo-700"
                      >
                        {asking ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
                        大飞研判 & 生成追问（{model === 'claude' ? 'Claude' : model === 'gemini' ? 'Gemini' : 'DeepSeek'}）
                      </Button>
                    </div>

                    <textarea
                      value={transcript}
                      onChange={e => setTranscript(e.target.value)}
                      rows={4}
                      placeholder="开启顶部「开启全场听写」会自动写入，或直接粘贴飞书会议字幕 / 输入同事刚说的话..."
                      className="w-full rounded-lg border border-slate-300 p-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
                    />
                    {interimText && (
                      <div className="text-xs text-slate-500 italic">实时识别中：{interimText}</div>
                    )}

                    {/* DaFei Advice Panel */}
                    {activeItem.ai_advice && (
                      <div className="border border-indigo-200 bg-indigo-50/50 rounded-xl p-3.5 space-y-2.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2">
                            {activeItem.ai_advice.verdict === 'pass' ? (
                              <Badge className="bg-emerald-600 text-white">✅ 可过关落账</Badge>
                            ) : activeItem.ai_advice.verdict === 'escalate' ? (
                              <Badge className="bg-red-600 text-white">🚨 需老板现场拍板</Badge>
                            ) : (
                              <Badge className="bg-amber-500 text-white">⚠️ 未给准信 · 建议追问</Badge>
                            )}
                            <span className="text-xs font-medium text-slate-700">{activeItem.ai_advice.verdict_reason}</span>
                          </div>
                          {activeItem.ai_advice.model_used && (
                            <span className="text-[11px] text-slate-500 font-mono">{activeItem.ai_advice.model_used}</span>
                          )}
                        </div>

                        {activeItem.ai_advice.host_speech && (
                          <div className="bg-white border border-indigo-100 rounded-lg p-3 flex items-start justify-between gap-3">
                            <div className="text-sm text-slate-900 leading-relaxed">
                              <span className="font-semibold text-indigo-700 mr-1.5">大飞主持词：</span>
                              {activeItem.ai_advice.host_speech}
                            </div>
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() => speakText(activeItem.ai_advice!.host_speech)}
                              className="shrink-0 gap-1"
                            >
                              <Volume2 className="h-3.5 w-3.5" />朗读
                            </Button>
                          </div>
                        )}

                        {(activeItem.ai_advice.follow_up_questions || []).length > 0 && (
                          <div className="space-y-1">
                            <div className="text-xs font-semibold text-indigo-900">建议追问话术（点击可朗读）：</div>
                            {activeItem.ai_advice.follow_up_questions.map((q, idx) => (
                              <button
                                key={idx}
                                onClick={() => speakText(q)}
                                className="w-full text-left text-xs bg-white/80 hover:bg-white border border-indigo-100 rounded px-2.5 py-1.5 text-slate-800 flex items-center justify-between gap-2"
                              >
                                <span>{idx + 1}. {q}</span>
                                <Volume2 className="h-3.5 w-3.5 text-indigo-500 shrink-0" />
                              </button>
                            ))}
                          </div>
                        )}
                      </div>
                    )}
                  </div>

                  {/* Confirm & Writeback Panel */}
                  <div className="bg-white border border-emerald-200 rounded-xl p-4 shadow-sm space-y-3">
                    <div className="flex items-center justify-between">
                      <h4 className="text-sm font-semibold text-emerald-900 flex items-center gap-1.5">
                        <CheckCircle2 className="h-4 w-4 text-emerald-600" />确认落账（写回飞书例会文档打 ✅ + 同步 ERP）
                      </h4>
                      {activeItem.confirmed_at && (
                        <span className="text-xs text-emerald-700">
                          已落账（{activeItem.confirmed_by}）
                        </span>
                      )}
                    </div>

                    {roomMode && (
                      <div className="space-y-2">
                        <div className="flex flex-wrap items-center gap-2">
                          {ROOM_VERDICTS.map((verdict, i) => (
                            <button
                              key={verdict}
                              type="button"
                              onClick={() => applyVerdict(verdict)}
                              className={`px-3 py-1.5 rounded-lg text-sm font-medium border transition ${
                                conclusion.startsWith(`裁定：${verdict}`)
                                  ? 'bg-emerald-600 text-white border-emerald-600'
                                  : 'bg-white text-slate-800 border-slate-300 hover:bg-emerald-50'
                              }`}
                            >
                              <span className="text-xs opacity-70 mr-1">{i + 1}</span>{verdict}
                            </button>
                          ))}
                        </div>
                        <p className="text-xs text-slate-500">
                          第 {activeItem.index} / {totalCount} 条，已定 {doneCount} 条 · → 或翻页笔：下一条并朗读 · ←：上一条 · 空格：朗读 / 停 · 1–5：裁定 · Ctrl+Enter：落账并进下一条
                        </p>
                      </div>
                    )}

                    <textarea
                      value={conclusion}
                      onChange={e => setConclusion(e.target.value)}
                      rows={2}
                      placeholder="填写本条会议最终结论（明确负责人、准确日期、数量/单号或验证标准）..."
                      className="w-full rounded-lg border border-slate-300 p-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-emerald-500"
                    />

                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                      <div>
                        <label className="text-xs text-slate-500 block mb-1">改派负责人（可选）</label>
                        <input
                          type="text"
                          value={newOwner}
                          onChange={e => setNewOwner(e.target.value)}
                          placeholder={activeItem.owner || '如：张三'}
                          className="w-full rounded-md border border-slate-300 px-2.5 py-1.5 text-sm"
                        />
                      </div>
                      <div>
                        <label className="text-xs text-slate-500 block mb-1">新截止日（可选）</label>
                        <input
                          type="date"
                          value={newDueDate}
                          onChange={e => setNewDueDate(e.target.value)}
                          className="w-full rounded-md border border-slate-300 px-2.5 py-1.5 text-sm"
                        />
                      </div>
                      <div className="flex items-end pb-1.5">
                        <label className="flex items-center gap-2 text-xs text-slate-700 cursor-pointer">
                          <input
                            type="checkbox"
                            checked={markTaskDone}
                            onChange={e => setMarkTaskDone(e.target.checked)}
                            className="rounded border-slate-300"
                          />
                          同步在 ERP 关闭此任务（done）
                        </label>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                      <div className="flex flex-wrap items-center gap-2 text-xs">
                        {activeItem.doc_sync && (
                          <Badge variant="outline" className={activeItem.doc_sync.ok ? 'border-emerald-300 text-emerald-700 bg-emerald-50' : 'border-amber-300 text-amber-700'}>
                            飞书文档：{activeItem.doc_sync.ok ? '已写 ✅' : (activeItem.doc_sync.reason || '未写入')}
                          </Badge>
                        )}
                        {activeItem.erp_sync && (
                          <Badge variant="outline" className={activeItem.erp_sync.ok ? 'border-emerald-300 text-emerald-700 bg-emerald-50' : 'border-amber-300 text-amber-700'}>
                            ERP：{activeItem.erp_sync.ok ? (activeItem.erp_sync.changes?.join('、') || '已同步') : (activeItem.erp_sync.reason || '未同步')}
                          </Badge>
                        )}
                      </div>

                      <Button
                        onClick={handleConfirm}
                        disabled={confirming || !conclusion.trim()}
                        className="bg-emerald-600 hover:bg-emerald-700 gap-1.5"
                      >
                        {confirming ? <Loader2 className="h-4 w-4 animate-spin" /> : <CheckCircle2 className="h-4 w-4" />}
                        确认落账（写飞书 + 更 ERP）
                      </Button>
                    </div>
                  </div>
                </>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
