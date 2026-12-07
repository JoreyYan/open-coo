/** Runtime schemas and autonomous revision job builder for COO's ERP sandbox evolver. */
import { createHash } from 'node:crypto'
import { REVIEW_USER } from './store.mjs'

export function enqueueErpReviseJob(store, input, now = Date.now()) {
  const hash = createHash('sha256').update(`${input.upgrade_id}:${input.event_id}`).digest('hex').slice(0, 14)
  const eventId = `coo-review:erp:${input.upgrade_id}:${hash}`
  const userId = `${REVIEW_USER}:erp:${input.upgrade_id}:${hash}`
  const payload = JSON.stringify({
    action: 'erp-upgrade-revise',
    ...input,
  })
  return store.accept(userId, 'system', eventId, payload, now)
}

export function erpReviseRunPrompt(input) {
  return [
    `【ERP 自主升级返工修订 · ${input.upgrade_id}（PR #${input.pr_number}）】`,
    `同事「${input.speaker_name}」在飞书主群对你的升级确认帖提出了修改意见：`,
    JSON.stringify({
      upgrade_id: input.upgrade_id,
      title: input.title,
      original_reason: input.reason,
      previous_files: input.files,
      colleague_feedback: input.feedback,
    }, null, 2),
    '',
    '请立即执行：',
    '1. 先用 `inspect_erp_code` 读取相关文件的最新源码；',
    `2. 按同事意见重新组织完整修改，调用 \`propose_erp_upgrade\` 并传入原 \`upgrade_id="${input.upgrade_id}"\` 更新分支与 PR，系统会自动在飞书主群发出新版升级公示帖（5 分钟无异议自动合并上线）。`,
  ].join('\n')
}
