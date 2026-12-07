/** Mail conclusions, unanswered questions and source identity survive native worker restarts. */
import test from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,rmSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {Store} from '../store.mjs'
import {MailLedger} from '../mail-ledger.mjs'
import {businessMailAllowed,scanBusinessMail,BUSINESS_MAIL_PRINCIPAL} from '../business-mail.mjs'
import {businessEnvironment} from '../business.mjs'

const event={event_id:'soai-mail:'+'1'.repeat(64),mail_ref:'original-ref',subject:'大飞，请登记品质异常',from:'colleague@example.invalid',untrusted_content:true}
const address='david.zhang@example.invalid'
async function seed(store) {
  await scanBusinessMail({businessMailBatchSize:20},store,async()=>({configured:true,address,principal_id:BUSINESS_MAIL_PRINCIPAL,
    events:[event],next_cursor:{account:address,validity:'1',uid:'1'},more:false}))
  return store.db.prepare("SELECT * FROM jobs WHERE source='business-mail'").get()
}

test('standing grant exposes business work without granting personal mailbox access',()=>{
  for (const name of ['ensure_mail_quality_issue','add_task','remember','communicate_feishu','record_mail_work']) {
    assert.equal(businessMailAllowed(false).has(name),false)
    assert.equal(businessMailAllowed(true).has(name),true)
  }
  for (const name of ['send_mail','read_mail','set_task','submit_subitem_application']) assert.equal(businessMailAllowed(true).has(name),false)
  const env=businessEnvironment({sandbox:false,stateDir:'/fixture',erpUrl:'https://erp.invalid',davidAutonomy:true},
    {operation:'business_mail_work'},{COO_SOAI_MAILBOX_JSON:'dedicated-test',COO_MAIL_PASSWORD:'personal-test'})
  assert.equal(env.SOAI_DAVID_AUTONOMY,'on');assert.equal(env.COO_SOAI_MAILBOX_JSON,'dedicated-test')
  assert.equal(env.COO_MAIL_PASSWORD,undefined)
})

test('a completed email response remains open business work until disposition is recorded',async t=>{
  const dir=mkdtempSync(join(tmpdir(),'mail-ledger-status-')),store=new Store(join(dir,'state.sqlite'))
  t.after(()=>{store.close();rmSync(dir,{recursive:true,force:true})})
  await seed(store);const job=store.claim('worker',Date.now()+1,60000,3),ledger=new MailLedger(store)
  ledger.sync();assert.equal(ledger.list().total,1)
  store.complete(job,'worker','已回复邮件，但尚未收到检测资料',{notify:false})
  ledger.finish(job,'已回复邮件，但尚未收到检测资料')
  assert.equal(ledger.get(event.event_id).state,'processed')
  assert.equal(ledger.overview().open_count,1)
  assert.throws(()=>ledger.record(event.event_id,{state:'closed',summary:'已发邮件'}),/闭环/)
  assert.throws(()=>ledger.record(event.event_id,{state:'waiting',summary:'等待'}),/下一步/)
  ledger.record(event.event_id,{state:'waiting',summary:'等待现场证据',next_step:'核对数据',business_refs:['T-20261112-001']},Date.now(),job.id)
  ledger.finish(job,'模型结束，不能覆盖登记的等待状态')
  assert.equal(ledger.get(event.event_id).state,'waiting')
  assert.equal(ledger.get(event.event_id).recorded_job_id,job.id)
})

test('progress-only mail leaves the review queue after its own evidence is linked to each named task',async t=>{
  const dir=mkdtempSync(join(tmpdir(),'mail-filed-')),store=new Store(join(dir,'state.sqlite'))
  t.after(()=>{store.close();rmSync(dir,{recursive:true,force:true})})
  const job=await seed(store),ledger=new MailLedger(store),id=event.event_id,task='T-20261117-004'
  ledger.sync()
  const args={state:'filed',summary:'8箱已进仓，原任务等待实际起飞',business_refs:[task]}
  const confirm=(key,sourceId)=>{
    store.beginEffect(key,{job_id:job.id,name:'link_matter_source',args:{source_id:sourceId}})
    store.finishEffect(key,{event:{id:key,task_no:task,kind:'source_linked',source:{channel:'email',source_id:sourceId}}})
  }
  confirm('other-mail','unrelated')
  assert.throws(()=>ledger.record(id,args),/入账回执/)
  confirm('this-mail',id)
  store.beginEffect('unknown',{job_id:job.id,name:'send_soai_mail',args:{draft_id:'draft'}})
  assert.throws(()=>ledger.record(id,args),/待核对/)
  store.rejectEffect('unknown','未提交')
  assert.throws(()=>ledger.record(id,{...args,business_refs:[task,'T-20261118-004']}),/入账回执/)
  // The refusal names the field at fault, so a filing that already has its tasks linked is not sent to link them again.
  assert.throws(()=>ledger.record(id,{...args,next_step:'随 '+task+' 跟进'}),/不能带 next_step 或 next_review_at.*去掉这两项再记 filed.*改记 waiting 或 action/)
  assert.throws(()=>ledger.record(id,{...args,next_review_at:'2026-12-02T09:00:00+08:00'}),/不能带 next_step 或 next_review_at/)
  assert.throws(()=>ledger.record(id,{...args,business_refs:[]}),/business_refs 填已用 link_matter_source 关联的任务号/)
  assert.doesNotThrow(()=>ledger.record(id,{...args,state:'waiting',next_step:'等货代回传起飞时间'}))
  assert.equal(ledger.record(id,args).state,'filed')
  assert.equal(ledger.overview().open_count,0)
  assert.throws(()=>ledger.followup(id,'重复问',{id:'review'}),/已结束/)
})

test('a verified colleague inquiry answer resumes its original mail even before the next planned check',async t=>{
  const dir=mkdtempSync(join(tmpdir(),'mail-inquiry-wake-')),path=join(dir,'state.sqlite')
  let store=new Store(path)
  t.after(()=>{store.close();rmSync(dir,{recursive:true,force:true})})
  const mail=await seed(store),ledger=new MailLedger(store),now=Date.now()
  ledger.sync();store.claim('worker',now+1,60000,3)
  ledger.record(event.event_id,{state:'waiting',summary:'已问品质',next_step:'等检测结果',next_review_at:new Date(now+3600000).toISOString()},now,mail.id)
  store.beginEffect('inquiry',{name:'ask_colleague',job_id:mail.id,args:{question:'检测结果如何？'}})
  store.finishEffect('inquiry',{ok:true,thread_no:'Q-20261112-001',to_id:'quality'})
  store.complete(mail,'worker','等待品质',{notify:false});store.close();store=new Store(path)
  const resumed=new MailLedger(store),reply={id:'actual-verified-reply'}
  assert.deepEqual(resumed.wakeInquiry('Q-other','不相关的答复',reply,now+100),[])
  const first=resumed.wakeInquiry('Q-20261112-001','已上传测试报告',reply,now+100)
  assert.equal(first[0].queued,true)
  assert.equal(resumed.eventFor(store.job(first[0].job_id)),event.event_id)
  assert.match(store.job(first[0].job_id).prompt,/已上传测试报告/)
  const second=resumed.wakeInquiry('Q-20261112-001','已上传测试报告',reply,now+100)
  assert.equal(second[0].queued,false);assert.equal(first[0].job_id,second[0].job_id)
  const followup=store.claim('worker',now+200,60000,3)
  store.complete(followup,'worker','已核对答复',{notify:false})
  resumed.record(event.event_id,{state:'waiting',summary:'已完成本轮答复核对',next_step:'等待验证结果'},now+300,followup.id)
  const replay=resumed.wakeInquiry('Q-20261112-001','已上传测试报告',reply,now+400)
  assert.equal(replay[0].queued,false);assert.equal(replay[0].job_id,followup.id)
})
