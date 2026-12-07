import test from 'node:test'
import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import {mkdtempSync,rmSync} from 'node:fs'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {Store} from '../store.mjs'
import {TaskWork} from '../task-work.mjs'

const person={id:'owner',name:'负责人',active:true,roles:[]}
const oldHash=value=>createHash('sha256').update(JSON.stringify(value)).digest('hex')
const source={channel:'feishu',source_id:'om_original',chat_id:'oc_original',actor_name:'负责人',
  occurred_at:'2026-11-12T10:00:00+08:00',actor_id:'ou_original',mail_ref:'original-mail'}
// Field orders from adjacent production snapshots; source identifiers and business text are fixtures.
const observed=[
  ['T-20261014-001',['channel','source_id','chat_id','actor_name','occurred_at','actor_id'],
    ['channel','source_id','actor_id','occurred_at','chat_id','actor_name']],
  ['T-20261014-002',['channel','source_id','mail_ref','actor_name','occurred_at','actor_id'],
    ['channel','source_id','actor_name','mail_ref','occurred_at','actor_id']],
  ['T-20261015-003',['channel','source_id','chat_id','actor_name'],['channel','source_id','actor_name','chat_id']],
]
const task=(no,keys)=>({task_no:no,title:'等待原采购交期',owner:person.name,status:'open',
  progress:{text:'原交期未变',source:Object.fromEntries(keys.map(key=>[key,source[key]]))}})
const projection=work=>Object.fromEntries(['state','next_run','rounds','version','checkpoint_job','updated_at',
  'next_step','waiting_on','waiting_members','owner_id','user_id'].map(key=>[key,work[key]]))
function fixture(t) {
  const dir=mkdtempSync(join(tmpdir(),'soai-task-fingerprint-')),path=join(dir,'state.sqlite')
  let store=new Store(path)
  t.after(()=>{store.close();rmSync(dir,{recursive:true,force:true})})
  return {get store(){return store},restart(){store.close();store=new Store(path);return store}}
}

for (const [no,beforeOrder,afterOrder] of observed) test(`${no} source field order and old hash preserve waiting work through restart`,t=>{
  const f=fixture(t),before=task(no,beforeOrder),after=task(no,afterOrder)
  assert.deepEqual(before,after)
  assert.notEqual(oldHash(before),oldHash(after))
  let work=new TaskWork(f.store,1000,{maxRounds:20})
  work.sync([before],[person],1000)
  f.store.db.prepare("UPDATE erp_task_work SET fingerprint=?,state='waiting',rounds=20,next_run=9000 WHERE task_no=?")
    .run(oldHash(before),no)
  const queued=f.store.accept(person.id,'feishu','erp-task:'+no+':1','原已排执行',9000,null,{task_no:no})
  const original=projection(work.get(no))
  work=new TaskWork(f.restart(),1000,{maxRounds:20})
  for (const [index,snapshot] of [after,before,after].entries()) {
    work.sync([snapshot],[person],2000+index*1000)
    work.schedule([person],2000+index*1000)
    assert.deepEqual(projection(work.get(no)),original)
    assert.equal(f.store.job(queued.id).state,'pending')
    assert.equal(f.store.jobs(person.id).length,1)
  }
  const fingerprint=work.get(no).fingerprint
  assert.notEqual(fingerprint,oldHash(before),'the old representation hash is replaced without waking work')
  work=new TaskWork(f.restart(),1000,{maxRounds:20})
  work.sync([after],[person],5000)
  assert.equal(work.get(no).fingerprint,fingerprint)
  assert.deepEqual(projection(work.get(no)),original)
})

test('a reordered snapshot cannot reset the exhausted continuation limit',t=>{
  const f=fixture(t),[no,beforeOrder,afterOrder]=observed[0],work=new TaskWork(f.store,1000,{maxRounds:20})
  work.sync([task(no,beforeOrder)],[person],1000)
  f.store.db.prepare("UPDATE erp_task_work SET rounds=20,state='blocked',next_run=NULL WHERE task_no=?").run(no)
  const before=projection(work.get(no))
  work.sync([task(no,afterOrder)],[person],9000);work.schedule([person],9000)
  assert.deepEqual(projection(work.get(no)),before)
  assert.equal(f.store.jobs(person.id).length,0)
  const changed=task(no,afterOrder);changed.progress.text='供应商已确认新的交期'
  work.sync([changed],[person],10000);work.schedule([person],10000)
  assert.equal(work.get(no).rounds,1)
  assert.equal(work.get(no).version,before.version+1)
  assert.equal(f.store.jobs(person.id).length,1)
})

test('an actual value change is not hidden by a stored legacy hash',t=>{
  const f=fixture(t),[no,keys]=observed[0],before=task(no,keys),work=new TaskWork(f.store,1000,{maxRounds:20})
  work.sync([before],[person],1000)
  f.store.db.prepare("UPDATE erp_task_work SET fingerprint=?,state='waiting',rounds=20,next_run=9000 WHERE task_no=?")
    .run(oldHash(before),no)
  const queued=f.store.accept(person.id,'feishu','erp-task:'+no+':1','旧排队',9000,null,{task_no:no})
  const changed={...before,progress:{...before.progress,text:'已收到本批货'}}
  work.sync([changed],[person],2000)
  assert.equal(work.get(no).rounds,0)
  assert.equal(work.get(no).next_run,2000)
  assert.equal(work.get(no).version,2)
  assert.equal(f.store.job(queued.id).state,'cancelled')
  work.schedule([person],2000)
  assert.equal(f.store.jobs(person.id).filter(j=>j.state==='pending').length,1)
})

test('nested object order is immaterial but ordered business arrays retain their meaning',t=>{
  const f=fixture(t),[no,keys]=observed[0],work=new TaskWork(f.store,1000)
  const first={...task(no,keys),steps:[{id:'arrival',target:{no:'PO-1',quantity:10}},{id:'inspect'}]}
  const reordered={...first,steps:[{target:{quantity:10,no:'PO-1'},id:'arrival'},{id:'inspect'}]}
  work.sync([first],[person],1000)
  const before=projection(work.get(no))
  work.sync([reordered],[person],1500)
  assert.deepEqual(projection(work.get(no)),before)
  work.sync([{...reordered,steps:[...reordered.steps].reverse()}],[person],1600)
  assert.equal(work.get(no).version,before.version+1)
  assert.equal(work.get(no).next_run,1600)
})

test('old matter hashes and verification timestamps migrate without new evidence',t=>{
  const f=fixture(t),[no,keys]=observed[0],work=new TaskWork(f.store,1000,{matterWork:true,maxRounds:20})
  const summary={task_no:no,revision:1,task_fingerprint:'business-v1',evidence_fingerprint:'evidence-v1',
    verification:{state:'incomplete',unmet_criteria:[{id:'receipt',reason:'等待到货'}],checked_at:'2026-11-14T00:00:00Z'}}
  const first={...task(no,keys),matter_summary:summary}
  work.sync([first],[person],1000)
  const {checked_at,...verification}=summary.verification
  f.store.db.prepare("UPDATE erp_task_work SET fingerprint=?,state='waiting',rounds=20,next_run=9000 WHERE task_no=?")
    .run(oldHash({...first,matter_summary:{...summary,verification}}),no)
  const before=projection(work.get(no)),latest={...first,matter_summary:{...summary,
    verification:{checked_at:'2026-11-15T00:00:00Z',unmet_criteria:[{reason:'等待到货',id:'receipt'}],state:'incomplete'}}}
  work.sync([latest],[person],2000)
  assert.deepEqual(projection(work.get(no)),before)
  assert.equal(work.get(no).snapshot.matter_summary.verification.checked_at,'2026-11-15T00:00:00Z')
  work.sync([{...latest,matter_summary:{...latest.matter_summary,evidence_fingerprint:'evidence-v2'}}],[person],3000)
  assert.equal(work.get(no).version,before.version+1)
  assert.equal(work.get(no).rounds,0)
  assert.equal(work.get(no).next_run,3000)
})

for (const state of ['done','failed','cancelled']) for (const rounds of [1,20]) test(`a ${state} task version at round ${rounds} survives refreshed prompts without blocking other due work`,t=>{
  const f=fixture(t),[no,firstOrder,secondOrder]=observed[0]
  const summary={task_no:no,revision:1,task_fingerprint:'business-v1',evidence_fingerprint:'evidence-v1',
    verification:{state:'incomplete',unmet_criteria:[{id:'receipt',reason:'等待到货'}],checked_at:'2026-11-14T15:01:05Z'}}
  const first={...task(no,firstOrder),matter_summary:summary}
  const otherNo='T-20261020-007',other={...task(otherNo,firstOrder),matter_summary:{...summary,task_no:otherNo}}
  let work=new TaskWork(f.store,1000,{matterWork:true,maxRounds:20})
  work.sync([first,other],[person],1000)
  const originalWork=work.get(no),event='erp-task:'+no+':'+originalWork.version
  const old=f.store.accept(person.id,'feishu',event,work.prompt(originalWork),2000,null,work.privateContext(originalWork))
  f.store.db.prepare('UPDATE jobs SET state=?,attempts=3,result=?,error=? WHERE id=?')
    .run(state,state==='done'?'已保存原结论':null,state==='failed'?'原失败原因':null,old.id)
  f.store.db.prepare('UPDATE erp_task_work SET rounds=? WHERE task_no=?').run(rounds,no)
  const keptJob=f.store.job(old.id),keptWork=projection(work.get(no))
  work=new TaskWork(f.restart(),1000,{matterWork:true,maxRounds:20})
  const latest={...task(no,secondOrder),matter_summary:{...summary,verification:{...summary.verification,checked_at:'2026-11-16T06:45:16Z'}}}
  work.sync([latest,other],[person],1500)
  assert.notEqual(work.prompt(work.get(no)),keptJob.prompt)
  assert.throws(()=>f.store.accept(person.id,'feishu',event,work.prompt(work.get(no)),2000,null,work.privateContext(work.get(no))),
    /Event id already has different content/,'ordinary event ingestion remains strict')
  work.schedule([person],3000);work.schedule([person],4000)
  assert.deepEqual(f.store.job(old.id),keptJob)
  assert.deepEqual(projection(work.get(no)),keptWork)
  assert.equal(f.store.jobs(person.id).filter(j=>JSON.parse(j.context_json).task_no===otherNo).length,1)
  assert.equal(work.get(otherNo).rounds,1)
  const updated={...latest,progress:{...latest.progress,text:'原采购单已实际到货'}}
  work.sync([updated,other],[person],5000);work.schedule([person],5000);work.schedule([person],5000)
  const resumed=f.store.jobs(person.id).filter(j=>JSON.parse(j.context_json).task_no===no)
  assert.equal(resumed.length,2)
  assert.equal(resumed.filter(j=>j.state==='pending').length,1)
  assert.deepEqual(f.store.job(old.id),keptJob)
  assert.equal(work.get(no).rounds,1)
  assert.equal(work.get(no).version,originalWork.version+1)
})

test('the continuation cap still stops a new event before creating it',t=>{
  const f=fixture(t),[no,keys]=observed[0],work=new TaskWork(f.store,1000,{maxRounds:20})
  work.sync([task(no,keys)],[person],1000)
  f.store.db.prepare('UPDATE erp_task_work SET rounds=20 WHERE task_no=?').run(no)
  work.schedule([person],3000);work.schedule([person],4000)
  assert.equal(work.get(no).state,'blocked')
  assert.equal(work.get(no).next_run,null)
  assert.equal(work.get(no).rounds,20)
  assert.equal(f.store.jobs(person.id).length,0)
  assert.equal(f.store.deliveries(person.id).length,1)
})
