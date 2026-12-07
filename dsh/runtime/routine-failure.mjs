/** Repeated periodic failures share a notice until a later run of that action succeeds. */
import {directoryFailureNoticeKey} from './directory-outage.mjs'
import {quotaFailureNoticeKey} from './model-quota.mjs'

const periodic=job=>job.event_id.startsWith('routine:')||job.event_id.startsWith('coo-review:')

export function routineAction(job) {
  try {
    const action=JSON.parse(job.prompt)?.action
    return typeof action==='string' && action.length ? action : null
  } catch (error) {
    if (error instanceof SyntaxError) return null
    throw error
  }
}

export function routineFailureNoticeKey(store,job,recipient,fallback) {
  if (!periodic(job)) return fallback
  const action=routineAction(job)
  if (!action) return fallback
  const success=store.db.prepare(`SELECT rowid FROM jobs WHERE source='system' AND state='done'
    AND (event_id LIKE 'routine:%' OR event_id LIKE 'coo-review:%')
    AND json_valid(prompt) AND json_extract(prompt,'$.action')=? ORDER BY rowid DESC LIMIT 1`).get(action)?.rowid??0
  const current=store.db.prepare('SELECT rowid FROM jobs WHERE id=?').get(job.id).rowid
  if (current<success) return null
  const first=store.db.prepare(`SELECT * FROM jobs WHERE source='system' AND state='failed' AND error=?
    AND (event_id LIKE 'routine:%' OR event_id LIKE 'coo-review:%')
    AND json_valid(prompt) AND json_extract(prompt,'$.action')=? AND rowid>?
    ORDER BY rowid LIMIT 1`).get(job.error,action,success)
  if (!first) return fallback
  const prefix='routine-failed:'+first.id+':'+recipient
  return quotaFailureNoticeKey(store,first,directoryFailureNoticeKey(store,first,prefix,first.error),first.error)
}

/** Keep sent audit receipts; discard pending duplicate warnings and warnings superseded by success. */
export function coalesceRoutineFailures(store,jobs,people) {
  for (const job of jobs) for (const person of people) {
    if (!periodic(job)) continue
    const prefix='routine-failed:'+job.id+':'+person.id
    const keep=routineFailureNoticeKey(store,job,person.id,prefix)
    store.db.prepare(`UPDATE deliveries SET state='cancelled',error='周期故障提醒已合并或后续执行已恢复'
      WHERE state='pending' AND user_id=? AND (job_id=? OR substr(job_id,1,?)=?)
      AND (? IS NULL OR job_id<>?)`).run(person.id,prefix,prefix.length+1,prefix+':',keep,keep)
  }
}
