/** Real local PostgreSQL execution; no credentials, production connection, or remote writes. */
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {createRequire} from 'node:module'
import {fileURLToPath} from 'node:url'
import {resolve,dirname} from 'node:path'
const require=createRequire(resolve(process.env.PGLITE_DEPS??'D:/code/_artifacts/iqc-standard-alignment-20261113/sql-rehearsal-deps','package.json'))
const {PGlite}=require('@electric-sql/pglite')
const db=new PGlite(),root=resolve(dirname(fileURLToPath(import.meta.url)),'..')
const task='T-20261113-001',other='T-20261113-002',done='T-20261113-003'
const actor={principal_id:'service:david',name:'David'},partyId='22222222-2222-4222-8222-222222222222'
let counter=0,checks=0
const operation=()=>`11111111-1111-4111-8111-${String(++counter).padStart(12,'0')}`
const clone=v=>JSON.parse(JSON.stringify(v)),j=v=>JSON.stringify(v)
const query=async(sql,params=[])=> (await db.query(sql,params)).rows
const rpc=async(name,values)=> (await query(`select public.${name}(${values.map((_,i)=>'$'+(i+1)).join(',')}) value`,values.map(v=>v&&typeof v==='object'?j(v):v)))[0].value
const check=(condition,message)=>{assert.ok(condition,message);checks++}
const rejects=async(fn,message)=>{await assert.rejects(fn,message);checks++}
const context=n=>rpc('coo_matter_context',[n,0,50])
const plan={schema_version:1,goal:'核实磁芯标准',scope:'核实磁芯标准',
  objects:[{id:'standard',kind:'erp',label:'工位参数',locator:{endpoint:'/api/parameters',station:'dongci'}}],
  criteria:[{id:'published',description:'原标准已发布',scope_quote:'核实磁芯标准',object_id:'standard',checks:[{path:'/status',operator:'eq',expected:'published'}]}],
  roles:[{party_id:partyId,role:'owner'}],dependencies:[],commitments:[]}
const save=async(n,p=plan,op=operation())=>{const c=await context(n);return rpc('coo_matter_save_plan',[n,p,c.matter.revision,c.task_fingerprint,actor,op])}
const observe=async(n,source=operation(),value={status:'published'})=>{
  const c=await context(n)
  const event={schema_version:1,kind:'trusted_observation',occurred_at:'2026-11-13T09:00:00+08:00',source:{channel:'erp',source_id:source},
    payload:{object_id:'standard',task_fingerprint:c.task_fingerprint,observation:value}}
  return rpc('coo_matter_append_event',[n,event,actor,operation(),true])
}
const verify=async(n,eventId,{close=true,result='met',op=operation(),ctx=null}={})=>{
  const c=ctx??await context(n)
  const v={schema_version:1,task_epoch:c.matter.task_epoch,evidence_fingerprint:'a'.repeat(64),summary:'已读取工位发布标准v10',results:[{criterion_id:'published',result,source_event_ids:eventId?[eventId]:[],note:'真实读回'}]}
  return rpc('coo_matter_verify',[n,v,c.matter.revision,c.task_fingerprint,actor,op,close])
}
try {
  await db.exec('create role anon; create role authenticated; create role service_role;')
  await db.exec(readFileSync(resolve(root,'sql/harness_task.sql'),'utf8'))
  await db.exec(readFileSync(resolve(root,'sql/coo_open_item.sql'),'utf8'))
  const schema=readFileSync(resolve(root,'sql/coo_people_matters.sql'),'utf8')
  const upgrade=readFileSync(resolve(root,'sql/coo_matter_version_conflicts.sql'),'utf8')
  check(schema.match(/errcode='PT409'/g)?.length===3,'fresh install uses HTTP conflicts for the three business guards')
  await db.exec(schema.replaceAll("errcode='PT409'","errcode='40001'"))
  await db.exec(upgrade)
  await db.exec(upgrade)
  await db.query(`insert into harness_task(task_no,title,detail,status,source,owner,due_date,done_at,done_note)
    values($1,'核实磁芯标准','保持原范围','open','chat','原负责人','2026-11-20',null,null),
          ($2,'核实磁芯标准','另一事项','proposed','ai','原负责人','2026-11-20',null,null),
          ($3,'核实磁芯标准','历史已完成','done','manual','原负责人','2026-11-20','2026-11-10T01:00:00Z','人工原结论')`,[task,other,done])
  const c0=await context(task)
  check(c0.matter.revision===0&&c0.matter.plan&&Object.keys(c0.matter.plan).length===0,'empty plan is explicit')
  check((await query('select count(*)::int n from coo_matter'))[0].n===0,'context is read-only')
  await rpc('coo_matter_summaries',[[task,other,done],false])
  check((await query('select count(*)::int n from coo_matter'))[0].n===0,'UI summaries are read-only')
  const batch=await rpc('coo_matter_summaries',[[task,other,done],true])
  check(batch.items.length===3&&(await query('select count(*)::int n from coo_matter'))[0].n===3,'batch initializes in one RPC')
  await rejects(()=>verify(task,null),/No completion criteria/)

  const party={id:partyId,kind:'employee',external_key:'directory:quality',display_name:'同名员工',source:{system:'directory',record_id:'quality',verified_at:'2026-11-13T01:00:00Z'}}
  const identity={channel:'wecom',namespace:'corp-one',external_id:'encrypted-one',verified_at:'2026-11-13T01:00:00Z',source:{system:'directory',record_id:'quality'}}
  const p=await rpc('coo_matter_upsert_party',[party,[identity],actor,operation()])
  check(p.party.id===partyId&&p.identities.length===1,'verified identities atomically created')
  await rejects(()=>rpc('coo_matter_upsert_party',[{...party,id:operation(),external_key:'directory:other'},[identity],actor,operation()]),/already belongs/)
  check((await query('select count(*)::int n from coo_party'))[0].n===1,'identity conflict rolls back party creation')
  const organizationId=operation()
  const organization={id:organizationId,kind:'organization',external_key:'directory:org-one',display_name:'源目录组织',source:{system:'directory',record_id:'org-one',verified_at:'2026-11-13T01:00:00Z'}}
  await rpc('coo_matter_upsert_party',[organization,[],actor,operation()])
  const profiled=await rpc('coo_matter_upsert_party',[{...party,profile:{roles:['quality'],job_title:'源目录岗位',responsibilities:'源目录职责',organization_id:organizationId}},[identity],actor,operation()])
  check(profiled.party.profile.organization_id===organizationId&&profiled.party.profile.roles[0]==='quality','explicit directory duties and organization persist')
  const retained=await rpc('coo_matter_upsert_party',[party,[identity],actor,operation()])
  check(retained.party.profile.job_title==='源目录岗位','omitted profile does not erase registered duties')
  await rejects(()=>rpc('coo_matter_upsert_party',[{...party,profile:{organization_id:partyId}},[identity],actor,operation()]),/Unknown organization/)
  await rejects(()=>rpc('coo_matter_upsert_party',[{...party,profile:{invented_role:'boss'}},[identity],actor,operation()]),/object fields/)

  const saveOp=operation(),saved=await save(task,plan,saveOp)
  check(saved.revision===1,'first plan version')
  const replay=await rpc('coo_matter_save_plan',[task,plan,0,c0.task_fingerprint,actor,saveOp])
  check(replay.replayed===true&&replay.revision===1,'plan retry preserves receipt')
  await rejects(()=>rpc('coo_matter_save_plan',[task,{...plan,goal:'changed'},0,c0.task_fingerprint,actor,saveOp]),/different content/)
  await rejects(()=>rpc('coo_matter_save_plan',[task,plan,0,c0.task_fingerprint,actor,operation()]),{code:'PT409'})
  const noChange=await save(task)
  check(noChange.revision===1,'unchanged plan does not increment revision')
  const invalid=clone(plan);invalid.criteria[0].checks=[]
  await rejects(()=>save(task,invalid),/Concrete checks/)
  const wrongScope=clone(plan);wrongScope.criteria[0].scope_quote='新加无关验收'
  await rejects(()=>save(task,wrongScope),/scope quote/)
  const unknown=clone(plan);unknown.unexpected=true
  await rejects(()=>save(task,unknown),/object fields/)
  const duplicate=clone(plan);duplicate.objects.push(duplicate.objects[0])
  await rejects(()=>save(task,duplicate),/Duplicate plan id/)

  const normal={schema_version:1,kind:'progress',occurred_at:null,source:{channel:'feishu',source_id:'om-original'},payload:{text:'正在核对'}}
  const eventOp=operation(),event=await rpc('coo_matter_append_event',[task,normal,actor,eventOp,false])
  check((await context(task)).matter.evidence_revision===1,'new ordinary source increments evidence revision')
  const again=await rpc('coo_matter_append_event',[task,normal,actor,operation(),false])
  check(again.event.id===event.event.id,'same source event deduplicates across operation IDs')
  check((await context(task)).matter.evidence_revision===1,'duplicate source never increments evidence revision')
  await rejects(()=>rpc('coo_matter_append_event',[task,{...normal,payload:{text:'篡改'}},actor,operation(),false]),/different content/)
  await rejects(()=>rpc('coo_matter_append_event',[task,{...normal,kind:'verification'},actor,operation(),false]),/reserved/)
  await rejects(()=>verify(task,event.event.id),/lacks current trusted observation/)
  const commitmentPlan=clone(plan)
  commitmentPlan.commitments=[{id:'promise-one',party_id:partyId,description:'按原范围发布',source_event_id:event.event.id,state:'open'}]
  const promised=await save(task,commitmentPlan)
  check(promised.revision===2,'sourced commitment retains the original event')
  await save(task)
  const checked=await verify(task,null,{close:false,result:'unknown'})
  check(checked.verification.all_met===false&&checked.task.status==='open','unknown check is audited without closing')
  check((await context(task)).matter.revision===3,'checking does not revise plan')
  const beforeReminder=await context(task)
  await db.query('update harness_task set remind_count=remind_count+1,last_reminded_at=now(),updated_at=now() where task_no=$1',[task])
  check((await context(task)).task_fingerprint===beforeReminder.task_fingerprint,'reminder bookkeeping does not invalidate evidence')
  const outdated=await context(other)
  await db.query('update harness_task set detail=$1 where task_no=$2',['同事更新了进展',other])
  const oldOp=operation()
  await rejects(()=>rpc('coo_matter_save_plan',[other,plan,outdated.matter.revision,outdated.task_fingerprint,actor,oldOp]),{code:'PT409'})
  const latest=await context(other)
  check(latest.task.detail==='同事更新了进展' && latest.matter.revision===outdated.matter.revision,'stale task write preserves updated task and plan')
  const staleEvent={schema_version:1,kind:'trusted_observation',occurred_at:null,source:{channel:'erp',source_id:operation()},
    payload:{object_id:'standard',task_fingerprint:outdated.task_fingerprint,observation:{status:'published'}}}
  await rejects(()=>rpc('coo_matter_append_event',[other,staleEvent,actor,operation(),true]),{code:'PT409'})
  const observation=await observe(task)
  const stalePlanObs=await observe(task)
  const adjusted=clone(plan);adjusted.goal='核实磁芯标准并保留原范围'
  await save(task,adjusted)
  await rejects(()=>verify(task,stalePlanObs.event.id),/lacks current trusted observation/)
  const currentObservation=await observe(task)
  await db.query(`insert into coo_open_item(item_key,owner_key,source,ref,title,state,next_nudge_at,close_reason)
    values('one','quality','task',$1,'原事项','waiting',now(),null),
          ('two','quality','task',$1,'人工已关闭','closed',null,'保留人工结论'),
          ('three','quality','task',$2,'另一事项','open',now(),null)`,[task,other])
  const beforeClose=await context(task),closeOp=operation()
  const closed=await verify(task,currentObservation.event.id,{op:closeOp,ctx:beforeClose})
  check(closed.task.status==='done'&&closed.verification.closed,'verified facts close original task')
  check(closed.task.owner==='原负责人'&&closed.task.source==='chat'&&closed.task.due_date==='2026-11-20','unrelated task fields preserved')
  const legacyAfter=await query('select * from coo_open_item order by id')
  check(closed.legacy_closed_count===1&&legacyAfter[0].state==='closed'&&legacyAfter[0].next_nudge_at===null,'legacy reminders stop atomically')
  check(legacyAfter[0].history.at(-1).verification_id===closed.verification.id&&legacyAfter[1].close_reason==='保留人工结论'&&legacyAfter[2].state==='open','legacy proof is linked and unrelated/manual conclusions preserved')
  check((await context(task)).latest_verification.current===true,'own completion proof remains current')
  const receiptCount=(await query('select count(*)::int n from coo_matter_verification'))[0].n
  await verify(task,currentObservation.event.id,{op:closeOp,ctx:beforeClose})
  check((await query('select count(*)::int n from coo_matter_verification'))[0].n===receiptCount,'verification retry does not rewrite or duplicate audit')
  await db.query("update harness_task set status='open',updated_at=now() where task_no=$1",[task])
  const reopened=await context(task)
  check(!reopened.latest_verification.current&&reopened.matter.task_epoch>beforeClose.matter.task_epoch,'reopen invalidates old proof')
  await rejects(()=>verify(task,currentObservation.event.id,{ctx:beforeClose}),{code:'PT409'})
  await rejects(()=>verify(task,currentObservation.event.id),/lacks current trusted observation/)
  const oldReplay=await verify(task,currentObservation.event.id,{op:closeOp,ctx:beforeClose})
  check(oldReplay.current===false&&oldReplay.current_task.status==='open','old receipt replay never recloses reopened task')

  await save(other)
  const otherObservation=await observe(other)
  await rejects(()=>verify(task,otherObservation.event.id),/does not belong/)
  const proposedClosed=await verify(other,otherObservation.event.id)
  check(proposedClosed.task.status==='done'&&proposedClosed.task.source==='ai','business proof can finish proposed without replacing it')
  await save(done)
  const doneBefore=(await context(done)).task,doneObs=await observe(done)
  const doneAfter=await verify(done,doneObs.event.id)
  check(doneAfter.task.done_at===doneBefore.done_at&&doneAfter.task.done_note===doneBefore.done_note,'already done preserves original completion metadata')

  const currentObs=await observe(task),taskBefore=(await context(task)).task
  await db.query("update coo_open_item set state='waiting',next_nudge_at=now() where item_key='one'")
  const beforeVerify=(await query('select count(*)::int n from coo_matter_verification'))[0].n
  await db.exec(`create function test_audit_failure() returns trigger language plpgsql as $$begin raise exception 'forced audit failure'; end$$;
    create trigger test_audit_failure before insert on coo_matter_verification for each row execute function test_audit_failure();`)
  await rejects(()=>verify(task,currentObs.event.id),/forced audit failure/)
  check((await context(task)).task.status===taskBefore.status&&(await query('select count(*)::int n from coo_matter_verification'))[0].n===beforeVerify,'audit failure rolls back task close and epoch')
  check((await query("select state from coo_open_item where item_key='one'"))[0].state==='waiting','failed verification does not close legacy item')
  await db.exec('drop trigger test_audit_failure on coo_matter_verification')
  await db.exec(`create function test_legacy_failure() returns trigger language plpgsql as $$begin raise exception 'forced legacy failure'; end$$;
    create trigger test_legacy_failure before update on coo_open_item for each row execute function test_legacy_failure();`)
  await rejects(()=>verify(task,currentObs.event.id),/forced legacy failure/)
  check((await context(task)).task.status==='open'&&(await query('select count(*)::int n from coo_matter_verification'))[0].n===beforeVerify,
    'legacy stop failure rolls back task, verification and completion event')
  await db.exec('drop trigger test_legacy_failure on coo_open_item')
  await rejects(()=>db.query('update coo_matter_event set payload=$1 where id=$2',[j({text:'tamper'}),event.event.id]),/append-only/)
  await rejects(()=>db.query('delete from coo_matter_verification'),/append-only/)
  const page=await rpc('coo_matter_context',[task,0,1])
  check(page.events.length===1&&page.next_event_offset===1&&page.event_total>1,'event pagination is explicit')

  await db.exec('set role authenticated')
  await rejects(()=>context(task),/permission denied/)
  await rejects(()=>db.query('select * from coo_matter'),/permission denied/)
  await db.exec('reset role;set role service_role')
  check((await context(task)).task.task_no===task,'service can call reviewed read RPC')
  await rejects(()=>db.query("insert into coo_matter(task_no) values('forbidden')"),/permission denied/)
  await rejects(()=>rpc('coo_matter_operation_begin',[operation(),{}]),/permission denied/)
  await db.exec('reset role')
  console.log(JSON.stringify({success:true,checks,engine:'PGlite local PostgreSQL',production_writes:0}))
} finally {await db.close()}
