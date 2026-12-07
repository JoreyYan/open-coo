/** Quiet hours hold proactive messages overnight (China time) and never hold replies to live messages. */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { parseQuietHours, quietUntil, isLiveReply, holdDelivery } from '../quiet-hours.mjs'

// 2026-10-24 22:00 China time = 14:00 UTC
const at = (day, hh, mm) => Date.UTC(2026, 9, day, hh - 8, mm)

test('window crossing midnight ends at the next 08:30 China time', () => {
  const spec = '21:00-08:30'
  assert.equal(quietUntil(at(24, 22, 0), spec), at(25, 8, 30))
  assert.equal(quietUntil(at(25, 4, 3), spec), at(25, 8, 30))
  assert.equal(quietUntil(at(24, 21, 0), spec), at(25, 8, 30))
  assert.equal(quietUntil(at(25, 8, 30), spec), null)
  assert.equal(quietUntil(at(25, 12, 0), spec), null)
  assert.equal(quietUntil(at(24, 20, 59), spec), null)
})

test('daytime windows and invalid specs', () => {
  assert.equal(quietUntil(at(25, 13, 0), '12:00-14:00'), at(25, 14, 0))
  assert.equal(quietUntil(at(25, 14, 0), '12:00-14:00'), null)
  for (const bad of ['21-8', '24:00-08:00', '21:00-21:00', '', null]) assert.throws(() => parseQuietHours(bad))
})

test('only replies to someone who wrote to SOAI are live', () => {
  assert.equal(isLiveReply({ source: 'feishu', event_id: 'ev_123', item_id: null }), true)
  assert.equal(isLiveReply({ source: 'erp', event_id: 'erp-msg-9', item_id: null }), true)
  assert.equal(isLiveReply({ source: 'feishu', event_id: 'task-reply:ev_1:T-1', item_id: null }), true)
  for (const event_id of ['erp-task:T-20261025-001:1', 'task-private-reply:x', 'followup:i1:2', 'routine:a', 'coo-review:2026-10-25T08'])
    assert.equal(isLiveReply({ source: 'feishu', event_id, item_id: null }), false, event_id)
  assert.equal(isLiveReply({ source: 'feishu', event_id: 'ev_1', item_id: 'item-1' }), false)
  assert.equal(isLiveReply({ source: 'system', event_id: 'ev_1', item_id: null }), false)
  assert.equal(isLiveReply(null), false)   // notification keys like coo:, coo-digest:, business: have no job
})

test('hold applies only inside the window and only to proactive messages', () => {
  const night = at(25, 4, 3), day = at(25, 10, 0)
  const proactive = { source: 'feishu', event_id: 'erp-task:T-1:1', item_id: null }
  const live = { source: 'feishu', event_id: 'ev_1', item_id: null }
  assert.equal(holdDelivery(proactive, night, '21:00-08:30'), true)
  assert.equal(holdDelivery(null, night, '21:00-08:30'), true)
  assert.equal(holdDelivery(live, night, '21:00-08:30'), false)
  assert.equal(holdDelivery(proactive, day, '21:00-08:30'), false)
  assert.equal(holdDelivery(proactive, night, undefined), false)
})
