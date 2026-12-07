/** Tests for parallel read-only subagents and the SOAI Ops Panel snapshot builder. */
import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { Store } from '../store.mjs'
import { subagentAllowedTools, runSubagents, selectSubagentModel, SUBAGENT_SCHEMA, SUBAGENT_TOOL_NAME } from '../subagents.mjs'
import { buildOpsSnapshot } from '../ops-panel.mjs'

test('subagentAllowedTools intersects parent allowlist and strips recursion and run_python', () => {
  const readTools = new Set(['list_tasks', 'get_matter_context', 'erp_get', 'run_python', SUBAGENT_TOOL_NAME])
  assert.deepEqual(subagentAllowedTools(readTools).sort(), ['erp_get', 'get_matter_context', 'list_tasks'])
  const parentAllow = new Set(['list_tasks', 'add_task', 'get_matter_context'])
  assert.deepEqual(subagentAllowedTools(readTools, parentAllow).sort(), ['get_matter_context', 'list_tasks'])
})

test('runSubagents executes multiple isolated read-only children in parallel and disposes handles', async () => {
  const active = new Map()
  const disposed = []
  const restricted = []
  const parentJob = { id: 'job-parent', user_id: 'boss', session_id: 'parent-session' }
  const ctx = {
    agents: {
      async create(options) {
        const sid = options.sessionId
        options.setup({ tools: { restrict: cfg => restricted.push(cfg.allow) } })
        let lastMsg = null
        const agent = {
          id: sid,
          session: { id: sid, snapshotEvents: () => [{ type: 'mock', id: lastMsg?.id }] },
          followup(msg) { lastMsg = msg },
          cancel() {},
          async whenIdle() {
            assert.equal(active.get(sid), parentJob, 'child inherits parent job binding')
            await new Promise(r => setTimeout(r, 20))
          },
        }
        return { agent, dispose: async () => { disposed.push(sid) } }
      },
    },
    sessions: { async flush() {} },
  }
  const result = await runSubagents({
    tasks: [
      { role: '核查 T-001', prompt: '读取 T-001' },
      { role: '核查 T-002', prompt: '读取 T-002', effort: 'low' },
    ],
    parentJob,
    allowedTools: ['get_matter_context', 'list_tasks'],
    ctx,
    config: { model: 'deepseek-v4-pro', stateDir: '/tmp', reasoningEffort: 'max', subagentTimeoutMs: 5000 },
    active,
    signal: new AbortController().signal,
    createMessage: text => ({ id: 'msg-' + text.slice(0, 16), content: [{ type: 'text', text }] }),
    sessionEvents: s => s.snapshotEvents(),
    completedOutput: (events, id) => (events[0]?.id === id ? 'OK:' + id : null),
    incompleteResponse: () => new Error('incomplete'),
  })
  assert.equal(result.success, true)
  assert.equal(result.count, 2)
  assert.equal(result.succeeded, 2)
  assert.equal(disposed.length, 2)
  assert.equal(active.size, 0)
  assert.deepEqual(restricted, [['get_matter_context', 'list_tasks'], ['get_matter_context', 'list_tasks']])
})

test('supports up to 20 subagents with Hydrogen default, Argon tier override, and bounded parallelism', async () => {
  assert.equal(SUBAGENT_SCHEMA.properties.tasks.maxItems, 20)
  const geminiCfg = {
    provider: 'gemini-official',
    model: 'gemini-4-neon',
    fastModel: 'gemini-4-hydrogen',
    subagentModel: 'gemini-4-hydrogen',
    subagentArgonModel: 'gemini-4-argon',
    reasoningEffort: 'max',
    subagentParallelism: 6,
    stateDir: '/tmp',
  }
  assert.deepEqual(selectSubagentModel(geminiCfg, { role: '库存查询', prompt: '查 ZB001' }), {
    provider: 'gemini-official',
    model: 'gemini-4-hydrogen',
    effort: 'low',
  })
  assert.deepEqual(selectSubagentModel(geminiCfg, { role: '矛盾比对', prompt: '比对三份出入库单', tier: 'argon' }), {
    provider: 'gemini-official',
    model: 'gemini-4-argon',
    effort: 'high',
  })

  let inflight = 0
  let peakInflight = 0
  const seenModels = []
  const active = new Map()
  const parentJob = { id: 'job-20', user_id: 'boss', session_id: 'parent-20' }
  const ctx = {
    agents: {
      async create(options) {
        seenModels.push(options.agentOptions.model)
        const sid = options.sessionId
        options.setup({ tools: { restrict() {} } })
        let lastMsg = null
        return {
          agent: {
            id: sid,
            session: { id: sid, snapshotEvents: () => [{ type: 'mock', id: lastMsg?.id }] },
            followup(msg) { lastMsg = msg },
            cancel() {},
            async whenIdle() {
              inflight += 1
              peakInflight = Math.max(peakInflight, inflight)
              await new Promise(r => setTimeout(r, 15))
              inflight -= 1
            },
          },
          dispose: async () => {},
        }
      },
    },
    sessions: { async flush() {} },
  }

  const tasks = Array.from({ length: 20 }, (_, i) => ({
    role: `子任务-${i + 1}`,
    prompt: `查询第 ${i + 1} 项`,
    ...(i % 5 === 0 ? { tier: 'argon' } : {}),
  }))

  const res = await runSubagents({
    tasks,
    parentJob,
    allowedTools: ['list_tasks'],
    ctx,
    config: geminiCfg,
    active,
    signal: new AbortController().signal,
    createMessage: text => ({ id: 'm-' + Math.random(), content: [{ type: 'text', text }] }),
    sessionEvents: s => s.snapshotEvents(),
    completedOutput: (events, id) => (events[0]?.id === id ? 'DONE' : null),
    incompleteResponse: () => new Error('incomplete'),
  })

  assert.equal(res.count, 20)
  assert.equal(res.succeeded, 20)
  assert.ok(peakInflight <= 6, `expected peakInflight <= 6, got ${peakInflight}`)
  assert.equal(res.results.filter(r => r.model === 'gemini-4-argon').length, 4)
  assert.equal(res.results.filter(r => r.model === 'gemini-4-hydrogen').length, 16)
})

test('buildOpsSnapshot reports lanes, attention buckets, and runtime versions without private bodies', () => {
  const temp = mkdtempSync(join(tmpdir(), 'soai-ops-'))
  const store = new Store(join(temp, 'work.sqlite'))
  try {
    store.accept('boss', 'feishu', 'om_live', '机密私聊正文不应泄露', 100)
    const mailUser = 'system:business-mail:' + 'a'.repeat(64)
    store.accept(mailUser, 'business-mail', 'soai-mail:' + 'a'.repeat(64), '机密邮件正文', 100, null,
      { business_mail_principal: 'soai-business-mail', mail_ref: 'b'.repeat(32), mailbox_address: 'd@example.invalid' })
    store.beginEffect('op-1', { name: 'link_matter_source', args: { task_no: 'T-20261124-001', quote: '私密引文' }, job_id: 'j1', at: 1000 })
    const snap = buildOpsSnapshot({
      store,
      taskWork: { all: () => [{ task_no: 'T-20261124-001', state: 'blocked', next_step: '等供应商回传', blocked_rounds: 3, snapshot: { status: 'open', title: '测试事项', owner: '周海宁' } }] },
      mailLedger: null,
      config: { model: 'deepseek-v4-pro', llmUrl: 'https://api.deepseek.com/anthropic', reasoningEffort: 'max', businessMailReasoningEffort: 'high', subagents: true, pythonExec: true, cooReview: true },
      laneSlots: { chat: 2, mail: 1, background: 1 },
      laneRunning: { chat: new Set(['r1']), mail: new Set(), background: new Set() },
      reviewing: null,
      modelQuota: { paused: () => false },
      startedAt: Date.now() - 5000,
    })
    assert.equal(snap.ok, true)
    assert.equal(snap.lanes.chat.active, 1)
    assert.equal(snap.lanes.chat.slots, 2)
    assert.equal(snap.lanes.chat.queued, 1)
    assert.equal(snap.lanes.mail.queued, 1)
    assert.equal(snap.attention.pending_effects.length, 1)
    assert.equal(snap.attention.blocked_tasks.length, 1)
    assert.equal(snap.runtime.subagents_enabled, true)
    const serialized = JSON.stringify(snap)
    assert.doesNotMatch(serialized, /机密私聊正文|机密邮件正文|私密引文/)
  } finally {
    store.close()
    rmSync(temp, { recursive: true, force: true })
  }
})
