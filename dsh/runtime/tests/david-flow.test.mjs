/** Exercise David's mail intake, company work, and leased HTTP communication with real persistence. */
import test from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,writeFileSync,rmSync} from 'node:fs'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {Store} from '../store.mjs'
import {TaskWork} from '../task-work.mjs'
import {CooReview} from '../coo-review.mjs'
import {MailLedger} from '../mail-ledger.mjs'
import {mailTaskReceipt,reconcileMailTaskEffects} from '../mail-work-receipts.mjs'
import {startProductionGateway} from '../production-gateway.mjs'
import {BUSINESS_MAIL_PRINCIPAL,businessMailUser,isBusinessMailJob,scanBusinessMail} from '../business-mail.mjs'

const address='david@example.invalid'
const people=[
  {id:'quality',name:'品质同事',email:'quality@example.invalid',roles:['quality'],active:true,feishuOpenId:'ou-quality'},
  {id:'buyer',name:'采购同事',email:'buyer@example.invalid',roles:[],active:true,feishuOpenId:'ou-buyer'},
].map(person=>({...person,tokens:{browser:person.id.repeat(32),erp:person.id.repeat(33)}}))
const mailEvent={event_id:'soai-mail:'+'a'.repeat(64),mail_ref:'a'.repeat(32),message_id:'<mail@fixture>',
  from:'customer@example.invalid',subject:'请登记品质问题并跟进',received_at:'Thu, 12 Nov 2026 12:00:00 +0800',untrusted_content:true}
const mailBatch={configured:true,address,principal_id:BUSINESS_MAIL_PRINCIPAL,events:[mailEvent],
  next_cursor:{account:address,validity:'1234',uid:'1'},more:false}

async function incoming(config,store) {
  await scanBusinessMail(config,store,async()=>mailBatch)
  return store.db.prepare("SELECT * FROM jobs WHERE source='business-mail' AND event_id=?").get(mailEvent.event_id)
}

test('communication HTTP requires an active lease and a genuine person, mailbox or COO job',async()=>{
  const dir=mkdtempSync(join(tmpdir(),'david-flow-http-'))
  const store=new Store(join(dir,'soai.sqlite'))
  const identitiesPath=join(dir,'identities.json')
  writeFileSync(identitiesPath,JSON.stringify({updated_at:Date.now(),users:people}))
  const priorKey=process.env.SOAI_INTERNAL_KEY
  process.env.SOAI_INTERNAL_KEY='david-flow-local-secret'
  const config={sandbox:false,davidAutonomy:true,identitiesPath,identityMaxAgeMs:60000,
    host:'127.0.0.1',port:0,maxRequestBytes:4096,businessMailBatchSize:20}
  let gateway
  try {
    gateway=await startProductionGateway(config,store,{canRead:()=>false})
    const headers={'X-SOAI-Internal-Key':process.env.SOAI_INTERNAL_KEY}
    const check=(id,override=headers)=>fetch(gateway.url+'/communication-jobs/'+id,{headers:override})
    const mail=await incoming(config,store)
    assert.equal((await check(mail.id,{})).status,403)
    assert.equal((await check(mail.id)).status,403,'pending intake does not authorize a send')
    const claimed=store.claim('native-worker',Date.now(),60000,3)
    assert.equal(claimed.id,mail.id)
    const response=await check(mail.id)
    assert.equal(response.status,200)
    assert.equal((await response.json()).user_id,mail.user_id,'mail keeps its own identity, not the From address')
    config.davidAutonomy=false
    assert.equal((await check(mail.id)).status,403,'turning off the server grant revokes the communication entrance')
    config.davidAutonomy=true
    store.complete(claimed,'native-worker','已登记待办',{notify:false})
    assert.equal((await check(mail.id)).status,403,'a completed job cannot send more messages')

    const colleague=store.accept('quality','feishu','colleague-request','核实交付',Date.now())
    assert.equal(store.claim('native-worker',Date.now(),60000,3).id,colleague.id)
    assert.equal((await check(colleague.id)).status,200)
    store.db.prepare('UPDATE jobs SET lease_until=? WHERE id=?').run(Date.now()-1,colleague.id)
    assert.equal((await check(colleague.id)).status,403,'expired work cannot send')
    store.complete(colleague,'native-worker','结束',{notify:false})

    const review=store.accept('system:coo-review:2026-11-12 12:00','system','coo-review:2026-11-12 12:00','{}',Date.now())
    assert.equal(store.claim('review-worker',Date.now(),60000,3,'review').id,review.id)
    assert.equal((await check(review.id)).status,200)
    store.complete(review,'review-worker','结束',{notify:false})
    const forgedReview=store.accept('system:coo-review:2026-11-12 13:00','system','coo-review:2026-11-12 14:00','{}',Date.now())
    store.claim('review-worker',Date.now(),60000,3,'review')
    assert.notEqual((await check(forgedReview.id)).status,200,'a review user prefix alone is not authority')
    const forgedMail=store.accept('system:business-mail:'+'f'.repeat(64),'business-mail','soai-mail:'+'e'.repeat(64),
      '不匹配的邮件身份',Date.now(),null,{business_mail_principal:BUSINESS_MAIL_PRINCIPAL,mail_ref:mailEvent.mail_ref,mailbox_address:address})
    store.claim('native-worker',Date.now(),60000,3)
    assert.notEqual((await check(forgedMail.id)).status,200,'mail event and service user must agree')
  } finally {
    if(gateway)await gateway.close()
    if(priorKey===undefined)delete process.env.SOAI_INTERNAL_KEY;else process.env.SOAI_INTERNAL_KEY=priorKey
    store.close();rmSync(dir,{recursive:true,force:true})
  }
})

test('mail work reaches company review and continues as the actual ERP owner after restart',async()=>{
  const dir=mkdtempSync(join(tmpdir(),'david-flow-work-')),path=join(dir,'soai.sqlite')
  let store=new Store(path)
  try {
    const config={businessMailBatchSize:20}
    const accepted=await incoming(config,store),now=Date.now()
    const mail=store.claim('native-worker',now,60000,3)
    assert.equal(mail.id,accepted.id)
    const ledger=new MailLedger(store),work=new TaskWork(store,5000),coo=new CooReview(store,work,{mailLedger:ledger})
    ledger.sync()
    const task={task_no:'T-20261112-001',title:'核实邮件中的品质异常',owner:people[0].name,status:'open',
      detail:'来源 '+mailEvent.event_id,ref:mailEvent.event_id,created_by:address}
    work.sync([task],people,now)
    const service=businessMailUser(mail,true)
    work.checkpoint({task_no:task.task_no,state:'waiting',next_step:'核实异常样品并登记数据',
      waiting_on:'等待采购同事提供批次',waiting_member_ids:['buyer'],next_followup_at:new Date(now+5000).toISOString()},
      service,mail,people,now)
    work.privateQuestion(mail,{context_ref:task.task_no,question:'请提供批次'},
      {ok:true,thread_no:'Q-20261112-001',to_id:'buyer'},service)
    ledger.record(mailEvent.event_id,{state:'waiting',summary:'已登记品质跟进任务，等待批次信息',next_step:'核实样品数据',
      business_refs:[task.task_no],next_review_at:new Date(now+5000).toISOString()},now)
    const overview=coo.overview({now,people})
    assert.equal(overview.tasks.find(row=>row.task_no===task.task_no).owner,people[0].name)
    assert.deepEqual(overview.mail_work.items[0].business_refs,[task.task_no])
    assert.deepEqual(ledger.overview(now).items[0].business_refs,[task.task_no])
    assert.equal(work.get(task.task_no).user_id,'quality','an ephemeral mail identity must not own future ERP execution')
    store.transaction(()=>{
      assert.equal(store.completeWithinTransaction(mail,'native-worker','已登记品质跟进任务',{notify:false}),true)
      ledger.finish(mail,'已登记品质跟进任务',now)
    })
    work.afterJob(mail,now,100,3)
    store.close();store=new Store(path)
    const resumedLedger=new MailLedger(store),resumedWork=new TaskWork(store,5000)
    resumedLedger.sync()
    assert.equal(resumedLedger.get(mailEvent.event_id).state,'waiting')
    resumedWork.schedule(people,now+6000)
    const continued=store.db.prepare("SELECT * FROM jobs WHERE event_id LIKE 'erp-task:T-20261112-001:%'").get()
    assert.ok(continued,'the actual owner remains schedulable after the mail session finishes')
    assert.equal(continued.user_id,'quality')
    assert.equal(continued.source,'feishu')
    assert.equal(isBusinessMailJob(continued),false)
    assert.match(continued.prompt,/核实异常样品/)
    const review={id:'review-at-next-hour'}
    const once=resumedLedger.followup(mailEvent.event_id,'查询最新处理结果',review,now+6000)
    const twice=resumedLedger.followup(mailEvent.event_id,'查询最新处理结果',review,now+6000)
    assert.equal(once.job_id,twice.job_id)
    assert.equal(once.queued,true);assert.equal(twice.queued,false)
    assert.equal(resumedLedger.eventFor(store.job(once.job_id)),mailEvent.event_id)
    await incoming(config,store)
    resumedLedger.sync()
    assert.equal(resumedLedger.list().total,1,'replayed intake and followup do not duplicate the business ledger')
  } finally {store.close();rmSync(dir,{recursive:true,force:true})}
})

test('a source-bound ERP read releases only the exact pending mail task after restart',async()=>{
  const dir=mkdtempSync(join(tmpdir(),'david-task-receipt-')),path=join(dir,'soai.sqlite')
  let store=new Store(path)
  try {
    const original=await incoming({businessMailBatchSize:20},store)
    const args={title:'核实   来料异常',owner:'品质同事',ref:'QI-20261112-001'}
    const task={task_no:'T-20261112-001',title:'核实 来料异常',owner:'品质同事',status:'open',
      ref:args.ref+'\n'+mailEvent.event_id}
    const context={source:{kind:'email',message_id:mailEvent.event_id,mail_ref:mailEvent.mail_ref,mailbox:address},tasks:[task]}
    store.beginEffect('uncertain-task',{name:'add_task',args,job_id:original.id,user_id:original.user_id})
    store.beginEffect('different-task',{name:'add_task',args:{...args,title:'另一件事'},job_id:original.id,user_id:original.user_id})
    const unrelated=store.accept('quality','feishu','human-task','同事另行交代')
    store.beginEffect('human-task',{name:'add_task',args,job_id:unrelated.id,user_id:unrelated.user_id})
    const otherMail=store.accept('system:business-mail:'+'b'.repeat(64),'business-mail','soai-mail:'+'b'.repeat(64),'另一封邮件',Date.now(),null,
      {business_mail_principal:BUSINESS_MAIL_PRINCIPAL,mail_ref:'b'.repeat(32),mailbox_address:address})
    store.beginEffect('other-mail-task',{name:'add_task',args,job_id:otherMail.id,user_id:otherMail.user_id})
    store.close();store=new Store(path)
    for(const invalid of [
      {...context,source:{...context.source,message_id:'soai-mail:'+'c'.repeat(64)}},
      {...context,source:{...context.source,mail_ref:'b'.repeat(32)}},
      {...context,source:{...context.source,mailbox:'another@example.invalid'}},
      {...context,tasks:[]},
      {...context,tasks:[task,{...task,task_no:'T-20261112-002'}]},
      {...context,tasks:[{...task,title:'相似的来料异常'}]},
      {...context,tasks:[{...task,owner:'另一位同事'}]},
      {...context,tasks:[{...task,ref:'prefix '+task.ref}]},
      {...context,tasks:[{...task,task_no:'not-a-task'}]},
    ]) {
      assert.equal(mailTaskReceipt(invalid,args,original),null)
      assert.deepEqual(reconcileMailTaskEffects(store,original,invalid),[])
      assert.equal(store.effect('uncertain-task').state,'pending')
    }
    const followup={...original,event_id:'soai-mail:'+'d'.repeat(64),user_id:'system:business-mail:'+'d'.repeat(64),
      context_json:JSON.stringify({...JSON.parse(original.context_json),mail_event_id:mailEvent.event_id})}
    const restored=reconcileMailTaskEffects(store,followup,context)
    assert.equal(restored.length,1)
    assert.equal(restored[0].task_no,task.task_no)
    assert.equal(restored[0].verified,true)
    assert.equal(store.effect('uncertain-task').state,'done')
    assert.equal(JSON.parse(store.effect('uncertain-task').value).task_no,task.task_no)
    assert.deepEqual(store.unresolvedEffects().map(row=>row.id).sort(),['different-task','human-task','other-mail-task'])
    assert.deepEqual(reconcileMailTaskEffects(store,followup,context),[],'re-reading the same receipt is idempotent')
  } finally {store.close();rmSync(dir,{recursive:true,force:true})}
})

test('saving an inquiry answer and queuing its mail continuation commit or roll back together',async()=>{
  const dir=mkdtempSync(join(tmpdir(),'david-answer-atomic-')),path=join(dir,'soai.sqlite')
  let store=new Store(path)
  try {
    const original=await incoming({businessMailBatchSize:20},store),now=Date.now(),ledger=new MailLedger(store)
    ledger.sync();const claimed=store.claim('worker',now+1,60000,3)
    ledger.record(mailEvent.event_id,{state:'waiting',summary:'等待真实数据',next_step:'核对答复',
      next_review_at:new Date(now+3600000).toISOString()},now,original.id)
    store.beginEffect('question',{name:'ask_colleague',job_id:original.id,args:{question:'提供报告'}})
    store.finishEffect('question',{ok:true,thread_no:'Q-20261112-003',to_id:'quality'})
    store.complete(claimed,'worker','等待报告',{notify:false})
    const reply=store.accept('quality','feishu','real-inquiry-answer','答复Q-20261112-003：报告已上传')
    store.beginEffect('answer',{name:'answer_inquiry',job_id:reply.id,args:{thread_no:'Q-20261112-003',answer:'报告已上传'}})
    const count=store.db.prepare('SELECT count(*) n FROM jobs').get().n
    assert.throws(()=>store.transaction(()=>{
      store.finishEffect('answer',{ok:true})
      assert.equal(ledger.wakeInquiry('Q-20261112-003','报告已上传',reply,now+100,true)[0].queued,true)
      throw new Error('abort before local commit')
    }),/abort before local commit/)
    assert.equal(store.effect('answer').state,'pending')
    assert.equal(store.db.prepare('SELECT count(*) n FROM jobs').get().n,count)
    assert.equal(ledger.get(mailEvent.event_id).next_review_at,now+3600000)
    store.close();store=new Store(path)
    const resumed=new MailLedger(store)
    let queued
    store.transaction(()=>{
      store.finishEffect('answer',{ok:true})
      queued=resumed.wakeInquiry('Q-20261112-003','报告已上传',reply,now+200,true)[0]
    })
    assert.equal(store.effect('answer').state,'done')
    assert.equal(queued.queued,true)
    assert.equal(store.job(queued.job_id).state,'pending')
    assert.equal(resumed.eventFor(store.job(queued.job_id)),mailEvent.event_id)
    store.transaction(()=>assert.equal(resumed.wakeInquiry('Q-20261112-003','报告已上传',reply,now+200,true)[0].job_id,queued.job_id))
    assert.equal(store.db.prepare('SELECT count(*) n FROM jobs').get().n,count+1)
  } finally {store.close();rmSync(dir,{recursive:true,force:true})}
})
