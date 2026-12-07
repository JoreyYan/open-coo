/** Read-only operational snapshot for the SOAI Ops Panel (no private message bodies or secrets). */
import { readFileSync } from 'node:fs'
import { receiptDiagnostics } from './effect-reconcile.mjs'
import { laneOf } from './store.mjs'

function pkgVersion(rel) {
  try { return JSON.parse(readFileSync(new URL(rel, import.meta.url), 'utf8')).version ?? null }
  catch { return null }
}

const VERSIONS = {
  node: process.version,
  dsh_agent: pkgVersion('../node_modules/@deepseek-ai/dsh-agent/package.json'),
  cordis: pkgVersion('../node_modules/@deepseek-ai/cordis/package.json'),
}

/** Build a sanitized, Superagent-style attention + live-lane snapshot for administrators. */
export function buildOpsSnapshot({
  store,
  taskWork,
  mailLedger,
  config,
  laneSlots,
  laneRunning,
  reviewing,
  modelQuota,
  startedAt,
  now = Date.now(),
}) {
  const pendingRows = store.db.prepare("SELECT id,user_id,source,event_id,item_id,run_at,attempts FROM jobs WHERE state='pending'").all()
  const runningRows = store.db.prepare("SELECT id,user_id,source,event_id,item_id,run_at,lease_until,attempts FROM jobs WHERE state='running'").all()
  const failedRows = store.db.prepare("SELECT id,user_id,source,event_id,item_id,error,attempts,run_at FROM jobs WHERE state='failed' ORDER BY rowid DESC LIMIT 20").all()

  const queued = { chat: 0, mail: 0, background: 0, review: 0 }
  for (const row of pendingRows) {
    const lane = laneOf(row)
    queued[lane] = (queued[lane] ?? 0) + 1
  }

  const allTasks = taskWork ? taskWork.all().filter(w => w.snapshot?.status === 'open') : []
  const blockedTasks = allTasks.filter(w => w.state === 'blocked').slice(0, 30).map(w => ({
    task_no: w.task_no,
    title: String(w.snapshot?.title ?? '').slice(0, 120),
    owner: w.snapshot?.owner ?? '',
    next_step: String(w.next_step ?? '').slice(0, 200),
    blocked_rounds: w.blocked_rounds ?? 0,
    continuation_failures: w.continuation_failures ?? 0,
  }))
  const waitingTasks = allTasks.filter(w => w.state === 'waiting').slice(0, 30).map(w => ({
    task_no: w.task_no,
    title: String(w.snapshot?.title ?? '').slice(0, 120),
    owner: w.snapshot?.owner ?? '',
    waiting_on: String(w.waiting_on ?? '').slice(0, 160),
    next_run: w.next_run ?? null,
  }))

  let openMailWork = []
  try {
    if (mailLedger) {
      openMailWork = store.db.prepare(
        "SELECT event_id,state,subject,summary,business_refs,updated_at FROM mail_work WHERE state IN ('received','action','waiting','failed') ORDER BY updated_at DESC LIMIT 30"
      ).all().map(r => ({
        event_id: r.event_id,
        state: r.state,
        subject: String(r.subject ?? '').slice(0, 140),
        summary: String(r.summary ?? '').slice(0, 220),
        business_refs: r.business_refs ? JSON.parse(r.business_refs) : [],
        updated_at: r.updated_at,
      }))
    }
  } catch { /* mail_work table may not exist in minimal unit tests */ }

  let mailScan = null
  try { mailScan = JSON.parse(store.state('business-mail-scan-status') ?? 'null') } catch {}

  const pendingEffects = receiptDiagnostics(store, now)
  return {
    ok: true,
    generated_at: now,
    runtime: {
      ...VERSIONS,
      uptime_sec: Math.max(0, Math.floor((now - startedAt) / 1000)),
      model: config.model,
      fast_model: config.fastModel ?? config.model,
      llm_url: config.llmUrl,
      reasoning_effort: config.reasoningEffort ?? 'off',
      mail_reasoning_effort: config.businessMailReasoningEffort ?? config.reasoningEffort ?? 'off',
      subagents_enabled: Boolean(config.subagents),
      python_exec_enabled: config.pythonExec !== false,
    },
    lanes: {
      chat: { active: laneRunning.chat.size, slots: laneSlots.chat, queued: queued.chat },
      mail: { active: laneRunning.mail.size, slots: laneSlots.mail, queued: queued.mail },
      background: { active: laneRunning.background.size, slots: laneSlots.background, queued: queued.background },
      review: { active: reviewing ? 1 : 0, slots: config.cooReview ? 1 : 0, queued: queued.review },
    },
    // Last 24 hours: how long due work waited before its first start, per lane.
    start_waits: store.startWaits(now - 86400000),
    review_mode: !config.cooReview ? 'off' : config.cooReviewObserve ? 'observe' : 'auto',
    running_jobs: runningRows.map(r => ({
      id: r.id,
      lane: laneOf(r),
      source: r.source,
      event_id: String(r.event_id).slice(0, 80),
      attempts: r.attempts,
      lease_remaining_ms: Math.max(0, (r.lease_until ?? now) - now),
    })),
    attention: {
      pending_effects: pendingEffects,
      blocked_tasks: blockedTasks,
      waiting_tasks: waitingTasks,
      open_mail_work: openMailWork,
      recent_failed_jobs: failedRows.map(r => ({
        id: r.id,
        lane: laneOf(r),
        source: r.source,
        event_id: String(r.event_id).slice(0, 80),
        attempts: r.attempts,
        error: String(r.error ?? '').slice(0, 240),
        run_at: r.run_at,
      })),
    },
    health: {
      quota_paused: Boolean(modelQuota?.paused?.()),
      business_mail_scan: mailScan,
      open_tasks_total: allTasks.length,
    },
  }
}
