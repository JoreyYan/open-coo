/** Unconfirmed write receipts: which reads finish them, which release them, and which receipts are not judged yet. */
import test from 'node:test'
import assert from 'node:assert/strict'
import { verifiers, settleable, pendingEffectBlocks, matterPlanReceipt, receiptDiagnostics } from '../effect-reconcile.mjs'

test('an uncertain matter plan locks only writes to the same matter while other unknown writes keep their lock',()=>{
  const args={task_no:'T-20261113-001',plan:{goal:'原目标'}}
  const pending={id:'plan-op',request_json:JSON.stringify({name:'save_matter_plan',args})}
  const businessMail=new Set(['send_soai_mail'])
  const blocked=(name,arguments_,operationId='new-op',receipt=pending)=>pendingEffectBlocks(receipt,
    {name,args:arguments_,operationId,businessMail,isBusinessMail:businessMail.has(name)})
  for (const name of ['save_matter_plan','link_matter_source','verify_matter']) {
    assert.equal(blocked(name,args),true)
    assert.equal(blocked(name,{task_no:'T-20261113-002'}),false)
  }
  assert.equal(blocked('save_matter_plan',args,'plan-op'),false,'same id may read back its own result')
  assert.equal(blocked('ask_colleague',{question:'核对供应商交期'}),false)
  assert.equal(blocked('send_soai_mail',{draft_id:'draft'}),false)
  assert.equal(blocked('get_matter_context',args),false)
  const unknown={id:'other-op',request_json:JSON.stringify({name:'erp_execute_write',args:{prepared_id:'p'}})}
  assert.equal(blocked('save_matter_plan',{task_no:'T-20261113-002'},'new-op',unknown),true)
  assert.equal(blocked('ask_colleague',{},'new-op',unknown),true)
  const noScope={id:'bad-plan',request_json:JSON.stringify({name:'save_matter_plan',args:{}})}
  assert.equal(blocked('add_task',{},'new-op',noScope),true,'unidentifiable plans cannot get resource isolation')
})

test('plan recovery requires its original task, arguments and operation id; unknown or absence is not rejection',()=>{
  const args={task_no:'T-20261113-001',expected_revision:2,expected_task_fingerprint:'task-hash',plan:{goal:'原目标'}}
  const receipt={name:'save_matter_plan',operation_id:'original-id',task_no:args.task_no,arguments:args,
    actor_email:'david.zhang@example.invalid',effect_state:'confirmed',result:{schema_version:1,task:{task_no:args.task_no}}}
  assert.deepEqual(matterPlanReceipt(receipt,args,'original-id'),{done:receipt.result})
  assert.deepEqual(matterPlanReceipt({...receipt,effect_state:'not_started',reason:'operator不允许该枚举'},args,'original-id'),
    {absent:'operator不允许该枚举'})
  for (const changed of [{operation_id:'another-id'},{task_no:'T-20261113-002'},
    {arguments:{...args,expected_revision:3}},{actor_email:''},{effect_state:'unknown'},{effect_state:'absent'}]) {
    assert.equal(matterPlanReceipt({...receipt,...changed},args,'original-id'),null)
  }
  assert.equal(matterPlanReceipt({found:false},args,'original-id'),null)
  assert.equal(verifiers.save_matter_plan.silent,true)
  assert.deepEqual(verifiers.save_matter_plan.read(args),{name:'save_matter_plan',arguments:args})
})

test('a quality issue receipt finishes when the issue is found and is released only on a real absence',()=>{
  const v=verifiers.ensure_quality_issue
  assert.deepEqual(v.read({source_message_id:'om_1',description:'x'}),{name:'get_quality_issue_source',arguments:{source_message_id:'om_1'}})
  assert.equal(v.settle({found:true,verified:true,issue:{issue_no:'QI-1'}}).done.issue.issue_no,'QI-1')
  assert.match(v.settle({found:false,verified:false,issue:null}).absent,/查不到/)
  assert.equal(v.settle(undefined),null)
  assert.equal(v.settle({found:true,verified:false}),null,'found but unverified decides nothing')
})

test('uncertain source, verification and progress writes isolate the exact original task',()=>{
  const businessMail=new Set(['send_soai_mail']),args={task_no:'T-20261117-001'}
  for (const tool of ['link_matter_source','verify_matter','report_task_progress','update_task_assignment','set_task']) {
    const pending={id:'original',request_json:JSON.stringify({name:tool,args})}
    const blocked=(name,task_no)=>pendingEffectBlocks(pending,{name,args:{task_no},operationId:'new',businessMail,isBusinessMail:false})
    assert.equal(blocked('save_matter_plan',args.task_no),tool!=='report_task_progress')
    assert.equal(blocked('save_matter_plan','T-20261117-002'),false)
    assert.equal(blocked('report_task_progress','T-20261117-002'),false)
    assert.equal(blocked('ask_colleague',args.task_no),false)
  }
  const pending={id:'plan',request_json:JSON.stringify({name:'save_matter_plan',args})}
  assert.equal(pendingEffectBlocks(pending,{name:'report_task_progress',args,operationId:'progress',businessMail,isBusinessMail:false}),false)
})

test('source/verification recovery requires the exact durable result and diagnostics exclude private arguments',()=>{
  for (const name of ['link_matter_source','verify_matter']) {
    const args={task_no:'T-20261117-001'},value={name,arguments:args,operation_id:'original',task_no:args.task_no,
      actor_email:'coo@example.invalid',effect_state:'confirmed',result:{success:true}}
    assert.equal(verifiers[name].settle(value,args,'original').done.success,true)
    assert.equal(verifiers[name].settle(value,args,'different'),null)
    assert.equal(verifiers[name].settle({...value,name:'save_matter_plan'},args,'original'),null)
    assert.equal(verifiers[name].silent,true)
    assert.equal(settleable({request_json:JSON.stringify({name,args,at:1})},{state:'done'},10000,100).name,name)
  }
  const data=receiptDiagnostics({unresolvedEffects:()=>[{id:'op',request_json:JSON.stringify({name:'verify_matter',args:{task_no:'T-20261117-001',password:'private'},job_id:'job',at:1})}],job:()=>({state:'done'})},1000)
  assert.equal(data[0].task_scoped,true)
  assert.equal(JSON.stringify(data).includes('private'),false)
})

test('attachments and images settle on the exact file name of the issue',()=>{
  const issue={issue_no:'QI-1',files:[{title:'RPT-1',file_url:'https://x'},{title:'om_2-img_3.jpg',file_url:'https://y'}]}
  assert.equal(verifiers.attach_file_to_issue.settle(issue,{issue_no:'QI-1',file_name:'RPT-1'}).done.file,'RPT-1')
  assert.match(verifiers.attach_file_to_issue.settle(issue,{issue_no:'QI-1',file_name:'RPT-2'}).absent,/QI-1 上没有这份附件/)
  assert.equal(verifiers.attach_quality_image.settle(issue,{issue_no:'QI-1',message_id:'om_2',resource_key:'img_3'}).done.file,'om_2-img_3.jpg')
  assert.equal(verifiers.attach_file_to_issue.settle({issue_no:'QI-1'},{file_name:'RPT-1'}),null,'no file list decides nothing')
})

test('a description revision settles on the new description and its source file',()=>{
  const v=verifiers.revise_quality_issue,args={issue_no:'QI-1',description:'新描述',source_message_id:'om_9'}
  assert.ok(v.settle({issue_no:'QI-1',description:'新描述',files:[{source_message_id:'om_9'}]},args).done.verified)
  assert.match(v.settle({issue_no:'QI-1',description:'旧描述',files:[]},args).absent,/还不是这次要改的内容/)
  assert.equal(v.settle({issue_no:'QI-1',description:'新描述',files:[]},args),null)
})

test('a technical document is released only when the read compared the file and found no match',()=>{
  const v=verifiers.attach_file_to_technical_documents
  assert.match(v.settle({documents:[],verification:null},{file_name:'a.pdf'}).absent,/没有和原文件一致/)
  assert.equal(v.settle({documents:[]},{file_name:'a.pdf'}),null,'a read without the comparison decides nothing')
})

test('receipts are judged only after their job stopped and the grace period passed',()=>{
  const receipt=(name,extra={})=>({request_json:JSON.stringify({name,args:{},user_id:'boss',job_id:'j',...extra})})
  assert.equal(settleable(receipt('ensure_quality_issue',{at:1000}),{state:'running'},1e9,600000),null,'a running job is never judged')
  assert.equal(settleable(receipt('ensure_quality_issue',{at:1000}),{state:'done'},500000,600000),null,'still in its grace period')
  assert.equal(settleable(receipt('ensure_quality_issue',{at:1000}),{state:'done'},700000,600000).name,'ensure_quality_issue')
  assert.equal(settleable(receipt('send_mail',{at:1000}),{state:'done'},1e9,600000),null,'mail is left to people')
  assert.equal(settleable(receipt('add_task',{at:1000}),{state:'done'},1e9,600000),null,'no reliable read, no judgement')
  assert.equal(settleable(receipt('ensure_quality_issue'),{state:'done',run_at:100},700100,600000).name,'ensure_quality_issue',
    'older receipts without a time fall back to the job time')
  assert.equal(settleable({request_json:null},null,1e9,600000),null)
})

test('dedicated SMTP reconciliation queries only its persisted receipt and never infers absence from unknown',()=>{
  const verifier=verifiers.send_soai_mail
  assert.deepEqual(verifier.read({draft_id:'d'}),{name:'get_soai_mail_delivery',arguments:{draft_id:'d'}})
  assert.equal(verifier.settle({draft_id:'d',state:'unknown'},{draft_id:'d'}),null)
  assert.equal(verifier.settle({draft_id:'other',state:'accepted'},{draft_id:'d'}),null)
  assert.equal(verifier.settle({draft_id:'d',state:'sent_copy_found',recipient_delivery_confirmed:false},{draft_id:'d'}).done.recipient_delivery_confirmed,false)
})

test('erp_execute_write releases deterministic unsubmitted 4xx validation failures but keeps 5xx/408 locked',()=>{
  const verifier=verifiers.erp_execute_write
  const args={prepared_id:'p1',fingerprint:'f1'}
  const bad400={prepared_id:'p1',fingerprint:'f1',state:'unknown',effect_state:'unknown',
    submitted:false,business_success:false,result:{http_status:400,data:{error:'badly formed hexadecimal UUID string',success:false}}}
  assert.match(verifier.settle(bad400,args).absent,/badly formed/)
  assert.equal(verifier.settle({...bad400,result:{http_status:500,data:{error:'boom'}}},args),null)
  assert.equal(verifier.settle({...bad400,result:{http_status:408,data:{error:'timeout'}}},args),null)
  assert.equal(verifier.settle({...bad400,submitted:true},args),null)
})
