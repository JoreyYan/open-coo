import test from 'node:test'
import assert from 'node:assert/strict'
import { describeToolActivity, extractThoughtHeadline, LiveProgressTracker } from '../live-progress.mjs'

test('describeToolActivity translates tools and subagents into concise Chinese headlines', () => {
  const inv = describeToolActivity('get_inventory', { sku: 'ZB-1001' })
  assert.match(inv.headline, /正在查实时库存 · ZB-1001/)
  assert.equal(inv.shortStep, '查库存 · ZB-1001')

  const sub = describeToolActivity('delegate_subagents', {
    tasks: [{ role: '查库存' }, { role: '查品质单' }, { role: '查排产' }, { role: '查出货' }],
  })
  assert.match(sub.headline, /并行派出 4 个子代理查证（查库存 \/ 查品质单 \/ 查排产 等）/)

  const childTool = describeToolActivity('get_quality_issue', { issue_no: 'QI-20261125-01' }, { isSubagent: true })
  assert.match(childTool.headline, /⚡ 子代理核查：正在调阅品质议题 · QI-20261125-01/)
})

test('extractThoughtHeadline extracts clean Chinese summary headings and ignores raw JSON', () => {
  assert.equal(extractThoughtHeadline('**核对乐马库存差异**\n先看 ZB-1001'), '核对乐马库存差异')
  assert.equal(extractThoughtHeadline('Let us check inventory first.'), null)
  assert.equal(extractThoughtHeadline('先查询飞书周会文档与任务状态。然后比对。'), '先查询飞书周会文档与任务状态')
})

test('LiveProgressTracker throttles rapid tool updates, builds step trail, and stops cleanly', async () => {
  const sent = []
  let fakeNow = 10_000
  const tracker = new LiveProgressTracker({
    config: { sandbox: false, feishuSendUrl: 'http://127.0.0.1:8080/internal/dsh/delivery' },
    throttleMs: 1000,
    now: () => fakeNow,
    fetchImpl: async (url, init) => {
      sent.push({ url, body: JSON.parse(init.body) })
      return new Response(JSON.stringify({ success: true }))
    },
  })

  const job = { id: 'job-1', session_id: 'sess-1' }
  tracker.start(job, 'om_msg_1')

  // First report fires immediately
  tracker.report(job, '🔍 **正在查实时库存 · ZB-1001...**', '查库存 · ZB-1001')
  assert.equal(sent.length, 1)
  assert.equal(sent[0].body.origin_message_id, 'om_msg_1')
  assert.match(sent[0].body.note, /第 1 步（查库存 · ZB-1001）/)

  // Rapid second + third report within throttle window coalesce into trailing flush
  fakeNow += 200
  tracker.report(job, '🔬 **正在调阅品质议题 · QI-01...**', '读品质单 · QI-01')
  tracker.onStreamChunk('sess-1', { type: 'block-start', index: 0, blockType: 'text' })
  assert.equal(sent.length, 1, 'throttled within 1000ms window')

  // Stop cancels pending trailing timer so final reply is never overwritten
  await tracker.stop('job-1')
  await new Promise(r => setTimeout(r, 900))
  assert.equal(sent.length, 1, 'no stale progress push after stop()')
})
