import test from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,rmSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {Store} from '../store.mjs'
import {MailLedger} from '../mail-ledger.mjs'
import {scanBusinessMail,BUSINESS_MAIL_PRINCIPAL} from '../business-mail.mjs'
import {mailRejections,preserveMailWork,autoContinueMailWork,mailFailureNotice,mailRecoveryNotice,notifyMailRecovery} from '../mail-recovery.mjs'

test('interrupted mail preserves confirmed actions and unknown receipts without claiming business completion',async t=>{
  const dir=mkdtempSync(join(tmpdir(),'mail-recovery-'));let store=new Store(join(dir,'state.sqlite'))
  t.after(()=>{store.close();rmSync(dir,{recursive:true,force:true})})
  const event={event_id:'soai-mail:'+'d'.repeat(64),mail_ref:'original',subject:'63760样机寄送',from:'buyer@example.invalid',untrusted_content:true}
  await scanBusinessMail({},store,async()=>({configured:true,address:'david@example.invalid',principal_id:BUSINESS_MAIL_PRINCIPAL,
    events:[event],next_cursor:{account:'david@example.invalid',validity:'1',uid:'1'},more:false}))
  const job=store.db.prepare("SELECT * FROM jobs WHERE source='business-mail'").get();let ledger=new MailLedger(store);ledger.sync()
  ledger.record(event.event_id,{state:'waiting',summary:'已有任务，已问非凡',next_step:'等运单和INV',business_refs:['T-20261116-001']},1000,job.id)
  const effect=(id,name,args)=>store.beginEffect(id,{job_id:job.id,name,args})
  effect('confirmed','ask_colleague',{context_ref:'T-20261116-001'});store.finishEffect('confirmed',{ok:true,thread_no:'Q-20261116-011'})
  effect('unknown','send_soai_mail',{draft_id:'original-draft'})
  effect('rejected','save_matter_plan',{task_no:'T-20261116-001'});store.rejectEffect('rejected','原范围引用错误')
  assert.equal(mailRejections(store,job,'save_matter_plan','T-20261116-001').length,1)
  assert.equal(mailRejections(store,{id:'other'},'save_matter_plan','T-20261116-001').length,0)
  store.transaction(()=>preserveMailWork(store,ledger,job,'业务参数连续校验未通过',2000))
  store.close();store=new Store(join(dir,'state.sqlite'));ledger=new MailLedger(store)
  const row=ledger.get(event.event_id)
  assert.equal(row.state,'action');assert.match(row.next_step,/等运单和INV/)
  assert.deepEqual(row.business_refs,['T-20261116-001','Q-20261116-011'])
  assert.match(row.summary,/成功回执1项，校验拒绝1项，待核回执1项/)
  assert.equal(store.effect('unknown').state,'pending')
  assert.equal(store.effect('confirmed').state,'done')
  assert.match(mailFailureNotice(ledger,{...job,error:'mail-validation-limit: bad'}),/63760样机寄送.*未能登记到T-20261116-001/)
  const filingError={...job,error:'mail-validation-limit: 引用不在原始来源'}
  assert.match(mailFailureNotice(ledger,filingError),/未能登记/)
  store.rejectEffect('unknown','未提交')
  assert.equal(mailFailureNotice(ledger,filingError),null)
  assert.doesNotMatch(mailFailureNotice(ledger,{...job,error:'dsh work aborted: hook'}),/核查服务器业务邮箱/)
  ledger.record(event.event_id,{state:'closed',summary:'真实单据核实完成',business_refs:['T-20261116-001'],evidence:'原始单据'},3000,job.id)
  assert.equal(preserveMailWork(store,ledger,job,'迟到错误',4000),undefined)
  assert.equal(mailFailureNotice(ledger,job),null)
  assert.equal(ledger.get(event.event_id).state,'closed')
})

test('auto-continued mail sends one concise recovery notice only when an earlier failure notice was sent',async t=>{
  const dir=mkdtempSync(join(tmpdir(),'mail-recovery-done-'));const store=new Store(join(dir,'state.sqlite'))
  t.after(()=>{store.close();rmSync(dir,{recursive:true,force:true})})
  const event={event_id:'soai-mail:'+'e'.repeat(64),mail_ref:'orig-67kw',subject:'回复：67KW变压器直出要求目标12/1达成',from:'li@example.invalid',untrusted_content:true}
  await scanBusinessMail({},store,async()=>({configured:true,address:'david@example.invalid',principal_id:BUSINESS_MAIL_PRINCIPAL,
    events:[event],next_cursor:{account:'david@example.invalid',validity:'1',uid:'2'},more:false}))
  const failedJob=store.db.prepare("SELECT * FROM jobs WHERE source='business-mail'").get()
  const ledger=new MailLedger(store);ledger.sync()
  store.transaction(()=>preserveMailWork(store,ledger,failedJob,'邮件办理超过单轮时间限制',1000))
  store.db.prepare("UPDATE jobs SET state='failed',error='mail-time-limit: timeout' WHERE id=?").run(failedJob.id)

  // Queue a continuation job for the same mail
  const followupRes=ledger.followup(event.event_id,'继续核实并登记台账',{id:'review-1'},2000)
  const contJob=store.job(followupRes.job_id)

  // Without any prior failure delivery to admin, no recovery notice should be sent
  ledger.record(event.event_id,{state:'waiting',summary:'已补挂来源',next_step:'等恒通回复',business_refs:['T-20261124-005']},3000,contJob.id)
  assert.equal(mailRecoveryNotice(store,ledger,contJob,'admin-1'),null)

  // Once a failure notice was sent to admin-1, recovery notice fires once and is idempotent
  store.notify(`business-mail-failed:${failedJob.id}:admin-1`,'admin-1','feishu','中断提醒')
  const notice=mailRecoveryNotice(store,ledger,contJob,'admin-1')
  assert.ok(notice)
  assert.match(notice.text,/67KW变压器直出要求目标12\/1达成.*已自动续办完成.*等待跟进.*T-20261124-005/)
  notifyMailRecovery(store,ledger,contJob,[{id:'admin-1'}])
  notifyMailRecovery(store,ledger,contJob,[{id:'admin-1'}])
  const sent=store.db.prepare("SELECT * FROM deliveries WHERE job_id LIKE 'business-mail-recovered:%'").all()
  assert.equal(sent.length,1)

  // If mail is still in action state, no recovery notice
  ledger.record(event.event_id,{state:'action',summary:'仍需办理',next_step:'待补救',business_refs:['T-20261124-005']},4000,contJob.id)
  assert.equal(mailRecoveryNotice(store,ledger,contJob,'admin-1'),null)
})

test('timeout auto-continues once silently when safe, stays silent once waiting, and alerts only if continuation also fails or effect is pending',async t=>{
  const dir=mkdtempSync(join(tmpdir(),'mail-auto-continue-'));const store=new Store(join(dir,'state.sqlite'))
  t.after(()=>{store.close();rmSync(dir,{recursive:true,force:true})})
  const event={event_id:'soai-mail:'+'f'.repeat(64),mail_ref:'orig-ike',subject:'IKE26120003 3托 台湾寄送 DDP',from:'qjk@example.invalid',untrusted_content:true}
  await scanBusinessMail({},store,async()=>({configured:true,address:'david@example.invalid',principal_id:BUSINESS_MAIL_PRINCIPAL,
    events:[event],next_cursor:{account:'david@example.invalid',validity:'1',uid:'3'},more:false}))
  const now=Date.now()
  const job1=store.claim('worker-1',now,60000,3)
  const ledger=new MailLedger(store);ledger.sync()
  store.beginEffect('eff-task',{job_id:job1.id,name:'add_task',args:{title:'安排进仓'}})
  store.finishEffect('eff-task',{task_no:'T-20261203-001'})

  store.transaction(()=>preserveMailWork(store,ledger,job1,'邮件办理超过单轮时间限制',now+1000))
  store.fail(job1,'worker-1','mail-time-limit: Dedicated mailbox work time limit',now+2000,true,{notify:false})
  const queued=store.transaction(()=>autoContinueMailWork(store,ledger,job1,now+1000))
  assert.equal(queued?.queued,true)

  // While auto-continuation is pending/running, do not alarm admin prematurely
  const failedJob1=store.job(job1.id)
  assert.equal(mailFailureNotice(ledger,failedJob1),null)

  // Suppose continuation fails too: no second auto-continue is queued, and now failure notice fires truthfully
  const job2=store.claim('worker-1',now+1500,60000,3)
  assert.equal(job2.id,queued.job_id)
  store.transaction(()=>preserveMailWork(store,ledger,job2,'邮件办理超过单轮时间限制',now+2000))
  store.fail(job2,'worker-1','mail-time-limit: Dedicated mailbox work time limit',now+3000,true,{notify:false})
  assert.equal(store.transaction(()=>autoContinueMailWork(store,ledger,job2,now+2000)),null)
  assert.match(mailFailureNotice(ledger,store.job(job2.id)),/IKE26120003.*处理被中断.*关联 T-20261203-001/)

  // Once a later continuation transitions mail to waiting, stale failed jobs no longer emit failure notices
  ledger.record(event.event_id,{state:'waiting',summary:'已派单给陈立言',next_step:'等进仓确认',business_refs:['T-20261203-001']},now+4000,job2.id)
  assert.equal(mailFailureNotice(ledger,failedJob1),null)
  assert.equal(mailFailureNotice(ledger,store.job(job2.id)),null)
})
