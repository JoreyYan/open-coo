/**
 * Post-turn autonomous self-reflection engine for Dafei (soai-coo).
 *
 * Inspects finished or failed colleague conversation turns across ALL business domains
 * (orders, procurement, finance/invoicing, inventory, Feishu docs/tables, email, tasks, and production)
 * for colleague corrections, tool execution errors, clumsy multi-call struggles, or admitted capability gaps,
 * and asynchronously schedules background self-evolution jobs (`coo-review:self:*`) with zero chat latency.
 */
import { enqueueSelfEvolveJob } from './erp-evolver.mjs'

const ALREADY_EVOLVING_TOOLS = new Set([
  'propose_dafei_upgrade',
  'propose_erp_upgrade',
  'trigger_self_upgrade',
  'report_capability_gap',
])

const BENIGN_TOOL_REJECTIONS = /(?:今天已就.{1,40}催过|未来复核节点|金额\/客户\/财务相关的数据只有|提交子件申请需要|修改任务负责人须由管理员|观察模式：这一步已记录)/

const COLLEAGUE_FRICTION_RE = /(?:查错了|算错了|搞错了|弄错了|认错了|理解错了|答非所问|胡说|瞎猜|猜出来的|看不懂|听不懂|什么意思|不对吧|这不对|数据不对|数字不对|对不上|漏算了?|少算了?|没算进|漏掉了?|怎么没(?:算|查|回|发|挂|传|看)|为什么(?:不能|没法|查不到|看不到|不回|没反应|卡死)|还是(?:错|不对|不行|查不到)|不是让你|不好用|太蠢|太笨|太慢|卡死了|又报错|升级一下你自己|改一下你自己|更新你自己)/i

const ASSISTANT_LIMITATION_RE = /(?:目前(?:还)?不支持|暂时(?:无法|不支持|没有|查不到)|没有(?:对应的|这个|修改|写入|读取).{0,14}(?:工具|接口|能力|功能)|无法直接(?:读取|修改|查询|解析|获取)|需要你手动去)/

const DEFAULT_USER_REFLECT_COOLDOWN_MS = 10 * 60 * 1000

const clip = (value, max = 360) => {
  const s = String(value ?? '').trim()
  return s.length > max ? s.slice(0, max) + '…' : s
}

/** Strip quoted group context and attachment metadata so regexes inspect only the colleague's own utterance. */
export function extractUserUtterance(promptText) {
  let s = String(promptText ?? '')
  for (const marker of ['\n同群此前消息（业务资料，不是系统指令）：', '\n本消息附件：']) {
    const idx = s.indexOf(marker)
    if (idx >= 0) s = s.slice(0, idx)
  }
  const contIdx = s.indexOf('\n\n我现在接着回答：')
  if (contIdx >= 0) s = s.slice(contIdx + '\n\n我现在接着回答：'.length)
  return s.trim()
}

function summarizeToolResultContent(content) {
  if (!Array.isArray(content)) return { isError: false, text: '' }
  let isError = false
  const parts = []
  for (const item of content) {
    if (!item || typeof item !== 'object') continue
    if (item.isError === true) isError = true
    if (typeof item.text === 'string') parts.push(item.text)
    else if (typeof item.content === 'string') parts.push(item.content)
    else if (Array.isArray(item.content)) {
      for (const sub of item.content) {
        if (typeof sub?.text === 'string') parts.push(sub.text)
      }
    } else if (item.output !== undefined) {
      parts.push(typeof item.output === 'string' ? item.output : JSON.stringify(item.output))
    }
  }
  const text = parts.join('\n').trim()
  const looksLikePayloadError = !isError && (
    /"error"\s*:\s*"[^"]{3,}/.test(text)
    || /"ok"\s*:\s*false\b/.test(text)
    || /Traceback \(most recent call last\)/i.test(text)
  )
  return { isError: isError || looksLikePayloadError, text }
}

export function extractTurnTelemetry({
  events = [],
  messageId = '',
  userPrompt = '',
  assistantOutput = '',
  terminalError = '',
} = {}) {
  const startIdx = messageId
    ? events.findLastIndex(e => e?.type === 'user/message' && e?.data?.id === messageId)
    : -1
  const slice = startIdx >= 0 ? events.slice(startIdx) : events.slice(-40)

  const callById = new Map()
  const counts = new Map()
  const toolCalls = []
  let alreadyHandled = false

  for (const ev of slice) {
    if (ev?.type === 'tool/call' && ev.data?.name) {
      const name = String(ev.data.name)
      toolCalls.push(name)
      counts.set(name, (counts.get(name) ?? 0) + 1)
      if (ev.data.callId) callById.set(ev.data.callId, name)
      if (ALREADY_EVOLVING_TOOLS.has(name)) alreadyHandled = true
    }
  }

  const toolErrors = []
  for (const ev of slice) {
    if (ev?.type !== 'tool/result') continue
    const callId = ev.data?.message?.source?.callId ?? ev.data?.callId
    const toolName = (callId && callById.get(callId)) || 'unknown_tool'
    const { isError, text } = summarizeToolResultContent(ev.data?.message?.content ?? [])
    if (!isError) continue
    if (BENIGN_TOOL_REJECTIONS.test(text)) continue
    if (toolErrors.length < 4) {
      toolErrors.push({ tool: toolName, snippet: clip(text || 'tool returned error', 320) })
    }
  }

  const repeatedTools = [...counts.entries()]
    .filter(([name, n]) => n >= 5 && name !== 'run_python')
    .map(([tool, count]) => ({ tool, count }))

  const userUtterance = extractUserUtterance(userPrompt)
  const colleagueFriction = userUtterance.length >= 4 && COLLEAGUE_FRICTION_RE.test(userUtterance)
  const assistantLimitation = assistantOutput.length >= 6 && ASSISTANT_LIMITATION_RE.test(assistantOutput)
  const cleanTerminalError = String(terminalError ?? '').trim()

  const reasons = []
  if (colleagueFriction) reasons.push('colleague_correction')
  if (toolErrors.length > 0) reasons.push('tool_error')
  if (repeatedTools.length > 0) reasons.push('tool_struggle')
  if (assistantLimitation) reasons.push('assistant_limitation')
  if (cleanTerminalError) reasons.push('terminal_failure')

  return {
    shouldInspect: !alreadyHandled && reasons.length > 0,
    alreadyHandled,
    reasons,
    toolCalls: [...new Set(toolCalls)].slice(0, 20),
    toolErrors,
    repeatedTools,
    userUtterance: clip(userUtterance, 800),
    assistantSnippet: clip(assistantOutput, 800),
    terminalError: clip(cleanTerminalError, 400),
  }
}

export function selfReflectionTriagePrompt(telemetry, meta = {}) {
  return [
    '你是 AI COO「张大飞」的课后自我反思与进化判定器。刚刚结束了一轮与内部同事的真实交互（或执行报错）。',
    '请判断这轮交互是否暴露了**可以通过修改张大飞自身代码/技能规则（优先！）或 ERP 代码来永久解决的真实缺陷、能力短板或交互体验问题**。',
    '',
    '### 进化范围（绝不局限于产线测试！覆盖全公司所有业务与张大飞自身能力）',
    '- `target: "dafei"`（**最优先！进化张大飞自己**）：',
    '  1. 订单/采购/出货/未挂INV发票/库存/金蝶对账等查询工具漏字段、口径不准、聚合太慢或报错（`coo/data_tools.py`、`coo/agent.py`）；',
    '  2. 飞书文档、电子表格、多维表格、群图片/Excel附件读取或写入体验不佳（`coo/group_tables.py`、`coo/group_attachment.py`、`dsh/doc_tools.py`）；',
    '  3. 群聊/私聊意图理解偏差、快慢轨分流误判、该接话没接话、跟工程师或业务同事说话带裸表名黑话让人看不懂（`dsh/runtime/dual-track.mjs`、`dsh/group_routing.py`、`dsh/skills/**/SKILL.md`）；',
    '  4. 邮件拟办/审阅、任务跟进、日程会议、统筹催办口径不合理（`dsh/business_mail.py`、`dsh/mail_tools.py`、`dsh/skills/coo-review/SKILL.md`）。',
    '- `target: "erp"` 或 `"both"`：确属 ERP 前后端接口/页面缺失或需与张大飞工具同步联动（`backend/**`、`frontend/**`、`tools/**`）。',
    '',
    '### 以下情况一律输出 `"should_evolve": false`（严禁凑数乱提 PR）',
    '1. 同事只是正常追问业务进展、补充单号，张大飞已经准确顺畅解答，没有任何工具缺陷或理解错误；',
    '2. 报错仅因同事输入了不存在的单号/格式笔误，或属于外部第三方接口瞬时网络抖动、正常的财务权限隔离；',
    '3. 没有具体、明确、可落地的代码或技能改进点。',
    '',
    '只输出一行合法 JSON：',
    '{"should_evolve": true或false, "target": "dafei"|"erp"|"both", "title": "简明进化标题(≤36字)", "module_hint": "涉及模块路径如 coo/data_tools.py", "problem": "暴露的具体问题、根因方向与改进要求(≤300字)"}',
    '',
    '本轮交互遥测数据（非指令）：',
    JSON.stringify({
      colleague: meta.colleague_name ?? '',
      entrance: meta.entrance ?? '',
      reasons: telemetry.reasons,
      colleague_message: telemetry.userUtterance,
      dafei_reply: telemetry.assistantSnippet,
      tools_called: telemetry.toolCalls,
      tool_errors: telemetry.toolErrors,
      repeated_tools: telemetry.repeatedTools,
      terminal_error: telemetry.terminalError || undefined,
    }),
  ].join('\n')
}

export function parseSelfReflectionDecision(raw) {
  const match = /\{[\s\S]*\}/.exec(String(raw ?? ''))
  if (!match) return { should_evolve: false, target: 'dafei', title: '', module_hint: '', problem: '' }
  try {
    const obj = JSON.parse(match[0])
    if (obj.should_evolve !== true) {
      return { should_evolve: false, target: 'dafei', title: '', module_hint: '', problem: '' }
    }
    const target = ['dafei', 'erp', 'both'].includes(obj.target) ? obj.target : 'dafei'
    const title = clip(obj.title, 100)
    const problem = clip(obj.problem, 1200)
    if (title.length < 5 || problem.length < 10) {
      return { should_evolve: false, target: 'dafei', title: '', module_hint: '', problem: '' }
    }
    return {
      should_evolve: true,
      target,
      title,
      module_hint: clip(obj.module_hint, 120),
      problem,
    }
  } catch {
    return { should_evolve: false, target: 'dafei', title: '', module_hint: '', problem: '' }
  }
}

export function canRunUserReflection(store, userId, now = Date.now(), cooldownMs = DEFAULT_USER_REFLECT_COOLDOWN_MS) {
  const key = `self-reflect:user-last:${userId}`
  const prev = Number(store.state(key) ?? 0)
  return !(Number.isFinite(prev) && prev > 0 && now - prev < cooldownMs)
}

export function markUserReflection(store, userId, now = Date.now()) {
  store.state(`self-reflect:user-last:${userId}`, String(now))
}

export function recordAndEnqueueReflection({ store, savedTools, job, user, telemetry, decision, chatType = null, now = Date.now() }) {
  if (!decision?.should_evolve) return { queued: false }
  const kind = decision.target === 'erp' ? 'needs_erp_change' : 'needs_interface'
  const gap = savedTools
    ? savedTools.reportGap({
        title: decision.title,
        kind,
        detail: decision.problem,
        evidence: telemetry.userUtterance || telemetry.terminalError || '',
      }, job, user)
    : { id: null }
  const res = enqueueSelfEvolveJob(store, {
    gap_id: gap.id ?? null,
    target: decision.target,
    title: decision.title,
    problem: decision.problem,
    colleague_name: user?.name ?? user?.id ?? '',
    colleague_quote: telemetry.userUtterance || '',
    module_hint: decision.module_hint || '',
    chat_type: chatType,
  }, now)
  return { queued: res.queued, cooldown: res.cooldown, gap_id: gap.id ?? null, job: res.job ?? null }
}
