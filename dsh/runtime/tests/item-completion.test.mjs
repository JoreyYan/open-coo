/** ERP-confirmed closure stops native follow-ups without requesting another human reply. */
import test from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,rmSync} from 'node:fs'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {Store} from '../store.mjs'
import {reconcileItemCompletion} from '../plugin.mjs'

const ref='T-20261025-001'
const proof={verified:true,ref,status:'done',task:{task_no:ref,status:'done',done_note:'北磁工位参数v10及协商记录已核实'}}

function fixture(t) {
  const dir=mkdtempSync(join(tmpdir(),'soai-item-completion-')),store=new Store(join(dir,'state.sqlite'))
  t.after(()=>{store.close();rmSync(dir,{recursive:true,force:true})})
  const origin=store.accept('boss','browser','origin','原交办',0)
  store.complete(store.claim('worker',0,10000,3),'worker','已登记',{notify:false})
  const item=store.saveItem('boss',origin.session_id,{ref,title:'核实磁芯标准',owner_id:'quality',
    owner_name:'品质',owner_email:'quality@example.invalid',due_at:'2026-10-28',next_nudge_at:1000},900)
  store.scheduleItem(item)
  const job=store.claim('worker',1000,10000,3)
  assert.equal(job.item_id,item.id)
  const pending=store.accept('boss','browser','another-followup','待跑催办',5000,item.id)
  return {store,item,job,pending}
}

test('verified ERP closure atomically stores proof, closes the item, and silently cancels pending follow-ups',async t=>{
  const {store,item,job,pending}=fixture(t)
  const result=await reconcileItemCompletion(store,job,'worker',async actual=>{
    assert.equal(actual,ref);return proof
  },2000)
  assert.equal(result.completed,true)
  const closed=store.item(item.id)
  assert.equal(closed.state,'closed');assert.equal(closed.next_nudge_at,null)
  assert.equal(closed.due_at,item.due_at);assert.equal(closed.owner_id,item.owner_id)
  assert.deepEqual(JSON.parse(closed.close_reason),proof)
  assert.equal(closed.history.at(-1).by,'system:erp-closure')
  assert.equal(store.job(job.id).state,'done')
  assert.equal(store.job(pending.id).state,'cancelled')
  assert.equal(store.scheduleItem(closed),null)
  assert.equal(store.db.prepare('SELECT count(*) n FROM deliveries').get().n,0)
})

test('unverified ERP state preserves the item and lets its existing turn continue',async t=>{
  const {store,item,job,pending}=fixture(t)
  const result=await reconcileItemCompletion(store,job,'worker',async()=>({...proof,verified:false,status:'open'}),2000)
  assert.equal(result.handled,false)
  assert.deepEqual(store.item(item.id),item)
  assert.equal(store.job(job.id).state,'running')
  assert.equal(store.job(pending.id).state,'pending')
})

test('failed or mismatched ERP verification cannot close an item or complete its job',async t=>{
  const {store,item,job,pending}=fixture(t)
  await assert.rejects(()=>reconcileItemCompletion(store,job,'worker',async()=>{throw Error('read unavailable')},2000),/read unavailable/)
  await assert.rejects(()=>reconcileItemCompletion(store,job,'worker',async()=>({...proof,ref:'T-20261025-002'}),2000),/reference did not match/)
  assert.deepEqual(store.item(item.id),item)
  assert.equal(store.job(job.id).state,'running')
  assert.equal(store.job(pending.id).state,'pending')
})

for (const state of ['closed','dropped']) test(`a concurrent ${state} decision retains its own evidence and history`,async t=>{
  const {store,item,job}=fixture(t)
  let terminal
  const result=await reconcileItemCompletion(store,job,'worker',async()=>{
    terminal=store.changeItem(item.id,'human',{state,evidence:'人工已核查的原结论'},1500)
    return proof
  },2000)
  assert.equal(result.completed,true)
  assert.deepEqual(store.item(item.id),terminal)
  assert.equal(store.job(job.id).state,'done')
  assert.equal(store.db.prepare('SELECT count(*) n FROM deliveries').get().n,0)
})

test('an expired or replaced job lease cannot change the item',async t=>{
  const {store,item,job,pending}=fixture(t)
  const expired=await reconcileItemCompletion(store,job,'worker',async()=>proof,11000)
  assert.equal(expired.completed,false)
  store.db.prepare('UPDATE jobs SET owner=? WHERE id=?').run('replacement',job.id)
  const replaced=await reconcileItemCompletion(store,job,'worker',async()=>proof,2000)
  assert.equal(replaced.completed,false)
  assert.deepEqual(store.item(item.id),item)
  assert.equal(store.job(pending.id).state,'pending')
})

test('a local closure failure rolls back job completion and leaves follow-ups intact',async t=>{
  const {store,item,job,pending}=fixture(t)
  store.changeItemWithinTransaction=()=>{throw Error('local closure failed')}
  await assert.rejects(()=>reconcileItemCompletion(store,job,'worker',async()=>proof,2000),/local closure failed/)
  assert.deepEqual(store.item(item.id),item)
  assert.equal(store.job(job.id).state,'running')
  assert.equal(store.job(pending.id).state,'pending')
  assert.equal(store.db.prepare('SELECT count(*) n FROM deliveries').get().n,0)
})

function queuedNotices(store,item) {
  const keys={followup:'item-followup:'+item.id+':old-proof',assignment:'item-assignment:'+item.id,
    sent:'item-followup:'+item.id+':already-sent',other:'item-followup:'+item.id+'-other:proof',
    result:'business-result:'+item.id}
  for (const key of Object.values(keys)) store.notify(key,'quality','feishu',key)
  const sent=store.deliveries('quality').find(row=>row.job_id===keys.sent)
  store.acknowledge(sent.id,'quality')
  return keys
}

function noticeStates(store) {
  return Object.fromEntries(store.deliveries('quality').map(row=>[row.job_id,row.state]))
}

test('ERP closure cancels only this item\'s unsent reminders and assignment',async t=>{
  const {store,item,job}=fixture(t),keys=queuedNotices(store,item)
  await reconcileItemCompletion(store,job,'worker',async()=>proof,2000)
  const states=noticeStates(store)
  assert.equal(states[keys.followup],'cancelled')
  assert.equal(states[keys.assignment],'cancelled')
  assert.equal(states[keys.sent],'delivered')
  assert.equal(states[keys.other],'pending')
  assert.equal(states[keys.result],'pending')
  assert.deepEqual(store.pendingDeliveries().map(row=>row.job_id).sort(),[keys.other,keys.result].sort())
})

for (const state of ['closed','dropped']) test(`manual ${state} also cancels unsent native reminders`,t=>{
  const {store,item,pending}=fixture(t),keys=queuedNotices(store,item)
  store.changeItem(item.id,'human',{state,evidence:'人工结论'},2000)
  const states=noticeStates(store)
  assert.equal(store.job(pending.id).state,'cancelled')
  assert.equal(states[keys.followup],'cancelled')
  assert.equal(states[keys.assignment],'cancelled')
  assert.equal(states[keys.sent],'delivered')
  assert.equal(states[keys.other],'pending')
  assert.equal(states[keys.result],'pending')
})

test('a delivery cancellation failure rolls back item closure, job completion, and notices',async t=>{
  const {store,item,job,pending}=fixture(t),keys=queuedNotices(store,item),before=noticeStates(store)
  const cancel=store.cancelItemFollowupsWithinTransaction.bind(store)
  store.cancelItemFollowupsWithinTransaction=(...args)=>{cancel(...args);throw Error('cancel failed')}
  await assert.rejects(()=>reconcileItemCompletion(store,job,'worker',async()=>proof,2000),/cancel failed/)
  assert.deepEqual(store.item(item.id),item)
  assert.equal(store.job(job.id).state,'running')
  assert.equal(store.job(pending.id).state,'pending')
  assert.deepEqual(noticeStates(store),before)
  assert.equal(noticeStates(store)[keys.followup],'pending')
})

test('changing an open item preserves its queued notices',t=>{
  const {store,item}=fixture(t),keys=queuedNotices(store,item),before=noticeStates(store)
  store.changeItem(item.id,'human',{state:'waiting',next_nudge_at:9000},2000)
  assert.deepEqual(noticeStates(store),before)
  assert.equal(noticeStates(store)[keys.followup],'pending')
})

test('a stale delivery pass skips reminders cancelled while another message was sending',t=>{
  const {store,item}=fixture(t),keys=queuedNotices(store,item)
  const snapshot=store.pendingDeliveries()
  store.changeItem(item.id,'human',{state:'closed',evidence:'业务已完成'},2000)
  const stillPending=snapshot.filter(row=>store.deliveryPending(row.id)).map(row=>row.job_id)
  assert.deepEqual(stillPending.sort(),[keys.other,keys.result].sort())
  assert.equal(snapshot.find(row=>row.job_id===keys.followup).state,'pending')
})
