import { PROACTIVE_JOB } from './quiet-hours.mjs'

/** Personal email is available only when its verified owner asks directly: in an ERP session,
 * or their Feishu/WeCom conversation, where the answer stays in the original conversation.
 * Jobs SOAI starts by itself, colleague continuations and the sandbox never reach anyone's mailbox. */
export function mailPrivate(config,job) {
  if (config.sandbox || job.item_id || /^(erp-task:|task-private-reply:|task-reply:)/.test(job.event_id)) return false
  if (job.source==='erp') return true
  if (!['feishu','wecom'].includes(job.source)) return false
  const context=job.context_json?JSON.parse(job.context_json):{}
  return context.chat_type==='p2p' || (context.chat_type==='group' && !PROACTIVE_JOB.test(job.event_id))
}
