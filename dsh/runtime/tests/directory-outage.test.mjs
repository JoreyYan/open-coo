/** Identity expiry pauses original work and never turns periodic scans into repeated business failures. */
import test from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,writeFileSync} from 'node:fs'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {Store} from '../store.mjs'
import {TaskWork} from '../task-work.mjs'
import {identities,identity} from '../config.mjs'
import {sandboxUsers} from '../sandbox-setup.mjs'
import {DIRECTORY_STALE_MESSAGE,DirectoryStaleError,recoverDirectoryJobs,pauseDirectoryJob,coalesceDirectorySchedules,directoryFailureNoticeKey} from '../directory-outage.mjs'

function fixture(t) {
  const dir=mkdtempSync(join(tmpdir(),'soai-directory-outage-')),store=new Store(join(dir,'state.sqlite'))
  t.after(()=>store.close())
  return {dir,store}
}

test('expired identity data remains unusable and fresh data still checks membership',t=>{
  const {dir}=fixture(t),path=join(dir,'identities.json'),config={sandbox:false,identitiesPath:path,identityMaxAgeMs:1000}
  writeFileSync(path,JSON.stringify({updated_at:Date.now()-2000,users:sandboxUsers}))
  assert.throws(()=>identities(config),DirectoryStaleError)
  assert.throws(()=>identity(config,'boss'),/access is suspended/)
  writeFileSync(path,JSON.stringify({updated_at:Date.now(),users:sandboxUsers.map(p=>({...p,active:false}))}))
  assert.throws(()=>identity(config,'boss'),/revoked/)
})

test('legacy directory failures retain original sessions and refund only one attempt exactly once',t=>{
  const {store}=fixture(t),rows=[]
  for(const source of ['system','feishu','erp','business-mail']) {
    const job=store.accept(source==='system'?'system:coo':'boss',source,'original-'+source,'original arguments',10)
    store.db.prepare("update jobs set state='failed',attempts=3,error=?,result='retained result' where id=?").run(DIRECTORY_STALE_MESSAGE,job.id)
    rows.push(job)
    store.notify('failed:'+job.id,'boss','feishu','stale warning')
    store.notify('routine-failed:'+job.id+':boss','boss','feishu','stale routine warning')
    store.notify('business-mail-failed:'+job.id+':boss','boss','feishu','stale mail warning')
  }
  const other=store.accept('system:coo','system','real-failure','{}',10)
  store.db.prepare("update jobs set state='failed',attempts=3,error='ERP write rejected' where id=?").run(other.id)
  store.notify('routine-failed:'+other.id+':boss','boss','feishu','real failure')
  const sent=store.pendingDeliveries().find(d=>d.job_id==='failed:'+rows[0].id)
  store.acknowledge(sent.id,'boss')
  const cancelled=store.accept('boss','feishu','cancelled','cancelled work',10)
  store.cancel(cancelled.id,'boss')
  store.db.prepare('update jobs set error=? where id=?').run(DIRECTORY_STALE_MESSAGE,cancelled.id)
  assert.equal(recoverDirectoryJobs(store,100),4)
  for(const job of rows) {
    const row=store.job(job.id)
    assert.equal(row.state,'pending');assert.equal(row.attempts,2)
    assert.equal(row.session_id,job.session_id);assert.equal(row.prompt,job.prompt)
    assert.equal(row.result,'retained result');assert.equal(row.error,DIRECTORY_STALE_MESSAGE)
    assert.equal(JSON.parse(store.state('directory-recovery:'+job.id)).attempts,3)
  }
  assert.equal(recoverDirectoryJobs(store,200),0)
  assert.equal(store.job(rows[0].id).attempts,2)
  assert.equal(store.job(other.id).state,'failed');assert.equal(store.job(cancelled.id).state,'cancelled')
  assert.equal(store.db.prepare('select state from deliveries where id=?').get(sent.id).state,'delivered')
  assert.deepEqual(store.pendingDeliveries().map(row=>row.job_id),['routine-failed:'+other.id+':boss'])
})

test('expiry during a running job pauses it without consuming another attempt or producing a notification',t=>{
  const {store}=fixture(t),job=store.accept('boss','feishu','human','original instruction',0)
  const claimed=store.claim('worker',1,100,3)
  assert.equal(pauseDirectoryJob(store,claimed,'wrong',new DirectoryStaleError(),2),true)
  assert.equal(store.job(job.id).state,'running')
  assert.equal(pauseDirectoryJob(store,claimed,'worker',new Error('ERP failure'),2),false)
  assert.equal(pauseDirectoryJob(store,claimed,'worker',new DirectoryStaleError(),2),true)
  assert.equal(store.job(job.id).state,'pending');assert.equal(store.job(job.id).attempts,0)
  assert.equal(store.pendingDeliveries().length,0)
  assert.equal(store.claim('next-worker',3,100,3).id,job.id)
})

test('a real failure after directory recovery gets one new notice while original outage audit and sent notices remain',t=>{
  const {store}=fixture(t),job=store.accept('boss','feishu','original','原群交办',0,null,{chat_type:'group',chat_id:'oc_original',message_id:'om_original'})
  store.db.prepare("update jobs set state='failed',error=?,attempts=3 where id=?").run(DIRECTORY_STALE_MESSAGE,job.id)
  store.notify('failed:'+job.id,'boss','feishu','old stale notice')
  store.acknowledge(store.pendingDeliveries()[0].id,'boss')
  recoverDirectoryJobs(store,100)
  const originalAudit=store.state('directory-recovery:'+job.id)
  const claimed=store.claim('worker',101,100,3)
  pauseDirectoryJob(store,claimed,'worker',new DirectoryStaleError(),102)
  assert.equal(store.state('directory-recovery:'+job.id),originalAudit)
  const resumed=store.claim('worker',103,100,3)
  store.fail(resumed,'worker','actual business failure',104,true)
  const key=directoryFailureNoticeKey(store,resumed,'failed:'+job.id,'actual business failure')
  assert.match(key,/:after-directory:/)
  assert.equal(store.pendingDeliveries()[0].job_id,key)
  for(const prefix of ['routine-failed:','business-mail-failed:']) {
    const original=prefix+job.id+':boss'
    store.notify(original,'boss','feishu','stale pending')
    const changed=directoryFailureNoticeKey(store,resumed,original,'actual business failure')
    store.notify(changed,'boss','feishu','actual failure')
    store.notify(changed,'boss','feishu','actual failure')
  }
  recoverDirectoryJobs(store,105)
  assert.equal(store.pendingDeliveries().length,3,'new real failures survive cleanup and duplicate notification attempts')
  assert.ok(store.pendingDeliveries().every(row=>row.job_id.includes(':after-directory:')))
  assert.equal(store.db.prepare('select state from deliveries where job_id=?').get('failed:'+job.id).state,'delivered')
})

test('only empty unexecuted periodic scans coalesce; manual options, running work and real failures remain',t=>{
  const {store}=fixture(t)
  const add=(event,options={},action='schedule',who='system:coo',when=10)=>store.accept(who,'system',event,JSON.stringify({action,options}),when)
  const old=add('routine:schedule:old'),latest=add('routine:schedule:latest',{},'schedule','system:coo',20)
  const manual=add('manual-schedule'),specific=add('routine:schedule:specific',{task_id:'one'})
  const morning=add('routine:morning:one',{},'morning'),post=add('routine:post:one',{},'post')
  const running=add('routine:schedule:running'),realFailure=add('routine:schedule:real-failure')
  store.db.prepare("update jobs set state='running',attempts=1 where id=?").run(running.id)
  store.db.prepare("update jobs set attempts=1,error='business failed' where id=?").run(realFailure.id)
  assert.equal(coalesceDirectorySchedules(store),1)
  assert.equal(store.job(old.id).state,'cancelled');assert.equal(store.job(latest.id).state,'pending')
  assert.equal(JSON.parse(store.job(old.id).result).replacement_job_id,latest.id)
  for(const row of [manual,specific,morning,post,realFailure]) assert.equal(store.job(row.id).state,'pending')
  assert.equal(store.job(running.id).state,'running');assert.equal(coalesceDirectorySchedules(store),0)
})

for(const laterState of ['pending','running','done','failed']) test(`later ${laterState} ERP work supersedes an old native follow-up for the exact same matter`,t=>{
  const {store}=fixture(t),tasks=new TaskWork(store,1000),ref='T-20261019-014'
  tasks.sync([{task_no:ref,title:'SOP',owner:'验收负责人',status:'open'}],sandboxUsers,100)
  const origin=store.accept('boss','feishu','original-message','原交办',10)
  const item=store.saveItem('boss',origin.session_id,{ref,title:'SOP',owner_email:'boss@example.invalid',owner_name:'验收负责人',
    owner_id:'boss',next_nudge_at:100,origin_job_id:origin.id})
  const old=store.scheduleItem(item)
  store.db.prepare("update jobs set state='failed',error=?,attempts=3 where id=?").run(DIRECTORY_STALE_MESSAGE,old.id)
  store.beginEffect('unknown-original',{name:'attach_file_to_issue',job_id:old.id})
  const latest=store.accept('boss','feishu','erp-task:'+ref+':1','当前续办',500,null,{task_no:ref})
  store.db.prepare('update jobs set state=? where id=?').run(laterState,latest.id)
  recoverDirectoryJobs(store,200)
  assert.equal(store.job(old.id).state,'cancelled')
  assert.equal(JSON.parse(store.job(old.id).result).replacement_job_id,latest.id)
  assert.equal(store.job(latest.id).state,laterState)
  assert.equal(store.effect('unknown-original').state,'pending','original business receipts remain available to recovery')
  assert.equal(recoverDirectoryJobs(store,300),0)
})

test('another matter cannot replace a stale original task and old automatic versions do not revive',t=>{
  const {store}=fixture(t),tasks=new TaskWork(store,1000),ref='T-20261019-014'
  tasks.sync([{task_no:ref,title:'SOP',owner:'验收负责人',status:'open'}],sandboxUsers,100)
  const old=store.accept('boss','feishu','erp-task:'+ref+':0','旧版本',10,null,{task_no:ref})
  const human=store.accept('boss','erp','human-original','真实人工交办',10,null,{task_no:ref})
  for(const job of [old,human])store.db.prepare("update jobs set state='failed',error=?,attempts=3 where id=?").run(DIRECTORY_STALE_MESSAGE,job.id)
  store.accept('boss','feishu','erp-task:T-20261019-017:1','另一事项',100,null,{task_no:'T-20261019-017'})
  recoverDirectoryJobs(store,200)
  assert.equal(store.job(old.id).state,'cancelled')
  assert.equal(store.job(human.id).state,'pending')
  assert.equal(store.job(human.id).session_id,human.session_id)
})

test('an open native item never revives a follow-up for its completed ERP task',t=>{
  const {store}=fixture(t),tasks=new TaskWork(store,1000),ref='T-20261019-014'
  tasks.sync([{task_no:ref,title:'SOP',owner:'验收负责人',status:'done'}],sandboxUsers,100)
  const origin=store.accept('boss','feishu','old-origin','原交办',10)
  const item=store.saveItem('boss',origin.session_id,{ref,title:'SOP',owner_email:'boss@example.invalid',owner_name:'验收负责人',
    owner_id:'boss',next_nudge_at:100,origin_job_id:origin.id})
  const followup=store.scheduleItem(item)
  store.db.prepare("update jobs set state='failed',error=?,attempts=3 where id=?").run(DIRECTORY_STALE_MESSAGE,followup.id)
  recoverDirectoryJobs(store,200)
  assert.equal(store.job(followup.id).state,'cancelled')
  assert.equal(JSON.parse(store.job(followup.id).result).reason,'Original ERP task is terminal')
  assert.equal(store.item(item.id).state,'open','directory recovery does not invent an item closure')
})
