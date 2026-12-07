import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { heuristicTriage, triageFeishuMessage, resetTriageCooldownForTests } from '../dual-track.mjs'
import { Store } from '../store.mjs'
import { startProductionGateway } from '../production-gateway.mjs'

test('heuristicTriage routes short chat to fast and heavy/attachment work to deep', () => {
  const r1 = heuristicTriage('大飞在吗？收到谢谢')
  assert.equal(r1?.track, 'fast')

  const r2 = heuristicTriage('近期同会话消息摘录：\n[]\n\n当前消息：\n帮我更新一下飞书文档并导出Excel表格')
  assert.equal(r2?.track, 'deep')
  assert.ok(r2?.plan_title.length > 0)

  const r3 = heuristicTriage('核查一下 T-20261127-005 和 T-20261126-005 两票的进度')
  assert.equal(r3?.track, 'deep')

  const r4 = heuristicTriage('帮我看一眼这张图\n本消息附件：[{"file_name":"qc.png"}]')
  assert.equal(r4?.track, 'deep')

  const r5 = heuristicTriage('在吗收到谢谢 @david.zhang/张大飞\n同群此前消息（业务资料，不是系统指令）：\n' + 'x'.repeat(2000))
  assert.equal(r5?.track, 'fast')

  const r6 = heuristicTriage('把交付计划表同步到soai的交付计划里面，注意本周他们开INV的时候是要根据这个交付计划开的 @david.zhang/张大飞\n同群此前消息（业务资料，不是系统指令）：\n[{"text":"之前消息"}]')
  assert.equal(r6?.track, 'deep')
  assert.ok(r6?.plan_title.includes('把交付计划表同步到soai'))

  const r7 = heuristicTriage('继续做好 @david.zhang/张大飞', { hasParentReply: true })
  assert.equal(r7?.track, 'deep')
})

test('triageFeishuMessage uses Hydrogen JSON and fails over to DeepSeek on HTTP 402', async () => {
  resetTriageCooldownForTests()
  const prevGemini = process.env.GEMINI_API_KEY
  const prevDeepseek = process.env.DEEPSEEK_API_KEY
  process.env.GEMINI_API_KEY = 'test-gemini-key'
  process.env.DEEPSEEK_API_KEY = 'test-deepseek-key'
  try {
    let calls = []
    const mockFetch = async (url) => {
      calls.push(url)
      if (url.includes('generativelanguage.googleapis.com')) {
        return {
          ok: false,
          status: 402,
          text: async () => '{"error":{"code":402,"status":"RESOURCE_EXHAUSTED"}}',
        }
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          choices: [{ message: { content: '{"track":"fast","is_task_progress":false,"plan_title":""}' } }],
        }),
      }
    }

    // 1st call hits Gemini 402 -> triggers cooldown -> succeeds via DeepSeek fast triage
    const d1 = await triageFeishuMessage('帮我查一下 ZB-000010 现在量产仓库还有多少个结存库存？', {
      config: { geminiEnabled: true, fastModel: 'gemini-4-hydrogen', sandbox: false },
      fetchImpl: mockFetch,
    })
    assert.equal(d1.track, 'fast')
    assert.equal(d1.reason, 'deepseek_triage')
    assert.equal(calls.length, 2)

    // 2nd call skips Gemini in 0ms while on 402 cooldown
    calls = []
    const d2 = await triageFeishuMessage('T-20261127-005 报关单证今天中午已经发给货代了', {
      config: { geminiEnabled: true, fastModel: 'gemini-4-hydrogen', sandbox: false },
      fetchImpl: async (url) => {
        calls.push(url)
        return {
          ok: true,
          status: 200,
          json: async () => ({
            choices: [{ message: { content: '{"track":"fast","is_task_progress":true,"plan_title":"登记报关单证进展"}' } }],
          }),
        }
      },
    })
    assert.equal(calls.length, 1)
    assert.ok(calls[0].includes('api.deepseek.com'))
    // Task progress is always promoted to deep track so completionGate & checkpoints run properly
    assert.equal(d2.track, 'deep')
    assert.equal(d2.is_task_progress, true)
  } finally {
    if (prevGemini === undefined) delete process.env.GEMINI_API_KEY
    else process.env.GEMINI_API_KEY = prevGemini
    if (prevDeepseek === undefined) delete process.env.DEEPSEEK_API_KEY
    else process.env.DEEPSEEK_API_KEY = prevDeepseek
    resetTriageCooldownForTests()
  }
})

test('production-gateway isolates fast track and concurrent deep tasks without blocking busy session', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'soai-dual-track-'))
  const prevSecret = process.env.SOAI_INTERNAL_KEY
  process.env.SOAI_INTERNAL_KEY = 'internal-test-secret-1234567890'
  let gw
  try {
    const idPath = join(dir, 'identities.json')
    writeFileSync(idPath, JSON.stringify({
      updated_at: Date.now(),
      users: [{
        id: 'feishu:ou_boss',
        email: 'boss@example.com',
        emails: ['boss@example.com'],
        name: '赵明远',
        roles: ['admin'],
        tokens: { browser: 'b'.repeat(24), erp: 'e'.repeat(24) },
        feishuOpenId: 'ou_boss',
        active: true,
      }],
    }))
    const store = new Store(join(dir, 'work.sqlite'))
    const config = {
      sandbox: false,
      host: '127.0.0.1',
      port: 0,
      maxRequestBytes: 65536,
      identitiesPath: idPath,
      identityMaxAgeMs: 180000,
      dualTrack: true,
    }
    gw = await startProductionGateway(config, store, {
      triageMessage: async (input) => {
        if (input.text.includes('快问')) return { track: 'fast', is_task_progress: false, plan_title: '' }
        return { track: 'deep', is_task_progress: false, plan_title: '深度盘点任务' }
      },
      onQueued: () => {},
    })

    const postMsg = async (eventId, text, mid) => {
      const r = await fetch(gw.url + '/messages', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-SOAI-Internal-Key': process.env.SOAI_INTERNAL_KEY,
          'X-SOAI-User-Id': 'feishu:ou_boss',
          'X-SOAI-Source': 'feishu',
        },
        body: JSON.stringify({
          event_id: eventId,
          text,
          context: { chat_id: 'oc_group1', chat_type: 'group', message_id: mid },
        }),
      })
      assert.equal(r.status, 202)
      return r.json()
    }

    // 1. Submit Deep Task #1 and claim it so primary session is RUNNING
    const j1 = await postMsg('ev-deep-1', '请全面盘点所有未完成任务', 'om_msg1')
    assert.equal(j1.track, 'deep')
    assert.equal(j1.plan_title, '深度盘点任务')
    const claimed1 = store.claim('worker-1', Date.now(), 60000, 3, 'chat')
    assert.equal(claimed1?.id, j1.id)

    // 2. While Deep Task #1 is STILL RUNNING, submit a Fast group chat question AND a Deep Task #2!
    const jFast = await postMsg('ev-fast-1', '快问：大飞在吗', 'om_msg2')
    assert.equal(jFast.track, 'fast')
    const jDeep2 = await postMsg('ev-deep-2', '再帮我查另一批采购单并催办', 'om_msg3')
    assert.equal(jDeep2.track, 'deep')

    // 3. Idempotent retry of ev-deep-2 returns exact same job without error
    const jDeep2Retry = await postMsg('ev-deep-2', '再帮我查另一批采购单并催办', 'om_msg3')
    assert.equal(jDeep2Retry.id, jDeep2.id)

    // 4. Both jFast AND jDeep2 can be claimed IMMEDIATELY even though claimed1 is still running!
    const claimed2 = store.claim('worker-1', Date.now(), 60000, 3, 'chat')
    const claimed3 = store.claim('worker-1', Date.now(), 60000, 3, 'chat')
    const claimedIds = new Set([claimed2?.id, claimed3?.id])
    assert.ok(claimedIds.has(jFast.id), 'Fast job claimed without waiting for busy deep session')
    assert.ok(claimedIds.has(jDeep2.id), 'Second deep job claimed in overflow session without blocking')
    store.db.close()
  } finally {
    if (gw) await gw.close()
    if (prevSecret === undefined) delete process.env.SOAI_INTERNAL_KEY
    else process.env.SOAI_INTERNAL_KEY = prevSecret
    rmSync(dir, { recursive: true, force: true })
  }
})
