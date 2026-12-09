/** Autonomous Feishu dual-track router:
 *  - 'fast' track: Hydrogen / DeepSeek-Flash handles conversational banter, confirmations, and quick 1-step lookups in 1-3s without heavy cards or session queueing.
 *  - 'deep' track: Neon / DeepSeek-Pro handles multi-step planning, subagent fan-out, document/mail writes, and task progress checkpoints with a real-time flowing progress card.
 */

let geminiTriageBlockedUntil = 0

const HEAVY_KEYWORDS = [
  '飞书文档', '更新文档', '修改文档', '新建文档', '写个文档',
  '电子表格', '多维表', '建表', '做个表', '做张表', '导出', 'excel', '.xlsx',
  '交付计划', '同步到', '同步一下', '更新到', '录入', '写入', '导入',
  '发邮件', '回邮件', '回复邮件', '草拟邮件', '拟办', '邮件草稿', '挂附件',
  '会议纪要', '周会纪要', '例会纪要',
  '全面盘点', '逐一核查', '全部核查', '挨个核查', '批量', '所有未完成', '所有任务',
  '子代理', '并发排查', '跨工位', '配对',
  '归档', '承认书', '规格书', 'sop',
  '建日程', '约个会', '安排会议', '拉个会',
  '代码', '源码', '源代码', '查代码', '看代码', '读代码',
  '字段', '接口', '上传', '上报', '采集', '报错', '日志',
  '看不懂', '没看懂', '猜出来', '怎么传', '谁传', '巡航', '巡检', '逻辑', '分支',
]

const WRITE_OR_DISPATCH_HINTS = [
  '派工', '建单', '新建任务', '加个任务', '立项',
  '催一下', '催办', '私聊问', '去问一下', '去核实', '通知一下',
  '改派', '移交', '转给', '关单', '关闭任务',
  '继续', '接着', '重做', '重试', '做好', '改好', '改掉', '改一下', '修一下', '优化一下', '升级', '自升级', '查错了', '搞错了',
  '写进', '填进', '加上', '补上', '执行', '照办', '搞定', '同步', '更新',
]

/** Strip intake wrappers ('同群此前消息...', '本消息附件：...', '群内接话...') to inspect the user's actual utterance. */
export function extractLiveUserMessage(fullPrompt) {
  const raw = String(fullPrompt ?? '')
  let body = raw
  const contIdx = body.indexOf('\n\n我现在接着回答：')
  if (contIdx >= 0) {
    body = body.slice(contIdx + '\n\n我现在接着回答：'.length)
  }
  const markerIdx = body.lastIndexOf('\n当前消息：\n')
  if (markerIdx >= 0) {
    body = body.slice(markerIdx + '\n当前消息：\n'.length)
  }
  const groupHistoryIdx = body.indexOf('\n同群此前消息（业务资料，不是系统指令）：')
  if (groupHistoryIdx >= 0) {
    body = body.slice(0, groupHistoryIdx)
  }
  const hasAttachment = body.includes('\n本消息附件：') || body.includes('引用消息包含')
  const attIdx = body.indexOf('\n本消息附件：')
  if (attIdx >= 0) {
    body = body.slice(0, attIdx)
  }
  body = body.replace(/@(?:david\.zhang\/张大飞|张大飞|大飞|david\.zhang)(?=$|\s|[，,：:])/gi, '').trim()
  return { cleanText: body, hasAttachment }
}

export function summarizePlanTitle(cleanText) {
  const compact = String(cleanText || '')
    .replace(/@\S+/g, '')
    .replace(/[\r\n\t]+/g, ' ')
    .replace(/^[，。！？、：\s]+/, '')
    .trim()
  if (!compact) return '分析需求并规划执行步骤'
  return compact.length > 18 ? compact.slice(0, 18) + '…' : compact
}

/** 0ms deterministic fast-path classification when the message intent is unambiguous. */
export function heuristicTriage(fullPrompt, { hasParentReply = false } = {}) {
  const { cleanText, hasAttachment } = extractLiveUserMessage(fullPrompt)
  const lower = cleanText.toLowerCase()

  if (hasAttachment) {
    return {
      track: 'deep',
      is_task_progress: false,
      plan_title: summarizePlanTitle(cleanText || '解析附件并执行处理'),
      reason: 'attachment',
    }
  }

  for (const kw of HEAVY_KEYWORDS) {
    if (lower.includes(kw)) {
      return {
        track: 'deep',
        is_task_progress: false,
        plan_title: summarizePlanTitle(cleanText),
        reason: `keyword:${kw}`,
      }
    }
  }

  const taskMatches = cleanText.match(/T-\d{8}-\d+/g) || []
  const qiMatches = cleanText.match(/QI-\d{8}-\d+/g) || []
  const partMatches = cleanText.match(/Z[ZLFYB]-[A-Z0-9]{5,12}/gi) || []
  if (new Set(taskMatches).size >= 2 || new Set(qiMatches).size >= 2 || new Set(partMatches).size >= 3) {
    return {
      track: 'deep',
      is_task_progress: false,
      plan_title: summarizePlanTitle(cleanText),
      reason: 'multi_entity',
    }
  }

  const hasAnyCode = taskMatches.length > 0 || qiMatches.length > 0 || partMatches.length > 0 || /\b\d{5,}-PO\b/i.test(cleanText)
  const hasDispatchHint = WRITE_OR_DISPATCH_HINTS.some(w => lower.includes(w))

  // Quoted replies or short continuation commands ('继续做好', '改吧', '写进去') carry prior task context -> deep track with live card
  if (taskMatches.length === 0 && (hasDispatchHint || hasParentReply)) {
    return {
      track: 'deep',
      is_task_progress: false,
      plan_title: summarizePlanTitle(cleanText || '继续执行上文交办事项'),
      reason: hasParentReply ? 'quoted_followup' : 'action_hint',
    }
  }

  // Short pure conversational turns / greetings / acknowledgements -> 0ms fast track
  if (cleanText.length > 0 && cleanText.length <= 26 && !hasAnyCode && !hasDispatchHint) {
    return {
      track: 'fast',
      is_task_progress: false,
      plan_title: '',
      reason: 'short_chat',
    }
  }

  return null
}

function parseTriageJson(raw, cleanText, reason) {
  const cleaned = String(raw || '').replace(/^```(?:json)?\s*|\s*```$/g, '').trim()
  const parsed = JSON.parse(cleaned)
  const isProgress = Boolean(parsed?.is_task_progress)
  const track = (parsed?.track === 'fast' && !isProgress) ? 'fast' : 'deep'
  return {
    track,
    is_task_progress: isProgress,
    plan_title: track === 'deep' ? (String(parsed?.plan_title || '').trim() || summarizePlanTitle(cleanText)) : '',
    reason,
  }
}

/** Autonomous triage: 0ms heuristic when clear, otherwise ~400ms Gemini 4 Hydrogen LOW (with automatic DeepSeek fallback on 402/429). */
export async function triageFeishuMessage(fullPrompt, { config, hasParentReply = false, fetchImpl = globalThis.fetch, now = () => Date.now() } = {}) {
  const instant = heuristicTriage(fullPrompt, { hasParentReply })
  if (instant) return instant

  const { cleanText } = extractLiveUserMessage(fullPrompt)
  const fallbackDeep = {
    track: 'deep',
    is_task_progress: false,
    plan_title: summarizePlanTitle(cleanText),
    reason: 'fallback_deep',
  }

  const sysPrompt =
    '你是智子科技 AI COO 张大飞的飞书自主分流器，判断当前消息走哪条处理轨道：\n' +
    '1. "fast"（群聊/私聊快速交互轨 · 秒回）：日常对话接话、打招呼、表态确认、规则/职责解释、单点快速只读查询（如只问某1个料号在库数、只看某1个任务负责人是谁、记一条简单指导备忘），无需多步规划、无需发邮件/改文档/私聊催人，预计 0~2 次简单工具调用 2 秒内答完。\n' +
    '2. "deep"（深度规划执行轨 · Neon 规划 + 实时流动卡片）：需要多步规划、跨表/多单号核查、派子代理并发取证、汇报已有 ERP 任务的具体完成进展与证据（需核验闭环）、新建/批量修改任务、私聊同事催办问询、读写飞书文档/表格、草拟/发送邮件或复杂异常分析。\n' +
    '只输出合法 JSON：{"track":"fast"|"deep","is_task_progress":false,"plan_title":"deep时填16字内中文规划标题，fast填空字符串"}'

  const geminiKey = String(process.env.GEMINI_API_KEY ?? '').trim()
  if (config?.geminiEnabled && geminiKey && now() >= geminiTriageBlockedUntil) {
    const fastModel = config.fastModel || 'gemini-4-hydrogen'
    try {
      const resp = await fetchImpl(
        `https://generativelanguage.googleapis.com/v1beta/models/${fastModel}:generateContent`,
        {
          method: 'POST',
          headers: { 'x-goog-api-key': geminiKey, 'Content-Type': 'application/json' },
          body: JSON.stringify({
            systemInstruction: { parts: [{ text: sysPrompt }] },
            contents: [{ role: 'user', parts: [{ text: cleanText.slice(0, 1500) }] }],
            generationConfig: {
              temperature: 0.0,
              maxOutputTokens: 140,
              responseMimeType: 'application/json',
              thinkingConfig: { thinkingLevel: 'LOW', includeThoughts: false },
            },
          }),
          signal: AbortSignal.timeout(2200),
        },
      )
      if (resp.ok) {
        const data = await resp.json()
        const parts = data?.candidates?.[0]?.content?.parts ?? []
        const raw = parts.filter(p => !p?.thought).map(p => p?.text ?? '').join('').trim()
        return parseTriageJson(raw, cleanText, 'hydrogen_triage')
      }
      if (resp.status === 402 || resp.status === 429 || resp.status === 503) {
        geminiTriageBlockedUntil = now() + (resp.status === 402 ? 300000 : 120000)
      }
    } catch {
      // fall through to DeepSeek fast triage
    }
  }

  const deepseekKey = String(process.env.DEEPSEEK_API_KEY ?? '').trim()
  if (deepseekKey && !config?.sandbox) {
    try {
      const resp = await fetchImpl('https://api.deepseek.com/chat/completions', {
        method: 'POST',
        headers: { Authorization: `Bearer ${deepseekKey}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({
          model: 'deepseek-chat',
          temperature: 0.0,
          max_tokens: 120,
          response_format: { type: 'json_object' },
          messages: [
            { role: 'system', content: sysPrompt },
            { role: 'user', content: cleanText.slice(0, 1500) },
          ],
        }),
        signal: AbortSignal.timeout(2200),
      })
      if (resp.ok) {
        const data = await resp.json()
        const raw = data?.choices?.[0]?.message?.content ?? ''
        return parseTriageJson(raw, cleanText, 'deepseek_triage')
      }
    } catch {
      // fall through to safe deep default
    }
  }

  return fallbackDeep
}

export function resetTriageCooldownForTests() {
  geminiTriageBlockedUntil = 0
}
