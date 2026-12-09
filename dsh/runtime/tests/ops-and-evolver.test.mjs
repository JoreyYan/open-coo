import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, rmSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { Store } from '../store.mjs'
import { OpsStream } from '../ops-stream.mjs'
import { parseGroupRiskDecision, enqueueGroupRiskJob } from '../group-risk.mjs'
import { enqueueErpReviseJob, erpReviseRunPrompt, enqueueSelfEvolveJob, selfEvolveRunPrompt } from '../erp-evolver.mjs'
import { heuristicTriage } from '../dual-track.mjs'
import { businessEnvironment } from '../business.mjs'

test('OpsStream validates live watchers, deduplicates fingerprints, and queues review-lane impulses', () => {
  const dir = mkdtempSync(join(tmpdir(), 'soai-ops-test-'))
  try {
    const store = new Store(join(dir, 'work.sqlite'))
    const ops = new OpsStream(store)
    const readTools = new Set(['supabase_query', 'erp_get', 'get_inventory'])

    // Rejects network/process imports and write tools
    assert.throws(() => ops.checkWatcher({
      name: 'w_bad_net',
      description: 'attempts direct network access',
      uses: ['supabase_query'],
      code: 'import requests\nprint({"triggered": False})\n',
    }, readTools), /联网|进程/)

    assert.throws(() => ops.checkWatcher({
      name: 'w_bad_write',
      description: 'attempts write tool access',
      uses: ['add_task'],
      code: 'print({"triggered": False})\n',
    }, readTools), /只读工具/)

    // Accepts clean watcher & saves versions
    const def = ops.checkWatcher({
      name: 'w_pd_post_loadtest',
      description: '监控拉载后PD复测异常与工位断流',
      tables: ['pdtest_runs', 'loadtest_runs'],
      min_interval_sec: 180,
      uses: ['supabase_query'],
      code: 'import json\nprint(json.dumps({"triggered": True, "fingerprint": "sn-1", "title": "PD复测不良", "summary": "发现1颗"}))\n',
    }, readTools)
    const saved = ops.saveWatcher(def, { id: 'system:coo-review:1', name: '张大飞' })
    assert.equal(saved.version, 1)
    assert.equal(ops.listWatchers().length, 1)

    const parsed = ops.parseWatcherOutput('{"triggered":true,"fingerprint":"sn-1","title":"PD复测不良","summary":"发现26CA02899"}', 'w_pd_post_loadtest')
    assert.equal(parsed.triggered, true)

    // First impulse enqueues a review-lane job; duplicate fingerprint is suppressed
    const first = ops.recordAndEnqueue([parsed.impulse], 1700000000000)
    assert.ok(first?.job)
    assert.equal(first.fresh_count, 1)
    const claimed = store.claim('worker-1', 1700000000001, 60000, 3, 'review')
    assert.equal(claimed?.id, first.job.id)

    const duplicate = ops.recordAndEnqueue([parsed.impulse], 1700000005000)
    assert.equal(duplicate, null)
    store.db.close()
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('Group risk and ERP revision jobs enqueue cleanly onto review lane', () => {
  const dir = mkdtempSync(join(tmpdir(), 'soai-risk-test-'))
  try {
    const store = new Store(join(dir, 'work.sqlite'))
    const dec = parseGroupRiskDecision('```json\n{"intervene": true, "topic": "烘烤3H后拉载复测PD不良"}\n```')
    assert.equal(dec.intervene, true)
    assert.equal(dec.topic, '烘烤3H后拉载复测PD不良')

    const riskJob = enqueueGroupRiskJob(store, {
      chat_id: 'oc_main',
      message_id: 'om_123',
      speaker_name: '周晓青',
      speaker_open_id: 'ou_zxq',
      text: '烘烤3H过后拉载再次测PD不良',
      recent: [],
    }, dec.topic, 1700000010000)
    assert.ok(riskJob.event_id.startsWith('coo-review:risk:'))

    const revJob = enqueueErpReviseJob(store, {
      event_id: 'ev_99',
      upgrade_id: 'UPG-20261205-ABC',
      pr_number: 88,
      branch: 'david/upg-abc',
      title: '增加烘烤登记',
      reason: '缺工序追溯',
      files: ['backend/baking_api.py'],
      speaker_name: '赵明远',
      feedback: '加上出炉时间校验',
      chat_id: 'oc_main',
      message_id: 'om_reply_1',
    }, 1700000020000)
    assert.ok(revJob.event_id.startsWith('coo-review:erp:UPG-20261205-ABC:'))
    store.db.close()
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('businessEnvironment compartmentalizes cloud MCP & GitHub tokens exclusively to erp_evolver and infra_mcp', () => {
  const prodConfig = {
    sandbox: false,
    erpUrl: 'https://erp-api.example.com',
    stateDir: '/tmp/soai-state',
    identitiesPath: '/tmp/soai-state/identities.json',
    davidAutonomy: true,
    erpWrite: true,
    matterWork: true,
    port: 7331,
    feishuSendUrl: 'http://127.0.0.1:8080/internal/dsh/send',
  }
  const fakeSource = {
    PATH: '/usr/bin',
    COO_KEY: 'coo-k',
    SOAI_GITHUB_TOKEN: 'github_pat_secret',
    SOAI_RAILWAY_TOKEN: 'railway_secret',
    SOAI_SUPABASE_PAT: 'sbp_secret',
    SOAI_VERCEL_TOKEN: 'vercel_secret',
  }

  for (const op of ['execute', 'mail', 'business_mail', 'erp_write', 'routine']) {
    const env = businessEnvironment(prodConfig, { operation: op, action: 'status' }, fakeSource)
    assert.equal(env.SOAI_GITHUB_TOKEN, undefined, `SOAI_GITHUB_TOKEN leaked into ${op}`)
    assert.equal(env.SOAI_RAILWAY_TOKEN, undefined, `SOAI_RAILWAY_TOKEN leaked into ${op}`)
    assert.equal(env.SOAI_SUPABASE_PAT, undefined, `SOAI_SUPABASE_PAT leaked into ${op}`)
    assert.equal(env.SOAI_VERCEL_TOKEN, undefined, `SOAI_VERCEL_TOKEN leaked into ${op}`)
  }

  for (const op of ['erp_evolver', 'infra_mcp']) {
    const env = businessEnvironment(prodConfig, { operation: op }, fakeSource)
    assert.equal(env.SOAI_GITHUB_TOKEN, 'github_pat_secret')
    assert.equal(env.SOAI_RAILWAY_TOKEN, 'railway_secret')
    assert.equal(env.SOAI_SUPABASE_PAT, 'sbp_secret')
    assert.equal(env.SOAI_VERCEL_TOKEN, 'vercel_secret')
  }

  // Sandbox mode never receives cloud tokens even for infra_mcp
  const sandboxEnv = businessEnvironment({ ...prodConfig, sandbox: true }, { operation: 'infra_mcp' }, fakeSource)
  assert.equal(sandboxEnv.SOAI_GITHUB_TOKEN, undefined)
  assert.equal(sandboxEnv.SOAI_RAILWAY_TOKEN, undefined)
})

test('Dafei self-evolution queue deduplicates repeated conversation friction within cooldown and builds targeted prompts', () => {
  const dir = mkdtempSync(join(tmpdir(), 'soai-self-evolve-'))
  try {
    const store = new Store(join(dir, 'work.sqlite'))
    const t0 = 1700001000000
    const first = enqueueSelfEvolveJob(store, {
      gap_id: 7,
      target: 'dafei',
      title: '出货查询自动穿透展示未挂发票明细',
      problem: '同事问未挂 INV 是怎么回事时，原出货统计工具默认漏算未关联发票的出库行',
      colleague_name: '赵明远',
      colleague_quote: '(未挂 INV) 是怎么回事？',
      module_hint: 'coo/data_tools.py',
      chat_type: 'group',
    }, t0)
    assert.equal(first.queued, true)
    assert.equal(first.cooldown, false)
    assert.ok(first.job.event_id.startsWith('coo-review:self:'))

    // Claimable directly on the COO review lane
    const claimed = store.claim('worker-self', t0 + 1, 60000, 3, 'review')
    assert.equal(claimed?.id, first.job.id)

    // Duplicate topic within 30 minutes is suppressed by cooldown
    const dup = enqueueSelfEvolveJob(store, {
      gap_id: 7,
      target: 'dafei',
      title: '出货查询自动穿透展示未挂发票明细！',
      problem: '再次触发同一问题',
      module_hint: 'coo/data_tools.py',
    }, t0 + 5 * 60 * 1000)
    assert.equal(dup.queued, false)
    assert.equal(dup.cooldown, true)

    // After 31 minutes, topic can be re-evaluated if still needed
    const afterCooldown = enqueueSelfEvolveJob(store, {
      gap_id: 7,
      target: 'dafei',
      title: '出货查询自动穿透展示未挂发票明细',
      problem: '冷却窗口后新进展',
      module_hint: 'coo/data_tools.py',
    }, t0 + 31 * 60 * 1000)
    assert.equal(afterCooldown.queued, true)

    // Prompt builders select propose_dafei_upgrade for self upgrades
    const selfPrompt = selfEvolveRunPrompt({
      gap_id: 7,
      target: 'dafei',
      title: '优化群聊职责识别',
      problem: '误催非品质负责人',
    })
    assert.match(selfPrompt, /propose_dafei_upgrade/)
    assert.match(selfPrompt, /resolve_capability_gap/)

    const revPromptSelf = erpReviseRunPrompt({
      upgrade_id: 'DF-20261209-112233',
      target_scope: 'dafei',
      pr_number: 285,
      title: '优化群聊职责识别',
      reason: '同事纠正',
      files: ['dsh/skills/coo-review/SKILL.md'],
      speaker_name: '赵明远',
      feedback: '把仓库退货场景也写清楚',
    })
    assert.match(revPromptSelf, /张大飞自身进化升级返工修订/)
    assert.match(revPromptSelf, /propose_dafei_upgrade/)

    // Short colleague correction/upgrade/code-verification utterances route to deep track instead of short_chat fast track
    const route = heuristicTriage('大飞，你查错了，自己升级改一下')
    assert.equal(route?.track, 'deep')
    assert.equal(heuristicTriage('是通过看代码得出的还是猜出来的？')?.track, 'deep')
    assert.equal(heuristicTriage('你提的需求我看不懂，哪个字段没上传？')?.track, 'deep')
    store.db.close()
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})
