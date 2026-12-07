/** Repeated routine errors keep one warning while each attempt retains its own execution record. */
import test from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,rmSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {Store} from '../store.mjs'
import {routineFailureNoticeKey,coalesceRoutineFailures} from '../routine-failure.mjs'

test('duplicate failures share a sent notice, cancel queued duplicates, and a new incident follows recovery',t=>{
  const root=mkdtempSync(join(tmpdir(),'soai-routine-failure-')),store=new Store(join(root,'work.sqlite'))
  t.after(()=>{store.close();rmSync(root,{recursive:true,force:true})})
  const create=(event,state,error='source conflict',action='coo-review')=>{
    const job=store.accept('system:coo','system','coo-review:'+event,JSON.stringify({action,options:{}}),1)
    store.db.prepare('UPDATE jobs SET state=?,error=? WHERE id=?').run(state,error,job.id)
    return store.job(job.id)
  }
  const a=create('a','failed'),b=create('b','failed'),key=job=>'routine-failed:'+job.id+':boss'
  store.notify(key(a),'boss','feishu','first');store.acknowledge(store.pendingDeliveries()[0].id,'boss')
  store.notify(key(b),'boss','feishu','duplicate')
  assert.equal(routineFailureNoticeKey(store,b,'boss',key(b)),key(a))
  coalesceRoutineFailures(store,[a,b],[{id:'boss'}])
  assert.equal(store.pendingDeliveries().length,0)
  assert.equal(store.deliveries('boss')[0].state,'delivered')
  const other=create('other','failed','another failure')
  assert.equal(routineFailureNoticeKey(store,other,'boss',key(other)),key(other))
  create('recovered','done',null)
  assert.equal(routineFailureNoticeKey(store,b,'boss',key(b)),null)
  const next=create('new-incident','failed')
  assert.equal(routineFailureNoticeKey(store,next,'boss',key(next)),key(next))
  store.state('directory-recovery:'+next.id,JSON.stringify({error:'identity outage'}))
  store.notify(key(next),'boss','feishu','old identity notice')
  store.acknowledge(store.pendingDeliveries()[0].id,'boss')
  const fresh=routineFailureNoticeKey(store,next,'boss',key(next))
  assert.match(fresh,/:after-directory:/)
  const duplicate=create('same-new-incident','failed')
  assert.equal(routineFailureNoticeKey(store,duplicate,'boss',key(duplicate)),fresh)
  assert.equal(store.job(a.id).state,'failed')
  assert.equal(store.job(b.id).error,'source conflict')
})
