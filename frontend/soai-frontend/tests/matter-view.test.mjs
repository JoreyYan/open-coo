import test from 'node:test'
import assert from 'node:assert/strict'
import { importedReports, messageRecord, verificationLabel, sourceLink, readMatterResponse } from '../src/app/erp/coo/matters/model.ts'

const item = () => ({task:{status:'done'},matter:{plan:{criteria:[{id:'delivery'}]}},verification:{state:'satisfied'},latest_verification:{current:true,all_met:true,results:[{criterion_id:'delivery',result:'met',source_event_ids:['event']}]}})
test('ERP done and an empty plan do not mean verified business completion', () => {
  const row=item();row.matter.plan={}
  assert.equal(verificationLabel(row).tone,'neutral')
  assert.notEqual(verificationLabel(row).label,'完成条件已满足')
})
test('history text retains original registration instead of substituting the import time',()=>{
  const event={recorded_at:'2026-11-13T10:00:00Z',payload:{reports:[{original_recorded_at:'2026-11-01T09:00:00Z',original_actor:'钱立新',report:{text:'已催交期',waiting_on:'供应商承诺日期'}},null]}}
  assert.deepEqual(importedReports(event),[{text:'已催交期',waiting:'供应商承诺日期',recordedAt:'2026-11-01T09:00:00Z',actor:'钱立新'}])
})
test('a captured message version preserves its original text without claiming an edit time',()=>{
  const event={kind:'message_received',occurred_at:null,recorded_at:'2026-11-13T10:00:00Z',payload:{record:{text:'供应商回复：\n周五补货'},original_sent_at:'2026-11-01T09:00:00Z'}}
  assert.deepEqual(messageRecord(event),{text:'供应商回复：\n周五补货',sentAt:'2026-11-01T09:00:00Z',capturedAt:'2026-11-13T10:00:00Z'})
  assert.equal(event.occurred_at,null)
})
test('all criteria require current verification and original evidence references', () => {
  assert.equal(verificationLabel(item()).tone,'good')
  for(const change of [r=>r.latest_verification.current=false,r=>r.latest_verification=null,r=>r.latest_verification.results[0].source_event_ids=[],r=>r.matter.plan.criteria.push({id:'unverified'}),r=>r.latest_verification.results[0].result='unknown']) {
    const row=item();change(row);assert.notEqual(verificationLabel(row).tone,'good')
  }
})
test('unsafe links and failed or malformed reads never appear as valid evidence or empty success', async()=>{
  assert.equal(sourceLink('javascript:alert(1)'),undefined)
  assert.equal(sourceLink('https://example.invalid/evidence'),'https://example.invalid/evidence')
  for(const [value,status] of [[{success:false,error:'暂不可用'},503],[{success:true,people:[]},200],[{success:true,events:[]},200]]) {
    await assert.rejects(readMatterResponse(new Response(JSON.stringify(value),{status}), 'events' in value))
  }
  const value={success:true,people:[],items:[]}
  assert.deepEqual(await readMatterResponse(new Response(JSON.stringify(value)),false),value)
})
