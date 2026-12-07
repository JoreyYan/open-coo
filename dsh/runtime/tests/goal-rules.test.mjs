/** Goal rules on ERP task continuation: delayed "blocked", a round cap with resets, and gate records. */
import test from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,rmSync} from 'node:fs'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {Store} from '../store.mjs'
import {TaskWork} from '../task-work.mjs'

const people=[{id:'boss',name:'负责人',roles:['admin'],active:true},{id:'quality',name:'品质',roles:[],active:true}]
const task={task_no:'T-20261024-001',title:'套管SOP',owner:'品质',status:'open',due_date:'2026-10-30'}
const open=(name,fn)=>test(name,()=>{
  const dir=mkdtempSync(join(tmpdir(),'soai-goal-rules-')),store=new Store(join(dir,'state.sqlite'))
  try {fn(store)} finally {store.close();rmSync(dir,{recursive:true,force:true})}
})
const save=(work,job,state,now)=>work.checkpoint({task_no:task.task_no,state,next_step:'下一步'},people[0],job,people,now)

open('blocked is accepted only after three consecutive rounds and resets after a round without it',store=>{
  const work=new TaskWork(store,1000,{goalRules:true})
  work.sync([task],people,1000)
  const round=n=>store.accept('boss','feishu','round-'+n,'续办 '+n,1000)
  const first=round(1)
  assert.throws(()=>save(work,first,'blocked',1100),/连续第1轮/)
  save(work,first,'waiting',1100)
  assert.equal(work.get(task.task_no).blocked_rounds,1,'switching in the same round keeps the blocked attempt')
  assert.throws(()=>save(work,round(2),'blocked',1200),/连续第2轮/)
  save(work,round(3),'blocked',1300)
  assert.equal(work.get(task.task_no).state,'blocked')
  save(work,round(4),'ready',1400)
  assert.equal(work.get(task.task_no).blocked_rounds,0)
  const plain=new TaskWork(store,1000)
  save(plain,round(5),'blocked',1500)
  assert.equal(plain.get(task.task_no).state,'blocked','without goal rules blocked is accepted at once')
})

open('autonomous continuation stops at the round cap, notifies once and resumes after new ERP evidence',store=>{
  const work=new TaskWork(store,1000,{goalRules:true,maxRounds:2})
  work.sync([task],people,1000)
  const finish=()=>store.db.prepare("UPDATE jobs SET state='done' WHERE state='pending'").run()
  const continuation=()=>store.db.prepare("SELECT * FROM jobs WHERE event_id LIKE 'erp-task:%' ORDER BY rowid DESC").get()
  work.schedule(people,2000)
  assert.equal(work.get(task.task_no).rounds,1)
  finish();work.schedule(people,2500)
  assert.equal(work.get(task.task_no).rounds,1,'the same continuation event is not counted twice')
  save(work,continuation(),'ready',2600)
  work.schedule(people,3600);finish()
  assert.equal(work.get(task.task_no).rounds,2)
  save(work,continuation(),'ready',3700)
  const jobs=store.db.prepare('SELECT count(*) n FROM jobs').get().n
  work.schedule(people,4700);work.schedule(people,5000)
  const stopped=work.get(task.task_no)
  assert.equal(stopped.state,'blocked');assert.equal(stopped.next_run,null)
  assert.equal(store.db.prepare('SELECT count(*) n FROM jobs').get().n,jobs,'no continuation beyond the cap')
  const notices=store.db.prepare("SELECT * FROM deliveries WHERE job_id LIKE 'task-round-limit:%'").all()
  assert.equal(notices.length,1);assert.equal(notices[0].user_id,'quality')
  work.sync([{...task,due_date:'2026-11-05'}],people,6000)
  assert.equal(work.get(task.task_no).rounds,0)
  work.schedule(people,6000)
  assert.equal(work.get(task.task_no).rounds,1,'changed ERP evidence resumes autonomous continuation')
})

open('a person working on the task restarts the round count',store=>{
  const work=new TaskWork(store,1000,{goalRules:true,maxRounds:2})
  work.sync([task],people,1000)
  work.schedule(people,2000)
  assert.equal(work.get(task.task_no).rounds,1)
  save(work,store.accept('boss','feishu','human-message','继续跟进套管',2100),'ready',2100)
  assert.equal(work.get(task.task_no).rounds,0)
})

open('gate events record each attempt and resolve with the turn',store=>{
  const work=new TaskWork(store,1000,{goalRules:true})
  const job=store.accept('boss','feishu','gate','闸门',1000)
  work.recordGate(job,1,[{task_no:task.task_no,requirements:['调用soai_task_checkpoint保存本轮下一步']}],1000)
  work.recordGate(job,2,[{task_no:task.task_no,requirements:['调用soai_task_checkpoint保存本轮下一步']}],1100)
  work.resolveGate(job,true)
  const rows=store.db.prepare('SELECT * FROM gate_events WHERE job_id=? ORDER BY attempt').all(job.id)
  assert.deepEqual(rows.map(r=>[r.attempt,r.resolved]),[[1,1],[2,1]])
})
