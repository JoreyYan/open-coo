/** SQLite-backed intake, long-lived items, leases, effects, and delivery receipts. */
import { DatabaseSync } from 'node:sqlite'
import { randomUUID } from 'node:crypto'
import { existsSync, mkdirSync } from 'node:fs'
import { dirname } from 'node:path'
import { directoryFailureNoticeKey } from './directory-outage.mjs'
import { quotaFailureNoticeKey } from './model-quota.mjs'

/** Every COO review runs as its own system user (and session): `system:coo-review:<China hour>`. */
export const REVIEW_USER = 'system:coo-review'
export const isReviewUser = userId => String(userId ?? '').startsWith(REVIEW_USER)
export const LANES = new Set(['main','chat','mail','background','review'])
/** A person's own live message (not an autonomous continuation or follow-up). */
const LIVE_SQL = `(source IN ('feishu','wecom','browser','erp','operator') AND item_id IS NULL
  AND event_id NOT LIKE 'erp-task:%' AND event_id NOT LIKE 'followup:%')`
/** The lane a job belongs to; mirrors claim(). */
export function laneOf(job) {
  if (isReviewUser(job.user_id)) return 'review'
  if (job.source==='business-mail') return 'mail'
  const live=['feishu','wecom','browser','erp','operator'].includes(job.source) && !job.item_id
    && !String(job.event_id).startsWith('erp-task:') && !String(job.event_id).startsWith('followup:')
  return live?'chat':'background'
}

/** A sandbox owns its database; none of these tables address the production DB. */
export class Store {
  constructor(path, {access='initialize'}={}) {
    if (!['initialize','read','write'].includes(access)) throw Error('Invalid work database access')
    if (access==='initialize') mkdirSync(dirname(path), { recursive: true })
    else if (!existsSync(path)) throw Error('Existing work database required')
    this.db = new DatabaseSync(path,{readOnly:access==='read'})
    if (access!=='initialize') this.db.exec('PRAGMA busy_timeout=5000')
    const version=this.db.prepare('PRAGMA user_version').get().user_version
    if (access!=='initialize') {
      if (version!==6) {this.db.close();throw Error('Runtime work database is not ready')}
      return
    }
    if (![0,1,2,3,4,5,6].includes(version)) {this.db.close();throw new Error('Unsupported work database version')}
    this.db.exec(`PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;
      CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY,user_id TEXT NOT NULL UNIQUE);
      CREATE TABLE IF NOT EXISTS jobs(
        id TEXT PRIMARY KEY,session_id TEXT NOT NULL,user_id TEXT NOT NULL,
        source TEXT NOT NULL,event_id TEXT NOT NULL,prompt TEXT NOT NULL,item_id TEXT,
        run_at INTEGER NOT NULL,state TEXT NOT NULL DEFAULT 'pending',
        attempts INTEGER NOT NULL DEFAULT 0,lease_until INTEGER,owner TEXT,
        result TEXT,error TEXT,message_json TEXT, UNIQUE(user_id,source,event_id));
      CREATE INDEX IF NOT EXISTS jobs_due ON jobs(state,run_at);
      CREATE TABLE IF NOT EXISTS coo_open_item(
        id TEXT PRIMARY KEY,item_key TEXT NOT NULL UNIQUE,session_id TEXT NOT NULL,
        creator_id TEXT NOT NULL,owner_email TEXT NOT NULL,owner_name TEXT NOT NULL,owner_id TEXT,
        ref TEXT NOT NULL,title TEXT NOT NULL,state TEXT NOT NULL,
        due_at TEXT,next_nudge_at INTEGER,version INTEGER NOT NULL,
        history TEXT NOT NULL,closed_at TEXT,close_reason TEXT);
      CREATE TABLE IF NOT EXISTS effects(
        id TEXT PRIMARY KEY,state TEXT NOT NULL,value TEXT);
      CREATE TABLE IF NOT EXISTS deliveries(
        id TEXT PRIMARY KEY,job_id TEXT NOT NULL UNIQUE,user_id TEXT NOT NULL,
        source TEXT NOT NULL,text TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'pending',error TEXT);
      CREATE TABLE IF NOT EXISTS drafts(
        id TEXT PRIMARY KEY,session_id TEXT NOT NULL,user_id TEXT NOT NULL,
        ref TEXT NOT NULL,title TEXT NOT NULL,original TEXT NOT NULL,
        proposed TEXT NOT NULL,evidence TEXT NOT NULL,status TEXT NOT NULL,
        UNIQUE(session_id,ref,title));
      CREATE TABLE IF NOT EXISTS observations(item_id TEXT PRIMARY KEY,fingerprint TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS runtime_state(key TEXT PRIMARY KEY,value TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS routine_completions(
        id TEXT PRIMARY KEY,session_id TEXT NOT NULL,message_json TEXT NOT NULL,result TEXT);
      CREATE TABLE IF NOT EXISTS job_starts(job_id TEXT PRIMARY KEY,lane TEXT NOT NULL,due_at INTEGER NOT NULL,started_at INTEGER NOT NULL);
      CREATE INDEX IF NOT EXISTS job_starts_at ON job_starts(started_at);`)
    if (!this.db.prepare('PRAGMA table_info(coo_open_item)').all().some(c=>c.name==='owner_id')) {
      this.db.exec('ALTER TABLE coo_open_item ADD COLUMN owner_id TEXT')
    }
    if (!this.db.prepare('PRAGMA table_info(jobs)').all().some(c=>c.name==='context_json')) {
      this.db.exec('ALTER TABLE jobs ADD COLUMN context_json TEXT')
    }
    if (!this.db.prepare('PRAGMA table_info(coo_open_item)').all().some(c=>c.name==='origin_job_id')) {
      this.db.exec('ALTER TABLE coo_open_item ADD COLUMN origin_job_id TEXT')
    }
    if (!this.db.prepare('PRAGMA table_info(effects)').all().some(c=>c.name==='request_json')) {
      this.db.exec('ALTER TABLE effects ADD COLUMN request_json TEXT')
    }
    this.db.exec('PRAGMA user_version=6')
  }

  transaction(fn) {
    this.db.exec('BEGIN IMMEDIATE')
    try { const result = fn(); this.db.exec('COMMIT'); return result }
    catch (error) { this.db.exec('ROLLBACK'); throw error }
  }

  state(key,value) {
    if (value!==undefined) this.db.prepare('INSERT INTO runtime_state VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value').run(key,String(value))
    return this.db.prepare('SELECT value FROM runtime_state WHERE key=?').get(key)?.value
  }
  completion(id,sessionId,make) {
    let row=this.db.prepare('SELECT * FROM routine_completions WHERE id=?').get(id)
    if (!row) {
      this.db.prepare('INSERT INTO routine_completions VALUES(?,?,?,NULL)').run(id,sessionId,JSON.stringify(make()))
      row=this.db.prepare('SELECT * FROM routine_completions WHERE id=?').get(id)
    }
    if (row?.message_json) {
      const msg=JSON.parse(row.message_json)
      if (msg?.source?.kind==='plugin' && typeof msg.source.plugin==='string' && msg.source.plugin) {
        msg.source={kind:msg.source.plugin}
        row={...row,message_json:JSON.stringify(msg)}
      }
    }
    return row
  }
  finishCompletion(id,result) {this.db.prepare('UPDATE routine_completions SET result=? WHERE id=?').run(result,id)}

  session(userId) {
    this.db.prepare('INSERT OR IGNORE INTO sessions VALUES(?,?)').run(randomUUID(), userId)
    return this.db.prepare('SELECT * FROM sessions WHERE user_id=?').get(userId)
  }

  isSessionRunning(sessionId) {
    return Boolean(this.db.prepare("SELECT 1 FROM jobs WHERE session_id=? AND state='running' LIMIT 1").get(sessionId))
  }

  existingJob(userId, source, eventId) {
    return this.db.prepare('SELECT * FROM jobs WHERE user_id=? AND source=? AND event_id=?').get(userId, source, eventId) ?? null
  }

  accept(userId, source, eventId, prompt, runAt = Date.now(), itemId = null, context = null) {
    return this.transaction(() => this.acceptWithinTransaction(userId,source,eventId,prompt,runAt,itemId,context))
  }

  /** Accept work while its caller owns the surrounding evidence/state transaction. */
  acceptWithinTransaction(userId,source,eventId,prompt,runAt,itemId=null,context=null) {
      // WeCom conversations keep their own transcript; authorization remains the real employee's.
      if (source==='wecom' && (!context?.chat_id || !['p2p','group'].includes(context.chat_type))) {
        throw new Error('WeCom work requires its original conversation')
      }
      const sessionKey = source==='wecom'
        ? 'wecom:'+JSON.stringify([userId,context.chat_type,context.chat_id])
        : (typeof context?.session_scope==='string' && context.session_scope ? context.session_scope : userId)
      const session = this.session(sessionKey)
      this.db.prepare(`INSERT OR IGNORE INTO jobs
        (id,session_id,user_id,source,event_id,prompt,item_id,run_at,context_json) VALUES(?,?,?,?,?,?,?,?,?)`)
        .run(randomUUID(), session.id, userId, source, eventId, prompt, itemId, runAt,context?JSON.stringify(context):null)
      const job = this.db.prepare('SELECT * FROM jobs WHERE user_id=? AND source=? AND event_id=?')
        .get(userId, source, eventId)
      if (job.prompt !== prompt || job.item_id !== itemId || job.context_json!==(context?JSON.stringify(context):null)) throw new Error('Event id already has different content')
      return job
  }

  /** Claim due work without interrupting a session; direct messages precede queued background work.
   * Lanes: 'main' (every non-review job, legacy single lane), 'chat' (a person's live message),
   * 'mail' (dedicated mailbox work), 'background' (continuations, follow-ups and routines), 'review'.
   * A session never runs two jobs at once, whichever lanes they belong to. */
  claim(owner, now, leaseMs, maxAttempts, lane = 'main') {
    if (!LANES.has(lane)) throw new Error('Unknown work lane: '+lane)
    return this.transaction(() => {
      this.db.prepare(`UPDATE jobs SET state='pending',owner=NULL,lease_until=NULL
        WHERE state='running' AND lease_until<=?`).run(now)
      this.db.prepare(`UPDATE jobs SET state='failed',error='Retry limit reached'
        WHERE state='pending' AND attempts>=?`).run(maxAttempts)
      const review = lane === 'review' ? 1 : 0
      const scope = lane==='chat' ? `AND source<>'business-mail' AND ${LIVE_SQL}`
        : lane==='mail' ? `AND source='business-mail'`
        : lane==='background' ? `AND source<>'business-mail' AND NOT (${LIVE_SQL})` : ''
      const job = this.db.prepare(`SELECT * FROM jobs j WHERE state='pending' AND run_at<=?
        AND (substr(user_id,1,${REVIEW_USER.length})='${REVIEW_USER}')=?
        ${scope}
        AND NOT EXISTS(SELECT 1 FROM jobs r WHERE r.session_id=j.session_id AND r.state='running')
        ORDER BY CASE WHEN ${LIVE_SQL} THEN 0 ELSE 1 END,
          run_at,rowid LIMIT 1`).get(now, review)
      if (!job) return null
      this.db.prepare(`UPDATE jobs SET state='running',owner=?,lease_until=?,attempts=attempts+1 WHERE id=?`)
        .run(owner, now + leaseMs, job.id)
      // First start only: how long due work waited for a slot or for its own busy session.
      // Thirty days are kept, so the table stays small.
      if (!job.attempts) {
        this.db.prepare('INSERT OR IGNORE INTO job_starts VALUES(?,?,?,?)').run(job.id,laneOf(job),job.run_at,now)
        this.db.prepare('DELETE FROM job_starts WHERE started_at<?').run(now-30*86400000)
      }
      return this.job(job.id)
    })
  }

  /** Per lane since `since`: how many jobs started and how long they waited after becoming due (ms). */
  startWaits(since) {
    const lanes={}
    for (const row of this.db.prepare('SELECT lane,started_at-due_at wait FROM job_starts WHERE started_at>=? ORDER BY wait').all(since)) {
      (lanes[row.lane]??=[]).push(Math.max(0,row.wait))
    }
    const at=(waits,share)=>waits[Math.min(waits.length-1,Math.floor(waits.length*share))]
    return Object.fromEntries(Object.entries(lanes).map(([lane,waits])=>[lane,
      {count:waits.length,p50_ms:at(waits,0.5),p95_ms:at(waits,0.95),max_ms:waits.at(-1),over_30s:waits.filter(w=>w>30000).length}]))
  }

  job(id) { return this.db.prepare('SELECT * FROM jobs WHERE id=?').get(id) }
  message(job, make) {
    if (!job.message_json) this.db.prepare('UPDATE jobs SET message_json=? WHERE id=?')
      .run(JSON.stringify(make()), job.id)
    const msg = JSON.parse(this.job(job.id).message_json)
    // dsh 0.2.2 (format v4) retires {kind:'plugin', plugin:'X'} wrappers in favor of producer-owned {kind:'X'}.
    if (msg?.source?.kind==='plugin' && typeof msg.source.plugin==='string' && msg.source.plugin) {
      msg.source={kind:msg.source.plugin}
    }
    return msg
  }
  jobs(userId) { return this.db.prepare('SELECT * FROM jobs WHERE user_id=? ORDER BY rowid').all(userId) }
  failedRoutines() {return this.db.prepare(`SELECT * FROM jobs WHERE source='system' AND (user_id='system:coo' OR substr(user_id,1,${REVIEW_USER.length})='${REVIEW_USER}')
    AND state='failed'`).all()}
  failedBusinessMail() {return this.db.prepare("SELECT * FROM jobs WHERE source='business-mail' AND state='failed'").all()}
  heartbeat(id, owner, until) {
    return this.db.prepare(`UPDATE jobs SET lease_until=? WHERE id=? AND owner=? AND state='running'`)
      .run(until, id, owner).changes === 1
  }

  complete(job, owner, text, {notify=true,observation}={}) {
    return this.transaction(() => this.completeWithinTransaction(job,owner,text,{notify,observation}))
  }

  /** Complete a job atomically with caller-owned continuation state. */
  completeWithinTransaction(job, owner, text, {notify=true,observation,recovered=false}={}) {
      const changed = this.db.prepare(`UPDATE jobs SET state='done',result=?,owner=NULL,lease_until=NULL
        WHERE id=? AND state='running' AND owner=?`).run(text, job.id, owner).changes
      if (!changed) return false
      if (recovered) {
        const prefix='failure-incident:'+job.session_id+':'+job.source+':'
        this.db.prepare('DELETE FROM runtime_state WHERE substr(key,1,?)=?').run(prefix.length,prefix)
      }
      if (observation) this.db.prepare(`INSERT INTO observations VALUES(?,?)
        ON CONFLICT(item_id) DO UPDATE SET fingerprint=excluded.fingerprint`).run(job.item_id,observation)
      if (notify) this.db.prepare(`INSERT OR IGNORE INTO deliveries(id,job_id,user_id,source,text) VALUES(?,?,?,?,?)`)
        .run(randomUUID(), job.id, job.user_id, job.source, text)
      return true
  }
  observation(itemId) {return this.db.prepare('SELECT fingerprint FROM observations WHERE item_id=?').get(itemId)?.fingerprint}

  fail(job, owner, error, retryAt, terminal = false, {notify=true}={}) {
    this.transaction(()=>{
      const changed=this.db.prepare(`UPDATE jobs SET state=?,error=?,run_at=?,owner=NULL,lease_until=NULL
        WHERE id=? AND owner=? AND state='running'`)
        .run(terminal ? 'failed' : 'pending', String(error), retryAt, job.id, owner).changes
      if (changed && terminal && notify) {
        const category=String(error).startsWith('dsh request failed:')?String(error)
          :String(error).startsWith('dsh work ended without')?'incomplete-response':String(error)
        const key='failure-incident:'+job.session_id+':'+job.source+':'+category
        if (!this.state(key)) {
          this.state(key,job.id)
          const reason=category==='dsh request failed: CONTEXT_WINDOW_EXCEEDED'
            ?'历史上下文超过模型容量，压缩恢复尚未成功。':'执行未正常完成，请核查执行记录。'
          this.notify(quotaFailureNoticeKey(this,job,directoryFailureNoticeKey(this,job,'failed:'+job.id,error),error),job.user_id,job.source,
            '部分工作暂未完成，执行记录已保留。'+reason+'同一故障不再逐项重复提醒。')
        }
      }
    })
  }

  cancel(id, userId) {
    const job = this.job(id)
    if (!job || job.user_id !== userId) throw new Error('Job not found')
    this.db.prepare(`UPDATE jobs SET state='cancelled',owner=NULL,lease_until=NULL
      WHERE id=? AND state IN ('pending','running')`).run(id)
    return this.job(id)
  }

  item(id) {
    const row = this.db.prepare('SELECT * FROM coo_open_item WHERE id=?').get(id)
    return row ? { ...row, history: JSON.parse(row.history) } : null
  }
  items() { return this.db.prepare('SELECT id FROM coo_open_item ORDER BY rowid').all().map(r => this.item(r.id)) }

  saveItem(userId, sessionId, fields, now = Date.now()) {
    return this.transaction(() => {
      const key = (fields.owner_id ?? fields.owner_email) + '|' + fields.ref
      const existing = this.db.prepare('SELECT id FROM coo_open_item WHERE item_key=?').get(key)
      if (existing) return this.item(existing.id)
      const id = randomUUID()
      this.db.prepare(`INSERT INTO coo_open_item
        (id,item_key,session_id,creator_id,owner_email,owner_name,ref,title,state,due_at,
         next_nudge_at,version,history,owner_id,origin_job_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`)
        .run(id, key, sessionId, userId, fields.owner_email, fields.owner_name,
          fields.ref, fields.title, 'open', fields.due_at ?? null, fields.next_nudge_at,
          1, JSON.stringify([{ at: new Date(now).toISOString(), kind: 'open', by: userId }]),fields.owner_id ?? null,fields.origin_job_id ?? null)
      return this.item(id)
    })
  }

  changeItem(id, userId, fields, now = Date.now()) {
    return this.transaction(() => this.changeItemWithinTransaction(id,userId,fields,now))
  }

  /** Update one item and cancel pending follow-ups inside the caller's existing transaction. */
  changeItemWithinTransaction(id,userId,fields,now=Date.now()) {
    const item = this.item(id)
    if (!item) throw new Error('Item not found')
    const state = fields.state ?? item.state
    const closed = ['closed','dropped'].includes(state)
    const history = [...item.history, { at: new Date(now).toISOString(), by: userId, ...fields }]
    this.db.prepare(`UPDATE coo_open_item SET state=?,due_at=?,next_nudge_at=?,version=version+1,
      history=?,closed_at=?,close_reason=? WHERE id=?`)
      .run(state, fields.due_at ?? item.due_at, closed ? null : (fields.next_nudge_at ?? item.next_nudge_at),
        JSON.stringify(history), closed ? new Date(now).toISOString() : null,
        closed ? fields.evidence : null, id)
    this.cancelItemFollowupsWithinTransaction(id,closed)
    return this.item(id)
  }

  /** Cancel this item's queued work and, on closure, its unsent assignment and follow-up notices. */
  cancelItemFollowupsWithinTransaction(id,closed=false) {
    this.db.prepare("UPDATE jobs SET state='cancelled' WHERE item_id=? AND state='pending'").run(id)
    if (closed) {
      const prefix='item-followup:'+id+':'
      this.db.prepare(`UPDATE deliveries SET state='cancelled',error='事项已关闭，取消未发送的催办'
        WHERE state='pending' AND (substr(job_id,1,?)=? OR job_id=?)`)
        .run(prefix.length,prefix,'item-assignment:'+id)
    }
  }

  /** Whether responsibility was transferred away from its original creator to a different current owner. */
  isTransferredItem(item) {
    if (!item?.owner_id || item.owner_id===item.creator_id) return false
    const transfer=item.history.findLast(event=>event.kind==='owner-transfer')
    return Boolean(transfer && (!transfer.to_id || transfer.to_id===item.owner_id))
  }

  /** Reassign an open item to a new colleague and cancel any queued follow-ups on the previous owner/creator. */
  transferItemOwner(id,actorId,person,extraFields={},now=Date.now()) {
    return this.transaction(()=>{
      const item=this.item(id)
      if (!item) throw new Error('Item not found')
      const state=extraFields.state??item.state
      const closed=['closed','dropped'].includes(state)
      const nextKey=(person.id??person.email)+'|'+item.ref
      const conflict=this.db.prepare('SELECT id FROM coo_open_item WHERE item_key=? AND id<>?').get(nextKey,id)
      const itemKey=conflict?nextKey+'|'+id:nextKey
      const history=[...item.history,{
        at:new Date(now).toISOString(),
        kind:'owner-transfer',
        by:'system:owner-transfer',
        actor:actorId,
        from_id:item.owner_id??item.creator_id,
        to_id:person.id,
        ...(extraFields.evidence?{evidence:extraFields.evidence}:{}),
      }]
      this.db.prepare(`UPDATE coo_open_item SET item_key=?,owner_id=?,owner_email=?,owner_name=?,
        state=?,due_at=?,next_nudge_at=?,version=version+1,history=?,closed_at=?,close_reason=? WHERE id=?`)
        .run(itemKey,person.id,person.email??'',person.name??'',state,extraFields.due_at??item.due_at,
          closed?null:(extraFields.next_nudge_at??item.next_nudge_at),JSON.stringify(history),
          closed?new Date(now).toISOString():null,closed?extraFields.evidence:null,id)
      this.cancelItemFollowupsWithinTransaction(id,closed)
      const prefix='item-followup:'+id+':'
      this.db.prepare(`UPDATE deliveries SET state='cancelled',error='事项已转交新负责人，取消旧催办'
        WHERE state='pending' AND user_id<>? AND (substr(job_id,1,?)=? OR job_id=?)`)
        .run(person.id,prefix.length,prefix,'item-assignment:'+id)
      return this.item(id)
    })
  }

  scheduleItem(item, runAt = item.next_nudge_at) {
    if (['closed','dropped'].includes(item.state)) return null
    const reassigned=this.isTransferredItem(item)
    const origin = item.origin_job_id?this.job(item.origin_job_id):this.db.prepare(
      `SELECT source,context_json FROM jobs WHERE session_id=? AND item_id IS NULL ORDER BY rowid LIMIT 1`).get(item.session_id)
    const mailOrigin=origin?.source==='business-mail',privateFollowup=Boolean(reassigned) || mailOrigin || origin?.source==='wecom'
    return this.accept(reassigned||mailOrigin?item.owner_id:item.creator_id, privateFollowup?'feishu':origin?.source ?? 'browser', `followup:${item.id}:${item.version}`,
      `继续跟进长期事项。先读取 soai_item_get 并查询 ERP 最新证据；不要把缺失数据当作完成。事项编号：${item.id}`,
      runAt, item.id,privateFollowup?null:origin?.context_json?JSON.parse(origin.context_json):null)
  }

  effect(id) { return this.db.prepare('SELECT * FROM effects WHERE id=?').get(id) }
  unresolvedEffects() {return this.db.prepare("SELECT * FROM effects WHERE state='pending'").all()}
  beginEffect(id,request=null) { this.db.prepare(`INSERT INTO effects(id,state,value,request_json) VALUES(?,'pending',NULL,?)
    ON CONFLICT(id) DO UPDATE SET state='pending',value=NULL,request_json=COALESCE(excluded.request_json,effects.request_json)
    WHERE effects.state!='done'`).run(id,request?JSON.stringify(request):null) }
  finishEffect(id, value) { this.db.prepare(`UPDATE effects SET state='done',value=? WHERE id=?`).run(JSON.stringify(value), id) }
  /** Finished writes of the given tools in one job, oldest first; they survive restarts. */
  doneEffects(jobId,names) {
    return this.db.prepare(`SELECT value FROM effects WHERE state='done' AND json_extract(request_json,'$.job_id')=?
      AND json_extract(request_json,'$.name') IN (${names.map(()=>'?').join(',')}) ORDER BY rowid`)
      .all(jobId,...names).map(row=>JSON.parse(row.value))
  }
  rejectEffect(id,error) {this.db.prepare("UPDATE effects SET state='rejected',value=? WHERE id=? AND state='pending'").run(JSON.stringify({error}),id)}
  deliveries(userId) { return this.db.prepare('SELECT * FROM deliveries WHERE user_id=? ORDER BY rowid').all(userId) }
  pendingDeliveries() { return this.db.prepare(`SELECT * FROM deliveries WHERE state='pending'`).all() }
  deliveryPending(id) { return this.db.prepare('SELECT state FROM deliveries WHERE id=?').get(id)?.state==='pending' }
  notify(key,userId,source,text) {
    this.db.prepare(`INSERT OR IGNORE INTO deliveries(id,job_id,user_id,source,text) VALUES(?,?,?,?,?)`)
      .run(randomUUID(),key,userId,source,text)
  }
  acknowledge(id, userId) {
    const result = this.db.prepare(`UPDATE deliveries SET state='delivered',error=NULL WHERE id=? AND user_id=?`).run(id, userId)
    if (!result.changes) throw new Error('Delivery not found')
  }
  deliveryError(id, error) { this.db.prepare('UPDATE deliveries SET error=? WHERE id=?').run(String(error),id) }

  draft(userId, sessionId, args) {
    this.db.prepare(`INSERT OR IGNORE INTO drafts VALUES(?,?,?,?,?,?,?,?,?)`)
      .run(randomUUID(), sessionId, userId, args.ref, args.title, args.original, args.proposed,
        JSON.stringify(args.evidence), 'proposed')
    return this.db.prepare('SELECT * FROM drafts WHERE session_id=? AND ref=? AND title=?')
      .get(sessionId, args.ref, args.title)
  }
  drafts(userId) { return this.db.prepare('SELECT * FROM drafts WHERE user_id=?').all(userId) }
  close() { this.db.close() }
}
