import test from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,rmSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {Store} from '../store.mjs'
import {enqueue,receipt,retainRule,ruleContext} from '../operator-coaching.mjs'
test('a coaching status reader opens the active volume while its worker holds a write lock',()=>{
  const dir=mkdtempSync(join(tmpdir(),'coach-status-test-')),path=join(dir,'work.sqlite')
  const worker=new Store(path)
  try {
    const operator=new Store(path,{access:'write'})
    let job
    try {job=enqueue(operator,{thread:'lock',event:'first',text:'核对'})} finally {operator.close()}
    worker.transaction(()=>{
      const reader=new Store(path,{access:'read'})
      try {assert.equal(receipt(reader.job(job.id)).state,'pending')} finally {reader.close()}
    })
  } finally {worker.close();rmSync(dir,{recursive:true,force:true})}
})
test('a successful retry returns the reply and the prior attempt error separately',()=>{
  const store=new Store(':memory:')
  try {
    const job=enqueue(store,{thread:'retry',event:'first',text:'核对'})
    const claimed=store.claim('worker',Date.now(),30000,3)
    store.fail(claimed,'worker','中断',Date.now(),false,{notify:false})
    store.complete(store.claim('worker',Date.now(),30000,3),'worker','已核对',{notify:false})
    const result=receipt(store.job(job.id))
    assert.equal(result.attempts,2)
    assert.equal(result.state,'done')
    assert.equal(result.reply,'已核对')
    assert.equal(result.error,null)
    assert.equal(result.previous_error,'中断')
  } finally {store.close()}
})
test('operator messages are private, replayable and restricted to approved rule revisions',()=>{
  const store=new Store(':memory:')
  try {
    const base={thread:'meeting',event:'first',text:'核对',rule:{key:'meeting',text:'核对来源'}}
    const job=enqueue(store,base)
    assert.equal(enqueue(store,base).id,job.id)
    assert.throws(()=>enqueue(store,{...base,text:'不同消息'}))
    assert.throws(()=>enqueue(store,{...base,roles:['admin']}))
    assert.throws(()=>enqueue(store,{...base,document:'https://example.org/docx/1'}))
    assert.throws(()=>receipt(store.accept('a','erp','one','test')))
    assert.equal(receipt(job).thread,'meeting')
    assert.equal(ruleContext(store),'')
    assert.deepEqual(retainRule(store,job),retainRule(store,job))
    assert.match(ruleContext(store),/核对来源/)
    const next={thread:'meeting',text:'更新规则',rule:{key:'meeting',text:'核对原件'}}
    assert.throws(()=>retainRule(store,enqueue(store,{...next,event:'bad'})))
    retainRule(store,enqueue(store,{...next,event:'update',rule:{...next.rule,replaces:job.id}}))
    assert.doesNotMatch(ruleContext(store),/核对来源/)
    assert.throws(()=>retainRule(store,job))
    assert.equal(store.deliveries(job.user_id).length,0)
  } finally {store.close()}
})
