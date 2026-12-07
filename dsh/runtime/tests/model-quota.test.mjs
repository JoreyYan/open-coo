/** A shared model outage preserves work across channels without replaying business writes or flooding notices. */
import test from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync} from 'node:fs'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {Store} from '../store.mjs'
import {TaskWork} from '../task-work.mjs'
import {sandboxUsers} from '../sandbox-setup.mjs'
import {directoryFailureNoticeKey} from '../directory-outage.mjs'
import {ModelQuotaRecovery,MODEL_QUOTA_MESSAGE,isModelQuota,quotaFailureNoticeKey} from '../model-quota.mjs'

const options={baseUrl:'https://api.deepseek.com/v1',model:'deepseek-v4-flash',checkMs:900000}
function fixture(t) {
  const store=new Store(join(mkdtempSync(join(tmpdir(),'soai-model-quota-')),'state.sqlite'))
  t.after(()=>store.close())
  return {store,quota:new ModelQuotaRecovery(store,options)}
}
const status=(now,changes={})=>({provider:'deepseek-official',base_url:'https://api.deepseek.com',model:options.model,
  checked_at:now,verified:true,is_available:true,...changes})

test('only exact model quota pauses work, preserving original message, effect and lease ownership',t=>{
  const {store,quota}=fixture(t),job=store.accept('boss','erp','human','original',0)
  store.message(job,()=>({id:'original-input',content:[]}));store.beginEffect('original-write',{job_id:job.id,name:'erp_execute_write'})
  const claimed=store.claim('worker',1,1000,3)
  for(const error of ['dsh request failed: RATE_LIMIT','ERP write rejected','QUOTA','quota exceeded']) {
    assert.equal(quota.pause(claimed,'worker',new Error(error),2),false)
    assert.equal(quota.paused(),false)
  }
  assert.equal(isModelQuota(new Error(MODEL_QUOTA_MESSAGE)),true)
  quota.pause(claimed,'wrong-owner',new Error(MODEL_QUOTA_MESSAGE),2)
  assert.equal(store.job(job.id).state,'running')
  quota.pause(claimed,'worker',new Error(MODEL_QUOTA_MESSAGE),2)
  assert.equal(store.job(job.id).state,'pending');assert.equal(store.job(job.id).attempts,0)
  assert.equal(JSON.parse(store.job(job.id).message_json).id,'original-input')
  assert.equal(store.effect('original-write').state,'pending')
  assert.throws(()=>quota.assertReady(),/QUOTA/)
  const audit=store.state('model-quota-recovery:'+job.id)
  quota.pause(claimed,'worker',new Error(MODEL_QUOTA_MESSAGE),3)
  assert.equal(store.state('model-quota-recovery:'+job.id),audit)
  quota.notify(sandboxUsers.filter(u=>u.roles.includes('admin')));quota.notify(sandboxUsers.filter(u=>u.roles.includes('admin')))
  assert.equal(store.pendingDeliveries().length,1)
})

test('historical quota failures recover once, retain sent notices and preserve unrelated failures and cancellations',t=>{
  const {store,quota}=fixture(t),jobs=[]
  for(const source of ['system','feishu','erp','business-mail']) {
    const job=store.accept(source==='system'?'system:coo':'boss',source,'original-'+source,'{}',10)
    store.db.prepare("update jobs set state='failed',attempts=3,error=?,result='retained output' where id=?").run(MODEL_QUOTA_MESSAGE,job.id)
    jobs.push(job)
    for(const key of ['failed:'+job.id,'routine-failed:'+job.id+':boss','business-mail-failed:'+job.id+':boss'])store.notify(key,'boss','feishu','quota warning')
  }
  const sent=store.pendingDeliveries()[0];store.acknowledge(sent.id,'boss')
  store.state('directory-recovery:'+jobs[0].id,JSON.stringify({state:'failed',error:'old directory outage'}))
  store.notify(directoryFailureNoticeKey(store,jobs[0],'failed:'+jobs[0].id,MODEL_QUOTA_MESSAGE),'boss','feishu','quota after directory')
  const unrelated=store.accept('boss','erp','business-failure','failure',0)
  store.db.prepare("update jobs set state='failed',error='ERP write rejected' where id=?").run(unrelated.id)
  store.notify('failed:'+unrelated.id,'boss','feishu','actual failure')
  const cancelled=store.accept('boss','feishu','cancelled','cancelled',0);store.cancel(cancelled.id,'boss')
  store.db.prepare('update jobs set error=? where id=?').run(MODEL_QUOTA_MESSAGE,cancelled.id)
  assert.equal(quota.recover(100),4)
  for(const job of jobs) {
    const value=store.job(job.id)
    assert.equal(value.state,'pending');assert.equal(value.attempts,2)
    assert.equal(value.session_id,job.session_id);assert.equal(value.result,'retained output')
  }
  assert.equal(quota.recover(200),0)
  assert.equal(store.job(unrelated.id).state,'failed');assert.equal(store.job(cancelled.id).state,'cancelled')
  assert.equal(store.db.prepare('select state from deliveries where id=?').get(sent.id).state,'delivered')
  assert.deepEqual(store.pendingDeliveries().map(d=>d.job_id),['failed:'+unrelated.id])
})

test('periodic empty scans coalesce while manual jobs and distinct routine options remain',t=>{
  const {store,quota}=fixture(t)
  const make=(event,input,at)=>{
    const job=store.accept('system:coo','system',event,JSON.stringify(input),at)
    store.db.prepare("update jobs set state='failed',error=?,attempts=3 where id=?").run(MODEL_QUOTA_MESSAGE,job.id);return job
  }
  const old=make('routine:schedule:old',{action:'schedule',options:{}},1),latest=make('routine:schedule:new',{action:'schedule',options:{}},2)
  const manual=make('manual',{action:'schedule',options:{}},3),specific=make('routine:schedule:options',{action:'schedule',options:{dry:true}},4)
  const morning=make('morning',{action:'morning',options:{}},5)
  quota.recover(10)
  assert.equal(store.job(old.id).state,'cancelled')
  for(const job of [latest,manual,specific,morning])assert.equal(store.job(job.id).state,'pending')
})

test('obsolete native and completed ERP continuations do not revive, but human requests keep their original IDs',t=>{
  const {store,quota}=fixture(t),tasks=new TaskWork(store,1000),ref='T-20261019-014'
  tasks.sync([{task_no:ref,title:'SOP',owner:'验收负责人',status:'done'}],sandboxUsers,100)
  const origin=store.accept('boss','feishu','origin','original',0)
  const item=store.saveItem('boss',origin.session_id,{ref,title:'SOP',owner_email:'boss@example.invalid',owner_name:'验收负责人',owner_id:'boss',next_nudge_at:100})
  const old=store.scheduleItem(item),human=store.accept('boss','erp','human-request','read task history',10,null,{task_no:ref})
  for(const job of [old,human])store.db.prepare("update jobs set state='failed',error=?,attempts=3 where id=?").run(MODEL_QUOTA_MESSAGE,job.id)
  quota.recover(200)
  assert.equal(store.job(old.id).state,'cancelled');assert.equal(store.job(human.id).state,'pending')
})

test('account checks persist their cadence across restart and only fresh verified same-account availability resumes work',async t=>{
  const {store,quota}=fixture(t),now=Date.now();quota.record(new Error(MODEL_QUOTA_MESSAGE),now)
  let calls=0
  await quota.check(async request=>{calls++;assert.deepEqual(request,{operation:'model_status',base_url:options.baseUrl,model:options.model});return status(now,{is_available:false})},now)
  const restarted=new ModelQuotaRecovery(store,options)
  await restarted.check(async()=>{throw new Error('must not probe')},now+899999)
  assert.equal(calls,1);assert.equal(restarted.paused(),true)
  const makeDue=()=>store.state('model-quota-outage',JSON.stringify({...restarted.episode(),next_check_at:Date.now()}))
  for(const changes of [{verified:false},{is_available:'true'},{is_available:null},{provider:'other'},
    {base_url:'https://other.invalid'},{model:'other'},{checked_at:now-2000},{checked_at:now+1e9}]) {
    makeDue()
    await restarted.check(async()=>status(Date.now(),changes))
    assert.equal(restarted.paused(),true)
  }
  makeDue();await restarted.check(async()=>{throw new Error('status network failed')})
  assert.equal(restarted.paused(),true)
  const firstId=restarted.episode().id
  makeDue();await restarted.check(async()=>status(Date.now()))
  assert.equal(restarted.paused(),false)
  restarted.succeeded(restarted.attempt())
  quota.record(new Error(MODEL_QUOTA_MESSAGE),Date.now());assert.notEqual(quota.episode().id,firstId)
})

test('available balance followed by another quota error keeps the same incident and probe deadline',async t=>{
  const {store,quota}=fixture(t),now=Date.now();quota.record(new Error(MODEL_QUOTA_MESSAGE),now)
  quota.notify([sandboxUsers[0]])
  const firstId=quota.episode().id
  await quota.check(async()=>status(Date.now()),now)
  const attempt=quota.attempt()
  const nextCheck=quota.episode().next_check_at
  quota.record(new Error(MODEL_QUOTA_MESSAGE),now+1)
  quota.notify([sandboxUsers[0]])
  assert.equal(quota.paused(),true);assert.equal(quota.episode().id,firstId)
  assert.equal(quota.episode().next_check_at,nextCheck);assert.equal(store.pendingDeliveries().length,1)
  await quota.check(async()=>{throw new Error('must not generate or probe again')},now+899999)
  assert.equal(quota.episode().last_check_at,now)
  quota.succeeded(attempt);assert.equal(quota.episode().model_succeeded_at,undefined,'an in-flight completion cannot release a renewed pause')
  store.state('model-quota-outage',JSON.stringify({...quota.episode(),next_check_at:Date.now()}))
  await quota.check(async()=>status(Date.now()))
  quota.succeeded(attempt);assert.equal(quota.episode().model_succeeded_at,undefined,'the prior resumption cannot confirm a later one')
  quota.succeeded(quota.attempt());assert.ok(quota.episode().model_succeeded_at)
})

test('simultaneous balance checks share one read and never issue a generation probe',async t=>{
  const {quota}=fixture(t);quota.record(new Error(MODEL_QUOTA_MESSAGE))
  let finish,calls=0
  const read=request=>{calls++;assert.equal(request.operation,'model_status');return new Promise(resolve=>{finish=resolve})}
  const first=quota.check(read),second=quota.check(read)
  assert.equal(calls,1);finish(status(Date.now()));await Promise.all([first,second])
  assert.equal(quota.paused(),false)
})

test('a real business failure after quota recovery gets a new notice without losing the first incident audit',async t=>{
  const {store,quota}=fixture(t),job=store.accept('boss','feishu','human','original',0,null,{chat_id:'oc_original',message_id:'om_original',chat_type:'group'})
  store.db.prepare("update jobs set state='failed',error=?,attempts=3 where id=?").run(MODEL_QUOTA_MESSAGE,job.id)
  store.notify('failed:'+job.id,'boss','feishu','old sent notice');const sent=store.pendingDeliveries()[0];store.acknowledge(sent.id,'boss')
  quota.recover(1);const audit=store.state('model-quota-recovery:'+job.id)
  const claimed=store.claim('worker',2,1000,3);quota.pause(claimed,'worker',new Error(MODEL_QUOTA_MESSAGE),3)
  assert.equal(store.state('model-quota-recovery:'+job.id),audit)
  const resumed=store.claim('worker',4,1000,3);store.fail(resumed,'worker','actual ERP failure',5,true)
  const key=quotaFailureNoticeKey(store,resumed,'failed:'+job.id,'actual ERP failure')
  assert.match(key,/:after-model-quota:/);assert.equal(store.pendingDeliveries()[0].job_id,key)
  quota.recover(6);assert.equal(store.pendingDeliveries()[0].job_id,key)
  assert.equal(store.db.prepare('select state from deliveries where id=?').get(sent.id).state,'delivered')
  assert.equal(JSON.parse(store.job(job.id).context_json).chat_id,'oc_original')
})

test('when primary provider is gemini-official, stale DeepSeek quota outage clears on recover and never freezes chat',t=>{
  const {store,quota:dsQuota}=fixture(t)
  const chatJob=store.accept('boss','feishu','om_stuck_card','这种数量有多少？',10,null,{chat_id:'oc_main',message_id:'om_stuck_card',chat_type:'group'})
  const bgJob=store.accept('boss','feishu','erp-task:T-1','bg',11)
  const claimed=store.claim('worker',12,1000,3,'background')
  assert.equal(dsQuota.pause(claimed,'worker',new Error(MODEL_QUOTA_MESSAGE),13),true)
  assert.equal(dsQuota.paused(),true)

  // Reboot with primary provider = gemini-official
  const geminiQuota=new ModelQuotaRecovery(store,{provider:'gemini-official',baseUrl:'https://api.deepseek.com/anthropic',model:'gemini-4-neon',checkMs:900000})
  assert.equal(geminiQuota.paused(),false)
  geminiQuota.recover(20)
  assert.equal(Boolean(geminiQuota.episode()?.recovered_at),true)
  assert.equal(store.job(chatJob.id).state,'pending')
  assert.equal(store.job(bgJob.id).state,'pending')
  assert.equal(store.job(bgJob.id).error,null)

  // Even if a fallback DeepSeek call throws MODEL_QUOTA_MESSAGE, geminiQuota never pauses
  const chatClaimed=store.claim('worker',21,1000,3,'chat')
  assert.equal(chatClaimed.id,chatJob.id)
  assert.equal(geminiQuota.pause(chatClaimed,'worker',new Error(MODEL_QUOTA_MESSAGE),22),false)
  assert.equal(geminiQuota.paused(),false)
})
