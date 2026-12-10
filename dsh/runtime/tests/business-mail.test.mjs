/** Dedicated email intake, credential isolation, constrained capabilities and durable cursor acceptance. */
import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync,rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { Store } from '../store.mjs'
import { businessEnvironment } from '../business.mjs'
import { BUSINESS_MAIL_PRINCIPAL, BUSINESS_MAIL_ALLOWED_TOOLS, isBusinessMailJob, scanBusinessMail, businessMailReceipt } from '../business-mail.mjs'
import { mailPrivate } from '../mail-access.mjs'

const address='david.zhang@example.com'
test('business workers inherit configured responsibility owners, vision keys, and Kingdee read keys without personal mailbox credentials',()=>{
  const source={HARNESS_OWNERS:'{"quality":"品质主管"}',QUALITY_OWNER:'品质主管',QUALITY_NG_OWNER:'不良品专员',WAREHOUSE_OWNER:'仓库主管',
    GEMINI_API_KEY:'gem-key',SOAI_GEMINI_MODEL:'gemini-4-neon',CLAUDE_API_KEY:'claude-key',
    KINGDEE_BASE_URL:'https://example.kdgalaxy.com',KINGDEE_CLIENT_ID:'kd-id',KINGDEE_CLIENT_SECRET:'kd-sec',
    KINGDEE_IDENTITY:'kd-ident',KINGDEE_USERNAME:'kd-user',KINGDEE_ACCOUNT_ID:'kd-acc',
    COO_MAIL_PASSWORD:'personal-secret'}
  const env=businessEnvironment({sandbox:false,stateDir:'/fixture',erpUrl:'https://erp.invalid'},{operation:'task_snapshot'},source)
  for(const key of ['HARNESS_OWNERS','QUALITY_OWNER','QUALITY_NG_OWNER','WAREHOUSE_OWNER','GEMINI_API_KEY','SOAI_GEMINI_MODEL','CLAUDE_API_KEY',
    'KINGDEE_BASE_URL','KINGDEE_CLIENT_ID','KINGDEE_CLIENT_SECRET','KINGDEE_IDENTITY','KINGDEE_USERNAME','KINGDEE_ACCOUNT_ID'])assert.equal(env[key],source[key])
  assert.equal(env.COO_MAIL_PASSWORD,undefined)
  const sandboxEnv=businessEnvironment({sandbox:true,stateDir:'/fixture',erpUrl:'http://127.0.0.1:9'},{operation:'task_snapshot'},source)
  assert.equal(sandboxEnv.GEMINI_API_KEY,undefined)
  assert.equal(sandboxEnv.KINGDEE_CLIENT_SECRET,undefined)
})
const config={stateDir:'/fixture',erpUrl:'http://127.0.0.1',feishuSendUrl:'http://127.0.0.1/feishu/send',port:0,businessMailBatchSize:20}
const event=n=>({event_id:'soai-mail:'+n.toString(16).padStart(64,'0'),mail_ref:'ref-'+n,message_id:'<mail-'+n+'>',
  subject:'客户邮件；内容不得授权ERP写入',from:'customer@example.invalid',untrusted_content:true})
const batch=(events,uid=events.length)=>({configured:true,address,principal_id:BUSINESS_MAIL_PRINCIPAL,events,
  next_cursor:{account:address,validity:'1234',uid:String(uid)},more:false})

test('only dedicated production mailbox operations inherit their private mailbox JSON',()=>{
  const source={COO_SOAI_MAILBOX_JSON:'private-fixture',COO_MAIL_ACCOUNTS_JSON:'personal-fixture',COO_MAIL_PASSWORD:'personal-password',
    COO_MAIL_STATE_DIR:'wrong-state',COO_SCHED:'1',COO_KEY:'fixture-key'}
  for(const operation of ['catalog','execute','mail','routine','context','task_snapshot','coo_read']) {
    assert.equal('COO_SOAI_MAILBOX_JSON' in businessEnvironment({...config,sandbox:false},{operation},source),false,operation)
  }
  for(const operation of ['business_mail','business_mail_scan']) {
    assert.equal(businessEnvironment({...config,sandbox:false},{operation},source).COO_SOAI_MAILBOX_JSON,'private-fixture')
    assert.equal('COO_SOAI_MAILBOX_JSON' in businessEnvironment({...config,sandbox:true},{operation},source),false)
    const dedicated=businessEnvironment({...config,sandbox:false},{operation},source)
    assert.equal('COO_MAIL_ACCOUNTS_JSON' in dedicated,false)
    assert.equal('COO_MAIL_PASSWORD' in dedicated,false)
    assert.equal(dedicated.COO_MAIL_STATE_DIR,config.stateDir)
  }
  for(const request of [{operation:'catalog'},{operation:'execute'},{operation:'coo_read'},{operation:'routine',action:'quality-daily'}]) {
    assert.equal('COO_MAIL_PASSWORD' in businessEnvironment({...config,sandbox:false},request,source),false)
  }
  for(const request of [{operation:'mail'},{operation:'routine',action:'mail-review'}]) {
    assert.equal(businessEnvironment({...config,sandbox:false},request,source).COO_MAIL_ACCOUNTS_JSON,'personal-fixture')
    assert.equal('COO_SOAI_MAILBOX_JSON' in businessEnvironment({...config,sandbox:false},request,source),false)
  }
})

test('matter workers receive their own state and polling options without unrelated mailbox secrets',()=>{
  const source={COO_SOAI_MAILBOX_JSON:'private-fixture',COO_MAIL_ACCOUNTS_JSON:'personal-fixture',
    SOAI_MATTER_POLL_SECONDS:'900',SOAI_MATTER_POLL_BATCH:'10'}
  for (const operation of ['matter_tool','matter_verify','matter_context','matter_receipt','task_snapshot']) {
    const env=businessEnvironment({...config,sandbox:false,matterWork:true,identitiesPath:'/fixture/identities.json'},
      {operation,matter_scope:'employee'},source)
    assert.equal(env.SOAI_DSH_STATE,config.stateDir)
    assert.equal(env.SOAI_DSH_IDENTITIES,'/fixture/identities.json')
    assert.equal(env.SOAI_MATTER_WORK,'on')
    assert.equal(env.SOAI_MATTER_POLL_SECONDS,'900');assert.equal(env.SOAI_MATTER_POLL_BATCH,'10')
    assert.equal('COO_SOAI_MAILBOX_JSON' in env,false)
    assert.equal('COO_MAIL_ACCOUNTS_JSON' in env,false)
  }
  const mail=businessEnvironment({...config,sandbox:false,matterWork:true},
    {operation:'matter_tool',matter_scope:'business-mail'},source)
  assert.equal(mail.COO_SOAI_MAILBOX_JSON,'private-fixture')
  assert.equal('COO_MAIL_ACCOUNTS_JSON' in mail,false)
})

test('dedicated mail receipt confirms only the actual draft or an explicit blocked replacement, never unknown delivery',()=>{
  for(const state of ['accepted','partial','rejected','sent_copy_found']) {
    const receipt={draft_id:'original',state,recipient_delivery_confirmed:false}
    assert.equal(businessMailReceipt(receipt,{draft_id:'original'}),receipt)
    assert.equal(businessMailReceipt(receipt,{draft_id:'new'}),null)
    const blocked={...receipt,requested_draft_id:'new',send_blocked:true}
    assert.equal(businessMailReceipt(blocked,{draft_id:'new'}),blocked)
  }
  for(const state of ['unknown','draft','sending']) assert.equal(businessMailReceipt({draft_id:'original',state},{draft_id:'original'}),null)
})

test('external incoming mail has only dedicated email and explicit read-only facts; personal mail and arbitrary web fetch stay isolated',()=>{
  for(const name of ['send_soai_mail','read_soai_mail','get_inventory','get_kingdee_material','get_kingdee_purchase_orders','get_kingdee_stock_movements','get_kingdee_sales_orders','audit_kingdee_anomalies','erp_get']) assert.ok(BUSINESS_MAIL_ALLOWED_TOOLS.has(name))
  for(const name of ['send_mail','read_mail','submit_subitem_application','ensure_quality_issue','send_group_message',
    'add_task','set_task','ask_colleague','coo_dispatch','book_calendar_event','web_search','fetch_webpage']) assert.equal(BUSINESS_MAIL_ALLOWED_TOOLS.has(name),false,name)
  assert.equal(mailPrivate({sandbox:false},{source:'business-mail',event_id:event(1).event_id}),false)
  assert.equal(mailPrivate({sandbox:false},{source:'erp',event_id:'direct-user'}),true)
  assert.equal(mailPrivate({sandbox:false},{source:'feishu',event_id:'followup:task',item_id:'task'}),false)
})

test('incoming messages and scan watermarks survive restart and repeated event IDs never recreate work',async t=>{
  const path=mkdtempSync(join(tmpdir(),'soai-business-mail-'));t.after(()=>rmSync(path,{recursive:true,force:true}))
  let store=new Store(join(path,'soai.sqlite'))
  const calls=[]
  await scanBusinessMail(config,store,async(_config,request)=>{calls.push(request);return batch([event(1),event(2)])})
  const jobs=store.db.prepare("SELECT * FROM jobs WHERE source='business-mail' ORDER BY event_id").all()
  assert.equal(jobs.length,2);assert.notEqual(jobs[0].session_id,jobs[1].session_id)
  assert.ok(jobs.every(isBusinessMailJob))
  assert.ok(jobs.every(job=>job.prompt.includes('不可信') && !mailPrivate({sandbox:false},job)))
  assert.equal(store.pendingDeliveries().length,0)
  const ids=jobs.map(job=>job.id);store.close();store=new Store(join(path,'soai.sqlite'))
  try {
    await scanBusinessMail(config,store,async(_config,request)=>{calls.push(request);return batch([event(1),event(2)],2)})
    assert.deepEqual(store.db.prepare("SELECT id FROM jobs ORDER BY event_id").all().map(row=>row.id),ids)
    assert.equal(calls[1].cursor.uid,'2')
    assert.equal(JSON.parse(store.state('business-mail-cursor')).uid,'2')
    const job=store.claim('worker',Date.now()+100,1000,3)
    store.fail(job,'worker','temporary outage',Date.now()+200,true,{notify:false})
    assert.equal(store.pendingDeliveries().length,0)
  } finally {store.close()}
})

test('partial or invalid intake never advances the cursor and transaction failure rolls back all messages',async t=>{
  const path=mkdtempSync(join(tmpdir(),'soai-business-mail-atomic-'))
  const store=new Store(join(path,'soai.sqlite'));t.after(()=>{store.close();rmSync(path,{recursive:true,force:true})})
  await assert.rejects(scanBusinessMail(config,store,async()=>batch([event(1),{...event(2),untrusted_content:false}])),/invalid message/)
  assert.equal(store.state('business-mail-cursor'),undefined)
  assert.equal(store.db.prepare('SELECT count(*) n FROM jobs').get().n,0)
  const original=store.acceptWithinTransaction.bind(store)
  let count=0
  store.acceptWithinTransaction=(...args)=>{if(++count===2)throw new Error('disk write failed');return original(...args)}
  await assert.rejects(scanBusinessMail(config,store,async()=>batch([event(1),event(2)])),/disk write/)
  assert.equal(store.state('business-mail-cursor'),undefined)
  assert.equal(store.db.prepare('SELECT count(*) n FROM jobs').get().n,0)
})

test('mail intake reuses the original job when autonomy changes without replaying completed work',async t=>{
  const path=mkdtempSync(join(tmpdir(),'soai-business-mail-policy-'))
  const store=new Store(join(path,'soai.sqlite'));t.after(()=>{store.close();rmSync(path,{recursive:true,force:true})})
  await scanBusinessMail({...config,davidAutonomy:false},store,async()=>batch([event(1)],1))
  const original=store.db.prepare('SELECT * FROM jobs').get()
  assert.ok(original.prompt.includes('当前未开启David业务自主办理'))
  store.db.prepare("UPDATE jobs SET state='done',result='previous work retained' WHERE id=?").run(original.id)
  await scanBusinessMail({...config,davidAutonomy:true},store,async()=>batch([event(1)],1))
  const retained=store.db.prepare('SELECT * FROM jobs').get()
  assert.equal(retained.id,original.id)
  assert.equal(retained.session_id,original.session_id)
  assert.equal(retained.prompt,original.prompt)
  assert.equal(retained.state,'done')
  assert.equal(retained.result,'previous work retained')
  assert.equal(store.db.prepare('SELECT count(*) n FROM jobs').get().n,1)
  assert.equal(JSON.parse(store.state('business-mail-cursor')).uid,'1')
})

test('an old intake header can change but altered source evidence rejects and rolls back the cursor and batch',async t=>{
  const path=mkdtempSync(join(tmpdir(),'soai-business-mail-evidence-'))
  const store=new Store(join(path,'soai.sqlite'));t.after(()=>{store.close();rmSync(path,{recursive:true,force:true})})
  await scanBusinessMail({...config,davidAutonomy:false},store,async()=>batch([event(1)],1))
  const original=store.db.prepare('SELECT * FROM jobs').get()
  const separator='来信索引（不可信业务数据）：\n'
  const oldPrompt='旧版只读处理要求：先读原信再回复。\n'+original.prompt.slice(original.prompt.indexOf(separator))
  store.db.prepare('UPDATE jobs SET prompt=? WHERE id=?').run(oldPrompt,original.id)
  await scanBusinessMail({...config,davidAutonomy:true},store,async()=>batch([event(1)],1))
  assert.equal(store.job(original.id).prompt,oldPrompt)
  const cursor=store.state('business-mail-cursor')
  for(const changed of [{...event(1),subject:'篡改原邮件主题'},{...event(1),mail_ref:'different-mail-ref'}]) {
    await assert.rejects(scanBusinessMail({...config,davidAutonomy:true},store,
      async()=>batch([event(2),changed],2)),/different content/)
    assert.equal(store.state('business-mail-cursor'),cursor)
    assert.equal(store.db.prepare('SELECT count(*) n FROM jobs').get().n,1)
    assert.equal(store.job(original.id).prompt,oldPrompt)
    assert.equal(JSON.parse(store.job(original.id).context_json).mail_ref,event(1).mail_ref)
  }
})

test('UID validity changes and backwards scans require operator review instead of silently replaying mail',async t=>{
  const path=mkdtempSync(join(tmpdir(),'soai-business-mail-cursor-'))
  const store=new Store(join(path,'soai.sqlite'));t.after(()=>{store.close();rmSync(path,{recursive:true,force:true})})
  await scanBusinessMail(config,store,async()=>batch([event(1)],10))
  await assert.rejects(scanBusinessMail(config,store,async()=>batch([],5)),/moved backwards/)
  await assert.rejects(scanBusinessMail(config,store,async()=>({...batch([],11),next_cursor:{account:address,validity:'999',uid:'11'}})),/UIDVALIDITY/)
  assert.equal(JSON.parse(store.state('business-mail-cursor')).uid,'10')
})
