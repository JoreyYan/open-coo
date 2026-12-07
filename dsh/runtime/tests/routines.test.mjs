/** The durable clock preserves the existing COO schedule without deployment-time broadcasts. */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { routineSlots, mailReviewSlots, reviewSlots, groupProgressSlot } from '../routines.mjs'

test('group progress uses one stable key throughout each twenty-minute window',()=>{
  const slot=time=>groupProgressSlot(Date.parse('2026-11-23T'+time+'+08:00'))
  assert.deepEqual(slot('10:00:00'),slot('10:19:59'))
  assert.equal(slot('10:20:00').run_at-slot('10:00:00').run_at,1200000)
  assert.notEqual(slot('10:39:59').event_id,slot('10:40:00').event_id)
})

test('COO review runs on every China hour from 8 to 23; 8:00 is full and 23:00 is the evening review',()=>{
  const at=value=>Date.parse('2026-10-26T'+value+':00+08:00')
  assert.deepEqual(reviewSlots(at('07:59'),at('08:00')).map(s=>[s.stamp,s.kind,s.evening]),[['2026-10-26 08:00','full',false]])
  assert.deepEqual(reviewSlots(at('08:59'),at('09:01')).map(s=>[s.kind,s.event_id]),[['delta','coo-review:2026-10-26 09:00']])
  assert.deepEqual(reviewSlots(at('22:59'),at('23:00')).map(s=>[s.kind,s.evening]),[['delta',true]])
  assert.deepEqual(reviewSlots(at('06:59'),at('07:00')),[],'no review outside 8-23')
  assert.deepEqual(reviewSlots(at('09:10'),at('09:50')),[],'no review between hours')
  assert.deepEqual(reviewSlots(at('09:00'),at('09:00')),[])
})

test('after a restart only the latest missed review runs, never a backlog',()=>{
  const at=value=>Date.parse('2026-10-26T'+value+':00+08:00')
  const slots=reviewSlots(at('09:58'),at('12:20'))
  assert.equal(slots.length,1);assert.equal(slots[0].stamp,'2026-10-26 12:00');assert.equal(slots[0].run_at,at('12:00'))
  assert.deepEqual(reviewSlots(at('09:58'),at('12:20'),{hours:[8,18]}),[],'only configured hours count')
  assert.equal(reviewSlots(at('07:00'),at('20:00'),{hours:[8,18]})[0].stamp,'2026-10-26 18:00')
  assert.throws(()=>reviewSlots(0,1,{hours:[24]}),/Invalid/)
})

test('COO routine times use China time and keep independent schedule and ingest switches',()=>{
  const at=Date.parse('2026-10-16T08:30:01+08:00')
  assert.deepEqual(routineSlots(at-60000,at).map(x=>x.action),['morning','schedule'])
  assert.deepEqual(routineSlots(at-60000,at,{scheduled:false}).map(x=>x.action),[])
  const poll=Date.parse('2026-10-16T12:07:01+08:00')
  assert.deepEqual(routineSlots(poll-60000,poll,{scheduled:false}).map(x=>x.action),['poll'])
  assert.deepEqual(routineSlots(poll-60000,poll,{ingest:false}).map(x=>x.action),['schedule'])
  const evening=Date.parse('2026-10-16T17:30:01+08:00')
  assert.deepEqual(routineSlots(evening-60000,evening).map(x=>x.action),['evening','schedule'])
  const sunday=Date.parse('2026-11-29T20:30:01+08:00')
  assert.deepEqual(routineSlots(sunday-60000,sunday).map(x=>x.action),['weekly-meeting','schedule'])
  const monday=Date.parse('2026-11-30T20:30:01+08:00')
  assert.deepEqual(routineSlots(monday-60000,monday).map(x=>x.action),['schedule'])
})

test('mail review runs at 8, 12, 15 and 18 China time with stable restart catch-up slots',()=>{
  const at=value=>Date.parse('2026-10-20T'+value+':00+08:00')
  assert.deepEqual(mailReviewSlots(at('07:59')),[])
  for (const [time,count] of [['08:00',1],['12:00',2],['15:00',3],['18:00',4],['23:59',4]]) {
    const slots=mailReviewSlots(at(time))
    assert.equal(slots.length,count)
    assert.equal(slots.at(-1).run_at,at(['08:00','12:00','15:00','18:00'][count-1]))
  }
  assert.deepEqual(mailReviewSlots(at('18:00')),mailReviewSlots(at('20:00')))
  assert.equal(new Set(mailReviewSlots(at('18:00')).map(s=>s.event_id)).size,4)
  assert.deepEqual(mailReviewSlots(at('18:00'),{scheduled:false}),[])
  assert.throws(()=>mailReviewSlots(at('18:00'),{hours:[8,8]}),/Invalid/)
})

test('first boot is quiet; restart retains deterministic slots and bounds missed periodic runs',()=>{
  const at=Date.parse('2026-10-16T08:30:31+08:00')
  assert.deepEqual(routineSlots(at,at),[])
  assert.deepEqual(routineSlots(at-120000,at),routineSlots(at-120000,at))
  assert.ok(routineSlots(at-86400000,at).length<=8)
  const slots=routineSlots(at-86400000,at)
  assert.equal(new Set(slots.map(x=>x.event_id)).size,slots.length)
})
