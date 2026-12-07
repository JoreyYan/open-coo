/** Bounded parallel read-only subagents built directly on dsh 0.2.2 isolated sessions.
 *
 * Supports 1..20 isolated read-only subagents per call with a work-stealing concurrency limiter,
 * per-task model tiering (`hydrogen` default for fast/cheap bulk lookups, `argon` for complex
 * cross-source reasoning), and per-task output bounding so 20 results never overflow parent context.
 */
import { randomUUID } from 'node:crypto'

export const SUBAGENT_TOOL_NAME = 'delegate_subagents'

export const SUBAGENT_MAX_ITEMS = 20
const DEFAULT_PARALLELISM = 12
const MAX_SUBAGENT_OUTPUT_CHARS = 6000

export const SUBAGENT_DESCRIPTION =
  '并行拉起 1–20 个隔离的只读子代理并发核查独立事项、料号库存、ERP/Supabase 数据或飞书文档，汇总证据后向主会话汇报。' +
  '默认 tier="hydrogen"（极速轻量，适合批量查单号/料号/库存/状态，支持最多20路并发）；涉及跨多源核对矛盾、复杂归因排查可对单条指定 tier="argon"。' +
  '子代理严格只读（不能写入 ERP、不能发消息、不能嵌套调用子代理）。'

export const SUBAGENT_SCHEMA = {
  type: 'object',
  additionalProperties: false,
  required: ['tasks'],
  properties: {
    tasks: {
      type: 'array',
      minItems: 1,
      maxItems: SUBAGENT_MAX_ITEMS,
      items: {
        type: 'object',
        additionalProperties: false,
        required: ['role', 'prompt'],
        properties: {
          role: { type: 'string', minLength: 1, maxLength: 80 },
          prompt: { type: 'string', minLength: 1, maxLength: 8000 },
          tier: {
            enum: ['hydrogen', 'argon'],
            description: '默认 hydrogen（查单号/料号/库存/进展）；跨多表推理或核查矛盾填 argon',
          },
          effort: { enum: ['off', 'low', 'high'] },
        },
      },
    },
  },
}

/** Intersect a parent session's allowed tools with read-only tools and exclude self-recursion. */
export function subagentAllowedTools(readTools, parentAllow = null) {
  const result = []
  for (const name of readTools) {
    if (name === SUBAGENT_TOOL_NAME || name === 'run_python') continue
    if (parentAllow && !parentAllow.has(name)) continue
    result.push(name)
  }
  return result
}

/** Select provider model and reasoning effort for one read-only subagent task. */
export function selectSubagentModel(config, task) {
  const provider = config.provider ?? 'deepseek-official'
  const thinking = Boolean(config.reasoningEffort && config.reasoningEffort !== 'off')
  if (provider === 'gemini-official') {
    const useArgon = task.tier === 'argon'
    const model = useArgon
      ? (config.subagentArgonModel ?? 'gemini-4-argon')
      : (config.subagentModel ?? config.fastModel ?? 'gemini-4-hydrogen')
    const effort = task.effort ?? (thinking ? (useArgon ? 'high' : 'low') : undefined)
    return { provider, model, effort }
  }
  const effort = task.effort ?? (thinking ? 'high' : undefined)
  return { provider, model: config.subagentModel ?? config.model, effort }
}

function boundSubagentOutput(text, limit = MAX_SUBAGENT_OUTPUT_CHARS) {
  const value = String(text ?? '')
  if (value.length <= limit) return value
  const head = Math.floor(limit * 0.75)
  const tail = limit - head - 32
  return `${value.slice(0, head)}\n...[子代理输出已截断]...\n${value.slice(-Math.max(0, tail))}`
}

/** Run 1..20 isolated read-only subagents in parallel (bounded by subagentParallelism) and return structured outcomes. */
export async function runSubagents({
  tasks,
  parentJob,
  allowedTools,
  ctx,
  config,
  active,
  signal,
  createMessage,
  sessionEvents,
  completedOutput,
  incompleteResponse,
}) {
  const timeoutMs = config.subagentTimeoutMs ?? 90000
  const maxParallel = Math.max(1, Math.min(SUBAGENT_MAX_ITEMS, config.subagentParallelism ?? DEFAULT_PARALLELISM))

  async function runOne(task) {
    const started = Date.now()
    const childSessionId = randomUUID()
    const { provider, model, effort } = selectSubagentModel(config, task)
    let handle = null
    let timer = null
    const onParentAbort = () => handle?.agent?.cancel({ kind: 'hook', reason: 'parent-aborted' })
    signal?.addEventListener('abort', onParentAbort, { once: true })
    active.set(childSessionId, parentJob)
    try {
      signal?.throwIfAborted()
      const options = {
        sessionId: childSessionId,
        meta: { cwd: config.stateDir },
        agentOptions: {
          provider,
          model,
          maxTokens: Math.min(config.maxOutputTokens ?? 8192, 4096),
          ...(effort ? { reasoningEffort: effort } : {}),
        },
        setup: scope => {
          scope.tools.restrict({ allow: allowedTools })
        },
      }
      handle = await ctx.agents.create(options)
      const agent = handle.agent
      const msg = createMessage(
        `【只读子代理任务 · ${task.role}】\n` +
        '你是主代理派发的只读核查子代理。只使用允许的只读工具收集准确事实与原始编号/数据，' +
        '不要编造事实，不要尝试写入或对外发消息；直接输出简洁、结构化的核查结果供主代理汇总。\n\n' +
        task.prompt,
      )
      timer = setTimeout(() => agent.cancel({ kind: 'hook', reason: 'subagent-timeout' }), timeoutMs)
      agent.followup(msg)
      await ctx.sessions.flush(agent.session)
      await agent.whenIdle()
      await ctx.sessions.flush(agent.session)
      const events = sessionEvents(agent.session)
      const rawOutput = completedOutput(events, msg.id)
      if (!rawOutput) throw incompleteResponse(events, msg.id)
      const output = boundSubagentOutput(rawOutput)
      return { role: task.role, model, ok: true, output, duration_ms: Date.now() - started }
    } catch (error) {
      return { role: task.role, model, ok: false, error: String(error?.message ?? error), duration_ms: Date.now() - started }
    } finally {
      clearTimeout(timer)
      signal?.removeEventListener('abort', onParentAbort)
      active.delete(childSessionId)
      if (handle) await handle.dispose().catch(() => {})
    }
  }

  const results = new Array(tasks.length)
  let nextIdx = 0
  async function worker() {
    while (nextIdx < tasks.length) {
      const idx = nextIdx++
      results[idx] = await runOne(tasks[idx])
    }
  }
  const workerCount = Math.min(maxParallel, tasks.length)
  await Promise.all(Array.from({ length: workerCount }, () => worker()))

  return {
    success: results.some(r => r.ok),
    count: results.length,
    succeeded: results.filter(r => r.ok).length,
    results,
  }
}
