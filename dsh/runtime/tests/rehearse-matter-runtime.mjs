/** Real native Loader + Python IPC + local PostgreSQL; invoke explicitly with PGLITE_DEPS installed. */
import test from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {spawn,execFile} from 'node:child_process'
import {once} from 'node:events'
import {createServer} from 'node:http'
import {randomUUID} from 'node:crypto'
import {DatabaseSync} from 'node:sqlite'
import {fixture} from '../sandbox-services.mjs'
import {setupSandbox,sandboxUsers} from '../sandbox-setup.mjs'
import {Store,REVIEW_USER} from '../store.mjs'
import {businessCall} from '../business.mjs'
import {matterFixture} from './matter-fixture.mjs'

const taskNo='T-20261113-001',delay=ms=>new Promise(resolve=>setTimeout(resolve,ms))
const until=async(fn)=>{const end=Date.now()+30000;while(Date.now()<end){const value=await fn();if(value)return value;await delay(40)}throw Error('Matter runtime acceptance timed out')}
const task={task_no:taskNo,title:'统一事项原生验收：核实已到数量300',detail:'以真实入库数量达到300完成',owner:'验收负责人',status:'open',source:'chat'}
const plan={schema_version:1,goal:task.title,scope:task.detail,
  objects:[{id:'received',kind:'erp',label:'原业务记录',locator:{path:'/api/erp/deploy/param',params:{deployment_id:'fixture-line',product_code:'fixture-product'}}}],
  criteria:[{id:'received300',description:'原业务数量达到300',scope_quote:task.detail,object_id:'received',checks:[{path:'/received',operator:'gte',expected:300}]}],
  roles:[],dependencies:[],commitments:[]}

async function launch(config,path) {
  const script=join(config.stateDir,'launch.mjs')
  writeFileSync(script,`import {readFileSync} from 'node:fs';import {startRuntime} from ${JSON.stringify(new URL('../main.mjs',import.meta.url).href)};await startRuntime(JSON.parse(readFileSync(process.argv[2],'utf8')));`)
  const env={}
  for(const key of ['PATH','SystemRoot','SYSTEMROOT','TEMP','TMP','PATHEXT','HOME','USERPROFILE']) if(process.env[key])env[key]=process.env[key]
  Object.assign(env,{SOAI_INTERNAL_KEY:'fixture-key',DEEPSEEK_API_KEY:'fixture-model',COO_KEY:'fixture-coo',
    SUPABASE_URL:config.erpUrl,SUPABASE_SERVICE_ROLE_KEY:'fixture-storage',COO_SCHED:'0',COO_INGEST:'0'})
  const child=spawn(process.execPath,[script,path],{env,cwd:config.stateDir,windowsHide:true,stdio:['ignore','pipe','pipe']})
  let output='',logs='',ready=false
  child.stdout.on('data',data=>{output+=data;ready=output.includes('soai-ready')})
  child.stderr.on('data',data=>{logs+=data})
  await until(()=>{if(child.exitCode!==null)throw Error(logs+'\n'+output);return ready})
  return {logs:()=>logs,kill:async()=>{
    if(child.exitCode!==null)return
    const ended=once(child,'exit')
    if(process.platform==='win32')await new Promise((resolve,reject)=>execFile('taskkill',['/PID',String(child.pid),'/T','/F'],e=>e?reject(e):resolve()))
    else child.kill('SIGKILL')
    await ended
  }}
}

async function scenario(t,received,changes={},historyGrowth=false,legacyRecordSelect=false) {
  const external=await fixture();t.after(()=>external.close())
  const source=await matterFixture({tasks:[task],plan,businessValue:{received},fallbackBase:external.base});t.after(()=>source.close())
  let originalImport
  if (historyGrowth) {
    const provenance={channel:'feishu',source_id:'om_original_report'}
    const first={kind:'progress',text:'已登记第一项进展',at:'2026-11-12T01:00:00Z',source:provenance}
    const second={...first,text:'同一原消息补充的第二项进展'}
    const imported={original_record_id:'1',original_recorded_at:first.at,original_actor:null,
      report:{kind:first.kind,text:first.text,at:first.at,source_provenance:provenance}}
    const event={schema_version:1,kind:'imported_progress',occurred_at:null,source:provenance,
      payload:{origin:'coo-progress-history',reports:[imported]}}
    originalImport=(await source.rpc('coo_matter_append_event',{p_task_no:taskNo,p_event:event,
      p_actor:{principal_id:'fixture:legacy-importer'},p_operation_id:randomUUID()})).event
    await source.db.query(`insert into coo_open_item(item_key,owner_key,source,ref,owner_name,history)
      values('legacy-original','boss','task',$1,'验收负责人',$2)`,[taskNo,JSON.stringify([first,second])])
  }
  // The task's own turn performs this verification; the periodic poll is not due yet.
  await source.db.query('update coo_matter set last_checked_at=clock_timestamp() where task_no=$1',[taskNo])
  if (legacyRecordSelect) {
    const original=structuredClone(plan)
    original.objects[0]={id:'received',kind:'record',label:'原业务记录',locator:{table:'erp_record',key:'record_id',value:'fixture-record',
      select:{path:'/items',match:{'/received':300}}}}
    await source.db.query('update coo_matter set plan=$2,last_checked_at=null where task_no=$1',[taskNo,JSON.stringify(original)])
  }
  const dir=mkdtempSync(join(tmpdir(),'soai-matter-native-')),{path,config}=setupSandbox(dir,source.base,
    {sandbox:false,modelMode:'live',identityMaxAgeMs:120000,matterWork:true,davidAutonomy:true,
      taskSyncMs:60000,pollMs:30,leaseMs:5000,retryMs:10000,followupMs:60000,turnTimeoutMs:30000,completionGate:true,...changes})
  writeFileSync(config.identitiesPath,JSON.stringify({updated_at:Date.now(),users:sandboxUsers}))
  writeFileSync(path,JSON.stringify(config))
  const seed=new Store(join(config.stateDir,'soai.sqlite'))
  const job=seed.accept('boss','feishu','erp-task:'+taskNo+':fixture','原任务定时续办',Date.now(),null,{chat_type:'p2p',task_no:taskNo})
  seed.close()
  const runtime=await launch(config,path);t.after(()=>runtime.kill())
  const db=new DatabaseSync(join(config.stateDir,'soai.sqlite'));db.exec('PRAGMA busy_timeout=5000');t.after(()=>db.close())
  await until(()=>{
    const row=db.prepare('select state,error from jobs where id=?').get(job.id)
    if(row.state==='failed' || (row.state==='pending'&&row.error))throw Error(row.error+'\n'+runtime.logs())
    return row.state==='done'
  })
  return {source,external,db,job,runtime,config,path,originalImport}
}

test('persisted legacy row selectors remain unknown while native task synchronization continues',{timeout:60000},async t=>{
  const {source,external,db,runtime}=await scenario(t,300,{},false,true)
  assert.equal((await source.db.query('select status from harness_task where task_no=$1',[taskNo])).rows[0].status,'open')
  const context=(await source.rpc('coo_matter_context',{p_task_no:taskNo}))
  assert.equal(context.latest_verification.results[0].result,'unknown')
  assert.match(context.latest_verification.summary,/列选择字符串/)
  assert.equal(db.prepare('select count(*) n from erp_task_work where task_no=?').get(taskNo).n,1)
  assert.doesNotMatch(runtime.logs(),/ERP task synchronization failed/)
  assert.equal(external.state.messages.length,0)
})

test('growing history from the same message imports incrementally before native task verification',{timeout:60000},async t=>{
  const {source,db,job,config,path,runtime,originalImport}=await scenario(t,300,{},true)
  const events=(await source.db.query("select * from coo_matter_event where kind='imported_progress' order by recorded_at")).rows
  assert.equal(events.length,2)
  assert.equal(events[0].id,originalImport.id)
  assert.deepEqual(events[0].payload,originalImport.payload)
  assert.equal(events[1].payload.reports.length,1)
  assert.equal(events[1].payload.reports[0].report.text,'同一原消息补充的第二项进展')
  assert.equal(db.prepare('select state from jobs where id=?').get(job.id).state,'done')
  await runtime.kill()
  const polls=()=>source.state.calls.filter(call=>call.path==='/rest/v1/rpc/coo_matter_summaries').length
  const before=polls()
  const restarted=await launch(config,path);t.after(()=>restarted.kill())
  await until(()=>polls()>before)
  assert.equal((await source.db.query("select count(*)::int n from coo_matter_event where kind='imported_progress'")).rows[0].n,2)
})

test('objective business evidence closes the original task before any model turn or reminder',{timeout:60000},async t=>{
  const {source,external,db,job}=await scenario(t,300)
  const row=(await source.db.query('select status,done_note from harness_task where task_no=$1',[taskNo])).rows[0]
  assert.equal(row.status,'done');assert.ok(row.done_note)
  assert.equal(external.state.models.length,0);assert.equal(external.state.messages.length,0)
  assert.equal(db.prepare('select state from jobs where id=?').get(job.id).state,'done')
  assert.equal(db.prepare('select count(*) n from effects where state=\'pending\'').get().n,0)
})

test('incomplete business evidence enters the real model context with exact goals and unmet criteria',{timeout:60000},async t=>{
  const {source,external,db,job}=await scenario(t,100)
  assert.equal((await source.db.query('select status from harness_task where task_no=$1',[taskNo])).rows[0].status,'open')
  const modelText=external.state.models.flatMap(request=>request.messages.map(message=>
    typeof message.content==='string'?message.content:JSON.stringify(message.content))).join('\n')
  assert.match(modelText,/权威统一事项上下文/);assert.match(modelText,/原业务数量达到300/)
  assert.match(modelText,/received300/);assert.match(modelText,/"received":100/)
  const work=db.prepare('select state,next_step from erp_task_work where task_no=?').get(taskNo)
  assert.equal(work.state,'waiting');assert.match(work.next_step,/原业务数量缺口/)
  assert.match(db.prepare('select result from jobs where id=?').get(job.id).result,/已保留原业务缺口/)
  assert.equal(db.prepare('select count(*) n from deliveries where job_id=?').get(job.id).n,0,
    'automatic continuation output stays in its work history instead of notifying the colleague')
  assert.equal(external.state.messages.length,0)
})

for (const condition of ['invalid','confirmed','unknown']) test(`original matter plan receipt recovers ${condition} through its original worker operation and PostgreSQL`,{timeout:60000},async t=>{
  const external=await fixture();t.after(()=>external.close())
  const source=await matterFixture({tasks:[{...task,status:'proposed'}],fallbackBase:external.base});t.after(()=>source.close())
  const dir=mkdtempSync(join(tmpdir(),'soai-plan-receipt-')),{path,config}=setupSandbox(dir,source.base,
    {sandbox:false,modelMode:'live',identityMaxAgeMs:120000,matterWork:true,davidAutonomy:true,
      taskSyncMs:60000,effectReconcileMs:100,effectGraceMs:1,pollMs:30,leaseMs:5000,retryMs:10000,
      followupMs:60000,turnTimeoutMs:30000})
  writeFileSync(config.identitiesPath,JSON.stringify({updated_at:Date.now(),users:sandboxUsers}))
  writeFileSync(path,JSON.stringify(config))
  const seed=new Store(join(config.stateDir,'soai.sqlite'))
  const job=seed.accept('boss','feishu','old-plan-write','登记原事项计划',Date.now()-10000,null,{chat_type:'p2p'})
  seed.claim('fixture-owner',Date.now(),60000,3)
  const operationId=randomUUID(),binding={email:'boss@example.invalid',name:'验收负责人',roles:['admin'],surface:'erp',allow_send:false}
  const sourceRequest={binding,matter_scope:'employee',matter_job_id:job.id,matter_event_id:job.event_id,principal_id:'boss'}
  const current=await businessCall({...config,sandbox:true},{operation:'matter_context',task_no:taskNo,...sourceRequest},AbortSignal.timeout(10000))
  const intended=structuredClone(plan)
  if(condition==='invalid') intended.criteria[0].checks[0].operator='greater_than'
  const args={task_no:taskNo,plan:intended,expected_revision:current.matter.revision,expected_task_fingerprint:current.task_fingerprint}
  seed.beginEffect(operationId,{name:'save_matter_plan',args,user_id:'boss',job_id:job.id,at:Date.now()-10000})
  if(condition==='confirmed') await businessCall({...config,sandbox:true},{operation:'matter_tool',name:'save_matter_plan',arguments:args,
    operation_id:operationId,...sourceRequest},AbortSignal.timeout(10000))
  seed.db.prepare("update jobs set state='done',lease_until=null where id=?").run(job.id)
  seed.close()
  const savesBefore=source.state.calls.filter(call=>call.path==='/rest/v1/rpc/coo_matter_save_plan').length
  const runtime=await launch(config,path);t.after(()=>runtime.kill())
  const db=new DatabaseSync(join(config.stateDir,'soai.sqlite'));db.exec('PRAGMA busy_timeout=5000');t.after(()=>db.close())
  await until(()=>source.state.calls.some(call=>call.path==='/rest/v1/coo_matter_operation'))
    .catch(error=>{throw Error(error.message+'\n'+runtime.logs())})
  await until(()=>db.prepare('select state from effects where id=?').get(operationId).state===(condition==='invalid'?'rejected':'done'))
  assert.equal(source.state.calls.filter(call=>call.path==='/rest/v1/rpc/coo_matter_save_plan').length,savesBefore+(condition==='unknown'?1:0),
    'a saved plan is not repeated; an uncommitted valid plan continues once under its original idempotent operation')
  assert.equal(db.prepare('select count(*) n from deliveries').get().n,0)
  assert.equal(external.state.models.length,0);assert.equal(external.state.messages.length,0)
})

test('cross-channel review cites originals on one task and survives a lost receipt without closing it', {timeout:60000}, async t=>{
  const other='T-20261113-002'
  const source=await matterFixture({tasks:[task,{...task,task_no:other}]})
  t.after(()=>source.close())
  const dir=mkdtempSync(join(tmpdir(),'soai-cross-source-'))
  const {config}=setupSandbox(dir,source.base,{matterWork:true,davidAutonomy:true,sandbox:true})
  writeFileSync(config.identitiesPath,JSON.stringify({updated_at:Date.now(),users:sandboxUsers}))
  const store=new Store(join(config.stateDir,'soai.sqlite'))
  t.after(()=>store.close())
  const job=store.accept('boss','feishu','review-originals','汇总订单原件',Date.now(),null,{chat_type:'p2p'})
  store.claim('reviewer',Date.now(),60000,3)
  const binding={email:'boss@example.invalid',name:'验收负责人',roles:['admin'],surface:'erp',allow_send:false}
  const scope={binding,matter_scope:'employee',matter_job_id:job.id,matter_event_id:job.event_id,principal_id:'boss'}
  async function original(number,channel,quote) {
    const result=await source.rpc('coo_matter_append_event',{p_task_no:number,p_operation_id:randomUUID(),p_trusted:false,
      p_actor:{principal_id:'fixture:ingest'},p_event:{schema_version:1,kind:'source_linked',occurred_at:null,
        source:{channel,source_id:randomUUID()},payload:{quote}}})
    return result.event.id
  }
  const ids=[await original(taskNo,'email','已寄B版图纸'),await original(taskNo,'feishu','要求核对AAS版')]
  const foreign=await original(other,'erp','另一批次')
  const args={task_no:taskNo,source_event_ids:ids,summary:'已收到B版，AAS是否适用仍待核。'}
  const name='record_matter_summary',id=randomUUID()
  store.beginEffect(id,{name,args,user_id:'boss',job_id:job.id,at:Date.now()})
  const call=(operation,arguments_,operation_id)=>businessCall(config,{operation,name,arguments:arguments_,operation_id,...scope},AbortSignal.timeout(10000))
  const saved=await call('matter_tool',args,id)
  const receipt=await call('matter_receipt',args,id)
  assert.equal(receipt.effect_state,'confirmed')
  assert.equal(receipt.result.event.id,saved.event.id)
  const repeated=await call('matter_tool',{...args,source_event_ids:[...ids].reverse()},randomUUID())
  assert.equal(repeated.event.id,saved.event.id)
  await assert.rejects(call('matter_tool',{...args,source_event_ids:[ids[0],foreign]},randomUUID()),/当前事项/)
  const current=await source.rpc('coo_matter_context',{p_task_no:taskNo})
  assert.equal(current.task.status,'open')
  assert.equal(current.events.filter(e=>e.kind==='historical_review').length,1)
  assert.deepEqual(saved.event.payload.source_event_ids,[...ids].sort())
})

for (const name of ['link_matter_source','verify_matter','unplanned-verification']) test(`lost ${name} reply recovers its actual PostgreSQL receipt without a new write or model turn`,{timeout:60000},async t=>{
  const external=await fixture();t.after(()=>external.close())
  const source=await matterFixture({tasks:[{...task,status:'proposed'}],...(name==='unplanned-verification'?{}:{plan}),businessValue:{received:100},fallbackBase:external.base});t.after(()=>source.close())
  const dir=mkdtempSync(join(tmpdir(),'soai-source-receipt-')),{path,config}=setupSandbox(dir,source.base,
    {sandbox:false,modelMode:'live',identityMaxAgeMs:120000,matterWork:true,davidAutonomy:true,
      taskSyncMs:60000,effectReconcileMs:100,effectGraceMs:1,pollMs:30,leaseMs:5000,retryMs:10000,followupMs:60000,turnTimeoutMs:30000})
  writeFileSync(config.identitiesPath,JSON.stringify({updated_at:Date.now(),users:sandboxUsers}));writeFileSync(path,JSON.stringify(config))
  const seed=new Store(join(config.stateDir,'soai.sqlite'))
  const job=seed.accept('boss','feishu','lost-'+name,'核实原事项来源',Date.now()-10000,null,{chat_type:'p2p'})
  seed.claim('fixture-owner',Date.now(),60000,3)
  const id=randomUUID(),binding={email:'boss@example.invalid',name:'验收负责人',roles:['admin'],surface:'erp',allow_send:false}
  const original={binding,matter_scope:'employee',matter_job_id:job.id,matter_event_id:job.event_id,principal_id:'boss'}
  const tool=name==='unplanned-verification'?'verify_matter':name
  const args=tool==='verify_matter'?{task_no:taskNo,close:true}:{task_no:taskNo,channel:'erp',source_id:'received',object_id:'received',quote:'100',relationship:'本批已到100，仍未达到300'}
  seed.beginEffect(id,{name:tool,args,user_id:'boss',job_id:job.id,at:Date.now()-10000})
  await businessCall({...config,sandbox:true},{operation:'matter_tool',name:tool,arguments:args,operation_id:id,...original},AbortSignal.timeout(10000))
  seed.db.prepare("UPDATE jobs SET state='done',lease_until=null WHERE id=?").run(job.id);seed.close()
  const writeCount=()=>source.state.calls.filter(call=>['/rest/v1/rpc/coo_matter_append_event','/rest/v1/rpc/coo_matter_verify'].includes(call.path)).length
  const writesBefore=writeCount()
  const runtime=await launch(config,path);t.after(()=>runtime.kill())
  const db=new DatabaseSync(join(config.stateDir,'soai.sqlite'));db.exec('PRAGMA busy_timeout=5000');t.after(()=>db.close())
  await until(()=>db.prepare('SELECT state FROM effects WHERE id=?').get(id).state==='done').catch(error=>{throw Error(error.message+'\n'+runtime.logs())})
  const writesAfter=writeCount()
  assert.equal(writesAfter,writesBefore)
  assert.equal((await source.db.query('SELECT status FROM harness_task WHERE task_no=$1',[taskNo])).rows[0].status,'proposed')
  assert.equal(external.state.models.length,0);assert.equal(external.state.messages.length,0)
  assert.equal(db.prepare('SELECT count(*) n FROM deliveries').get().n,0)
})

test('partial business change wakes only the related task while a completion claim cannot bypass verification',{timeout:60000},async t=>{
  const {source,external,db,config}=await scenario(t,100,{taskSyncMs:300})
  const before=db.prepare('select fingerprint,version from erp_task_work where task_no=?').get(taskNo)
  source.state.businessValue={received:200}
  await source.db.query("update coo_matter set last_checked_at=clock_timestamp()-interval '1 hour' where task_no=$1",[taskNo])
  await until(()=>db.prepare("select count(*) n from jobs where state='done' and json_extract(context_json,'$.task_no')=?").get(taskNo).n>=2)
  const changed=db.prepare('select fingerprint,version from erp_task_work where task_no=?').get(taskNo)
  assert.notEqual(changed.fingerprint,before.fingerprint);assert.ok(changed.version>before.version)
  const modelText=external.state.models.flatMap(request=>request.messages.map(message=>
    typeof message.content==='string'?message.content:JSON.stringify(message.content))).join('\n')
  assert.match(modelText,/"received":200/)
  let result
  try {
    result=await businessCall(config,{operation:'execute',name:'set_task',arguments:{task_no:taskNo,action:'done',note:'我已经完成了'},
      operation_id:'claim-only-attempt',binding:{email:'boss@example.invalid',name:'验收负责人',roles:['admin'],surface:'erp',allow_send:false},
      source_message:'我已经完成了'},AbortSignal.timeout(10000))
  } catch(error) {assert.match(error.message,/verify_matter|原业务条件/)}
  if (result) assert.equal(result.closure.closed,false)
  assert.equal((await source.db.query('select status from harness_task where task_no=$1',[taskNo])).rows[0].status,'open')
})

test('pending plan blocks old-plan closure and queued reminders while a human reads, contacts colleagues and verifies another task',{timeout:60000},async t=>{
  const external=await fixture();t.after(()=>external.close())
  const otherNo='T-20261113-002'
  const source=await matterFixture({tasks:[task,{...task,task_no:otherNo,title:'另一事项'}],plan,
    businessValue:{received:300},fallbackBase:external.base});t.after(()=>source.close())
  await source.db.query('update coo_matter set last_checked_at=clock_timestamp()')
  const dir=mkdtempSync(join(tmpdir(),'soai-plan-isolation-')),{path,config}=setupSandbox(dir,source.base,
    {sandbox:false,modelMode:'live',identityMaxAgeMs:120000,matterWork:true,davidAutonomy:true,
      taskSyncMs:60000,effectReconcileMs:100000,effectGraceMs:1,pollMs:30,leaseMs:5000,
      retryMs:10000,followupMs:60000,turnTimeoutMs:30000,completionGate:true})
  writeFileSync(config.identitiesPath,JSON.stringify({updated_at:Date.now(),users:sandboxUsers}))
  writeFileSync(path,JSON.stringify(config))
  const seed=new Store(join(config.stateDir,'soai.sqlite'))
  const old=seed.accept('boss','feishu','old-plan','原计划操作',Date.now()-10000,null,{chat_type:'p2p'})
  seed.db.prepare("update jobs set state='done' where id=?").run(old.id)
  const id=randomUUID()
  seed.beginEffect(id,{name:'save_matter_plan',args:{task_no:taskNo,plan,expected_revision:1,expected_task_fingerprint:'a'.repeat(64)},
    user_id:'boss',job_id:old.id,at:Date.now()-10000})
  const automatic=seed.accept('boss','feishu','erp-task:'+taskNo+':queued','已排队自动续办',Date.now(),null,{chat_type:'p2p',task_no:taskNo})
  const human=seed.accept('boss','feishu','human-plan-read','事项计划隔离验收',Date.now(),null,{chat_type:'p2p',task_no:taskNo})
  const unrelated=seed.accept('boss','feishu','other-plan-write','事项独立核验验收',Date.now(),null,{chat_type:'p2p',task_assessed:true})
  seed.close()
  const runtime=await launch(config,path);t.after(()=>runtime.kill())
  const db=new DatabaseSync(join(config.stateDir,'soai.sqlite'));db.exec('PRAGMA busy_timeout=5000');t.after(()=>db.close())
  await until(()=>{
    const rows=db.prepare('select state,error from jobs where id in (?,?,?)').all(human.id,automatic.id,unrelated.id)
    if(rows.some(row=>row.error))throw Error(JSON.stringify(rows)+'\n'+runtime.logs())
    return rows.every(row=>['done','cancelled'].includes(row.state))
  })
  const tasks=(await source.db.query('select task_no,status from harness_task order by task_no')).rows
  assert.deepEqual(tasks.map(row=>row.status),['open','done'])
  assert.equal(source.state.calls.filter(call=>call.path==='/rest/v1/rpc/coo_matter_verify'&&call.args.p_task_no===taskNo).length,0)
  assert.equal(db.prepare('select state from effects where id=?').get(id).state,'pending')
  assert.equal(external.state.inquiries.length,1)
  assert.match(db.prepare('select result from jobs where id=?').get(human.id).result,/本事项计划写入回执尚未确认/)
  assert.equal(db.prepare('select count(*) n from deliveries where job_id=?').get(automatic.id).n,0)
  assert.equal(db.prepare('select count(*) n from jobs where event_id like ?').get('erp-task:'+taskNo+':%').n,1)
  const prompts=JSON.stringify(external.state.models)
  assert.match(prompts,/本事项计划写入回执尚未确认/)
  assert.match(prompts,/权威统一事项上下文/)
})

test('an already queued automatic job holds silently and resumes once after its plan receipt is rejected',{timeout:60000},async t=>{
  const external=await fixture();t.after(()=>external.close())
  const source=await matterFixture({tasks:[task],plan,businessValue:{received:300},fallbackBase:external.base});t.after(()=>source.close())
  await source.db.query('update coo_matter set last_checked_at=clock_timestamp()')
  const dir=mkdtempSync(join(tmpdir(),'soai-plan-resume-')),{path,config}=setupSandbox(dir,source.base,
    {sandbox:false,modelMode:'live',identityMaxAgeMs:120000,matterWork:true,davidAutonomy:true,
      taskSyncMs:60000,effectReconcileMs:100000,effectGraceMs:3600000,pollMs:30,leaseMs:5000,
      retryMs:10000,followupMs:100,turnTimeoutMs:30000})
  writeFileSync(config.identitiesPath,JSON.stringify({updated_at:Date.now(),users:sandboxUsers}))
  writeFileSync(path,JSON.stringify(config))
  const seed=new Store(join(config.stateDir,'soai.sqlite'))
  const old=seed.accept('boss','feishu','old-invalid-plan','原计划操作',Date.now()-10000,null,{chat_type:'p2p'})
  seed.db.prepare("update jobs set state='done' where id=?").run(old.id)
  const id=randomUUID(),invalid=structuredClone(plan)
  invalid.criteria[0].checks[0].operator='greater_than'
  const args={task_no:taskNo,plan:invalid,expected_revision:1,expected_task_fingerprint:'a'.repeat(64)}
  seed.beginEffect(id,{name:'save_matter_plan',args,user_id:'boss',job_id:old.id,at:Date.now()})
  const automatic=seed.accept('boss','feishu','erp-task:'+taskNo+':1','已排队自动续办',Date.now(),null,{chat_type:'p2p',task_no:taskNo})
  seed.close()
  const runtime=await launch(config,path);t.after(()=>runtime.kill())
  const store=new Store(join(config.stateDir,'soai.sqlite'));store.db.exec('PRAGMA busy_timeout=5000');t.after(()=>store.close())
  await until(()=>store.job(automatic.id).state==='done')
  assert.match(store.job(automatic.id).result,/本轮不催办或按旧计划闭环/)
  await delay(300)
  assert.equal(store.db.prepare("select count(*) n from jobs where event_id like 'erp-task:%'").get().n,1)
  assert.equal((await source.db.query('select status from harness_task')).rows[0].status,'open')
  const receipt=await businessCall({...config,sandbox:true},{operation:'matter_receipt',name:'save_matter_plan',arguments:args,operation_id:id},AbortSignal.timeout(10000))
  assert.equal(receipt.effect_state,'not_started')
  store.rejectEffect(id,receipt.reason)
  await until(()=>store.db.prepare("select count(*) n from jobs where event_id like 'erp-task:%' and state='done'").get().n===2)
  assert.equal((await source.db.query('select status from harness_task')).rows[0].status,'done')
  assert.equal(store.db.prepare("select count(*) n from jobs where event_id like 'erp-task:%'").get().n,2)
  assert.equal(store.pendingDeliveries().length,0)
  assert.equal(external.state.models.length,0);assert.equal(external.state.messages.length,0)
})

test('a task completed between reminder verification and readback creates no inquiry or reminder',{timeout:60000},async t=>{
  const external=await fixture();t.after(()=>external.close())
  const reviewNo='T-20261020-002',reviewTask={...task,task_no:reviewNo,title:'统筹验收：SOP下发',owner:'品质同事'}
  const source=await matterFixture({tasks:[reviewTask],plan:{...plan,goal:reviewTask.title},
    businessValue:{received:100},fallbackBase:external.base});t.after(()=>source.close())
  await source.db.query('update coo_matter set last_checked_at=clock_timestamp() where task_no=$1',[reviewNo])
  let verified=false,crossed=false
  const proxy=createServer(async(req,res)=>{
    try {
      const chunks=[];for await(const chunk of req)chunks.push(chunk)
      const body=Buffer.concat(chunks),headers={...req.headers};delete headers.host
      const response=await fetch(source.base+req.url,{method:req.method,headers,...(body.length?{body}:{})})
      const result=Buffer.from(await response.arrayBuffer())
      if (req.url==='/rest/v1/rpc/coo_matter_verify' && response.ok) verified=true
      else if (verified && !crossed && req.url==='/rest/v1/rpc/coo_matter_context' && response.ok) {
        const value=JSON.parse(result.toString('utf8'))
        assert.equal(value.task.status,'open');assert.equal(value.latest_verification.all_met,false)
        await source.db.query("update harness_task set status='done' where task_no=$1",[reviewNo])
        crossed=true
      }
      res.writeHead(response.status,Object.fromEntries(response.headers));res.end(result)
    } catch(error) {res.writeHead(500,{'Content-Type':'application/json'});res.end(JSON.stringify({error:error.message}))}
  })
  await new Promise(resolve=>proxy.listen(0,'127.0.0.1',resolve))
  t.after(async()=>{proxy.closeAllConnections();await new Promise(resolve=>proxy.close(resolve))})
  const base=`http://127.0.0.1:${proxy.address().port}`,dir=mkdtempSync(join(tmpdir(),'soai-matter-notify-'))
  const {path,config}=setupSandbox(dir,base,{sandbox:false,modelMode:'live',identityMaxAgeMs:120000,matterWork:true,
    davidAutonomy:true,cooReview:true,taskSyncMs:60000,pollMs:30,leaseMs:5000,retryMs:10000,
    followupMs:600000,turnTimeoutMs:30000})
  writeFileSync(config.identitiesPath,JSON.stringify({updated_at:Date.now(),users:sandboxUsers}))
  writeFileSync(path,JSON.stringify(config))
  const seed=new Store(join(config.stateDir,'soai.sqlite')),stamp='2026-11-13 09:00'
  const job=seed.accept(REVIEW_USER+':'+stamp,'system','coo-review:'+stamp,
    JSON.stringify({action:'coo-review',kind:'full',stamp}),Date.now())
  seed.close()
  const runtime=await launch(config,path);t.after(()=>runtime.kill())
  const db=new DatabaseSync(join(config.stateDir,'soai.sqlite'));db.exec('PRAGMA busy_timeout=5000');t.after(()=>db.close())
  await until(()=>{
    const row=db.prepare('select state,error from jobs where id=?').get(job.id)
    if(row.state==='failed' || row.error)throw Error(row.error+'\n'+runtime.logs())
    return row.state==='done'
  })
  assert.equal(crossed,true)
  assert.equal(external.state.inquiries.length,0)
  assert.equal(db.prepare("select count(*) n from coo_decisions where job_id=? and kind in ('ask','notify')").get(job.id).n,0)
  const notice=db.prepare("select value from effects where json_extract(request_json,'$.job_id')=? and json_extract(request_json,'$.name')='coo_notify'").get(job.id)
  assert.equal(JSON.parse(notice.value).notified,false)
  assert.equal(JSON.parse(notice.value).reason,'原任务已登记完成')
  assert.equal(db.prepare("select count(*) n from deliveries where job_id like 'coo:%'").get().n,0)
})
