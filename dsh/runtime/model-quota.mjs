/** Account-wide model outages retain original work until the same provider verifies available quota. */
import {createHash,randomUUID} from 'node:crypto'
import {supersedingWork} from './directory-outage.mjs'

export const MODEL_QUOTA_MESSAGE='dsh request failed: QUOTA'
export const isModelQuota=error=>(typeof error==='string'?error:error?.message)===MODEL_QUOTA_MESSAGE
const auditKey=id=>'model-quota-recovery:'+id
const stateKey='model-quota-outage'

/** Sent or cancelled quota notices cannot suppress a later, genuine business failure. */
export function quotaFailureNoticeKey(store,job,key,error) {
  return store.state(auditKey(job.id))&&!isModelQuota(error)
    ?key+':after-model-quota:'+createHash('sha256').update(String(error)).digest('hex').slice(0,16):key
}

export class ModelQuotaRecovery {
  constructor(store,{provider='deepseek-official',baseUrl,model,checkMs}) {
    this.store=store;this.provider=provider;this.baseUrl=baseUrl;this.model=model;this.checkMs=checkMs;this.checking=null
  }
  isPrimaryDeepseek() {return this.provider==='deepseek-official'}
  episode() {return JSON.parse(this.store.state(stateKey)??'null')}
  paused() {
    if(!this.isPrimaryDeepseek())return false
    const value=this.episode();return Boolean(value&&!value.recovered_at)
  }
  assertReady() {if(this.paused())throw new Error(MODEL_QUOTA_MESSAGE)}
  attempt() {this.assertReady();return this.episode()?.resume_id??null}
  record(error,now=Date.now()) {
    if(!this.isPrimaryDeepseek()||!isModelQuota(error))return false
    if(!this.paused()) {
      const previous=this.episode()
      this.store.state(stateKey,JSON.stringify(previous?.recovered_at&&!previous.model_succeeded_at
        ?{...previous,recovered_at:null,status:'unavailable'}
        :{id:randomUUID(),started_at:now,next_check_at:Math.max(now,previous?.next_check_at??now),error:MODEL_QUOTA_MESSAGE}))
    }
    return true
  }
  /** An available balance permits resumption; only a completed model turn confirms recovery. */
  succeeded(attempt,now=Date.now()) {
    const episode=this.episode()
    if(attempt&&episode?.recovered_at&&episode.resume_id===attempt&&!episode.model_succeeded_at) {
      this.store.state(stateKey,JSON.stringify({...episode,model_succeeded_at:now}))
    }
  }
  /** Refund only the attempt that encountered quota; preserve original evidence, messages and side effects. */
  pause(job,owner,error,now=Date.now()) {
    if(!this.record(error,now))return false
    this.store.transaction(()=>{
      const changed=this.store.db.prepare(`UPDATE jobs SET state='pending',error=?,run_at=?,attempts=max(0,attempts-1),owner=NULL,lease_until=NULL
        WHERE id=? AND state='running' AND owner=?`).run(MODEL_QUOTA_MESSAGE,now,job.id,owner).changes
      if(changed&&!this.store.state(auditKey(job.id)))this.store.state(auditKey(job.id),JSON.stringify({at:now,state:'running',error:MODEL_QUOTA_MESSAGE,attempts:job.attempts,result:job.result}))
    })
    return true
  }
  /** Repair only proven quota failures; current matter owners replace obsolete automatic continuations. */
  recover(now=Date.now()) {
    return this.store.transaction(()=>{
      if(!this.isPrimaryDeepseek()) {
        const ep=this.episode()
        if(ep&&!ep.recovered_at) {
          this.store.state(stateKey,JSON.stringify({...ep,recovered_at:now,resume_id:randomUUID(),model_succeeded_at:now,status:'switched_primary_provider'}))
        }
      }
      let count=0
      for(const job of this.store.db.prepare("SELECT * FROM jobs WHERE state IN ('failed','pending') AND error=?").all(MODEL_QUOTA_MESSAGE)) {
        if(!this.isPrimaryDeepseek()) {
          const replacement=supersedingWork(this.store,job)
          if(replacement)this.store.db.prepare("UPDATE jobs SET state='cancelled',result=?,owner=NULL,lease_until=NULL WHERE id=?").run(JSON.stringify(replacement),job.id)
          else if(job.state==='failed')this.store.db.prepare("UPDATE jobs SET state='pending',error=NULL,attempts=max(0,attempts-1),owner=NULL,lease_until=NULL WHERE id=?").run(job.id)
          else this.store.db.prepare("UPDATE jobs SET error=NULL,owner=NULL,lease_until=NULL WHERE id=?").run(job.id)
          count++
          continue
        }
        if(this.store.state(auditKey(job.id)))continue
        this.record(job.error,now)
        const replacement=supersedingWork(this.store,job)
        this.store.state(auditKey(job.id),JSON.stringify({at:now,state:job.state,error:job.error,attempts:job.attempts,result:job.result,replacement}))
        if(replacement)this.store.db.prepare("UPDATE jobs SET state='cancelled',result=?,owner=NULL,lease_until=NULL WHERE id=?").run(JSON.stringify(replacement),job.id)
        else this.store.db.prepare("UPDATE jobs SET state='pending',attempts=max(0,attempts-1),owner=NULL,lease_until=NULL WHERE id=?").run(job.id)
        count++
      }
      for(const row of this.store.db.prepare("SELECT key FROM runtime_state WHERE key LIKE 'model-quota-recovery:%'").all()) {
        const id=row.key.slice('model-quota-recovery:'.length),routine='routine-failed:'+id+':',mail='business-mail-failed:'+id+':'
        const directoryNotice='failed:'+id+':after-directory:'+createHash('sha256').update(MODEL_QUOTA_MESSAGE).digest('hex').slice(0,16)
        this.store.db.prepare(`UPDATE deliveries SET state='cancelled',error='Model quota outage: original work retained'
          WHERE state='pending' AND instr(job_id,':after-model-quota:')=0
            AND (job_id=? OR job_id=? OR substr(job_id,1,?)=? OR substr(job_id,1,?)=?)`)
          .run('failed:'+id,directoryNotice,routine.length,routine,mail.length,mail)
      }
      // Empty periodic scans share a durable business queue; manual routines and specific options remain separate.
      const scans=this.store.db.prepare(`SELECT * FROM jobs WHERE state='pending' AND source='system' AND user_id='system:coo'
        AND event_id LIKE 'routine:schedule:%' AND error=? ORDER BY run_at DESC,rowid DESC`).all(MODEL_QUOTA_MESSAGE)
        .filter(row=>{
          try {const value=JSON.parse(row.prompt);return value.action==='schedule'&&value.options&&typeof value.options==='object'
            &&!Array.isArray(value.options)&&Object.keys(value.options).length===0&&Object.keys(value).every(k=>['action','options'].includes(k))}
          catch {return false /* Malformed routine data keeps its original validation failure. */}
        })
      for(const row of scans.slice(1))this.store.db.prepare("UPDATE jobs SET state='cancelled',result=? WHERE id=?")
        .run(JSON.stringify({reason:'Periodic due scan superseded',replacement_job_id:scans[0].id}),row.id)
      return count
    })
  }
  /** Probe account availability without generation; unknown, stale or unrelated responses never release work. */
  async check(probe,now=Date.now()) {
    if(this.checking)return this.checking
    const episode=this.episode()
    if(!episode||episode.recovered_at||episode.next_check_at>now)return
    this.store.state(stateKey,JSON.stringify({...episode,last_check_at:now,next_check_at:now+this.checkMs}))
    this.checking=(async()=>{
      let status
      try {status=await probe({operation:'model_status',base_url:this.baseUrl,model:this.model})}
      catch {status={verified:false,reason:'status_unavailable'}}
      const current=this.episode()
      if(current?.id!==episode.id||current.recovered_at)return
      const normalize=value=>String(value??'').replace(/\/+$/,'').replace(/\/v1$/,'')
      const matched=status?.verified===true&&status.provider==='deepseek-official'&&normalize(status.base_url)===normalize(this.baseUrl)
        &&status.model===this.model&&Number.isFinite(status.checked_at)&&status.checked_at>=now-1000&&status.checked_at<=Date.now()+1000
      this.store.state(stateKey,JSON.stringify({...current,status:matched?(status.is_available===true?'available':'unavailable'):'unknown',
        ...(matched&&status.is_available===true?{recovered_at:Date.now(),resume_id:randomUUID()}:{}),reason:matched?undefined:status?.reason??'unverified_status'}))
    })().finally(()=>{this.checking=null})
    return this.checking
  }
  /** One administrator notice per account incident, independent of the number of affected channels or jobs. */
  notify(administrators) {
    const episode=this.episode()
    if(!episode||episode.recovered_at)return
    for(const person of administrators)this.store.notify('model-quota:'+episode.id+':'+person.id,person.id,'feishu',
      `David 的模型账户额度不足，已暂停需要模型的工作；原请求、邮件和执行记录均已保留。请为当前模型 API Key 所属账户充值。系统每 ${this.checkMs/60000} 分钟只读检查余额，确认可用后自动继续，不需要重复提交。`)
  }
}
