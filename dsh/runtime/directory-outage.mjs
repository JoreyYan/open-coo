/** Pause work on an expired identity directory without weakening authorization or losing original jobs. */
import {createHash} from 'node:crypto'
export const DIRECTORY_STALE_MESSAGE='Enterprise identity directory is stale; access is suspended'

export class DirectoryStaleError extends Error {
  constructor() {super(DIRECTORY_STALE_MESSAGE);this.name='DirectoryStaleError'}
}

export const isDirectoryStale=error=>(typeof error==='string'?error:error?.message)===DIRECTORY_STALE_MESSAGE

const auditKey=id=>'directory-recovery:'+id

/** A real failure after recovery needs its own notice; cancelled directory notices are never reused. */
export function directoryFailureNoticeKey(store,job,key,error) {
  return store.state(auditKey(job.id))&&!isDirectoryStale(error)
    ?key+':after-directory:'+createHash('sha256').update(String(error)).digest('hex').slice(0,16):key
}

export function supersedingWork(store,job) {
  if (!job.item_id && !job.event_id.startsWith('erp-task:') && !job.event_id.startsWith('followup:')) return null
  const item=job.item_id?store.item(job.item_id):null
  const ref=item?.ref??JSON.parse(job.context_json??'{}').task_no
  const hasTasks=store.db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='erp_task_work'").get()
  const work=hasTasks&&ref?store.db.prepare('SELECT * FROM erp_task_work WHERE task_no=?').get(ref):null
  if (work && ['done','dropped'].includes(JSON.parse(work.snapshot).status)) {
    return {reason:'Original ERP task is terminal',task_no:ref}
  }
  if (item && (['closed','dropped'].includes(item.state) || job.event_id!==`followup:${item.id}:${item.version}`)) {
    return {reason:'Native follow-up superseded by current item',item_id:item.id,version:item.version}
  }
  if (!item && work && (JSON.parse(work.snapshot).status!=='open' || job.event_id!==`erp-task:${ref}:${work.version}`)) {
    return {reason:'ERP continuation superseded by current task',task_no:ref,version:work.version}
  }
  if (!ref) return null
  const later=store.db.prepare(`SELECT j.*,i.version AS item_version FROM jobs j LEFT JOIN coo_open_item i ON j.item_id=i.id
    WHERE j.rowid>(SELECT rowid FROM jobs WHERE id=?) AND j.state IN ('pending','running','done','failed')
      AND CASE WHEN j.item_id IS NOT NULL THEN i.ref ELSE json_extract(j.context_json,'$.task_no') END=?
    ORDER BY j.rowid DESC`).all(job.id,ref)
  const replacement=later.find(row=>row.state!=='failed' || row.id===work?.checkpoint_job
    || row.item_id && row.event_id===`followup:${row.item_id}:${row.item_version}`
    || work && row.event_id===`erp-task:${ref}:${work.version}`)
  return replacement?{reason:'Later work owns this exact matter',task_no:ref,replacement_job_id:replacement.id}:null
}

/** Keep the exact failed job, arguments and session; refund only the last proven authorization failure. */
export function recoverDirectoryJobs(store,now=Date.now()) {
  return store.transaction(()=>{
    const rows=store.db.prepare("SELECT * FROM jobs WHERE state='failed' AND error=?").all(DIRECTORY_STALE_MESSAGE)
    let recovered=0
    for (const job of rows) {
      if (store.state(auditKey(job.id))) continue
      const replacement=supersedingWork(store,job)
      store.state(auditKey(job.id),JSON.stringify({at:now,state:job.state,error:job.error,attempts:job.attempts,result:job.result,replacement}))
      if (replacement) store.db.prepare("UPDATE jobs SET state='cancelled',result=?,owner=NULL,lease_until=NULL WHERE id=?")
        .run(JSON.stringify(replacement),job.id)
      else store.db.prepare("UPDATE jobs SET state='pending',attempts=max(0,attempts-1),owner=NULL,lease_until=NULL WHERE id=?")
        .run(job.id)
      recovered++
    }
    // Cancel only notices tied to the known identity failure; sent messages and unrelated failures stay intact.
    for (const row of store.db.prepare("SELECT key FROM runtime_state WHERE key LIKE 'directory-recovery:%'").all()) {
      const id=row.key.slice('directory-recovery:'.length),prefix='routine-failed:'+id+':',mailPrefix='business-mail-failed:'+id+':'
      store.db.prepare(`UPDATE deliveries SET state='cancelled',error='Identity outage: original work retained for recovery'
        WHERE state='pending' AND instr(job_id,':after-directory:')=0
          AND (job_id=? OR substr(job_id,1,?)=? OR substr(job_id,1,?)=?)`)
        .run('failed:'+id,prefix.length,prefix,mailPrefix.length,mailPrefix)
    }
    return recovered
  })
}

/** An in-flight job blocked by directory expiry remains retryable without spending a business attempt. */
export function pauseDirectoryJob(store,job,owner,error,now=Date.now()) {
  if (!isDirectoryStale(error)) return false
  store.transaction(()=>{
    const changed=store.db.prepare(`UPDATE jobs SET state='pending',error=?,run_at=?,attempts=max(0,attempts-1),owner=NULL,lease_until=NULL
      WHERE id=? AND state='running' AND owner=?`).run(DIRECTORY_STALE_MESSAGE,now,job.id,owner).changes
    if (changed && !store.state(auditKey(job.id))) store.state(auditKey(job.id),JSON.stringify({at:now,state:'running',error:DIRECTORY_STALE_MESSAGE,attempts:job.attempts,result:job.result}))
  })
  return true
}

/** Empty periodic schedule jobs scan the same durable due queue; only the newest unexecuted scan is needed. */
export function coalesceDirectorySchedules(store) {
  return store.transaction(()=>{
    const rows=store.db.prepare(`SELECT * FROM jobs WHERE state='pending' AND source='system' AND user_id='system:coo'
      AND event_id LIKE 'routine:schedule:%' AND (attempts=0 OR error=?) ORDER BY run_at DESC,rowid DESC`).all(DIRECTORY_STALE_MESSAGE)
    const scans=rows.filter(row=>{
      let value
      try {value=JSON.parse(row.prompt)} catch {return false /* Malformed jobs retain their own failure path. */}
      return value.action==='schedule' && value.options && typeof value.options==='object' && !Array.isArray(value.options)
        && Object.keys(value.options).length===0 && Object.keys(value).every(key=>['action','options'].includes(key))
    })
    for (const row of scans.slice(1)) store.db.prepare("UPDATE jobs SET state='cancelled',result=? WHERE id=?")
      .run(JSON.stringify({reason:'Periodic due scan superseded',replacement_job_id:scans[0].id}),row.id)
    return scans.length>1?scans.length-1:0
  })
}
