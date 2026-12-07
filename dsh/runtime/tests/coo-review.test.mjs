/** COO review rules that code owns: workdays, slots, limits, overview flags, dispatch and the review lane. */
import test from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,rmSync} from 'node:fs'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {Store,REVIEW_USER} from '../store.mjs'
import {TaskWork} from '../task-work.mjs'
import {CooReview,workdaysBetween,threadDate,chooseSlot,meetingDescription,digestRecipient,confirmationText,observeLive,observedText} from '../coo-review.mjs'

// 2026-10-23 is a Friday; 2026-10-26 is a Monday.
const at=value=>Date.parse(value+'+08:00')
const people=[{id:'boss',name:'负责人',email:'boss@example.invalid',roles:['admin'],active:true},
  {id:'quality',name:'品质',email:'quality@example.invalid',roles:[],active:true},
  {id:'buyer',name:'采购',email:'buyer@example.invalid',roles:[],active:true}]
const task=(n,fields={})=>({task_no:'T-20261020-00'+n,title:'任务'+n,owner:'品质',status:'open',due_date:'2026-11-30',created_by:'boss@example.invalid',...fields})
const open=(name,fn)=>test(name,()=>{
  const dir=mkdtempSync(join(tmpdir(),'soai-coo-review-')),store=new Store(join(dir,'state.sqlite'))
  try {fn(store)} finally {store.close();rmSync(dir,{recursive:true,force:true})}
})

test('workdays count weekdays after the start date, so a Friday question is two workdays old on Tuesday',()=>{
  assert.equal(workdaysBetween(at('2026-10-23T10:00:00'),at('2026-10-27T09:00:00')),2)
  assert.equal(workdaysBetween(at('2026-10-26T10:00:00'),at('2026-10-28T09:00:00')),2)
  assert.equal(workdaysBetween(at('2026-10-26T10:00:00'),at('2026-10-26T23:00:00')),0)
  assert.equal(workdaysBetween(at('2026-10-24T10:00:00'),at('2026-10-25T23:00:00')),0,'a weekend adds nothing')
  assert.equal(threadDate('Q-20261023-007'),at('2026-10-23T09:00:00'))
  assert.equal(threadDate('not-a-thread'),null)
})

test('meeting slots are weekday 9-18 China time, two hours ahead, half-hour aligned and free for everyone',()=>{
  const friday=at('2026-10-23T16:40:00')
  assert.deepEqual(chooseSlot([],{now:friday,durationMin:30}),{start:at('2026-10-26T09:00:00'),end:at('2026-10-26T09:30:00')},
    'too late on Friday, skips the weekend')
  const monday=at('2026-10-26T08:10:00')
  assert.equal(chooseSlot([],{now:monday,durationMin:30}).start,at('2026-10-26T10:30:00'),'two hours notice, rounded up to the half hour')
  const busy=[[at('2026-10-26T10:00:00'),at('2026-10-26T11:15:00')],[at('2026-10-26T11:30:00'),at('2026-10-26T12:00:00')]]
  assert.equal(chooseSlot(busy,{now:monday,durationMin:15}).start,at('2026-10-26T12:00:00'))
  assert.equal(chooseSlot([],{now:at('2026-10-26T15:00:00'),durationMin:30}).start,at('2026-10-26T17:00:00'))
  assert.equal(chooseSlot([],{now:at('2026-10-26T15:31:00'),durationMin:30}).start,at('2026-10-27T09:00:00'),'must end by 18:00')
  const blocked=new Set([Math.floor((at('2026-10-26T12:00:00')+8*3600000)/86400000)])
  assert.equal(chooseSlot([],{now:monday,durationMin:30,blockedDays:blocked}).start,at('2026-10-27T09:00:00'))
  assert.throws(()=>chooseSlot([],{now:monday,durationMin:45}),/30/)
  assert.equal(chooseSlot([[monday,monday+30*86400000]],{now:monday,durationMin:30}),null)
})

test('the meeting description always states purpose, decisions, agenda, tasks and preparation',()=>{
  const text=meetingDescription({purpose:'定交期',decisions:['供应商选哪家'],agenda:['看报价','定交期'],task_nos:['T-20261020-001'],
    materials:'报价单',prep:[{member_id:'buyer',text:'带三家报价'}]},id=>people.find(p=>p.id===id).name)
  for (const part of ['目的：定交期','需要定下来的事：','1. 供应商选哪家','议程：','2. 定交期','相关任务：T-20261020-001','资料：报价单','- 采购：带三家报价']) {
    assert.ok(text.includes(part),part)
  }
})

test('the digest goes to the configured colleague, or to an administrator when that name is not found',()=>{
  assert.equal(digestRecipient(people,'采购').id,'buyer')
  assert.equal(digestRecipient(people,'quality@example.invalid').id,'quality')
  assert.equal(digestRecipient(people,'不存在').id,'boss')
})

open('each lane claims only its own jobs',store=>{
  store.accept('boss','feishu','main-1','同事消息',1000)
  store.accept(REVIEW_USER+':2026-10-26 09:00','system','coo-review:2026-10-26 09:00','{}',1000)
  assert.equal(store.claim('owner',2000,60000,3,'review').user_id,REVIEW_USER+':2026-10-26 09:00')
  assert.equal(store.claim('owner',2000,60000,3,'review'),null)
  assert.equal(store.claim('owner',2000,60000,3).user_id,'boss')
})

open('dispatch writes the next step and schedules a round; a busy task only keeps the directive',store=>{
  const work=new TaskWork(store,60000,{goalRules:true,maxRounds:20})
  work.sync([task(1),task(2)],people,1000)
  const first=work.dispatch('T-20261020-001',{next_step:'采购今天下单',done_criteria:'ERP里采购单已下'},5000)
  assert.equal(first.queued,true);assert.equal(first.first_criteria,true)
  const saved=work.get('T-20261020-001')
  assert.equal(saved.state,'ready');assert.equal(saved.next_run,5000);assert.equal(saved.coo_directive,'采购今天下单')
  assert.equal(saved.done_criteria,'ERP里采购单已下')
  assert.match(work.prompt(saved),/SOAI 统筹盘点给本任务的指令（本轮优先落实）：采购今天下单/)
  assert.match(work.prompt(saved),/ERP里采购单已下/)
  assert.equal(work.dispatch('T-20261020-001',{next_step:'再催',done_criteria:'改过的标准'},6000).first_criteria,false)
  work.schedule(people,6000)
  const before=work.get('T-20261020-001')
  const busy=work.dispatch('T-20261020-001',{next_step:'换个办法'},7000)
  assert.equal(busy.queued,false)
  assert.equal(work.get('T-20261020-001').next_run,before.next_run);assert.equal(work.get('T-20261020-001').coo_directive,'换个办法')
  const job=store.db.prepare("SELECT * FROM jobs WHERE event_id LIKE 'erp-task:T-20261020-001:%'").get()
  work.checkpoint({task_no:'T-20261020-001',state:'waiting',next_step:'等采购'},people[0],job,people,8000)
  assert.equal(work.get('T-20261020-001').coo_directive,null,'a saved checkpoint consumes the directive')
  store.db.prepare('UPDATE erp_task_work SET rounds=20 WHERE task_no=?').run('T-20261020-002')
  assert.throws(()=>work.dispatch('T-20261020-002',{next_step:'再试'},9000),/上限/)
  work.sync([task(1),task(2),task(3,{owner:'不在通讯录'})],people,9000)
  assert.throws(()=>work.dispatch('T-20261020-003',{next_step:'做'},9000),/无法唯一匹配/)
  assert.equal(work.cooQuestion('T-20261020-003','buyer','Q-20261024-001','谁负责？'),false,'no resumable owner, no resume hook')
})

open('an answer to a COO question resumes the original task like a colleague question does',store=>{
  const work=new TaskWork(store,60000)
  work.sync([task(1)],people,1000)
  assert.equal(work.cooQuestion('T-20261020-001','buyer','Q-20261024-002','交期定了吗？'),true)
  assert.deepEqual(work.openQuestions().map(q=>[q.task_no,q.member_id,q.by]),[['T-20261020-001','buyer','coo']])
  store.transaction(()=>work.privateReply(people[2],{thread_no:'Q-20261024-002',answer:'周五到货'},{id:'answer-job'},5000))
  const resumed=store.db.prepare("SELECT * FROM jobs WHERE event_id LIKE 'task-private-reply:Q-20261024-002:%'").get()
  assert.equal(resumed.user_id,'quality');assert.match(resumed.prompt,/周五到货/)
  assert.equal(work.get('T-20261020-001').state,'ready');assert.deepEqual(work.openQuestions(),[])
})

open('the overview flags overdue work, long waits and missing terms, and orders the urgent first',store=>{
  const work=new TaskWork(store,60000,{goalRules:true,maxRounds:20}),coo=new CooReview(store,work,{maxRounds:20})
  const now=at('2026-10-27T10:00:00')
  work.sync([task(1,{due_date:'2026-10-20'}),task(2),task(3,{status:'proposed'}),task(4,{priority:1})],people,at('2026-10-21T10:00:00'))
  const job=store.accept('boss','feishu','ask-2','问',1000)
  work.checkpoint({task_no:'T-20261020-002',state:'waiting',next_step:'等采购回复',waiting_member_ids:['buyer']},people[0],job,people,at('2026-10-21T10:00:00'))
  store.db.prepare('INSERT INTO task_evidence VALUES(?,?,?)').run('private-question:Q-20261023-001','T-20261020-002',
    JSON.stringify({kind:'private-question',member_id:'buyer',thread_no:'Q-20261023-001',text:'交期？'}))
  const view=coo.overview({now,people,since:at('2026-10-27T09:00:00')})
  const byNo=Object.fromEntries(view.tasks.map(t=>[t.task_no,t]))
  assert.ok(byNo['T-20261020-001'].flags.includes('overdue'))
  assert.equal(byNo['T-20261020-002'].waiting_workdays,2);assert.ok(byNo['T-20261020-002'].flags.includes('waiting_2_workdays'))
  assert.deepEqual(byNo['T-20261020-002'].open_questions,[{to:'采购',thread_no:'Q-20261023-001'}])
  assert.ok(byNo['T-20261020-002'].flags.includes('no_done_criteria'))
  assert.ok(byNo['T-20261020-002'].flags.includes('scope_unassigned'))
  assert.equal(byNo['T-20261020-002'].scope_kind,'unassigned')
  assert.equal(view.proposed_tasks[0].scope_kind,'unassigned')
  assert.equal(view.tasks[0].task_no,'T-20261020-004','urgent first');assert.equal(view.tasks[1].task_no,'T-20261020-001')
  assert.deepEqual(view.proposed_tasks.map(t=>t.task_no),['T-20261020-003'])
  const later=coo.overview({now:at('2026-10-29T10:00:00'),people})
  assert.ok(later.tasks.find(t=>t.task_no==='T-20261020-002').flags.includes('waiting_4_workdays'))
  assert.equal(later.changes,null,'the first review has no previous run to compare with')
})

open('review retains reported work and its source separately from overdue dates and scheduler updates',store=>{
  const work=new TaskWork(store,60000),coo=new CooReview(store,work)
  const progress={at:'2026-10-23T10:00:00+08:00',text:'已催供应商，等待分批发货计划',by:'采购',waiting_on:'分批发货计划',
    source:{channel:'feishu',message_id:'om_report'}}
  work.sync([task(1,{due_date:'2026-10-20',progress}),task(2),task(3,{status:'proposed',progress})],people,at('2026-10-26T10:00:00'))
  work.dispatch('T-20261020-001',{next_step:'核对供应商交期'},at('2026-10-27T09:00:00'))
  const view=coo.overview({now:at('2026-10-27T10:00:00'),people})
  const row=view.tasks.find(t=>t.task_no==='T-20261020-001')
  assert.deepEqual(row.reported_progress,progress)
  assert.equal(row.days_since_report,2,'scheduling does not reset the date of the human report')
  assert.ok(row.flags.includes('overdue'),'activity does not erase the original deadline')
  assert.equal(view.tasks.find(t=>t.task_no==='T-20261020-002').reported_progress,null)
  assert.equal(view.tasks.find(t=>t.task_no==='T-20261020-002').days_since_report,null)
  assert.deepEqual(view.proposed_tasks[0].reported_progress,progress)
  assert.equal(work.get('T-20261020-003').snapshot.status,'proposed','the read does not accept a suggestion')
  assert.match(coo.fallbackDigest(view,{id:'review-fallback'}),/已登记进展：已催供应商，等待分批发货计划；等待：分批发货计划/)
})

open('done-criteria confirmations wait for the morning batch: one entry per task, closed tasks dropped, asked once',store=>{
  const work=new TaskWork(store,60000),coo=new CooReview(store,work)
  work.sync([task(1),task(2),task(3)],people,1000)
  const job={id:'review-1'}
  work.dispatch('T-20261020-001',{next_step:'下单',done_criteria:'采购单已下'},2000)
  coo.record(job,'criteria_confirm',{task_no:'T-20261020-001',member_id:'boss',summary:'待确认'},2000)
  work.dispatch('T-20261020-001',{next_step:'下单',done_criteria:'采购单已下且供应商回了交期'},3000)
  coo.record(job,'criteria_confirm',{task_no:'T-20261020-001',member_id:'boss',summary:'待确认'},3000)
  work.dispatch('T-20261020-002',{next_step:'验证',done_criteria:'验证报告上传'},3000)
  coo.record(job,'criteria_confirm',{task_no:'T-20261020-002',member_id:'quality',summary:'待确认'},3000)
  work.dispatch('T-20261020-003',{next_step:'关单',done_criteria:'ERP 已关'},3000)
  coo.record(job,'criteria_confirm',{task_no:'T-20261020-003',member_id:'quality',summary:'待确认'},3000)
  work.sync([task(1),task(2),task(3,{status:'done'})],people,4000)
  const {byMember,stale}=coo.pendingConfirmations()
  assert.deepEqual(byMember.get('boss').map(i=>[i.task_no,i.criteria,i.ids.length]),[['T-20261020-001','采购单已下且供应商回了交期',2]],
    'two confirmations of one task become one entry with its latest criteria')
  assert.deepEqual(byMember.get('quality').map(i=>i.task_no),['T-20261020-002'])
  assert.equal(stale.length,1,'a task closed meanwhile is not asked about')
  assert.equal(confirmationText(byMember.get('boss')),
    '【请确认完成标准（1 条）】\n1. T-20261020-001「任务1」：采购单已下且供应商回了交期\n做到这样就算完成。哪条不对直接回复我怎么改；不回复就按这个标准办。')
  coo.markBatched([...byMember.get('boss').flatMap(i=>i.ids),...stale],5000)
  assert.deepEqual([...coo.pendingConfirmations().byMember.keys()],['quality'])
})

open('confirmations sent one by one before batching are not asked again',store=>{
  store.db.exec(`CREATE TABLE coo_decisions(id INTEGER PRIMARY KEY,job_id TEXT,kind TEXT NOT NULL,task_no TEXT,member_id TEXT,topic TEXT,
    summary TEXT NOT NULL,reason TEXT,detail TEXT,by_id TEXT NOT NULL,created_at INTEGER NOT NULL);
    INSERT INTO coo_decisions(kind,task_no,member_id,summary,by_id,created_at) VALUES('criteria_confirm','T-20261020-001','boss','请确认','coo',1000)`)
  const work=new TaskWork(store,60000),coo=new CooReview(store,work)
  work.sync([task(1)],people,1000)
  work.dispatch('T-20261020-001',{next_step:'下单',done_criteria:'采购单已下'},2000)
  assert.equal(store.db.prepare('SELECT batched_at FROM coo_decisions').get().batched_at,1000)
  assert.equal(coo.pendingConfirmations().byMember.size,0)
})

open('objective matter work never asks for a separate confirmation of saved completion criteria',store=>{
  const work=new TaskWork(store,1000),legacy=new CooReview(store,work)
  work.sync([task(1)],people,1000)
  work.dispatch(task(1).task_no,{next_step:'读取原业务结果',done_criteria:'原工位标准已发布'},2000)
  legacy.record({id:'old-review'},'criteria_confirm',{task_no:task(1).task_no,member_id:'quality',summary:'旧待确认'},2000)
  assert.equal(legacy.pendingConfirmations().byMember.size,1)
  const managed=new CooReview(store,work,{matterWork:true})
  assert.equal(managed.pendingConfirmations().byMember.size,0)
  assert.equal(store.db.prepare("SELECT count(*) n FROM coo_decisions WHERE kind='criteria_confirm'").get().n,1)
  assert.equal(store.pendingDeliveries().length,0)
  const description=meetingDescription({purpose:'核对记录',decisions:[],agenda:[]},id=>id)
  assert.match(description,/核对已有结论/)
  assert.doesNotMatch(description,/会私聊确认/)
})

open('hourly closure audits rotate all open tasks without restarting work or asking for another report',store=>{
  const work=new TaskWork(store,1000),rows=Array.from({length:7},(_,i)=>task(i+1))
  work.sync([...rows,task(8,{status:'done'}),task(9,{status:'proposed'})],people,1000)
  store.db.prepare('UPDATE erp_task_work SET rounds=20').run()
  const coo=new CooReview(store,work,{matterWork:true,maxRounds:20,closureReviewBatch:3})
  const initial=coo.overview({now:3600000,people})
  assert.equal(initial.closure_review.selected.length,3)
  assert.equal(initial.closure_review.selected[0].round_limit,true)
  assert.deepEqual(initial.write_receipts.pending,[])
  assert.deepEqual(coo.closureReview(3600001).selected,initial.closure_review.selected)
  const restarted=new CooReview(store,work,{matterWork:true,maxRounds:20,closureReviewBatch:3})
  const found=new Set([...initial.closure_review.selected,...restarted.closureReview(7200000).selected,
    ...restarted.closureReview(10800000).selected].map(r=>r.task_no))
  assert.deepEqual([...found].sort(),rows.map(r=>r.task_no))
  assert.equal(work.get(rows[0].task_no).rounds,20)
  assert.equal(store.pendingDeliveries().length,0)
  assert.throws(()=>new CooReview(store,work,{closureReviewBatch:0}),/batch/)
})

open('future checkpoints silence scheduled contact and completed work exposes no pending approval',store=>{
  const now=at('2026-11-18T09:00:00'),next=at('2027-02-18T09:00:00')
  const work=new TaskWork(store,60000),coo=new CooReview(store,work),row=task(1)
  work.sync([row],people,now)
  const job=store.accept('boss','feishu','long-approval','等客户验证',now,null,{task_no:row.task_no})
  work.checkpoint({task_no:row.task_no,state:'waiting',next_step:'到点核验',waiting_on:'客户承认',
    waiting_member_ids:['quality'],next_followup_at:new Date(next).toISOString()},people[0],job,people,now)
  const before=work.get(row.task_no)
  assert.throws(()=>work.dispatch(row.task_no,{next_step:'重复催办'},now+1),/未来复核节点/)
  work.sync([{...row,owner_reminder_after:new Date(next+1000).toISOString()}],people,now+1)
  assert.equal(work.get(row.task_no).version,before.version)
  assert.equal(work.get(row.task_no).next_run,next)
  assert.throws(()=>coo.nudgeCheck('buyer',row.task_no,next-1),/下次跟进/)
  assert.throws(()=>coo.nudgeCheck('quality',row.task_no,next),/下次跟进/)
  coo.nudgeCheck('quality',row.task_no,next+1000)
  work.sync([{...row,status:'done'}],people,next+2000)
  assert.equal(work.get(row.task_no).waiting_on,'')
  assert.deepEqual(work.get(row.task_no).waiting_members,[])
  assert.equal(work.get(row.task_no).next_step,'')
  assert.throws(()=>coo.nudgeCheck('quality',row.task_no,next+2000),/结束/)
})

open('nudges stop at two per matter per person per China day, and meetings respect issue and person limits',store=>{
  const work=new TaskWork(store,60000),coo=new CooReview(store,work)
  const job={id:'review-1'},now=at('2026-10-26T10:00:00')
  coo.nudgeCheck('buyer','T-20261020-001',now)
  coo.record(job,'notify',{member_id:'buyer',topic:'T-20261020-001',summary:'催'},now)
  coo.record(job,'ask',{member_id:'buyer',topic:'T-20261020-001',summary:'问'},now)
  assert.throws(()=>coo.nudgeCheck('buyer','T-20261020-001',now),/2 次/)
  coo.nudgeCheck('buyer','T-20261020-002',now)
  coo.nudgeCheck('quality','T-20261020-001',now)
  coo.nudgeCheck('buyer','T-20261020-001',at('2026-10-27T00:30:00'))
  const issue=coo.issueKey(['T-20261020-001'],'交期')
  coo.saveMeeting({id:'M-1',job_id:job.id,issue_key:issue,topic:'交期',purpose:'定交期',task_nos:['T-20261020-001'],attendees:['buyer','quality'],
    start_at:at('2026-10-26T14:00:00'),end_at:at('2026-10-26T14:30:00'),created_at:now})
  assert.throws(()=>coo.meetingCheck(['boss','quality'],issue,now),/3 天内/)
  const blocked=coo.meetingCheck(['boss','quality'],coo.issueKey([],'别的事'),now)
  assert.ok(blocked.has(Math.floor((at('2026-10-26T14:00:00')+8*3600000)/86400000)),'quality already has a COO meeting that day')
  coo.saveMeeting({id:'M-booked',job_id:'ask-1',issue_key:'booked:M-booked',topic:'同事约的会',purpose:'',task_nos:[],attendees:['boss'],
    start_at:at('2026-10-27T10:00:00'),end_at:at('2026-10-27T11:00:00'),created_at:now})
  assert.ok(!coo.meetingCheck(['boss'],coo.issueKey([],'又一件事'),now).has(Math.floor((at('2026-10-27T10:00:00')+8*3600000)/86400000)),
    'a meeting a colleague asked SOAI to book does not use up the COO\'s one-a-day limit')
  assert.deepEqual(coo.upcomingMeetings(now).map(m=>m.id),['M-1','M-booked'])
  coo.cancelMeeting('M-1','已解决')
  coo.meetingCheck(['boss','quality'],issue,now)
  const view=coo.overview({now:at('2026-10-26T15:00:00'),people})
  assert.deepEqual(view.meetings.map(m=>m.meeting_id),['M-booked'],
    'cancelled meetings leave the overview; meetings colleagues booked stay visible to the COO')
})

open('observe mode records one would-have-done row per action, matter and person a day and reports each once',store=>{
  const work=new TaskWork(store,60000),coo=new CooReview(store,work)
  const job={id:'review-observe'},now=at('2026-10-26T10:00:00'),read=new Set(['list_tasks'])
  for (const [name,args] of [['list_tasks',{}],['get_coo_overview',{}],['coo_record_decision',{}],['send_digest',{}],['coo_escalate',{to:'boss'}]]) {
    assert.equal(observeLive(name,args,read),true,name+' still runs')
  }
  for (const [name,args] of [['coo_notify',{}],['coo_dispatch',{}],['coo_escalate',{to:'owner'}],['schedule_meeting',{}],
    ['communicate_feishu',{}],['verify_matter',{}],['erp_post',{}],['a_tool_added_later',{}]]) {
    assert.equal(observeLive(name,args,read),false,name+' is only recorded')
  }
  const ask={member_id:'buyer',task_no:'T-20261020-001',text:'交期哪天能定？',expect_reply:true,reason:'等了两个工作日'}
  assert.equal(coo.observe(job,'coo_notify',ask,'采购',now).repeated,false)
  assert.equal(coo.observe({id:'review-next-hour'},'coo_notify',{...ask,text:'换个说法再问交期'},'采购',now+3600000).repeated,true,'reworded an hour later')
  assert.equal(coo.observe(job,'coo_notify',{...ask,member_id:'quality'},'品质',now).repeated,false,'another person')
  assert.equal(coo.observe(job,'coo_dispatch',{task_no:'T-20261020-001',next_step:'今天确认交期',reason:'逾期'},null,now).repeated,false,'another action')
  assert.equal(coo.observe(job,'coo_notify',ask,'采购',at('2026-10-27T09:00:00')).repeated,false,'a new China day')
  coo.nudgeCheck('buyer','T-20261020-001',now)
  assert.equal(store.db.prepare(`SELECT count(*) n FROM coo_decisions WHERE kind IN ('notify','ask','escalate_owner')`).get().n,0,
    'an observed nudge is not a nudge')
  const rows=coo.observedUnreported()
  assert.equal(rows.length,4)
  assert.equal(rows[0].summary,'coo_notify T-20261020-001 → 采购：交期哪天能定？')
  const text=observedText(rows)
  assert.match(text,/【观察模式 · 以下都没有执行】/);assert.match(text,/coo_dispatch T-20261020-001：今天确认交期（理由：逾期）/)
  assert.equal(observedText([]),'')
  coo.markBatched(rows.map(row=>row.id))
  assert.equal(coo.observedUnreported().length,0)
  assert.doesNotMatch(coo.fallbackDigest({tasks:[],proposed_total:0,items:[]},job),/本次统筹做了/,'observed rows are not listed as done')
})

open('a matter stops going to the same person after three nudges in a week, and to the boss after one escalation',store=>{
  const work=new TaskWork(store,60000),coo=new CooReview(store,work)
  const job={id:'review-week'},day=n=>at('2026-10-26T10:00:00')+n*86400000
  for (const n of [0,1,2]) {
    coo.nudgeCheck('buyer','T-20261020-001',day(n))
    coo.record(job,'ask',{member_id:'buyer',topic:'T-20261020-001',summary:'ask'},day(n))
  }
  assert.throws(()=>coo.nudgeCheck('buyer','T-20261020-001',day(3)),/不再催这个人/)
  coo.nudgeCheck('quality','T-20261020-001',day(3))
  coo.nudgeCheck('buyer','T-20261020-002',day(3))
  coo.nudgeCheck('buyer','T-20261020-001',day(8)+1000)
  assert.equal(coo.bossEscalatedAt('T-20261020-001',day(3)),null)
  assert.equal(coo.bossEscalatedAt(null,day(3)),null)
  coo.record(job,'escalate_boss',{task_no:'T-20261020-001',summary:'stuck'},day(3))
  assert.ok(coo.bossEscalatedAt('T-20261020-001',day(5)))
  assert.equal(coo.bossEscalatedAt('T-20261020-002',day(5)),null)
  assert.equal(coo.bossEscalatedAt('T-20261020-001',day(11)),null)
})
