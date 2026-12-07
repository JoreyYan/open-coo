/** Objective matter verification keeps original task identity, evidence and retry receipts. */
import test from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,rmSync} from 'node:fs'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {Store} from '../store.mjs'
import {TaskWork} from '../task-work.mjs'
import {BusinessOperationError} from '../business.mjs'
import {assertMatterContext,assertMatterResult,verifyMatterWork,verifyMatterNotification} from '../matter-work.mjs'

const no='T-20261025-001',binding={email:'quality@example.invalid',name:'品质',roles:[],surface:'erp',allow_send:false}
const person={id:'quality',name:'品质',roles:[],active:true}
const summary=(checked='2026-11-13T01:00:00Z')=>({task_no:no,revision:1,task_fingerprint:'task-v1',evidence_fingerprint:'source-v1',
  verification:{state:'incomplete',unmet_criteria:[{id:'station',reason:'待核已发布的精确工位参数'}],checked_at:checked}})
const task=()=>({task_no:no,title:'协商北磁标准并修改工位参数',detail:'原目标保留完整说明',owner:'品质',status:'open',matter_summary:summary()})
const context=()=>({schema_version:1,task:task(),matter:{task_no:no,revision:1,task_epoch:'epoch1',
  plan:{goal:'协商北磁标准并修改工位参数',criteria:[{id:'station',kind:'station_parameters',target:{deployment_id:'factory-line-iqc'}}]}},
  task_fingerprint:'task-v1',events:[{id:'event1',source_id:'om_actual',summary:'协商依据'}],parties:[{name:'品质',role:'owner'}],latest_verification:null})
function response(request,{closed=false,state=closed?'satisfied':'incomplete'}={}) {
  const value=context()
  if (closed) value.task.status='done'
  return {schema_version:1,context:value,verification:{state,unmet_criteria:state==='satisfied'?[]:[{id:'station',reason:'未满足'}],
    checked_at:'2026-11-13T01:00:00Z',evidence_fingerprint:'source-v1'},
    closure:{closed,task_no:no,status:closed?'done':'open',operation_id:request.operation_id,effect_state:'confirmed'}}
}
function fixture(t) {
  const dir=mkdtempSync(join(tmpdir(),'soai-matter-work-')),store=new Store(join(dir,'state.sqlite'))
  t.after(()=>{store.close();rmSync(dir,{recursive:true,force:true})})
  return {store,job:store.accept('quality','feishu','erp-task:'+no+':1','核验原任务',1000,null,{task_no:no})}
}

test('enabled matter work rejects missing schema instead of silently following the old chain',t=>{
  const {store}=fixture(t),work=new TaskWork(store,1000,{matterWork:true})
  assert.throws(()=>work.sync([{...task(),matter_summary:null}],[person],1000),/matter summary/)
  assert.equal(work.all().length,0)
})

test('check time alone does not wake work; an actual source revision does',t=>{
  const {store}=fixture(t),work=new TaskWork(store,1000,{matterWork:true})
  work.sync([task()],[person],1000)
  store.db.prepare("UPDATE erp_task_work SET state='waiting',rounds=7,next_run=9000 WHERE task_no=?").run(no)
  const before=work.get(no)
  work.sync([{...task(),matter_summary:summary('2026-11-13T02:00:00Z')}],[person],2000)
  const checked=work.get(no)
  assert.equal(checked.version,before.version);assert.equal(checked.rounds,7);assert.equal(checked.next_run,9000)
  assert.equal(checked.snapshot.matter_summary.verification.checked_at,'2026-11-13T02:00:00Z')
  work.sync([{...task(),matter_summary:{...summary(),revision:2,evidence_fingerprint:'source-v2'}}],[person],3000)
  assert.equal(work.get(no).version,before.version+1)
  assert.equal(work.get(no).rounds,0);assert.equal(work.get(no).next_run,3000)
})

test('a verification turn receives full evidence and only a confirmed objective result can close',async t=>{
  const {store,job}=fixture(t)
  let calls=0
  const call=async request=>{
    calls++
    assert.equal(request.operation,'matter_verify');assert.equal(request.task_no,no);assert.equal(request.close,true)
    assert.equal(request.matter_job_id,job.id);assert.equal(request.principal_id,'quality')
    assert.equal(request.passed,undefined)
    return response(request,{closed:true})
  }
  const result=await verifyMatterWork(store,job,binding,no,call)
  assert.equal(result.context.matter.plan.goal,task().title)
  assert.equal(result.context.events[0].source_id,'om_actual')
  assert.equal(result.closure.closed,true)
  assert.deepEqual(await verifyMatterWork(store,job,binding,no,call),result)
  assert.equal(calls,2)
})

test('a completed local receipt replays its operation against the current task epoch after reopening',async t=>{
  const {store,job}=fixture(t),ids=[]
  const closed=await verifyMatterWork(store,job,binding,no,async request=>{
    ids.push(request.operation_id);return response(request,{closed:true})
  })
  const reopened=await verifyMatterWork(store,job,binding,no,async request=>{
    ids.push(request.operation_id)
    const value=response(request,{state:'unverifiable'})
    value.context.matter.task_epoch='epoch2'
    value.context.task_fingerprint='task-v2'
    return value
  })
  assert.equal(ids.length,2);assert.equal(ids[1],ids[0])
  assert.equal(closed.closure.closed,true);assert.equal(reopened.closure.closed,false)
  assert.equal(reopened.context.task.status,'open');assert.equal(reopened.context.matter.task_epoch,'epoch2')
  assert.equal(JSON.parse(store.effect(ids[0]).value).context.matter.task_epoch,'epoch2')
  await assert.rejects(()=>verifyMatterWork(store,job,binding,no,async()=>{
    throw Error('current task state unavailable')
  }),/current task state unavailable/)
})

test('unplanned and incomplete tasks retain unmet conditions and cannot be completed by a model claim',async t=>{
  const {store,job}=fixture(t)
  const result=await verifyMatterWork(store,job,binding,no,async request=>response(request,{state:'unplanned'}))
  assert.equal(result.closure.closed,false);assert.equal(result.verification.state,'unplanned')
  const invalid=response({operation_id:'id'},{closed:true,state:'incomplete'})
  assert.throws(()=>assertMatterResult(invalid,no,'id'),/lacks satisfied business evidence/)
  assert.throws(()=>assertMatterContext({...context(),task:{task_no:'T-20261025-002'}},no),/matter context/)
})

test('unknown verification retries its original operation id and never invents a successful receipt',async t=>{
  const {store,job}=fixture(t),ids=[]
  await assert.rejects(()=>verifyMatterWork(store,job,binding,no,async request=>{
    ids.push(request.operation_id);throw Error('connection ended after request')
  }),/connection ended/)
  assert.equal(store.unresolvedEffects().length,1)
  const result=await verifyMatterWork(store,job,binding,no,async request=>{
    ids.push(request.operation_id);return response(request)
  })
  assert.equal(ids[0],ids[1]);assert.equal(result.closure.closed,false)
  assert.equal(store.unresolvedEffects().length,0)
})

test('uncertain plans stop verification and reminders only for their own task until the original receipt settles',async t=>{
  const {store,job}=fixture(t)
  store.beginEffect('other-plan',{name:'save_matter_plan',args:{task_no:'T-20261025-002'},job_id:job.id})
  let calls=0
  const call=async request=>{calls++;return response(request)}
  await verifyMatterWork(store,job,binding,no,call)
  store.beginEffect('this-plan',{name:'save_matter_plan',args:{task_no:no},job_id:job.id})
  await assert.rejects(()=>verifyMatterWork(store,job,binding,no,call),/计划写入回执正在核验/)
  await assert.rejects(()=>verifyMatterNotification(store,job,binding,no,'notice',call),/暂不按旧计划闭环或催办/)
  assert.equal(calls,1)
  assert.equal(store.unresolvedEffects().filter(row=>JSON.parse(row.request_json).name==='verify_matter').length,0)
  store.rejectEffect('this-plan','原请求校验失败，未写入')
  await verifyMatterWork(store,job,binding,no,call)
  assert.equal(calls,2)
})

test('pre-write rejection remains rejected and source or schema failures never become an empty result',async t=>{
  const {store,job}=fixture(t)
  await assert.rejects(()=>verifyMatterWork(store,job,binding,no,async()=>{
    throw new BusinessOperationError('schema unavailable','not_started')
  }),/schema unavailable/)
  assert.equal(store.unresolvedEffects().length,0)
  assert.equal(store.db.prepare('SELECT state FROM effects').get().state,'rejected')
  await assert.rejects(()=>verifyMatterWork(store,job,binding,no,async()=>({schema_version:0})),/Invalid matter result/)
  assert.equal(store.unresolvedEffects().length,1)
})

test('a dedicated COO reminder verifies through its real scope and sends nothing for a completed matter',async t=>{
  const {store,job}=fixture(t),requests=[]
  const result=await verifyMatterNotification(store,job,binding,no,'notify-key',async request=>{
    requests.push(request)
    assert.equal(request.operation,'matter_tool');assert.equal(request.name,'verify_matter')
    assert.equal(request.matter_scope,'review');assert.equal(request.matter_job_id,job.id)
    assert.notEqual(request.operation_id,'notify-key')
    return response(request,{closed:true})
  })
  if (result.notify_allowed) store.notify('coo:notify-key','quality','feishu','催办')
  assert.equal(result.notify_allowed,false)
  assert.equal(requests.length,1);assert.equal(requests[0].name,'verify_matter')
  assert.equal(store.pendingDeliveries().length,0)
})

test('unavailable or unplanned evidence rejects generic reminders; incomplete evidence exposes exact gaps',async t=>{
  const {store,job}=fixture(t)
  for (const state of ['unverifiable','unplanned']) {
    await assert.rejects(()=>verifyMatterNotification(store,job,binding,no,'notify-'+state,
      async request=>response(request,{state})),/不发送笼统催办/)
  }
  const incomplete=await verifyMatterNotification(store,job,binding,no,'notify-incomplete',async request=>response(request))
  assert.equal(incomplete.notify_allowed,true)
  assert.deepEqual(incomplete.verification.unmet_criteria,[{id:'station',reason:'未满足'}])
  assert.equal(store.pendingDeliveries().length,0)
})

test('retrying a reminder refreshes a confirmed receipt before deciding whether it may send',async t=>{
  const {store,job}=fixture(t),ids=[]
  const first=await verifyMatterNotification(store,job,binding,no,'notify-retry',async request=>{
    ids.push(request.operation_id);return response(request)
  })
  assert.equal(first.notify_allowed,true)
  const completed=await verifyMatterNotification(store,job,binding,no,'notify-retry',async request=>{
    ids.push(request.operation_id);return response(request,{closed:true})
  })
  assert.equal(completed.notify_allowed,false)
  const reopened=await verifyMatterNotification(store,job,binding,no,'notify-retry',async request=>{
    ids.push(request.operation_id)
    const value=response(request,{state:'unverifiable'});value.context.matter.task_epoch='epoch2'
    return value
  }).then(()=>assert.fail('A reopened task needs current business evidence'),error=>error)
  assert.match(reopened.message,/业务来源尚未核验/)
  assert.equal(ids.length,3);assert.ok(ids.every(id=>id===ids[0]))
  assert.equal(store.pendingDeliveries().length,0)
})

test('terminal tasks cancel only explicitly scoped pending COO reminders and preserve other business messages',t=>{
  const {store}=fixture(t),work=new TaskWork(store,1000,{matterWork:true})
  work.sync([task()],[person],1000)
  store.beginEffect('known',{name:'coo_notify',scope:'matter-task-notify',task_ref:no})
  store.finishEffect('known',{ok:true})
  store.beginEffect('legacy');store.finishEffect('legacy',{ok:true})
  store.beginEffect('other',{name:'coo_notify',scope:'matter-task-notify',task_ref:'T-20261025-002'})
  store.finishEffect('other',{ok:true})
  for (const key of ['coo:known','coo:legacy','coo:other','business-result']) store.notify(key,'quality','feishu','相同文字不能作为取消依据')
  work.sync([{...task(),matter_summary:{...summary(),revision:2}}],[person],2000)
  assert.equal(store.pendingDeliveries().length,4)
  work.sync([{...task(),status:'done'}],[person],3000)
  const rows=store.deliveries('quality')
  assert.equal(rows.find(row=>row.job_id==='coo:known').state,'cancelled')
  assert.equal(store.pendingDeliveries().length,3)
})
