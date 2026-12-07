/** Negative paths for leases, durable cancellation, intake conflicts, and sandbox scope. */
import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync,writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { Store,laneOf } from '../store.mjs'
import { DatabaseSync } from 'node:sqlite'
import { setupSandbox,sandboxUsers } from '../sandbox-setup.mjs'
import { readConfig,identity,authenticate } from '../config.mjs'

test('a transferred long-lived item runs privately for its new owner while retaining its original creator',()=>{
  const temp=mkdtempSync(join(tmpdir(),'soai-item-handoff-')),path=join(temp,'work.sqlite')
  let store=new Store(path)
  try {
    const origin=store.accept('old','feishu','om_original','原同事交办',1000,null,{chat_type:'group',chat_id:'oc_original'})
    const item=store.saveItem('old',origin.session_id,{owner_id:'old',owner_name:'原负责人',owner_email:'old@example.invalid',
      ref:'Q-20261015-001-A',title:'长期品质改善',next_nudge_at:5000,origin_job_id:origin.id},1000)
    const old=store.scheduleItem(item)
    store.notify('item-followup:'+item.id+':stale','old','feishu','旧催办')
    const transferred=store.transferItemOwner(item.id,'admin',{id:'new',name:'新负责人',email:'new@example.invalid'},{},2000)
    store.close();store=new Store(path)
    const reloaded=store.item(item.id),job=store.scheduleItem(reloaded)
    assert.equal(store.isTransferredItem(reloaded),true)
    assert.equal(job.user_id,'new');assert.equal(job.source,'feishu');assert.equal(job.context_json,null)
    assert.equal(reloaded.creator_id,'old');assert.equal(reloaded.session_id,origin.session_id)
    assert.notEqual(job.session_id,origin.session_id)
    assert.equal(store.job(old.id).state,'cancelled')
    assert.equal(store.deliveries('old')[0].state,'cancelled')
    assert.equal(store.scheduleItem(reloaded).id,job.id)
    // Also recognize historical owner-transfer entries even when recorded with an employee/admin actor in `by`.
    const manual=store.saveItem('old',origin.session_id,{owner_id:'old',owner_name:'原负责人',owner_email:'old@example.invalid',
      ref:'Q-20261015-001-B',title:'手工迁移长期事项',next_nudge_at:6000,origin_job_id:origin.id},1000)
    const manualHistory=[...manual.history,{kind:'owner-transfer',by:'admin-script',from_id:'old',to_id:'new',at:'2026-11-16T00:00:00Z'}]
    store.db.prepare('UPDATE coo_open_item SET owner_id=?,history=?,version=version+1 WHERE id=?')
      .run('new',JSON.stringify(manualHistory),manual.id)
    assert.equal(store.isTransferredItem(store.item(manual.id)),true)
    assert.equal(store.scheduleItem(store.item(manual.id)).user_id,'new')
  } finally {store.close()}
})

test('a direct instruction precedes due autonomous work without interrupting an active conversation',()=>{
  const temp=mkdtempSync(join(tmpdir(),'soai-message-priority-')),store=new Store(join(temp,'work.sqlite'))
  try {
    const background=store.accept('boss','feishu','erp-task:T-20261016-004:1','定时核查',1)
    const future=store.accept('other','browser','future','尚未到期的交办',500)
    const direct=store.accept('boss','feishu','om_direct','这件事找朱兰，让她发给你',10)
    const review=store.accept('system:coo-review:hour','system','coo-review:hour','小时统筹',1)
    const claimed=store.claim('main',20,100,3)
    assert.equal(claimed.id,direct.id)
    assert.equal(store.claim('second',20,100,3),null,'same conversation keeps its active lease')
    assert.equal(store.claim('review',20,100,3,'review').id,review.id)
    assert.equal(store.job(future.id).state,'pending')
    store.complete(claimed,'main','已联系资料提供人')
    assert.equal(store.claim('main',20,100,3).id,background.id,'background work remains queued and runs afterwards')
  } finally {store.close()}
})

test('chat, mail and background lanes claim only their own work and never share a running session',()=>{
  const temp=mkdtempSync(join(tmpdir(),'soai-lanes-')),store=new Store(join(temp,'work.sqlite'))
  try {
    const mailUser='system:business-mail:'+'a'.repeat(64)
    const mail=store.accept(mailUser,'business-mail','soai-mail:'+'a'.repeat(64),'处理邮件',1,null,
      {business_mail_principal:'soai-business-mail',mail_ref:'b'.repeat(32),mailbox_address:'david@example.invalid'})
    const routine=store.accept('system:coo','system','routine:ingest','{"action":"ingest"}',1)
    const continuation=store.accept('boss','feishu','erp-task:T-20261016-004:1','定时核查',1)
    const direct=store.accept('boss','feishu','om_direct','老板交办',5)
    const colleague=store.accept('worker','wecom','wc-1','同事提问',6,null,{chat_type:'p2p',chat_id:'member-a'})
    assert.equal(laneOf(mail),'mail');assert.equal(laneOf(routine),'background')
    assert.equal(laneOf(continuation),'background');assert.equal(laneOf(direct),'chat');assert.equal(laneOf(colleague),'chat')
    assert.throws(()=>store.claim('x',20,100,3,'bogus'),/Unknown work lane/)
    const mailJob=store.claim('mail',20,100,3,'mail')
    assert.equal(mailJob.id,mail.id)
    assert.equal(store.claim('mail',20,100,3,'mail'),null,'no other mailbox work is due')
    const first=store.claim('chat',20,100,3,'chat'),second=store.claim('chat',20,100,3,'chat')
    assert.deepEqual([first.id,second.id].sort(),[direct.id,colleague.id].sort(),'two people are served side by side')
    // The boss's continuation shares the boss's session, so it waits while that conversation runs.
    const bg=store.claim('bg',20,100,3,'background')
    assert.equal(bg.id,routine.id,'routines run beside live conversations and mail')
    assert.equal(store.claim('bg',20,100,3,'background'),null,'same session is never claimed twice')
    store.complete(first.id===direct.id?first:second,'chat','已处理')
    assert.equal(store.claim('bg',20,100,3,'background').id,continuation.id)
  } finally {store.close()}
})

test('WeCom keeps private and group transcripts separate while retaining the verified employee',()=>{
  const temp=mkdtempSync(join(tmpdir(),'soai-wecom-sessions-')),store=new Store(join(temp,'work.sqlite'))
  try {
    const accept=(id,type,chat)=>store.accept('boss','wecom',id,'Work',10,null,{chat_type:type,chat_id:chat})
    const privateJob=accept('one','p2p','member-a'),again=accept('two','p2p','member-a')
    const groupA=accept('three','group','group-a'),groupB=accept('four','group','group-b')
    assert.equal(privateJob.session_id,again.session_id)
    assert.equal(new Set([privateJob.session_id,groupA.session_id,groupB.session_id,store.session('boss').id]).size,4)
    assert.ok(store.jobs('boss').every(job=>job.user_id==='boss'))
    const item=store.saveItem('boss',groupA.session_id,{ref:'QI-WECOM',title:'Continue the verified work',
      owner_email:'quality@example.invalid',owner_name:'Quality',next_nudge_at:1000,origin_job_id:groupA.id})
    const followup=store.scheduleItem(item)
    assert.equal(followup.source,'feishu')
    assert.equal(followup.context_json,null,'proactive private follow-up must not carry WeCom group identifiers')
    assert.throws(()=>store.accept('boss','wecom','invalid','Work'),/original conversation/)
  } finally {store.close()}
})

test('one lease owns a job; expired work resumes and cancellation survives reopen',()=>{
  const temp=mkdtempSync(join(tmpdir(),'soai-store-')),path=join(temp,'work.sqlite')
  let store=new Store(path)
  const job=store.accept('boss','browser','e1','Work',10)
  assert.equal(store.accept('boss','browser','e1','Work',10).id,job.id)
  assert.throws(()=>store.accept('boss','browser','e1','Different',10),/different content/)
  const first=store.claim('worker-one',10,100,3)
  assert.equal(first.id,job.id)
  assert.equal(store.claim('worker-two',50,100,3),null)
  const resumed=store.claim('worker-two',111,100,3)
  assert.equal(resumed.attempts,2)
  assert.equal(store.complete(first,'worker-one','obsolete result'),false)
  assert.equal(store.complete(resumed,'worker-two','success'),true)
  assert.equal(store.deliveries('boss').length,1)
  assert.throws(()=>store.acknowledge(store.deliveries('boss')[0].id,'quality'),/not found/)
  const pending=store.accept('boss','erp','e2','Later',1000)
  store.cancel(pending.id,'boss');store.close();store=new Store(path)
  assert.equal(store.job(pending.id).state,'cancelled')
  assert.equal(store.claim('worker-three',2000,100,3),null)
  store.close()
})

test('follow-up retains the same item identity; promise and closure retain history',()=>{
  const temp=mkdtempSync(join(tmpdir(),'soai-items-')),store=new Store(join(temp,'work.sqlite'))
  const session=store.session('boss')
  store.accept('boss','feishu','original','Work')
  const fields={owner_email:'quality@example.invalid',owner_name:'品质同事',ref:'QI-1',title:'品质验证',next_nudge_at:Date.now()+10000}
  const first=store.saveItem('boss',session.id,fields)
  assert.equal(store.saveItem('boss',session.id,fields).id,first.id)
  const followup=store.scheduleItem(first)
  assert.equal(store.scheduleItem(first).id,followup.id)
  const promised=store.changeItem(first.id,'quality',{state:'promised',due_at:'2026-10-16T10:00:00+08:00'})
  assert.equal(promised.history.length,2)
  assert.equal(store.job(followup.id).state,'cancelled')
  store.scheduleItem(promised)
  store.changeItem(first.id,'boss',{state:'closed',evidence:'Verified ERP status and report'})
  assert.equal(store.items().length,1)
  assert.equal(store.items()[0].history.length,3)
  assert.ok(store.jobs('boss').filter(j=>j.item_id).every(j=>j.state==='cancelled'))
  store.close()
})

test('sandbox rejects production endpoints and rechecks identity and entrance tokens',()=>{
  const temp=mkdtempSync(join(tmpdir(),'soai-config-'))
  const {path,config}=setupSandbox(temp,'http://127.0.0.1:34567')
  assert.equal(readConfig(path).sandbox,true)
  assert.throws(()=>authenticate(config,'erp',sandboxUsers[0].tokens.browser),/Authentication/)
  assert.equal(authenticate(config,'browser',sandboxUsers[0].tokens.browser).id,'boss')
  const changed=structuredClone(sandboxUsers);changed[0].active=false
  writeFileSync(config.identitiesPath,JSON.stringify(changed))
  assert.throws(()=>identity(config,'boss'),/revoked/)
  writeFileSync(path,JSON.stringify({...config,erpUrl:'https://erp-api.example.com'}))
  assert.throws(()=>readConfig(path),/Sandbox URLs/)
  writeFileSync(path,JSON.stringify({...config,host:'0.0.0.0'}))
  assert.throws(()=>readConfig(path),/Invalid sandbox config/)
})

test('shared memory and the exact group follow-up reply origin survive restart',()=>{
  const temp=mkdtempSync(join(tmpdir(),'soai-group-')),path=join(temp,'work.sqlite')
  let store=new Store(path)
  const privateJob=store.accept('boss','erp','private','Private',1)
  const context={chat_type:'group',chat_id:'oc_group',message_id:'om_request',parent_id:'om_file'}
  const group=store.accept('boss','feishu','group','Group',2,null,context)
  assert.equal(group.session_id,privateJob.session_id)
  const otherGroup=store.accept('boss','feishu','other-group','Other',3,null,{...context,chat_id:'oc_other'})
  assert.equal(group.session_id,otherGroup.session_id)
  const fields={origin_job_id:group.id,owner_id:'boss',owner_email:'boss@example.invalid',owner_name:'同事',ref:'QI-GROUP',title:'验证',next_nudge_at:10000}
  const item=store.saveItem('boss',group.session_id,fields)
  const followup=store.scheduleItem(item)
  assert.equal(followup.session_id,group.session_id)
  assert.deepEqual(JSON.parse(followup.context_json),context)
  store.close();store=new Store(path)
  assert.equal(store.session('boss').id,group.session_id)
  const claimed=store.claim('worker',2,100,3)
  store.complete(claimed,'worker','Private response')
  const next=store.claim('worker',3,100,3)
  store.fail(next,'worker','Fixture failure',100,true)
  assert.deepEqual(JSON.parse(store.job(next.id).context_json),context)
  assert.ok(store.deliveries('boss').some(d=>d.job_id==='failed:'+group.id))
  store.close()
})

test('version four work databases upgrade without replacing existing sessions or work',()=>{
  const temp=mkdtempSync(join(tmpdir(),'soai-upgrade-')),path=join(temp,'work.sqlite')
  let store=new Store(path)
  const job=store.accept('boss','erp','existing','Existing work',1)
  store.close()
  const previous=new DatabaseSync(path)
  previous.exec('ALTER TABLE coo_open_item DROP COLUMN origin_job_id; ALTER TABLE effects DROP COLUMN request_json; PRAGMA user_version=4')
  previous.close()
  store=new Store(path)
  assert.equal(store.db.prepare('PRAGMA user_version').get().user_version,6)
  assert.equal(store.session('boss').id,job.session_id)
  assert.equal(store.job(job.id).prompt,'Existing work')
  assert.ok(store.db.prepare('PRAGMA table_info(coo_open_item)').all().some(c=>c.name==='origin_job_id'))
  store.close()
})

test('rejected effects do not block writes; retry records pending again and unknown effects remain',()=>{
  const temp=mkdtempSync(join(tmpdir(),'soai-effects-')),store=new Store(join(temp,'work.sqlite'))
  const request={name:'attach_file_to_issue',args:{issue_no:'QI-1',file_name:'report.pptx'},user_id:'boss',job_id:'job'}
  store.beginEffect('rejected',request)
  store.rejectEffect('rejected','Denied before sending')
  assert.equal(store.unresolvedEffects().length,0)
  store.beginEffect('rejected',request)
  assert.equal(store.unresolvedEffects().length,1)
  assert.deepEqual(JSON.parse(store.effect('rejected').request_json),request)
  store.beginEffect('unknown',request)
  store.finishEffect('rejected',{verified:true})
  assert.deepEqual(store.unresolvedEffects().map(e=>e.id),['unknown'])
  store.close()
})

test('one unresolved provider incident alerts once across jobs and restart, then resets on recovery',()=>{
  const temp=mkdtempSync(join(tmpdir(),'soai-failures-')),path=join(temp,'work.sqlite')
  let store=new Store(path)
  const fail=(event,user='boss',error='dsh request failed: CONTEXT_WINDOW_EXCEEDED')=>{
    const job=store.accept(user,'feishu',event,'Original work',1)
    const claimed=store.claim('worker',1,100,3)
    assert.equal(claimed.id,job.id)
    store.fail(claimed,'worker',error,2,true)
    return job
  }
  const first=fail('one')
  store.close();store=new Store(path)
  const second=fail('two')
  assert.equal(store.deliveries('boss').length,1)
  assert.equal(store.job(second.id).state,'failed')
  assert.match(store.job(second.id).error,/CONTEXT_WINDOW_EXCEEDED/)
  fail('other-person','quality')
  assert.equal(store.deliveries('quality').length,1)
  fail('different-error','boss','dsh request failed: RATE_LIMIT')
  assert.equal(store.deliveries('boss').length,2)
  store.accept('boss','feishu','read-only-proof','Unchanged observation',1)
  store.complete(store.claim('worker',1,100,3),'worker','Unchanged',{notify:false})
  fail('still-overflowing')
  assert.equal(store.deliveries('boss').length,2)
  const recovered=store.accept('boss','feishu','recovered','Work',1)
  const claimed=store.claim('worker',1,100,3)
  store.transaction(()=>store.completeWithinTransaction(claimed,'worker','Recovered',{notify:false,recovered:true}))
  assert.equal(store.job(recovered.id).state,'done')
  fail('new-outage')
  assert.equal(store.deliveries('boss').length,3)
  assert.equal(store.job(first.id).state,'failed')
  store.close()
})

test('the first start of each job records its lane and how long it waited after becoming due',()=>{
  const temp=mkdtempSync(join(tmpdir(),'soai-waits-')),store=new Store(join(temp,'work.sqlite'))
  try {
    const first=store.accept('boss','feishu','om_first','第一条',1000)
    const second=store.accept('boss','feishu','om_second','同一人第二条',2000)
    store.accept('quality','feishu','erp-task:T-20261016-004:1','定时核查',1000)
    assert.equal(store.claim('chat',3000,100,3,'chat').id,first.id)
    assert.equal(store.claim('chat',3000,100,3,'chat'),null,'the second message waits for its own busy session')
    store.complete(first,'chat','done')
    assert.equal(store.claim('chat',50000,100,3,'chat').id,second.id)
    store.claim('bg',1500,100,3,'background')
    assert.deepEqual(store.startWaits(0),{chat:{count:2,p50_ms:48000,p95_ms:48000,max_ms:48000,over_30s:1},
      background:{count:1,p50_ms:500,p95_ms:500,max_ms:500,over_30s:0}})
    // A lease that expires and is claimed again is a retry, not another wait sample.
    store.claim('chat',60000,100,3,'chat')
    assert.equal(store.startWaits(0).chat.count,2)
    assert.deepEqual(store.startWaits(40000),{chat:{count:1,p50_ms:48000,p95_ms:48000,max_ms:48000,over_30s:1}})
  } finally {store.close()}
})
