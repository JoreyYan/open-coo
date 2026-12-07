/** The injected clock is Beijing time regardless of the server's own time zone. */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { turnClock } from '../turn-clock.mjs'

test('turn clock prints the Beijing date, weekday and minute',()=>{
  // 16:30 UTC on Friday is already 00:30 on Saturday in Beijing.
  assert.equal(turnClock(new Date('2026-10-23T16:30:00Z')),'本轮开始于北京时间 2026-10-24 星期六 00:30')
  assert.equal(turnClock(new Date('2026-10-26T01:05:59Z')),'本轮开始于北京时间 2026-10-26 星期一 09:05')
})
