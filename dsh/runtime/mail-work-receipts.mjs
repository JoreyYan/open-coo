/** Confirm an uncertain mail-created task from its exact durable source and ERP business identity. */
import {isBusinessMailJob} from './business-mail.mjs'

const title=value=>typeof value==='string'?value.replace(/\s+/gu,' ').trim():''
const text=value=>typeof value==='string'?value.trim():''
const sourceEvent=job=>JSON.parse(job.context_json).mail_event_id??job.event_id

/** A source read can confirm one task; a missing, ambiguous or unrelated row never releases the write lock. */
export function mailTaskReceipt(value,args,job) {
  if (!isBusinessMailJob(job) || !args || !title(args.title)) return null
  const context=JSON.parse(job.context_json),event=sourceEvent(job),source=value?.source
  if (source?.kind!=='email' || source.message_id!==event || source.mail_ref!==context.mail_ref
    || source.mailbox!==context.mailbox_address || !Array.isArray(value.tasks)) return null
  const expectedRef=((args.ref??'')+'\n'+event).trim()
  const matches=value.tasks.filter(row=>row && /^T-\d{8}-\d+$/.test(row.task_no??'')
    && ['open','proposed','done','dropped'].includes(row.status)
    && title(row.title)===title(args.title) && text(row.owner)===text(args.owner) && text(row.ref)===expectedRef)
  return matches.length===1?{...matches[0],reused:true,verified:true}:null
}

/** Reconcile only mail-task writes belonging to the exact message whose authenticated context was read. */
export function reconcileMailTaskEffects(store,job,value) {
  if (!isBusinessMailJob(job)) return []
  const settled=[]
  for (const pending of store.unresolvedEffects()) {
    if (!pending.request_json) continue
    const request=JSON.parse(pending.request_json),original=store.job(request.job_id)
    if (request.name!=='add_task' || !original || !isBusinessMailJob(original)
      || sourceEvent(original)!==sourceEvent(job)) continue
    const receipt=mailTaskReceipt(value,request.args,original)
    if (!receipt) continue
    store.finishEffect(pending.id,receipt)
    settled.push(receipt)
  }
  return settled
}
