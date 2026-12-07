import test from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,rmSync} from 'node:fs'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {Store} from '../store.mjs'
import {TaskWork} from '../task-work.mjs'

const people=[{id:'boss',name:'负责人',roles:['admin'],active:true},
  {id:'quality',name:'品质',roles:[],active:true},{id:'factory',name:'工厂',roles:[],active:true},
  {id:'other',name:'其他人',roles:[],active:true}]
const task={task_no:'T-20261020-001',title:'67kW套管SOP及入料检验',owner:'品质',status:'open',due_date:'2026-10-17'}

test('reassigning a task switches its scheduled operator and retains business evidence without the former private chat',t=>{
  const dir=mkdtempSync(join(tmpdir(),'soai-task-handoff-')),store=new Store(join(dir,'state.sqlite'))
  t.after(()=>{store.close();rmSync(dir,{recursive:true,force:true})})
  const work=new TaskWork(store,1000)
  work.sync([task],people,1000)
  const old=store.accept('quality','feishu','old-group','原负责人交办',1000,null,{chat_type:'group',chat_id:'oc_old_private',task_no:task.task_no})
  work.bind(task.task_no,people[1],old)
  store.db.prepare("INSERT INTO task_evidence VALUES(?,?,?)").run('original-report',task.task_no,JSON.stringify({text:'原事项业务证据'}))
  work.schedule(people,2000)
  work.sync([{...task,owner:'其他人'}],people,3000)
  assert.equal(work.get(task.task_no).owner_id,'other')
  assert.equal(work.get(task.task_no).user_id,'other')
  assert.equal(work.get(task.task_no).context,null)
  assert.equal(store.job(old.id).state,'cancelled')
  work.schedule(people,3000)
  const queued=store.jobs('other').filter(j=>j.event_id.startsWith('erp-task:'))
  assert.equal(queued.length,1)
  assert.equal(JSON.parse(queued[0].context_json).chat_type,'p2p')
  assert.doesNotMatch(queued[0].context_json,/oc_old_private/)
  assert.deepEqual(JSON.parse(store.db.prepare('SELECT evidence FROM task_evidence WHERE task_no=? AND event_id=?')
    .get(task.task_no,'original-report').evidence),{text:'原事项业务证据'})
  work.sync([{...task,owner:'其他人',title:'新资料更新'}],people,4000)
  assert.equal(work.get(task.task_no).user_id,'other')
})

test('a confirmed direct message satisfies only its exact task and member without inventing an inquiry',()=>{
  const dir=mkdtempSync(join(tmpdir(),'soai-confirmed-dm-')),path=join(dir,'state.sqlite')
  let store=new Store(path),work=new TaskWork(store,1000,{autonomy:true})
  try {
    const other={...task,task_no:'T-20261020-002'}
    work.sync([task,other],people,1000)
    const job=store.accept('boss','feishu','direct-instruction','联系品质索取报告',1000)
    work.checkpoint({task_no:task.task_no,state:'waiting',next_step:'等报告',waiting_member_ids:['quality']},people[0],job,people,1000)
    const receipt={success:true,channel:'dm',conversation_verified:true,message_id:'om_confirmed',chat_id:'oc_actual_dm',recipient_id:'quality'}
    const text='请发来原报告'
    assert.ok(work.requirements(work.get(task.task_no),job).some(s=>s.includes('实际问询')))
    work.confirmedDirectQuestion(job,{...receipt,message_id:'om_other_task'},text,'quality',other.task_no,people[0])
    assert.ok(work.requirements(work.get(task.task_no),job).some(s=>s.includes('实际问询')))
    assert.deepEqual(work.confirmedDirectQuestion(job,receipt,text,'quality',task.task_no,people[0]),
      {recorded:true,reused:false,task_no:task.task_no,message_id:'om_confirmed'})
    assert.deepEqual(work.requirements(work.get(task.task_no),job),[])
    assert.equal(store.db.prepare('SELECT count(*) n FROM task_questions').get().n,0,'a DM receipt does not become a group question')
    const evidence=JSON.parse(store.db.prepare('SELECT evidence FROM task_evidence WHERE event_id=? AND task_no=?')
      .get('direct-question:om_confirmed',task.task_no).evidence)
    assert.deepEqual(evidence,{kind:'direct-question',source:'feishu',member_id:'quality',message_id:'om_confirmed',
      chat_id:'oc_actual_dm',job_id:job.id,text})
    assert.equal('thread_no' in evidence,false)
    store.close();store=new Store(path);work=new TaskWork(store,1000,{autonomy:true})
    assert.equal(work.confirmedDirectQuestion(job,receipt,text,'quality',task.task_no,people[0]).reused,true)
    assert.deepEqual(work.requirements(work.get(task.task_no),job),[])
    assert.equal(store.db.prepare('SELECT count(*) n FROM task_evidence WHERE task_no=?').get(task.task_no).n,1)
    assert.throws(()=>work.confirmedDirectQuestion(job,receipt,'另一段文字','quality',task.task_no,people[0]),/conflicts/)
    work.checkpoint({task_no:task.task_no,state:'waiting',next_step:'等工厂报告',waiting_member_ids:['factory']},people[0],job,people,2000)
    assert.ok(work.requirements(work.get(task.task_no),job).some(s=>s.includes('实际问询')),'a different member still needs an actual request')
  } finally {store.close();rmSync(dir,{recursive:true,force:true})}
})

test('failed or unmatched direct-message receipts cannot satisfy the waiting requirement',()=>{
  const dir=mkdtempSync(join(tmpdir(),'soai-unconfirmed-dm-')),store=new Store(join(dir,'state.sqlite'))
  const work=new TaskWork(store,1000,{autonomy:true})
  try {
    work.sync([task],people,1000)
    const job=store.accept('boss','feishu','direct-instruction','联系品质',1000)
    work.checkpoint({task_no:task.task_no,state:'waiting',next_step:'等报告',waiting_member_ids:['quality']},people[0],job,people,1000)
    const receipt={success:true,channel:'dm',conversation_verified:true,message_id:'om_confirmed',chat_id:'oc_actual_dm',recipient_id:'quality'}
    for (const failed of [{...receipt,success:false},{...receipt,message_id:null},{...receipt,chat_id:null},
      {...receipt,channel:'group'},{...receipt,conversation_verified:false},{...receipt,recipient_id:'factory'}]) {
      assert.deepEqual(work.confirmedDirectQuestion(job,failed,'请发原报告','quality',task.task_no,people[0]),{recorded:false})
    }
    assert.deepEqual(work.confirmedDirectQuestion(job,receipt,'请发原报告',null,task.task_no,people[0]),{recorded:false})
    assert.throws(()=>work.confirmedDirectQuestion(job,receipt,'请发原报告','quality',task.task_no,people[3]),/operator/)
    assert.throws(()=>work.confirmedDirectQuestion({...job,user_id:'other'},receipt,'请发原报告','quality',task.task_no,people[3]),/operator/)
    assert.equal(store.db.prepare('SELECT count(*) n FROM task_evidence').get().n,0)
    assert.ok(work.requirements(work.get(task.task_no),job).some(s=>s.includes('实际问询')))
  } finally {store.close();rmSync(dir,{recursive:true,force:true})}
})

test('an uncertain plan pauses only its autonomous scheduling until its receipt is settled',()=>{
  const dir=mkdtempSync(join(tmpdir(),'soai-plan-wait-')),store=new Store(join(dir,'state.sqlite')),work=new TaskWork(store,1000)
  try {
    const other={...task,task_no:'T-20261020-002'}
    work.sync([task,other],people,1000)
    store.beginEffect('uncertain-plan',{name:'save_matter_plan',args:{task_no:task.task_no},user_id:'quality',job_id:'old'})
    work.schedule(people,2000)
    work.schedule(people,3000)
    assert.equal(work.get(task.task_no).rounds,0)
    assert.equal(work.get(other.task_no).rounds,1)
    assert.throws(()=>work.dispatch(task.task_no,{next_step:'重复保存计划'},3000),/回执正在核验/)
    assert.equal(store.jobs('quality').filter(j=>JSON.parse(j.context_json).task_no===task.task_no).length,0)
    const human=store.accept('quality','feishu','om_correction','资料找朱兰',3000)
    assert.equal(store.claim('worker',3000,100,3).id,human.id,'the original task remains available to a direct instruction')
    store.rejectEffect('uncertain-plan','服务端确认原请求校验拒绝，未写入')
    work.schedule(people,4000)
    assert.equal(work.get(task.task_no).rounds,1)
    assert.equal(work.get(task.task_no).snapshot.status,'open')
    assert.equal(store.deliveries('quality').length,0)
  } finally {store.close();rmSync(dir,{recursive:true,force:true})}
})

test('an already queued turn held for its plan resumes once after receipt recovery',()=>{
  const dir=mkdtempSync(join(tmpdir(),'soai-queued-plan-wait-')),store=new Store(join(dir,'state.sqlite')),work=new TaskWork(store,1000,{maxRounds:1})
  try {
    work.sync([task],people,1000)
    work.schedule(people,2000)
    const job=store.claim('worker',2000,1000,3),before=work.get(task.task_no)
    store.beginEffect('plan-pending',{name:'save_matter_plan',args:{task_no:task.task_no},user_id:'quality',job_id:'earlier'})
    assert.equal(work.holdPlanJob(job,'wrong-lease','等待核验'),false)
    assert.equal(work.get(task.task_no).version,before.version)
    assert.equal(work.holdPlanJob(job,'worker','等待核验'),true)
    assert.equal(work.holdPlanJob(job,'worker','等待核验'),false)
    assert.equal(work.get(task.task_no).version,before.version+1)
    assert.equal(work.get(task.task_no).rounds,before.rounds-1,'a held turn did not execute autonomous work')
    assert.equal(work.get(task.task_no).next_step,before.next_step)
    assert.equal(work.get(task.task_no).next_run,before.next_run)
    work.schedule(people,3000)
    assert.equal(store.claim('worker',3000,1000,3),null)
    store.rejectEffect('plan-pending','原请求校验失败，未写入')
    work.schedule(people,4000);work.schedule(people,4000)
    const resumed=store.claim('worker',4000,1000,3)
    assert.notEqual(resumed.id,job.id)
    assert.equal(JSON.parse(resumed.context_json).task_no,task.task_no)
    assert.equal(store.jobs('quality').length,2)
    assert.equal(store.deliveries('quality').length,0)
  } finally {store.close();rmSync(dir,{recursive:true,force:true})}
})

for (const status of ['done','dropped']) test(`ERP ${status} synchronization closes exact native references before their next follow-up`,()=>{
  const dir=mkdtempSync(join(tmpdir(),'soai-native-task-sync-')),store=new Store(join(dir,'state.sqlite')),work=new TaskWork(store,1000)
  try {
    work.sync([task],people,1000)
    const origin=store.accept('boss','feishu','source-task','原交办',1000,null,{chat_type:'p2p',task_no:task.task_no})
    const item=store.saveItem('boss',origin.session_id,{ref:task.task_no,title:'长期验证',owner_id:'quality',
      owner_email:'quality@example.invalid',owner_name:'品质',origin_job_id:origin.id,next_nudge_at:2000},1000)
    const native=store.scheduleItem(item)
    const unrelated=store.saveItem('boss',origin.session_id,{ref:task.task_no+'-other',title:'另一件事',
      owner_email:'quality@example.invalid',owner_name:'品质',next_nudge_at:2000},1000)
    store.notify('item-assignment:'+item.id,'quality','feishu','尚未发出的分派')
    store.notify('item-followup:'+item.id+':old','quality','feishu','尚未发出的催办')
    assert.equal(JSON.parse(native.context_json).task_no,task.task_no)
    const ended={...task,status,done_at:'2026-10-21T00:00:00Z',done_note:'原始业务已核实'}
    work.sync([ended],people,1500)
    assert.equal(work.get(task.task_no).state,'closed')
    assert.equal(store.job(origin.id).state,'cancelled')
    assert.equal(store.job(native.id).state,'cancelled')
    const closed=store.item(item.id)
    assert.equal(closed.state,status==='done'?'closed':'dropped')
    assert.equal(closed.next_nudge_at,null)
    assert.equal(JSON.parse(closed.close_reason).task.task_no,task.task_no)
    assert.equal(store.item(unrelated.id).state,'open')
    assert.equal(store.db.prepare("SELECT count(*) n FROM deliveries WHERE state='pending'").get().n,0)
    const lateTaskJob=store.accept('boss','feishu','late-task-job','迟到的任务催办',2000,null,{task_no:task.task_no})
    work.sync([ended],people,1600)
    assert.equal(store.job(lateTaskJob.id).state,'cancelled')
    assert.deepEqual(store.item(item.id),closed)
    const late=store.saveItem('other',origin.session_id,{ref:task.task_no,title:'迟到的旧责任记录',
      owner_email:'other@example.invalid',owner_name:'其他人',next_nudge_at:2500},1700)
    work.sync([ended],people,1800)
    assert.equal(store.item(late.id).state,status==='done'?'closed':'dropped')
    store.changeItem(late.id,'human',{state:'closed',evidence:'独立人工结论'},1900)
    const human=store.item(late.id)
    work.sync([task],people,2000)
    assert.equal(store.item(item.id).state,'open')
    assert.equal(store.item(item.id).next_nudge_at,3000)
    assert.equal(store.item(item.id).close_reason,null)
    assert.deepEqual(store.item(late.id),human)
  } finally {store.close();rmSync(dir,{recursive:true,force:true})}
})

test('a failed native terminal synchronization rolls back the task and its queued work',()=>{
  const dir=mkdtempSync(join(tmpdir(),'soai-terminal-rollback-')),store=new Store(join(dir,'state.sqlite')),work=new TaskWork(store,1000)
  try {
    work.sync([task],people,1000)
    const origin=store.accept('boss','feishu','terminal-source','原交办',1000,null,{task_no:task.task_no})
    const item=store.saveItem('boss',origin.session_id,{ref:task.task_no,title:task.title,
      owner_email:'quality@example.invalid',owner_name:'品质',next_nudge_at:2000},1000)
    const native=store.scheduleItem(item)
    store.changeItemWithinTransaction=()=>{throw Error('native write unavailable')}
    assert.throws(()=>work.sync([{...task,status:'done'}],people,1500),/native write unavailable/)
    assert.equal(work.get(task.task_no).snapshot.status,'open')
    assert.equal(store.item(item.id).state,'open')
    assert.equal(store.job(native.id).state,'pending')
  } finally {store.close();rmSync(dir,{recursive:true,force:true})}
})

test('ERP identity, group waiting and colleague wake survive restart without duplicate tasks or jobs',()=>{
  const dir=mkdtempSync(join(tmpdir(),'soai-task-work-')),path=join(dir,'state.sqlite')
  let store=new Store(path),work=new TaskWork(store,1000)
  try {
    work.sync([task],people,1000)
    assert.equal(work.all().length,1)
    assert.equal(work.get(task.task_no).owner_id,'quality')
    const job=store.accept('boss','feishu','sop-report','SOP已经改善',1000,null,
      {chat_type:'group',chat_id:'oc_group',message_id:'om_source'})
    work.checkpoint({task_no:task.task_no,state:'waiting',next_step:'核实IQC发布',waiting_on:'工厂提供现场执行证据',
      waiting_member_ids:['factory']},people[0],job,people,1000)
    work.question(job,'oc_group','om_question','请工厂确认SOP下发和IQC检验项。',['factory'])
    assert.match(work.prompt(work.get(task.task_no)),/SOP已经改善/)
    assert.equal(work.questions(people[2],'oc_group').length,1)
    assert.equal(work.questions(people[3],'oc_group').length,0)
    assert.equal(work.questions(people[2],'oc_other').length,0)
    const later=store.accept('boss','feishu','other-group','同一任务在另一群的进展',1200,null,
      {chat_type:'group',chat_id:'oc_other',message_id:'om_other'})
    work.bind(task.task_no,people[0],later,1200)
    store.close();store=new Store(path);work=new TaskWork(store,1000)
    const evidence={event_id:'reply-one',question_id:'om_question',chat_id:'oc_group',message_id:'om_answer',text:'SOP已下发，IQC已经增加套管检验项'}
    assert.throws(()=>work.reply(people[3],evidence,1500),/No pending/)
    const result=work.reply(people[2],evidence,1500)
    assert.equal(result.task_no,task.task_no)
    work.reply(people[2],evidence,1500)
    const jobs=store.db.prepare("SELECT * FROM jobs WHERE event_id LIKE 'task-reply:%'").all()
    assert.equal(jobs.length,1)
    assert.equal(jobs[0].state,'pending')
    assert.equal(jobs[0].user_id,'boss')
    assert.equal(JSON.parse(jobs[0].context_json).message_id,'om_answer')
    assert.equal(JSON.parse(jobs[0].context_json).chat_id,'oc_group')
    assert.match(jobs[0].prompt,/工厂/)
    assert.match(jobs[0].prompt,/SOP已下发/)
    assert.equal(work.get(task.task_no).snapshot.due_date,'2026-10-17')
    assert.equal(work.all().length,1)
    assert.throws(()=>work.reply(people[2],{...evidence,text:'different'},1500),/Conflicting/)
    work.sync([{...task,status:'done'}],people,1600)
    assert.equal(work.get(task.task_no).state,'closed')
    assert.equal(store.job(jobs[0].id).state,'cancelled')
    work.schedule(people,10000)
    assert.equal(store.db.prepare("SELECT count(*) n FROM jobs WHERE state='pending' AND json_extract(context_json,'$.task_no')=?").get(task.task_no).n,0)
  } finally {store.close();rmSync(dir,{recursive:true,force:true})}
})

test('a completed response leaves unfinished ERP work scheduled, while unknown owners and proposals do not run',()=>{
  const dir=mkdtempSync(join(tmpdir(),'soai-task-schedule-')),store=new Store(join(dir,'state.sqlite')),work=new TaskWork(store,1000)
  try {
    work.sync([task,{...task,task_no:'T-20261020-002',owner:'unknown'},
      {...task,task_no:'T-20261020-003',status:'proposed'}],people,1000)
    work.schedule(people,2000);work.schedule(people,2000)
    const jobs=store.db.prepare("SELECT * FROM jobs WHERE event_id LIKE 'erp-task:%'").all()
    assert.equal(jobs.length,1)
    assert.equal(jobs[0].user_id,'quality')
    const claimed=store.claim('worker',2000,100,3)
    store.complete(claimed,'worker','请补资料')
    work.afterJob(claimed,2000)
    assert.equal(work.get(task.task_no).continuation_failures,1)
    assert.equal(work.get(task.task_no).state,'blocked')
    work.schedule(people,3000)
    assert.equal(store.db.prepare("SELECT count(*) n FROM jobs WHERE event_id LIKE 'erp-task:%'").get().n,2)
    const noAccess=store.accept('other','feishu','not-yours','任务',2000)
    assert.throws(()=>work.checkpoint({task_no:task.task_no,state:'waiting',next_step:'处理'},people[3],noAccess,people,2000),/unavailable/)
    assert.throws(()=>work.sync([{...task,status:'not-real'}],people,2000),/incomplete/)
    work.sync([],people,4000)
    assert.equal(work.get(task.task_no).state,'blocked')
    assert.equal(work.get(task.task_no).snapshot.status,'missing')
    work.sync([task],people,5000)
    assert.equal(work.get(task.task_no).snapshot.status,'open')
    work.afterJob(claimed,6000,10,3)
    assert.equal(work.get(task.task_no).next_run,6010)
    work.afterJob(claimed,7000,10,3)
    assert.equal(work.get(task.task_no).next_run,8000)
  } finally {store.close();rmSync(dir,{recursive:true,force:true})}
})

test('a waiting checkpoint needs an ERP progress receipt and a private inquiry; group questions cannot satisfy it',()=>{
  const dir=mkdtempSync(join(tmpdir(),'soai-handoff-')),store=new Store(join(dir,'state.sqlite')),work=new TaskWork(store,1000)
  try {
    work.sync([task],people,1000)
    const job=store.accept('boss','feishu','public-progress','SOP已经改善',1000,null,
      {chat_type:'group',chat_id:'oc_group',message_id:'om_source',task_no:task.task_no,progress_quote:'SOP已经改善'})
    const saved=work.checkpoint({task_no:task.task_no,state:'waiting',next_step:'核实IQC',waiting_on:'品质确认',waiting_member_ids:['quality']},people[0],job,people,1000)
    assert.equal(saved.pending_requirements.length,2)
    assert.equal(work.incompleteWork(job).length,1)
    work.sync([{...task,progress:{text:'SOP已经改善'}}],people,1100)
    assert.equal(work.requirements(work.get(task.task_no),job).length,1)
    work.question(job,'oc_other','om_wrong','询问其他群',['quality'])
    assert.equal(work.incompleteWork(job).length,1)
    work.question(job,'oc_group','om_real','请确认IQC是否已经增加检验项',['quality'])
    assert.equal(work.incompleteWork(job).length,1)
    work.privateQuestion(job,{context_ref:task.task_no,question:'请确认IQC是否已经增加检验项'},
      {ok:true,thread_no:'Q-PRIVATE',to_id:'quality'},people[0])
    assert.equal(work.incompleteWork(job).length,0)
    work.sync([{...task,progress:{text:'后续其他进展'}}],people,1200)
    assert.equal(work.incompleteWork(job).length,0,'a newer ERP report must not cause the old quote to be posted again')
  } finally {store.close();rmSync(dir,{recursive:true,force:true})}
})

test('scheduled group-origin work uses private delivery and private replies resume once after restart',()=>{
  const dir=mkdtempSync(join(tmpdir(),'soai-private-followup-')),path=join(dir,'state.sqlite')
  let store=new Store(path),work=new TaskWork(store,1000)
  try {
    work.sync([task],people,1000)
    const job=store.accept('boss','feishu','source','群内交办',1000,null,
      {chat_type:'group',chat_id:'oc_group',message_id:'om_source',task_no:task.task_no})
    work.checkpoint({task_no:task.task_no,state:'waiting',next_step:'私聊核实',waiting_member_ids:['quality']},people[0],job,people,1000)
    work.privateQuestion(job,{context_ref:task.task_no,question:'请确认现场执行'},
      {ok:true,thread_no:'Q-PRIVATE',to_id:'quality'},people[0])
    store.db.prepare("UPDATE jobs SET state='done' WHERE id=?").run(job.id)
    work.schedule(people,3000)
    const scheduled=store.db.prepare("SELECT * FROM jobs WHERE event_id LIKE 'erp-task:%'").get()
    assert.equal(JSON.parse(scheduled.context_json).chat_type,'p2p')
    assert.equal(JSON.parse(scheduled.context_json).message_id,undefined)
    assert.equal(work.get(task.task_no).context.chat_id,'oc_group','source evidence is preserved')
    store.close();store=new Store(path);work=new TaskWork(store,1000)
    const args={thread_no:'Q-PRIVATE',answer:'现场已培训'}
    store.transaction(()=>work.privateReply(people[3],args,job,4000))
    assert.equal(store.db.prepare("SELECT count(*) n FROM jobs WHERE event_id LIKE 'task-private-reply:%'").get().n,0)
    store.transaction(()=>work.privateReply(people[1],args,job,4000))
    store.transaction(()=>work.privateReply(people[1],args,job,4000))
    const resumed=store.db.prepare("SELECT * FROM jobs WHERE event_id LIKE 'task-private-reply:%'").all()
    assert.equal(resumed.length,1)
    assert.equal(JSON.parse(resumed[0].context_json).chat_type,'p2p')
    assert.equal(resumed[0].user_id,'boss')
    assert.match(resumed[0].prompt,/现场已培训/)
    assert.equal(store.job(scheduled.id).state,'cancelled')
    assert.equal(work.get(task.task_no).snapshot.due_date,task.due_date)
  } finally {store.close();rmSync(dir,{recursive:true,force:true})}
})

test('a batched private inquiry sent before checkpoints links exact authorized task references and reconciles after restart',()=>{
  const dir=mkdtempSync(join(tmpdir(),'soai-inquiry-order-')),path=join(dir,'state.sqlite')
  let store=new Store(path),work=new TaskWork(store,1000)
  try {
    const second={...task,task_no:'T-20261020-002'}
    const third={...task,task_no:'T-20261020-0010'}
    work.sync([task,second,third],people,1000)
    const job=store.accept('boss','feishu','batch','私聊交办',1000)
    const args={context_ref:task.task_no+' / '+second.task_no,question:'请确认两条进展'}
    const receipt={ok:true,thread_no:'Q-BATCH',to_id:'quality'}
    work.privateQuestion(job,args,receipt,people[3])
    assert.equal(store.db.prepare("SELECT count(*) n FROM task_evidence WHERE event_id='private-question:Q-BATCH'").get().n,0)
    work.privateQuestion(job,args,receipt,people[0])
    for (const t of [task,second]) {
      const saved=work.checkpoint({task_no:t.task_no,state:'waiting',next_step:'等私聊答复',waiting_member_ids:['quality']},people[0],job,people,1000)
      assert.deepEqual(saved.pending_requirements,[])
    }
    assert.equal(store.db.prepare("SELECT count(*) n FROM task_evidence WHERE event_id='private-question:Q-BATCH'").get().n,2)
    store.db.prepare('INSERT INTO effects(id,state,value,request_json) VALUES(?,?,?,?)').run('receipt','done',JSON.stringify(receipt),
      JSON.stringify({name:'ask_colleague',args,user_id:'boss',job_id:job.id}))
    store.db.prepare("DELETE FROM task_evidence WHERE event_id='private-question:Q-BATCH'").run()
    store.close();store=new Store(path);work=new TaskWork(store,1000)
    work.sync([task,second,third],people,2000)
    assert.equal(store.db.prepare("SELECT count(*) n FROM task_evidence WHERE event_id='private-question:Q-BATCH'").get().n,2)
    assert.equal(store.db.prepare("SELECT count(*) n FROM task_evidence WHERE event_id='private-question:Q-BATCH' AND task_no=?").get(third.task_no).n,0)
    const answer=store.accept('quality','feishu','answer-before-repair','已回复',2000)
    store.db.prepare('INSERT INTO effects(id,state,value,request_json) VALUES(?,?,?,?)').run('answer-receipt','done',JSON.stringify({ok:true}),
      JSON.stringify({name:'answer_inquiry',args:{thread_no:'Q-BATCH',answer:'两项已核实'},user_id:'quality',job_id:answer.id}))
    store.db.prepare("DELETE FROM task_evidence WHERE event_id='private-question:Q-BATCH'").run()
    work.sync([task,second,third],people,3000)
    work.sync([task,second,third],people,4000)
    assert.equal(store.db.prepare("SELECT count(*) n FROM jobs WHERE event_id LIKE 'task-private-reply:Q-BATCH:%'").get().n,2)
  } finally {store.close();rmSync(dir,{recursive:true,force:true})}
})

for (const chatType of ['p2p','group']) test(`WeCom ${chatType} task replies keep their source while scheduled follow-ups use clean Feishu private context`,()=>{
  const dir=mkdtempSync(join(tmpdir(),'soai-wecom-task-')),path=join(dir,'state.sqlite')
  let store=new Store(path),work=new TaskWork(store,1000)
  try {
    work.sync([task],people,1000)
    const context={chat_type:chatType,chat_id:chatType==='group'?'wecom-group':'wecom-person',
      message_id:'wecom-message',parent_id:'wecom-parent',wecom_bot_id:'bot',wecom_user_id:'wecom-person',
      req_id:'wecom-request',stream_id:'wecom-stream',received_at:1000,progress_quote:'现场已上线'}
    const job=store.accept('boss','wecom','wecom-source','现场已上线',1000,null,context)
    work.checkpoint({task_no:task.task_no,state:'waiting',next_step:'核实现场',waiting_member_ids:['quality']},people[0],job,people,1000)
    assert.equal(work.get(task.task_no).source,'wecom')
    assert.deepEqual(JSON.parse(store.job(job.id).context_json),context,'the original response still targets its WeCom conversation')
    work.privateQuestion(job,{context_ref:task.task_no,question:'请确认现场执行'},
      {ok:true,thread_no:'Q-WECOM',to_id:'quality'},people[0])
    store.db.prepare("UPDATE jobs SET state='done' WHERE id=?").run(job.id)
    store.close();store=new Store(path);work=new TaskWork(store,1000)
    work.schedule(people,3000)
    const scheduled=store.db.prepare("SELECT * FROM jobs WHERE event_id LIKE 'erp-task:%'").get()
    assert.equal(scheduled.source,'feishu')
    assert.equal(scheduled.user_id,'boss')
    assert.notEqual(scheduled.session_id,job.session_id,'private Feishu continuation cannot inherit the WeCom conversation session')
    assert.deepEqual(JSON.parse(scheduled.context_json),{chat_type:'p2p',task_no:task.task_no,progress_quote:'现场已上线'})
    work.bind(task.task_no,people[0],scheduled,3000)
    if (chatType==='group') {
      assert.equal(work.get(task.task_no).source,'wecom','retained group evidence keeps its actual source')
      assert.equal(work.get(task.task_no).context.chat_id,'wecom-group')
    }
    store.transaction(()=>work.privateReply(people[1],{thread_no:'Q-WECOM',answer:'现场已培训'},job,4000))
    const resumed=store.db.prepare("SELECT * FROM jobs WHERE event_id LIKE 'task-private-reply:%'").get()
    assert.equal(resumed.source,'feishu')
    assert.deepEqual(JSON.parse(resumed.context_json),{chat_type:'p2p',task_no:task.task_no,progress_quote:'现场已培训'})
  } finally {store.close();rmSync(dir,{recursive:true,force:true})}
})

test('an actual Feishu group answer replaces foreign-channel routing metadata',()=>{
  const dir=mkdtempSync(join(tmpdir(),'soai-task-channel-answer-')),store=new Store(join(dir,'state.sqlite')),work=new TaskWork(store,1000)
  try {
    work.sync([task],people,1000)
    const source=store.accept('boss','wecom','wecom-group-source','继续核实现场',1000,null,
      {chat_type:'group',chat_id:'wecom-group',message_id:'wecom-message',wecom_bot_id:'bot',
        wecom_user_id:'wecom-person',req_id:'wecom-request',stream_id:'wecom-stream',received_at:1000})
    work.checkpoint({task_no:task.task_no,state:'waiting',next_step:'核实现场',waiting_member_ids:['quality']},people[0],source,people,1000)
    const privateJob=store.accept('boss','feishu','private-check','请继续跟进',1100,null,
      {chat_type:'p2p',chat_id:'oc_private',message_id:'om_private'})
    work.bind(task.task_no,people[0],privateJob,1100)
    assert.equal(work.get(task.task_no).source,'wecom')
    assert.equal(work.get(task.task_no).context.chat_id,'wecom-group')
    work.question(privateJob,'oc_followup','om_question','请确认现场',['quality'],task.task_no,true)
    work.reply(people[1],{event_id:'feishu-answer',question_id:'om_question',chat_id:'oc_followup',
      message_id:'om_answer',text:'已完成现场确认'},2000)
    const resumed=store.db.prepare("SELECT * FROM jobs WHERE event_id LIKE 'task-reply:%'").get()
    assert.equal(resumed.source,'feishu')
    assert.deepEqual(JSON.parse(resumed.context_json),{chat_type:'group',task_no:task.task_no,
      chat_id:'oc_followup',message_id:'om_answer',progress_quote:'已完成现场确认'})
    assert.equal(work.get(task.task_no).source,'feishu')
  } finally {store.close();rmSync(dir,{recursive:true,force:true})}
})
