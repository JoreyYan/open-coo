/** ERP execution authority and receipt matching remain independent from model-selected tool fields. */
import test from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,rmSync} from 'node:fs'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {Store} from '../store.mjs'
import {TaskWork} from '../task-work.mjs'
import {businessEnvironment} from '../business.mjs'
import {businessMailAllowed} from '../business-mail.mjs'
import {erpPreparationReceipt,erpExecutionReceipt,erpHumanInstruction,erpDavidJob,erpMaterialReadJob} from '../erp-write.mjs'
import {verifiers} from '../effect-reconcile.mjs'

const prepared_id='21a93c59-f44f-40c7-8f55-690a7473af50',fingerprint='b'.repeat(64),operation_id='a'.repeat(64)
const prepared={success:true,state:'prepared',effect_state:'confirmed',verified:true,prepared_id,fingerprint,operation_id}
const executed={...prepared,state:'confirmed',submitted:true,result:{http_status:200,data:{success:true}}}

test('preparation and execution require their exact persisted identities and independent business success',()=>{
  assert.ok(erpPreparationReceipt(prepared,operation_id))
  assert.equal(erpPreparationReceipt(prepared,'c'.repeat(64)),null)
  assert.equal(erpPreparationReceipt(executed,operation_id),null)
  assert.ok(erpExecutionReceipt(executed,{prepared_id,fingerprint}))
  for(const change of [{prepared_id:'other'},{fingerprint:'c'.repeat(64)},{verified:false},{state:'unknown'},
    {submitted:false},{result:{http_status:202,data:{success:false}}},{result:{http_status:500,data:{success:true}}}]) {
    assert.equal(erpExecutionReceipt({...executed,...change},{prepared_id,fingerprint}),null,JSON.stringify(change))
  }
})

test('a live internal request is not interchangeable with an email, review or autonomous follow-up',()=>{
  for(const source of ['erp','feishu','wecom','browser']) assert.equal(erpHumanInstruction({source,event_id:'human'}),true)
  for(const source of ['business-mail','system']) assert.equal(erpHumanInstruction({source,event_id:'human'}),false)
  for(const event_id of ['erp-task:T-20261113-008:1','task-private-reply:Q:T-20261113-008','task-reply:om:T-20261113-008','followup:item','coo-review:hour']) {
    assert.equal(erpHumanInstruction({source:'feishu',event_id}),false,event_id)
  }
  assert.equal(erpHumanInstruction({source:'erp',event_id:'human',item_id:'item'}),false)
})

test('scheduling an ordinary employee item cannot acquire the server David write identity',()=>{
  const config={erpWrite:true,davidAutonomy:true}
  for(const job of [{source:'feishu',event_id:'followup:item',item_id:'item'},
    {source:'feishu',event_id:'erp-task:T-20261113-008:1'},
    {source:'erp',event_id:'human',context_json:JSON.stringify({erp_write_principal:'david'})}]) {
    assert.equal(erpDavidJob(config,job,false,false),false)
  }
  assert.equal(erpDavidJob(config,{},true,false),true)
  assert.equal(erpDavidJob(config,{},false,true),true)
  assert.equal(erpDavidJob({...config,erpWrite:false},{},true,true),false)
  assert.equal(businessMailAllowed(true,false).has('erp_execute_write'),false)
  assert.equal(businessMailAllowed(true,true).has('erp_execute_write'),true)
})

test('the material GET grant remains exact and independent from ERP mutation enablement',()=>{
  const config={erpWrite:false,davidAutonomy:true},args={path:'/api/erp/materials/lookup'}
  assert.equal(erpMaterialReadJob(config,{},false,true,'erp_get',args),true)
  assert.equal(erpMaterialReadJob(config,{},true,false,'erp_get',args),true)
  assert.equal(erpDavidJob(config,{},true,true),false)
  for(const [job,mail,review,name,input] of [
    [{source:'erp',event_id:'human'},false,false,'erp_get',args],
    [{source:'system',event_id:'routine:hour'},false,false,'erp_get',args],
    [{source:'feishu',event_id:'followup:item',item_id:'item'},false,false,'erp_get',args],
    [{},false,true,'erp_get',{path:'/api/erp/inventory/current'}],
    [{},false,true,'erp_execute_write',args],
  ])assert.equal(erpMaterialReadJob(config,job,mail,review,name,input),false)
  assert.equal(erpMaterialReadJob({...config,davidAutonomy:false},{},true,true,'erp_get',args),false)
})

test('review-owned explicit task delegation survives SQLite reopen and only grants the original task',()=>{
  const root=mkdtempSync(join(tmpdir(),'erp-write-grant-')),path=join(root,'state.sqlite')
  let store=new Store(path),work=new TaskWork(store,1000)
  const task_no='T-20261113-008',people=[{id:'rd',name:'研发',roles:[],active:true}]
  try {
    work.sync([{task_no,title:'补齐BOM',owner:'研发',status:'open'}],people,1000)
    work.dispatch(task_no,{next_step:'核实原BOM后执行',erp_write_grant:'david-v1'},1100)
    store.close();store=new Store(path);work=new TaskWork(store,1000)
    work.schedule(people,1200)
    const job=store.db.prepare("SELECT * FROM jobs WHERE event_id LIKE 'erp-task:%'").get()
    assert.ok(erpDavidJob({erpWrite:true,davidAutonomy:true},job,false,false))
    const context=JSON.parse(job.context_json)
    assert.equal(erpDavidJob({erpWrite:true,davidAutonomy:true},{...job,context_json:JSON.stringify({...context,task_no:'T-20261113-009'})},false,false),false)
  } finally {store.close();rmSync(root,{recursive:true,force:true})}
})

test('generic worker receives ERP grant flags and only mail-source David workers receive mailbox credentials',()=>{
  const config={sandbox:false,erpWrite:true,davidAutonomy:true,stateDir:'/fixture',erpUrl:'http://127.0.0.1',feishuSendUrl:'http://127.0.0.1/send'}
  const source={COO_KEY:'fixture',COO_SOAI_MAILBOX_JSON:'private-fixture',COO_MAIL_PASSWORD:'personal-fixture'}
  for(const request of [{operation:'execute'},{operation:'erp_write'},
    {operation:'erp_write',erp_write_principal:'david'},
    {operation:'erp_write',erp_write_source_kind:'email'}]) {
    const env=businessEnvironment(config,request,source)
    assert.equal(env.SOAI_ERP_WRITE,'on');assert.equal(env.COO_SOAI_MAILBOX_JSON,undefined)
    assert.equal(env.COO_MAIL_PASSWORD,undefined)
  }
  const env=businessEnvironment(config,{operation:'erp_write',erp_write_principal:'david',erp_write_source_kind:'email'},source)
  assert.equal(env.COO_SOAI_MAILBOX_JSON,'private-fixture')
  assert.equal(businessEnvironment({...config,sandbox:true},{operation:'erp_write',erp_write_principal:'david',erp_write_source_kind:'email'},source).COO_SOAI_MAILBOX_JSON,undefined)
})

test('background reconciliation performs only the original receipt read and never infers absence from unknown',()=>{
  assert.deepEqual(verifiers.erp_prepare_write.read({},operation_id),{name:'erp_get_write_receipt',arguments:{operation_id}})
  assert.ok(verifiers.erp_prepare_write.settle(prepared,{},operation_id).done)
  assert.deepEqual(verifiers.erp_execute_write.read({prepared_id,fingerprint}),{name:'erp_get_write_receipt',arguments:{prepared_id}})
  assert.equal(verifiers.erp_execute_write.settle({...executed,state:'unknown',verified:false},{prepared_id,fingerprint}),null)
  assert.ok(verifiers.erp_execute_write.settle(executed,{prepared_id,fingerprint}).done)
})
