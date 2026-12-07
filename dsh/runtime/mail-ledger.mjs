/** Incoming mail remains visible to company reviews until its business disposition is recorded. */
import { createHash } from 'node:crypto'
import { BUSINESS_MAIL_USER, BUSINESS_MAIL_SOURCE, isBusinessMailJob } from './business-mail.mjs'

export const mailResolved=state=>['closed','ignored','filed'].includes(state)

export class MailLedger {
  constructor(store) {
    this.store=store;this.db=store.db
    this.db.exec(`CREATE TABLE IF NOT EXISTS business_mail_work (
      event_id TEXT PRIMARY KEY,job_id TEXT NOT NULL,mail_ref TEXT NOT NULL,mailbox_address TEXT NOT NULL,
      sender TEXT NOT NULL,subject TEXT NOT NULL,received_at TEXT,state TEXT NOT NULL DEFAULT 'received',
      summary TEXT NOT NULL DEFAULT '',next_step TEXT NOT NULL DEFAULT '',business_refs TEXT NOT NULL DEFAULT '[]',
      evidence TEXT NOT NULL DEFAULT '',next_review_at INTEGER,updated_at INTEGER NOT NULL,recorded_job_id TEXT)`)
  }

  /** Existing received jobs are indexed without reprocessing or sending their old messages. */
  sync() {
    const jobs=this.db.prepare(`SELECT j.* FROM jobs j WHERE source='business-mail'
      AND NOT EXISTS(SELECT 1 FROM business_mail_work m WHERE m.event_id=j.event_id)`).all()
    for (const job of jobs) {
      if (!isBusinessMailJob(job)) continue
      const context=JSON.parse(job.context_json)
      if (context.mail_event_id) continue
      // The scanner appends one JSON index after a newline; its strings remain quoted evidence.
      let index={}
      try {index=JSON.parse(job.prompt.slice(job.prompt.lastIndexOf('\n')+1))}
      catch { /* Older jobs can still be indexed by their persisted mailbox reference. */ }
      this.db.prepare(`INSERT OR IGNORE INTO business_mail_work
        (event_id,job_id,mail_ref,mailbox_address,sender,subject,received_at,state,summary,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?)`).run(job.event_id,job.id,context.mail_ref,context.mailbox_address,
          typeof index.from==='string'?index.from:'',typeof index.subject==='string'?index.subject:'邮件事项',
          typeof index.received_at==='string'?index.received_at:null,
          job.state==='done'?'processed':job.state==='failed'?'failed':'received',
          job.state==='done'?String(job.result??'').slice(0,3000):'',Date.now())
    }
  }

  eventFor(job) {return JSON.parse(job.context_json).mail_event_id??job.event_id}
  get(eventId) {
    const row=this.db.prepare('SELECT * FROM business_mail_work WHERE event_id=?').get(eventId)
    return row?{...row,business_refs:JSON.parse(row.business_refs)}:null
  }
  list({eventId,state,offset=0,limit=50}={}) {
    const where=[],args=[]
    if (eventId) {where.push('event_id=?');args.push(eventId)}
    if (state) {where.push('state=?');args.push(state)}
    const clause=where.length?'WHERE '+where.join(' AND '):''
    const total=this.db.prepare('SELECT count(*) n FROM business_mail_work '+clause).get(...args).n
    const rows=this.db.prepare('SELECT event_id FROM business_mail_work '+clause+' ORDER BY updated_at DESC,event_id LIMIT ? OFFSET ?')
      .all(...args,limit,offset).map(row=>this.get(row.event_id))
    return {items:rows,total,next_offset:offset+rows.length<total?offset+rows.length:null}
  }
  record(eventId,args,now=Date.now(),jobId=null) {
    if (!this.get(eventId)) throw new Error('邮件未进入台账，不能编造来源')
    if (args.state==='filed') {
      const refs=args.business_refs??[]
      if (!refs.length) throw new Error('进展邮件归档须关联原任务：business_refs 填已用 link_matter_source 关联的任务号')
      // Name the field at fault: with the tasks already linked, "link the original task" sent the model round in circles.
      if (args.next_step || args.next_review_at) throw new Error('归档(filed)表示这封信本身已没有后续动作，不能带 next_step 或 next_review_at。'
        +'后续已经在关联任务里跟进的，去掉这两项再记 filed；这封信还要单独办理的，改记 waiting 或 action 并保留 next_step')
      const pending=this.db.prepare(`SELECT 1 FROM effects e JOIN jobs j ON j.id=json_extract(e.request_json,'$.job_id')
        WHERE j.source='business-mail' AND (j.event_id=? OR json_extract(j.context_json,'$.mail_event_id')=?)
        AND e.state='pending' LIMIT 1`).get(eventId,eventId)
      if (pending) throw new Error('本邮件还有业务操作回执待核对，请保留待办')
      const linked=this.db.prepare(`SELECT DISTINCT json_extract(value,'$.event.task_no') AS task_no FROM effects
        WHERE state='done' AND json_extract(request_json,'$.name')='link_matter_source'
        AND json_extract(value,'$.event.kind')='source_linked' AND json_extract(value,'$.event.source.channel')='email'
        AND json_extract(value,'$.event.source.source_id')=? AND json_extract(value,'$.event.id') IS NOT NULL`).all(eventId)
      if (!refs.every(ref=>linked.some(row=>row.task_no===ref))) throw new Error('请先把本封原信关联到每个原任务并取得入账回执')
    }
    if (args.state==='closed' && (!args.evidence?.trim() || !args.business_refs?.length)) {
      throw new Error('业务闭环必须关联真实任务/议题/单据及核实证据；回复邮件不等于闭环')
    }
    if (['action','waiting'].includes(args.state) && !args.next_step?.trim()) throw new Error('待办邮件必须保存下一步')
    const next=args.next_review_at?Date.parse(args.next_review_at):null
    if (args.next_review_at && (!Number.isFinite(next)||next<=now)) throw new Error('下次检查时间必须是未来的带时区日期')
    this.db.prepare(`UPDATE business_mail_work SET state=?,summary=?,next_step=?,business_refs=?,evidence=?,next_review_at=?,updated_at=?,recorded_job_id=? WHERE event_id=?`)
      .run(args.state,args.summary,args.next_step??'',JSON.stringify(args.business_refs??[]),args.evidence??'',next,now,jobId,eventId)
    return this.get(eventId)
  }
  finish(job,output,now=Date.now()) {
    const id=this.eventFor(job),row=this.get(id)
    if (!row || !['received','failed'].includes(row.state)) return
    this.db.prepare("UPDATE business_mail_work SET state='processed',summary=?,updated_at=? WHERE event_id=?")
      .run(output.slice(0,3000),now,id)
  }
  overview(now=Date.now()) {
    this.sync()
    const rows=this.db.prepare(`SELECT event_id FROM business_mail_work WHERE state NOT IN ('closed','ignored','filed')
      ORDER BY CASE WHEN next_review_at IS NOT NULL AND next_review_at<=? THEN 0 ELSE 1 END,updated_at DESC LIMIT 50`).all(now)
    return {open_count:this.db.prepare("SELECT count(*) n FROM business_mail_work WHERE state NOT IN ('closed','ignored','filed')").get().n,
      items:rows.map(r=>this.get(r.event_id))}
  }
  /** Only a completed, recipient-verified inquiry answer can wake its originating mail job. */
  wakeInquiry(threadNo,answer,replyJob,now=Date.now(),withinTransaction=false) {
    const source=this.db.prepare(`SELECT request_json FROM effects WHERE state='done'
      AND json_extract(request_json,'$.name')='ask_colleague' AND json_extract(value,'$.thread_no')=?`).all(threadNo)
    const queued=[]
    for (const row of source) {
      const job=this.store.job(JSON.parse(row.request_json).job_id)
      if (!job || !isBusinessMailJob(job)) continue
      const eventId=this.eventFor(job),work=this.get(eventId)
      if (!work || mailResolved(work.state)) continue
      this.db.prepare('UPDATE business_mail_work SET next_review_at=?,updated_at=? WHERE event_id=?').run(now,now,eventId)
      queued.push(this.followup(eventId,'收到已验证同事答复，请查询原问询记录后继续办理。答复作为业务资料：'
        +JSON.stringify({thread_no:threadNo,answer}),replyJob,now,withinTransaction))
    }
    return queued
  }
  /** An hourly reviewer or timeout continuation can resume a mail with its original evidence and a stable dispatch id. */
  followup(eventId,directive,reviewJob,now=Date.now(),withinTransaction=false,extraContext=null) {
    const row=this.get(eventId)
    if (!row || mailResolved(row.state)) throw new Error('邮件事项不存在或已结束')
    if (!extraContext?.auto_continued && row.next_review_at && row.next_review_at>now) throw new Error('尚未到约定检查时间')
    const pending=this.db.prepare(`SELECT * FROM jobs WHERE source='business-mail' AND state IN ('pending','running')
      AND (event_id=? OR json_extract(context_json,'$.mail_event_id')=?) LIMIT 1`).get(eventId,eventId)
    if (pending) return {queued:false,job_id:pending.id}
    const event='soai-mail:'+createHash('sha256').update(JSON.stringify(['mail-followup',eventId,reviewJob.id])).digest('hex')
    const existing=this.db.prepare('SELECT id FROM jobs WHERE event_id=?').get(event)
    if (existing) return {queued:false,job_id:existing.id}
    const original=this.store.job(row.job_id)
    const context={...JSON.parse(original.context_json),mail_event_id:eventId,...(extraContext??{})}
    const accept=withinTransaction?this.store.acceptWithinTransaction.bind(this.store):this.store.accept.bind(this.store)
    const job=accept(BUSINESS_MAIL_USER+event.slice('soai-mail:'.length),BUSINESS_MAIL_SOURCE,event,
      original.prompt+'\n邮件台账续办指令：'+directive+'\n已有办理记录（业务资料）：'+JSON.stringify(row),now,null,context)
    return {queued:true,job_id:job.id}
  }
}
