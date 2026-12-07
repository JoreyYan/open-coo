/** Quiet hours for proactive Feishu messages (China time, UTC+8, no daylight saving).
 * During the window SOAI still answers anyone who just wrote to it, but everything it starts itself —
 * task continuations, follow-ups, COO nudges and digests, inquiries to colleagues, notices — stays queued
 * and goes out on the first delivery pass after the window ends. Nothing is dropped. */

const CHINA_OFFSET_MS = 8 * 3600 * 1000
const DAY_MS = 24 * 3600 * 1000
// Jobs SOAI starts by itself. Jobs created from an inbound human message have no such prefix.
export const PROACTIVE_JOB =/^(erp-task:|task-private-reply:|followup:|routine:|coo-review:|mail-review-next:|meeting:|topic:)/

export function parseQuietHours(spec) {
  const m = /^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$/.exec(String(spec ?? ''))
  if (!m) throw new Error('quietHours looks like 21:00-08:30')
  const start = Number(m[1]) * 60 + Number(m[2]), end = Number(m[3]) * 60 + Number(m[4])
  if (start === end) throw new Error('quietHours start and end must differ')
  return { start, end }
}

/** When the current quiet window ends (epoch ms), or null outside the window. */
export function quietUntil(now, spec) {
  const { start, end } = parseQuietHours(spec)
  const local = now + CHINA_OFFSET_MS
  const minute = Math.floor((local % DAY_MS) / 60000)
  const inside = start < end ? minute >= start && minute < end : minute >= start || minute < end
  if (!inside) return null
  const dayStart = local - (local % DAY_MS)
  let endLocal = dayStart + end * 60000
  if (endLocal <= local) endLocal += DAY_MS
  return endLocal - CHINA_OFFSET_MS
}

/** A delivery answers a live human message when it belongs to (or reports the failure of) a job that
 * came from someone writing to SOAI. Notification keys (coo:, coo-digest:, business:, item-followup:, …)
 * have no such job and count as proactive. */
export function isLiveReply(job) {
  if (!job || job.source === 'system' || job.item_id) return false
  return !PROACTIVE_JOB.test(String(job.event_id ?? ''))
}

export function holdDelivery(job, now, spec) {
  return Boolean(spec) && quietUntil(now, spec) !== null && !isLiveReply(job)
}
