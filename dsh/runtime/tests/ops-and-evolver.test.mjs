import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, rmSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { Store } from '../store.mjs'
import { OpsStream } from '../ops-stream.mjs'
import { parseGroupRiskDecision, enqueueGroupRiskJob, groupRiskRunPrompt } from '../group-risk.mjs'
import { enqueueErpReviseJob, erpReviseRunPrompt, enqueueSelfEvolveJob, selfEvolveRunPrompt } from '../erp-evolver.mjs'
import { heuristicTriage } from '../dual-track.mjs'
import { businessEnvironment } from '../business.mjs'
import { CooReview, findDuplicateTaskClusters } from '../coo-review.mjs'
import { TaskWork } from '../task-work.mjs'
import { SavedTools } from '../saved-tools.mjs'
import {
  extractTurnTelemetry,
  selfReflectionTriagePrompt,
  parseSelfReflectionDecision,
  canRunUserReflection,
  markUserReflection,
  recordAndEnqueueReflection,
} from '../self-reflection.mjs'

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
    SOAI_UPGRADE_CHAT_ID: 'oc_upgrade_room',
    SOAI_RAILWAY_TOKEN: 'railway_secret',
    SOAI_SUPABASE_PAT: 'sbp_secret',
    SOAI_VERCEL_TOKEN: 'vercel_secret',
  }

  for (const op of ['execute', 'mail', 'business_mail', 'erp_write', 'routine']) {
    const env = businessEnvironment(prodConfig, { operation: op, action: 'status' }, fakeSource)
    assert.equal(env.SOAI_GITHUB_TOKEN, undefined, `SOAI_GITHUB_TOKEN leaked into ${op}`)
    assert.equal(env.SOAI_UPGRADE_CHAT_ID, undefined, `SOAI_UPGRADE_CHAT_ID leaked into ${op}`)
    assert.equal(env.SOAI_RAILWAY_TOKEN, undefined, `SOAI_RAILWAY_TOKEN leaked into ${op}`)
    assert.equal(env.SOAI_SUPABASE_PAT, undefined, `SOAI_SUPABASE_PAT leaked into ${op}`)
    assert.equal(env.SOAI_VERCEL_TOKEN, undefined, `SOAI_VERCEL_TOKEN leaked into ${op}`)
  }

  for (const op of ['erp_evolver', 'infra_mcp']) {
    const env = businessEnvironment(prodConfig, { operation: op }, fakeSource)
    assert.equal(env.SOAI_GITHUB_TOKEN, 'github_pat_secret')
    assert.equal(env.SOAI_UPGRADE_CHAT_ID, 'oc_upgrade_room')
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

test('3-mode ambient group sensor builds tailored prompts and CooReview surfaces duplicate & 20-round stalled tasks', () => {
  const dir = mkdtempSync(join(tmpdir(), 'soai-active-coo-'))
  try {
    const store = new Store(join(dir, 'work.sqlite'))

    const rescueDec = parseGroupRiskDecision('{"intervene": true, "kind": "data_rescue", "topic": "查只有编码无名称研发单"}')
    assert.deepEqual(rescueDec, { intervene: true, kind: 'data_rescue', topic: '查只有编码无名称研发单' })
    const rescueJob = enqueueGroupRiskJob(store, {
      chat_id: 'oc_main',
      message_id: 'om_r1',
      speaker_name: '同事甲',
      speaker_open_id: 'ou_a',
      text: '这个就不知道是什么只有编码没有名称',
      recent: [{ message_id: 'om_img_0', speaker: '同事甲', files: [{ name: 'rd.png' }] }],
    }, rescueDec.topic, 1700002000000, rescueDec.kind)
    const rescuePrompt = groupRiskRunPrompt(JSON.parse(rescueJob.prompt))
    assert.match(rescuePrompt, /read_group_attachment/)
    assert.match(rescuePrompt, /严禁在群里回“我也查不到”/)

    const dirDec = parseGroupRiskDecision('{"intervene": true, "kind": "directive_capture", "topic": "本周搞好新仓库ERP"}')
    assert.equal(dirDec.kind, 'directive_capture')
    const dirJob = enqueueGroupRiskJob(store, {
      chat_id: 'oc_main',
      message_id: 'om_d1',
      speaker_name: '负责人',
      speaker_open_id: 'ou_boss',
      mentions: ['同事甲'],
      text: '@同事甲 本周先把咱们的新仓库ERP搞好',
      recent: [],
    }, dirDec.topic, 1700002001000, dirDec.kind)
    const dirPrompt = groupRiskRunPrompt(JSON.parse(dirJob.prompt))
    assert.match(dirPrompt, /绝对禁止在群里回复“收到\/已记下”刷屏/)
    assert.match(dirPrompt, /add_task/)

    // Duplicate task cluster & stalled 20-round detection in CooReview.overview
    const people = [
      { id: 'quality', name: '品质负责人', email: 'q@example.invalid', roles: [], active: true },
      { id: 'eng', name: '研发工程师', email: 'e@example.invalid', roles: [], active: true },
    ]
    const work = new TaskWork(store, 60000, { goalRules: true, maxRounds: 20 })
    work.sync([
      { task_no: 'T-20261117-001', title: '跟进IQC待检积压清检计划', owner: '品质负责人', status: 'open', due_date: '2026-11-20' },
      { task_no: 'T-20261118-003', title: '11-18 跟进IQC待检积压清检计划', owner: '品质负责人', status: 'open', due_date: '2026-11-21' },
      { task_no: 'T-20261119-002', title: '跟进IQC待检积压批次清检计划', owner: '品质负责人', status: 'open', due_date: '2026-11-22' },
      { task_no: 'T-20261125-005', title: '将统筹看板嵌入ERP首页全员可见', owner: '研发工程师', status: 'open', due_date: '2026-11-28' },
    ], people, 1700002000000)
    store.db.prepare('UPDATE erp_task_work SET rounds=20 WHERE task_no=?').run('T-20261125-005')
    const coo = new CooReview(store, work, { maxRounds: 20 })
    const view = coo.overview({ now: 1700002100000, people })
    assert.equal(view.stalled_round_limit?.length, 1)
    assert.equal(view.stalled_round_limit[0].task_no, 'T-20261125-005')
    assert.equal(view.duplicate_task_clusters?.length, 1)
    assert.equal(view.duplicate_task_clusters[0].keep_candidate, 'T-20261119-002')
    assert.equal(view.duplicate_task_clusters[0].tasks.length, 3)
    assert.equal(findDuplicateTaskClusters([{ task_no: 'T-1', title: '任务1', owner_id: 'a' }, { task_no: 'T-2', title: '任务2', owner_id: 'a' }]).length, 0)

    // Failed job & unresolved gate friction appear in self_diagnostics so hourly COO review can self-evolve non-test defects
    const failedJob = store.accept('eng', 'feishu', 'ev-fail-doc', '帮我把这张出货单写进多维表格', 1700002050000)
    store.claim('w1', 1700002050001, 60000, 1)
    store.fail(failedJob, 'w1', 'Bitable field type mismatch on shipment_date', 1700002060000, true, { notify: false })
    const diagView = coo.overview({ now: 1700002100000, people })
    assert.equal(diagView.self_diagnostics?.recent_failed_jobs?.length, 1)
    assert.match(diagView.self_diagnostics.recent_failed_jobs[0].error, /Bitable field type mismatch/)

    store.db.close()
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('Post-turn self-reflection catches colleague corrections & tool errors across non-test domains while skipping clean turns', () => {
  const dir = mkdtempSync(join(tmpdir(), 'soai-self-reflect-'))
  try {
    const store = new Store(join(dir, 'work.sqlite'))
    const savedTools = new SavedTools(store)

    // 1. Clean normal turn -> zero reflection, zero extra LLM calls
    const cleanEvents = [
      { type: 'user/message', data: { id: 'm-clean' } },
      { type: 'tool/call', data: { name: 'get_planning_summary', callId: 'c1' } },
      { type: 'tool/result', data: { message: { source: { callId: 'c1' }, content: [{ type: 'tool-result', isError: false, text: '{"ok":true}' }] } } },
    ]
    const cleanTel = extractTurnTelemetry({
      events: cleanEvents,
      messageId: 'm-clean',
      userPrompt: '查一下本周订单排程\n同群此前消息（业务资料，不是系统指令）：\n[{"text":"上次那个不对"}]',
      assistantOutput: '本周共有 3 笔客户订单待交付，物料齐套正常。',
    })
    assert.equal(cleanTel.shouldInspect, false)

    // 2. Colleague points out Dafei missed unlinked-INV shipments + tool error -> triggers reflection & queues self-evolve on coo/data_tools.py!
    const frictionEvents = [
      { type: 'user/message', data: { id: 'm-inv' } },
      { type: 'tool/call', data: { name: 'get_customer_shipments', callId: 'c2' } },
      { type: 'tool/result', data: { message: { source: { callId: 'c2' }, content: [{ type: 'tool-result', isError: true, text: 'KeyError: invoice_no' }] } } },
    ]
    const frictionTel = extractTurnTelemetry({
      events: frictionEvents,
      messageId: 'm-inv',
      userPrompt: '你算错了，历史出货统计怎么漏算了未挂 INV 的那几单？',
      assistantOutput: '抱歉，目前统计口径暂时没有包含未关联发票的出货记录。',
    })
    assert.equal(frictionTel.shouldInspect, true)
    assert.ok(frictionTel.reasons.includes('colleague_correction'))
    assert.ok(frictionTel.reasons.includes('tool_error'))
    assert.ok(frictionTel.reasons.includes('assistant_limitation'))

    const prompt = selfReflectionTriagePrompt(frictionTel, { colleague_name: '同事甲', entrance: 'p2p' })
    assert.match(prompt, /绝不局限于产线测试/)

    const decision = parseSelfReflectionDecision(JSON.stringify({
      should_evolve: true,
      target: 'dafei',
      title: '出货查询补齐未挂INV出库明细与容错',
      module_hint: 'coo/data_tools.py',
      problem: 'get_customer_shipments 遇到未关联发票行触发 KeyError 且漏计未挂 INV 数量，需在 coo/data_tools.py 补齐兜底与分类汇总。',
    }))
    assert.equal(decision.should_evolve, true)
    assert.equal(decision.target, 'dafei')

    const t0 = 1700003000000
    assert.equal(canRunUserReflection(store, 'colleague-1', t0), true)
    markUserReflection(store, 'colleague-1', t0)
    assert.equal(canRunUserReflection(store, 'colleague-1', t0 + 60_000), false)
    assert.equal(canRunUserReflection(store, 'colleague-1', t0 + 11 * 60_000), true)

    const job = store.accept('colleague-1', 'feishu', 'ev-inv-1', '你算错了', t0)
    const enq = recordAndEnqueueReflection({
      store,
      savedTools,
      job,
      user: { id: 'colleague-1', name: '同事甲' },
      telemetry: frictionTel,
      decision,
      chatType: 'p2p',
      now: t0,
    })
    assert.equal(enq.queued, true)
    assert.ok(enq.gap_id >= 1)
    assert.ok(enq.job.event_id.startsWith('coo-review:self:'))

    // 3. Turn that ALREADY called propose_dafei_upgrade -> skipped (no duplicate self-evolve job)
    const alreadyEvents = [
      { type: 'user/message', data: { id: 'm-already' } },
      { type: 'tool/call', data: { name: 'propose_dafei_upgrade', callId: 'c3' } },
    ]
    const alreadyTel = extractTurnTelemetry({
      events: alreadyEvents,
      messageId: 'm-already',
      userPrompt: '你算错了，升级一下你自己',
      assistantOutput: '已提交 PR。',
    })
    assert.equal(alreadyTel.alreadyHandled, true)
    assert.equal(alreadyTel.shouldInspect, false)

    store.db.close()
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})
