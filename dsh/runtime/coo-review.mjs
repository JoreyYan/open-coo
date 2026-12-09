/** COO review: the hourly overview, decisions, meetings and the limits code enforces. The model decides; code keeps the rules. */
import { createHash } from 'node:crypto'
import {receiptDiagnostics} from './effect-reconcile.mjs'

const china=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'})
const HOUR=3600000,DAY=24*HOUR,CHINA=8*HOUR
export const chinaStamp=ms=>china.format(new Date(ms))
export const chinaDay=ms=>Math.floor((ms+CHINA)/DAY)
// A China day index times DAY is UTC midnight of the same calendar date, so getUTCDay is that date's weekday.
const weekday=day=>{const d=new Date(day*DAY).getUTCDay();return d>=1 && d<=5}
const clip=(text,size)=>{const value=String(text??'');return value.length>size?value.slice(0,size)+'…':value}
const NUDGES=['notify','ask','escalate_owner']

// Bother people less: one nudge a day and three in a rolling week per matter per person, then it goes to whoever
// assigned the work; the boss hears about one matter at most once a week until they answer.
export const LIMITS={nudgesPerDay:1,nudgesPerWeek:3,bossEscalationDays:7,meetingsPerPersonPerDay:1,meetingIssueDays:3,meetingMaxMinutes:30,
  meetingNoticeMs:2*HOUR,workStart:9,workEnd:18,searchDays:7,stuckRounds:3,reAskWorkdays:2,digestWorkdays:4}

/** Observe mode (SOAI_COO_REVIEW=observe): the review still reads, judges, records its own decisions and reports to
 * the boss; every other tool call is recorded as "would have done" and not executed. Unknown tools are not executed. */
const OBSERVE_LIVE=new Set(['get_coo_overview','coo_record_decision','send_digest','get_chat_members','soai_item_list','soai_item_get',
  'list_available_groups','list_mail_work','list_calendar_events','read_document_section','run_python','delegate_subagents',
  'list_saved_tools','run_saved_tool','report_capability_gap','list_capability_gaps',
  'list_live_watchers','inspect_erp_code','list_erp_upgrades',
  'infra_mcp_status','github_mcp','railway_mcp','supabase_mcp','vercel_mcp','call_cloud_mcp_tool'])
export const observeLive=(name,args,readTools)=>readTools.has(name) || OBSERVE_LIVE.has(name) || (name==='coo_escalate' && args?.to==='boss')
export const OBSERVE_NOTE='观察模式：这一步已记录为“本来会这么办”，没有执行，也没有任何人收到消息。继续盘点其他事项；不要换别的工具重做同一动作，简报里不能写成已办。'
export const OBSERVE_BRIEF='- 观察模式已开启：照常判断并调用你认为该用的工具；派工、催办、升级负责人、约会、发消息/邮件、写ERP和事项核验都只记录、不执行。recent_decisions 里 kind=observed 是今天已记录过的，同一件事不用再提。只读查询、coo_record_decision、升级老板和 send_digest 照常生效。\n'
export const observedText=rows=>rows.length?'\n\n【观察模式 · 以下都没有执行】统筹本来会做：\n'
  +rows.map(row=>'- '+row.summary+(row.reason?'（理由：'+clip(row.reason,120)+'）':'')).join('\n')
  +'\n哪条不该做或做得不对，直接回复这条说明。':''

/** Weekdays after `from`'s China date up to and including `to`'s. Public holidays are not modelled. */
export function workdaysBetween(from,to) {
  let count=0
  for (let day=chinaDay(from)+1;day<=chinaDay(to);day++) if (weekday(day)) count++
  return count
}

/** Inquiry numbers carry their China date (Q-YYYYMMDD-NNN); that date is when the question was asked. */
export function threadDate(threadNo) {
  const match=/^Q-(\d{4})(\d{2})(\d{2})-/.exec(String(threadNo??''))
  return match?Date.parse(`${match[1]}-${match[2]}-${match[3]}T09:00:00+08:00`):null
}

/** Earliest half-hour weekday slot in 09:00-18:00 China time, at least two hours ahead, free for every attendee. */
export function chooseSlot(busy,{now,durationMin,notBefore=now,blockedDays=new Set()}) {
  if (!Number.isInteger(durationMin) || durationMin<1 || durationMin>LIMITS.meetingMaxMinutes) throw new Error('会议时长最多 '+LIMITS.meetingMaxMinutes+' 分钟')
  const step=30*60000,length=durationMin*60000,from=Math.max(now+LIMITS.meetingNoticeMs,notBefore)
  for (let at=Math.ceil(from/step)*step;at<from+LIMITS.searchDays*DAY;at+=step) {
    const day=chinaDay(at),minute=((at+CHINA)%DAY)/60000
    if (!weekday(day) || blockedDays.has(day)) continue
    if (minute<LIMITS.workStart*60 || minute+durationMin>LIMITS.workEnd*60) continue
    if (busy.some(([start,end])=>start<at+length && end>at)) continue
    return {start:at,end:at+length}
  }
  return null
}

export function meetingDescription({purpose,decisions,agenda,task_nos=[],materials='',prep=[]},name) {
  return ['目的：'+purpose,'需要定下来的事：',...decisions.map((d,i)=>`${i+1}. ${d}`),'议程：',...agenda.map((a,i)=>`${i+1}. ${a}`),
    ...(task_nos.length?['相关任务：'+task_nos.join('、')]:[]),...(materials?['资料：'+materials]:[]),
    ...(prep.length?['会前准备：',...prep.map(p=>`- ${name(p.member_id)}：${p.text}`)]:[]),
    '（由 SOAI 统筹约；会后 SOAI 核对已有结论并写回原任务，仅对缺失信息再询问。）'].join('\n')
}

/** One message asking a colleague to confirm every pending done-criteria at once. */
export function confirmationText(items) {
  return [`【请确认完成标准（${items.length} 条）】`,
    ...items.map((item,i)=>`${i+1}. ${item.task_no}${item.title?'「'+item.title+'」':''}：${item.criteria}`),
    '做到这样就算完成。哪条不对直接回复我怎么改；不回复就按这个标准办。'].join('\n')
}

export function digestRecipient(people,configured) {
  const active=people.filter(p=>p.active)
  const named=active.filter(p=>[p.name,p.id,p.email].includes(configured))
  return named.length===1?named[0]:active.find(p=>p.roles.includes('admin'))??null
}

function normalizeTaskStem(title) {
  return String(title??'')
    .toLowerCase()
    .replace(/\d{2,4}[-/年.]\d{1,2}(?:[-/月.]\d{1,2}日?)?/g,'')
    .replace(/\d{1,2}月\d{1,2}日/g,'')
    .replace(/[\s\p{P}\p{S}]+/gu,'')
}

function bigrams(s) {
  const set=new Set()
  for (let i=0;i<s.length-1;i++) set.add(s.slice(i,i+2))
  return set
}

/** Detect potential duplicate open tasks under the same owner so COO merges them instead of triple-nudging. */
export function findDuplicateTaskClusters(tasks) {
  const byOwner=new Map()
  for (const t of tasks) {
    const key=t.owner_id||t.owner||''
    if (!key) continue
    const stem=normalizeTaskStem(t.title)
    if (stem.length<6) continue
    if (!byOwner.has(key)) byOwner.set(key,[])
    byOwner.get(key).push({task:t,stem,grams:bigrams(stem)})
  }
  const clusters=[]
  for (const [ownerKey,entries] of byOwner) {
    if (entries.length<2) continue
    const visited=new Set()
    for (let i=0;i<entries.length;i++) {
      if (visited.has(i)) continue
      const group=[entries[i]]
      for (let j=i+1;j<entries.length;j++) {
        if (visited.has(j)) continue
        const a=entries[i],b=entries[j]
        if (a.task.product_code && b.task.product_code && a.task.product_code!==b.task.product_code) continue
        const contains=a.stem.includes(b.stem) || b.stem.includes(a.stem)
        let inter=0
        for (const g of a.grams) if (b.grams.has(g)) inter++
        const dice=(a.grams.size+b.grams.size)>0?(2*inter)/(a.grams.size+b.grams.size):0
        if (contains || dice>=0.68) {
          visited.add(j)
          group.push(b)
        }
      }
      if (group.length>=2) {
        visited.add(i)
        const sorted=[...group.map(g=>g.task)].sort((x,y)=>y.task_no.localeCompare(x.task_no))
        clusters.push({
          owner:sorted[0].owner??ownerKey,
          owner_id:sorted[0].owner_id??null,
          keep_candidate:sorted[0].task_no,
          tasks:sorted.map(t=>({task_no:t.task_no,title:t.title,due_date:t.due_date,has_progress:Boolean(t.reported_progress)})),
        })
      }
    }
  }
  return clusters
}

export class CooReview {
  constructor(store,taskWork,{maxRounds=null,mailLedger=null,matterWork=false,closureReviewBatch=3}={}) {
    this.store=store;this.db=store.db;this.taskWork=taskWork;this.maxRounds=maxRounds;this.mailLedger=mailLedger;this.matterWork=matterWork
    if (!Number.isSafeInteger(closureReviewBatch) || closureReviewBatch<1 || closureReviewBatch>20) throw new Error('Invalid closure review batch')
    this.closureReviewBatch=closureReviewBatch
    this.db.exec(`CREATE TABLE IF NOT EXISTS coo_decisions(id INTEGER PRIMARY KEY,job_id TEXT,kind TEXT NOT NULL,
        task_no TEXT,member_id TEXT,topic TEXT,summary TEXT NOT NULL,reason TEXT,detail TEXT,by_id TEXT NOT NULL,created_at INTEGER NOT NULL);
      CREATE INDEX IF NOT EXISTS coo_decisions_at ON coo_decisions(created_at);
      CREATE TABLE IF NOT EXISTS coo_meetings(id TEXT PRIMARY KEY,job_id TEXT NOT NULL,issue_key TEXT NOT NULL,topic TEXT NOT NULL,
        purpose TEXT NOT NULL,task_nos TEXT NOT NULL,attendees TEXT NOT NULL,start_at INTEGER NOT NULL,end_at INTEGER NOT NULL,
        calendar_id TEXT,event_id TEXT,link TEXT,state TEXT NOT NULL,created_at INTEGER NOT NULL,followed_up_at INTEGER,cancel_reason TEXT);`)
    // Done-criteria confirmations wait for the next morning's digest; batched_at marks the ones already asked.
    // Rows written before this column existed were each sent as their own message at the time, so they count as asked.
    if (!this.db.prepare('PRAGMA table_info(coo_decisions)').all().some(c=>c.name==='batched_at')) {
      this.db.exec(`ALTER TABLE coo_decisions ADD COLUMN batched_at INTEGER;
        UPDATE coo_decisions SET batched_at=created_at WHERE kind='criteria_confirm'`)
    }
  }

  /** Done criteria still waiting for confirmation, one entry per task (its latest criteria), grouped by who confirms. */
  pendingConfirmations() {
    if (this.matterWork) return {byMember:new Map(),stale:[]}
    const byMember=new Map(),stale=[]
    for (const row of this.db.prepare(`SELECT id,task_no,member_id FROM coo_decisions
      WHERE kind='criteria_confirm' AND batched_at IS NULL ORDER BY id`).all()) {
      const work=row.task_no?this.taskWork.get(row.task_no):null
      if (!work || work.snapshot.status!=='open' || !work.done_criteria || !row.member_id) {stale.push(row.id);continue}
      const items=byMember.get(row.member_id)??new Map()
      const item=items.get(row.task_no)??{task_no:row.task_no,title:work.snapshot.title??'',criteria:work.done_criteria,ids:[]}
      item.ids.push(row.id)
      items.set(row.task_no,item)
      byMember.set(row.member_id,items)
    }
    return {byMember:new Map([...byMember].map(([member,items])=>[member,[...items.values()]])),stale}
  }
  markBatched(ids,now=Date.now()) {
    for (const id of ids) this.db.prepare('UPDATE coo_decisions SET batched_at=? WHERE id=? AND batched_at IS NULL').run(now,id)
  }

  record(job,kind,{task_no=null,member_id=null,topic=null,summary,reason=null,detail=null,by='coo'},now=Date.now()) {
    const id=this.db.prepare(`INSERT INTO coo_decisions(job_id,kind,task_no,member_id,topic,summary,reason,detail,by_id,created_at)
      VALUES(?,?,?,?,?,?,?,?,?,?)`).run(job?.id??null,kind,task_no,member_id,topic,clip(summary,2000),reason?clip(reason,1000):null,
      detail===null?null:JSON.stringify(detail),by,now).lastInsertRowid
    return Number(id)
  }
  decisionsFor(jobId) {return this.db.prepare('SELECT * FROM coo_decisions WHERE job_id=? ORDER BY id').all(jobId)}

  /** Observe mode: record what the review would have done instead of doing it.
   * The same action on the same matter and person is recorded once a China day, however it is reworded each hour. */
  observe(job,tool,args,toName=null,now=Date.now()) {
    const matter=args.task_no??args.event_id??args.meeting_id??args.topic
      ??createHash('sha256').update(JSON.stringify(args)).digest('hex').slice(0,16)
    const person=args.member_id??args.recipient_id??args.chat_id??args.to??''
    const topic=['observe',tool,matter,person].join('|')
    const seen=this.db.prepare(`SELECT id FROM coo_decisions WHERE kind='observed' AND topic=? AND created_at>=?`)
      .get(topic,chinaDay(now)*DAY-CHINA)
    if (seen) return {id:seen.id,repeated:true}
    const body=args.text??args.next_step??args.directive??args.summary??args.purpose??args.reason??JSON.stringify(args)
    const taskNo=/^T-\d{8}-\d+$/.test(args.task_no??'')?args.task_no:null
    return {repeated:false,id:this.record(job,'observed',{task_no:taskNo,member_id:args.member_id??null,topic,
      summary:tool+(taskNo?' '+taskNo:'')+(toName?' → '+toName:'')+'：'+clip(body,300),reason:args.reason??null,detail:{tool,args}},now)}
  }
  /** Observed actions the boss has not been shown yet; markBatched marks them shown. */
  observedUnreported() {
    return this.db.prepare(`SELECT id,summary,reason FROM coo_decisions WHERE kind='observed' AND batched_at IS NULL ORDER BY id LIMIT 30`).all()
  }

  /** "One matter, one person, at most two nudges a China day": a matter is a task number or a short topic. */
  nudgeCheck(memberId,topic,now=Date.now()) {
    const work=this.taskWork.get(topic)
    if (work) {
      if (['done','dropped','missing'].includes(work.snapshot.status)) throw new Error('原事项已结束或未生效，不再催办')
      const next=Math.max(work.state==='waiting'?work.next_run??0:0,
        memberId===work.owner_id?Date.parse(work.snapshot.owner_reminder_after)||0:0)
      if (next>now) throw new Error('事项已登记下次跟进时间 '+chinaStamp(next)+'，届时先核对证据')
    }
    const used=this.db.prepare(`SELECT count(*) n FROM coo_decisions WHERE kind IN (${NUDGES.map(()=>'?').join(',')})
      AND member_id=? AND topic=? AND created_at>=?`).get(...NUDGES,memberId,topic,(chinaDay(now)*DAY)-CHINA).n
    if (used>=LIMITS.nudgesPerDay) throw new Error(`今天已就「${topic}」催过这位同事 ${used} 次，达到每天 ${LIMITS.nudgesPerDay} 次上限；改为写进简报、升级或约会`)
    const week=this.db.prepare(`SELECT count(*) n FROM coo_decisions WHERE kind IN (${NUDGES.map(()=>'?').join(',')})
      AND member_id=? AND topic=? AND created_at>=?`).get(...NUDGES,memberId,topic,now-7*DAY).n
    if (week>=LIMITS.nudgesPerWeek) throw new Error(`近 7 天已就「${topic}」找过这位同事 ${week} 次，不再催这个人；先自己查业务记录核实，核实不了就用 coo_escalate to=boss 交给交办人定`)
  }
  /** The boss already has this matter in a recent digest: do not put it in front of them again until they answer. */
  bossEscalatedAt(taskNo,now=Date.now()) {
    if (!taskNo) return null
    return this.db.prepare(`SELECT max(created_at) at FROM coo_decisions WHERE kind='escalate_boss' AND task_no=? AND created_at>=?`)
      .get(taskNo,now-LIMITS.bossEscalationDays*DAY).at??null
  }

  meeting(id) {
    const row=this.db.prepare('SELECT * FROM coo_meetings WHERE id=?').get(id)
    return row?{...row,task_nos:JSON.parse(row.task_nos),attendees:JSON.parse(row.attendees)}:null
  }
  issueKey(taskNos,topic) {
    return taskNos.length?[...taskNos].sort().join(','):'topic:'+createHash('sha256').update(topic.trim()).digest('hex').slice(0,16)
  }
  /** Meetings: one COO meeting per person per day, one per matter every three days. Returns the days each attendee is taken. */
  meetingCheck(attendees,issueKey,now=Date.now()) {
    const recent=this.db.prepare(`SELECT topic,start_at FROM coo_meetings WHERE issue_key=? AND state!='cancelled' AND start_at>=?`)
      .get(issueKey,now-LIMITS.meetingIssueDays*DAY)
    if (recent) throw new Error(`这件事 ${chinaStamp(recent.start_at)} 已约过会（${recent.topic}），${LIMITS.meetingIssueDays} 天内不再约；改为私聊推进或升级`)
    const blocked=new Set()
    // Meetings people asked SOAI to book ('booked:') are theirs, not the COO's, and do not use up the COO's daily limit.
    for (const row of this.db.prepare(`SELECT attendees,start_at FROM coo_meetings WHERE state!='cancelled' AND end_at>=?
      AND issue_key NOT LIKE 'booked:%'`).all(now-DAY)) {
      if (JSON.parse(row.attendees).some(id=>attendees.includes(id))) blocked.add(chinaDay(row.start_at))
    }
    return blocked
  }
  saveMeeting(row) {
    this.db.prepare(`INSERT INTO coo_meetings(id,job_id,issue_key,topic,purpose,task_nos,attendees,start_at,end_at,calendar_id,event_id,link,state,created_at)
      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'scheduled',?)`).run(row.id,row.job_id,row.issue_key,row.topic,row.purpose,JSON.stringify(row.task_nos),
      JSON.stringify(row.attendees),row.start_at,row.end_at,row.calendar_id??null,row.event_id??null,row.link??null,row.created_at)
    return this.meeting(row.id)
  }
  cancelMeeting(id,reason) {
    this.db.prepare(`UPDATE coo_meetings SET state='cancelled',cancel_reason=? WHERE id=?`).run(reason,id)
    return this.meeting(id)
  }
  followedUp(id,now=Date.now()) {this.db.prepare('UPDATE coo_meetings SET followed_up_at=COALESCE(followed_up_at,?) WHERE id=?').run(now,id)}
  upcomingMeetings(now=Date.now()) {
    return this.db.prepare(`SELECT id FROM coo_meetings WHERE state='scheduled' AND end_at>? ORDER BY start_at LIMIT 50`).all(now)
      .map(r=>this.meeting(r.id))
  }

  /** Rotate original open tasks through a bounded hourly audit; selection is not business progress. */
  closureReview(now) {
    const eligible=this.taskWork.all().filter(work=>work.snapshot.status==='open' && !this.taskWork.busy(work.task_no))
    const previous=JSON.parse(this.store.state('coo:closure-review')??'{"requested":{}}')
    const slot=Math.floor(now/HOUR)
    let selected=previous.slot===slot?previous.selected:eligible.sort((a,b)=>(previous.requested[a.task_no]??0)-(previous.requested[b.task_no]??0)
      || a.task_no.localeCompare(b.task_no)).slice(0,this.closureReviewBatch).map(work=>work.task_no)
    selected=selected.filter(no=>eligible.some(work=>work.task_no===no))
    if (previous.slot!==slot) {
      const requested=Object.fromEntries(eligible.map(work=>[work.task_no,previous.requested[work.task_no]??0]))
      for (const no of selected) requested[no]=now
      this.store.state('coo:closure-review',JSON.stringify({slot,selected,requested}))
    }
    return {batch_size:this.closureReviewBatch,open_count:eligible.length,selected:selected.map(no=>{
      const work=eligible.find(row=>row.task_no===no)
      return {task_no:no,title:work.snapshot.title,verification:work.snapshot.matter_summary?.verification,
        round_limit:this.maxRounds!==null && work.rounds>=this.maxRounds}
    })}
  }

  /** One compact, code-built picture of the company's open work; the model reads it instead of paging through tools. */
  overview({now=Date.now(),kind='delta',people=[],since=null,evidenceAfter=0}={}) {
    const name=id=>people.find(p=>p.id===id)?.name??id
    const questions=this.taskWork.openQuestions()
    const dayStart=chinaDay(now)*DAY-CHINA
    const nudged=new Map(this.db.prepare(`SELECT topic,count(*) n FROM coo_decisions WHERE kind IN (${NUDGES.map(()=>'?').join(',')})
      AND created_at>=? GROUP BY topic`).all(...NUDGES,dayStart).map(r=>[r.topic,r.n]))
    const tasks=[],proposed=[]
    const scopeOf=s=>{
      const first=String(s.detail??'').split('\n',1)[0].trim()
      if (first==='事项归属：系统') return {scope_kind:'system',product_code:'',customer_code:''}
      if (first.startsWith('归属新品项目：')) return {scope_kind:'new_product',product_code:'',customer_code:first.slice('归属新品项目：'.length).trim()}
      if (first.startsWith('归属产品料号：')) {
        const [codesPart,custPart='']=first.slice('归属产品料号：'.length).split('｜客户料号：')
        return {scope_kind:'product',product_code:codesPart.trim(),customer_code:custPart.trim()}
      }
      return {scope_kind:s.scope_kind??'unassigned',product_code:s.product_code??'',customer_code:s.customer_code??''}
    }
    for (const work of this.taskWork.all()) {
      const s=work.snapshot,scope=scopeOf(s)
      const reported=s.progress?{at:s.progress.at,text:s.progress.text,by:s.progress.by??null,
        waiting_on:s.progress.waiting_on??'',source:s.progress.source??null}:null
      if (s.status==='proposed') {proposed.push({task_no:work.task_no,title:clip(s.title,60),owner:s.owner??null,
        ...scope,reported_progress:reported,matter_summary:s.matter_summary??null});continue}
      if (s.status!=='open') continue
      const asked=questions.filter(q=>q.task_no===work.task_no)
      const askedAt=asked.map(q=>threadDate(q.thread_no)).filter(Boolean)
      const executionUpdated=Math.max(work.updated_at,Date.parse(s.updated_at??'')||0)
      const reportedAt=Date.parse(reported?.at??'')
      const waitingSince=work.state==='waiting'?(askedAt.length?Math.min(...askedAt):work.updated_at):null
      const waiting=waitingSince===null?0:workdaysBetween(waitingSince,now)
      const due=s.due_date?Date.parse(String(s.due_date).slice(0,10)+'T23:59:59+08:00'):NaN
      const flags=[]
      if (s.priority===1) flags.push('urgent')
      if (due<now) flags.push('overdue'); else if (due-now<2*DAY) flags.push('due_soon')
      if (waiting>=LIMITS.digestWorkdays) flags.push('waiting_4_workdays'); else if (waiting>=LIMITS.reAskWorkdays) flags.push('waiting_2_workdays')
      if (!work.owner_id) flags.push('owner_unmatched')
      if (scope.scope_kind==='unassigned') flags.push('scope_unassigned')
      if (this.matterWork?s.matter_summary?.verification.state==='unplanned':!work.done_criteria) flags.push('no_done_criteria')
      if (this.maxRounds && work.rounds>=this.maxRounds) flags.push('round_limit')
      else if (work.rounds>=LIMITS.stuckRounds) flags.push('no_progress_3_rounds')
      if (work.continuation_failures) flags.push('continuation_failures')
      tasks.push({task_no:work.task_no,title:clip(s.title,80),owner:s.owner??null,owner_id:work.owner_id,proposer:s.created_by??null,
        dept:s.dept??null,...scope,priority:s.priority??null,due_date:s.due_date??null,state:work.state,next_step:clip(work.next_step,160),
        owner_reminder_after:s.owner_reminder_after??null,next_review_at:work.next_run?chinaStamp(work.next_run):null,
        waiting_on:clip(work.waiting_on,80),waiting_members:work.waiting_members.map(name),
        open_questions:asked.map(q=>({to:name(q.member_id),thread_no:q.thread_no})),
        last_execution_update:chinaStamp(executionUpdated),reported_progress:reported,
        days_since_report:Number.isFinite(reportedAt)?workdaysBetween(reportedAt,now):null,
        deferred:(work.state==='waiting' && work.next_run>now) || Date.parse(s.owner_reminder_after)>now,
        waiting_workdays:waiting,
        rounds:work.rounds,done_criteria:work.done_criteria??null,coo_directive:work.coo_directive??null,
        matter_summary:s.matter_summary??null,
        busy:this.taskWork.busy(work.task_no),nudged_today:nudged.get(work.task_no)??0,flags})
    }
    const weight=t=>(t.flags.includes('urgent')?8:0)+(t.flags.includes('overdue')?6:0)+(t.flags.includes('due_soon')?4:0)
      +(t.flags.includes('waiting_4_workdays')?3:0)+(t.flags.includes('round_limit')?3:0)+(t.flags.includes('waiting_2_workdays')?2:0)
    tasks.sort((a,b)=>weight(b)-weight(a) || b.waiting_workdays-a.waiting_workdays
      || (b.days_since_report??0)-(a.days_since_report??0))
    const items=this.store.items().filter(i=>!['closed','dropped'].includes(i.state)).map(i=>({id:i.id,title:clip(i.title,80),ref:i.ref,
      owner:i.owner_name,state:i.state,due_at:i.due_at,next_followup:i.next_nudge_at?chinaStamp(i.next_nudge_at):null}))
    const meetings=this.db.prepare(`SELECT * FROM coo_meetings WHERE state='scheduled' AND (end_at>? OR followed_up_at IS NULL) ORDER BY start_at`)
      .all(now-7*DAY).map(m=>({meeting_id:m.id,topic:m.topic,start:chinaStamp(m.start_at),end:chinaStamp(m.end_at),
        attendees:JSON.parse(m.attendees).map(name),task_nos:JSON.parse(m.task_nos),
        follow_up_needed:m.end_at<=now && !m.followed_up_at}))
    const decisions=this.db.prepare(`SELECT * FROM coo_decisions WHERE kind!='guidance' AND created_at>=? ORDER BY id DESC LIMIT 40`).all(now-DAY)
      .map(d=>({at:chinaStamp(d.created_at),kind:d.kind,task_no:d.task_no,member:d.member_id?name(d.member_id):null,summary:clip(d.summary,200)}))
    const guidance=this.db.prepare(`SELECT * FROM coo_decisions WHERE kind='guidance' AND created_at>=? ORDER BY id DESC LIMIT 20`).all(now-7*DAY)
      .map(d=>({at:chinaStamp(d.created_at),by:name(d.by_id),task_no:d.task_no,text:clip(d.summary,500)}))
    const evidence=this.db.prepare(`SELECT rowid,task_no,event_id,evidence FROM task_evidence WHERE rowid>?
      AND (event_id LIKE 'private-reply:%' OR event_id LIKE 'incoming:%' OR event_id LIKE 'task-reply:%') ORDER BY rowid`).all(evidenceAfter)
    const changes=since===null?null:{
      tasks_changed:this.db.prepare('SELECT task_no,state FROM erp_task_work WHERE updated_at>? ORDER BY updated_at DESC LIMIT 40').all(since),
      new_replies:evidence.slice(-20).map(r=>{const e=JSON.parse(r.evidence);return {task_no:r.task_no,from:e.speaker??null,text:clip(e.text,200)}}),
      gate_unresolved:this.db.prepare('SELECT count(*) n FROM gate_events WHERE created_at>? AND resolved=0').get(since).n,
      failed_jobs:this.db.prepare(`SELECT count(*) n FROM jobs WHERE state='failed' AND run_at>? AND user_id NOT LIKE 'system:%'`).get(since).n,
    }
    let openGaps=[]
    try {
      if (this.db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='capability_gaps'").get()) {
        openGaps=this.db.prepare(`SELECT id,title,kind,hits,user_name,updated_at, substr(detail,1,240) AS detail
          FROM capability_gaps WHERE state='open' ORDER BY hits DESC,updated_at DESC LIMIT 10`).all()
          .map(g=>({...g,updated_at:chinaStamp(g.updated_at)}))
      }
    } catch {}
    let recentFailedJobs=[],recentGateFriction=[]
    try {
      recentFailedJobs=this.db.prepare(`SELECT id,user_id,source,event_id,run_at,substr(error,1,240) AS error,substr(prompt,1,200) AS prompt_preview
        FROM jobs WHERE state='failed' AND run_at>=? ORDER BY run_at DESC LIMIT 8`).all(now-DAY)
        .map(j=>({at:chinaStamp(j.run_at),source:j.source,user:j.user_id.startsWith('system:')?j.user_id:name(j.user_id),
          event_id:clip(j.event_id,80),error:j.error,prompt_preview:j.prompt_preview}))
      recentGateFriction=this.db.prepare(`SELECT task_no,attempt,missing,created_at
        FROM gate_events WHERE created_at>=? AND COALESCE(resolved,0)=0 ORDER BY created_at DESC LIMIT 8`).all(now-DAY)
        .map(g=>({at:chinaStamp(g.created_at),task_no:g.task_no,attempt:g.attempt,missing:clip(g.missing,200)}))
    } catch {}
    const selfDiagnostics=(recentFailedJobs.length || recentGateFriction.length)
      ? {
          ...(recentFailedJobs.length?{recent_failed_jobs:recentFailedJobs}:{}),
          ...(recentGateFriction.length?{recent_gate_friction:recentGateFriction}:{}),
        }
      : null
    const stalledRoundLimit=tasks.filter(t=>t.flags.includes('round_limit') && !t.deferred).map(t=>({
      task_no:t.task_no,title:t.title,owner:t.owner,owner_id:t.owner_id,scope_kind:t.scope_kind,
      product_code:t.product_code,rounds:t.rounds,reported_progress:t.reported_progress,
    }))
    const duplicateClusters=findDuplicateTaskClusters(tasks)
    return {now:chinaStamp(now),kind,since:since===null?null:chinaStamp(since),tasks,proposed_tasks:proposed.slice(0,30),
      ...(this.mailLedger?{mail_work:this.mailLedger.overview(now)}:{}),
      ...(this.matterWork?{closure_review:this.closureReview(now),write_receipts:{pending:receiptDiagnostics(this.store,now)}}:{}),
      ...(stalledRoundLimit.length?{stalled_round_limit:stalledRoundLimit}:{}),
      ...(duplicateClusters.length?{duplicate_task_clusters:duplicateClusters}:{}),
      ...(openGaps.length?{open_capability_gaps:openGaps}:{}),
      ...(selfDiagnostics?{self_diagnostics:selfDiagnostics}:{}),
      proposed_total:proposed.length,items,meetings,recent_decisions:decisions,guidance,changes,
      undelivered:this.db.prepare(`SELECT count(*) n FROM deliveries WHERE state='pending' AND error IS NOT NULL AND source='feishu'`).get().n,
      evidence_rowid:evidence.at(-1)?.rowid??evidenceAfter}
  }

  /** Code-written digest used when a required digest was not sent by the model. */
  fallbackDigest(overview,job) {
    const stuck=overview.tasks.filter(t=>!t.deferred && t.flags.some(f=>['overdue','waiting_4_workdays','round_limit','waiting_2_workdays'].includes(f))).slice(0,5)
    const mine=this.decisionsFor(job.id).filter(d=>!['digest','observed'].includes(d.kind))
    return [`开放任务 ${overview.tasks.length} 件，待采纳 ${overview.proposed_total} 件，长期事项 ${overview.items.length} 件。`,
      ...(stuck.length?['最需要关注：',...stuck.map(t=>`- ${t.task_no} ${t.title}（${t.owner??'负责人未匹配'}；${t.flags.join('、')}）`
        +(t.reported_progress?`；已登记进展：${clip(t.reported_progress.text,160)}`
          +(t.reported_progress.waiting_on?`；等待：${clip(t.reported_progress.waiting_on,80)}`:''):''))]:['没有逾期或久等的任务。']),
      ...(mine.length?['本次统筹做了：',...mine.map(d=>`- ${d.summary}`)]:[]),
      '（本条由系统按盘点数据生成：统筹这次没有写简报。）'].join('\n')
  }
}
