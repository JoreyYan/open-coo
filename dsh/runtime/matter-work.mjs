/** Validate company-matter evidence and preserve code-owned verification receipts. */
import {BusinessOperationError,operationId} from './business.mjs'

export const MATTER_READ_TOOLS=new Set(['get_matter_context','list_people_matters'])
export const MATTER_TOOLS=new Set([...MATTER_READ_TOOLS,'save_matter_plan','link_matter_source','record_matter_summary','verify_matter'])
const states=new Set(['satisfied','incomplete','unverifiable','unplanned'])
const object=value=>value!==null && typeof value==='object' && !Array.isArray(value)
const text=value=>typeof value==='string' && value.length>0

/** A plan with an uncertain write receipt prevents verification against the previous plan. */
export function hasPendingMatterPlan(store,taskNo) {
  return Boolean(store.db.prepare(`SELECT 1 FROM effects WHERE state='pending'
    AND json_extract(request_json,'$.name')='save_matter_plan'
    AND json_extract(request_json,'$.args.task_no')=?`).get(taskNo))
}

function requireSettledPlan(store,taskNo) {
  if (hasPendingMatterPlan(store,taskNo)) throw new Error(taskNo+' 的计划写入回执正在核验，暂不按旧计划闭环或催办；可继续查询资料和联系同事')
}

function verification(value) {
  if (!object(value) || !states.has(value.state) || !Array.isArray(value.unmet_criteria)
    || value.unmet_criteria.some(item=>!object(item) || !text(item.id) || !text(item.reason))) {
    throw new Error('Invalid matter verification result')
  }
}

/** Require a summary for the original task; a missing schema is never an empty workload. */
export function assertMatterSummary(value,taskNo) {
  if (!object(value) || value.task_no!==taskNo || !Number.isSafeInteger(value.revision) || value.revision<0
    || !text(value.task_fingerprint) || !text(value.evidence_fingerprint)) throw new Error('Invalid matter summary for '+taskNo)
  verification(value.verification)
  return value
}

/** Check times do not create new business evidence or restart autonomous work. */
export function stableMatterSummary(value) {
  const {checked_at,...verified}=value.verification
  return {...value,verification:verified}
}

/** A task turn receives the complete goal and its own relationships, not another task's context. */
export function assertMatterContext(value,taskNo) {
  if (!object(value) || value.schema_version!==1 || !object(value.task) || value.task.task_no!==taskNo
    || !object(value.matter) || value.matter.task_no!==taskNo || !Number.isSafeInteger(value.matter.revision)
    || !text(value.task_fingerprint) || !Array.isArray(value.events) || !Array.isArray(value.parties)) {
    throw new Error('Invalid matter context for '+taskNo)
  }
  return value
}

/** Only a confirmed service result for this task and operation may report objective closure. */
export function assertMatterResult(value,taskNo,id) {
  if (!object(value) || value.schema_version!==1) throw new Error('Invalid matter result')
  assertMatterContext(value.context,taskNo)
  verification(value.verification)
  const closure=value.closure
  if (!object(closure) || closure.task_no!==taskNo || closure.operation_id!==id
    || closure.effect_state!=='confirmed' || typeof closure.closed!=='boolean'
    || !['open','proposed','done','dropped'].includes(closure.status)) throw new Error('Unconfirmed matter closure receipt')
  if (closure.closed && (closure.status!=='done' || value.context.task.status!=='done'
    || value.verification.state!=='satisfied')) throw new Error('Matter closure lacks satisfied business evidence')
  return value
}

/** Retry an uncertain verification with its original operation id; never replay an untracked close. */
export const matterVerificationId=(job,taskNo)=>operationId(job.session_id,job.id,'matter_verify',{task_no:taskNo,close:true})

/** Replay the original operation id against current task state, including after a confirmed close. */
export async function verifyMatterWork(store,job,binding,taskNo,call,signal) {
  requireSettledPlan(store,taskNo)
  const args={task_no:taskNo,close:true},id=matterVerificationId(job,taskNo)
  store.beginEffect(id,{name:'verify_matter',args,user_id:job.user_id,job_id:job.id,at:Date.now()})
  try {
    const value=assertMatterResult(await call({operation:'matter_verify',...args,operation_id:id,binding,
      matter_scope:'employee',matter_job_id:job.id,matter_event_id:job.event_id,principal_id:job.user_id},signal),taskNo,id)
    store.finishEffect(id,value)
    return value
  } catch(error) {
    if (error instanceof BusinessOperationError && error.effectState==='not_started') store.rejectEffect(id,error.message)
    throw error
  }
}

/** A dedicated COO reminder first rechecks the task; an unavailable source never becomes a nudge. */
export async function verifyMatterNotification(store,job,binding,taskNo,notificationKey,call,signal) {
  requireSettledPlan(store,taskNo)
  const args={task_no:taskNo,close:true}
  const id=operationId(job.session_id,job.id,'coo_notify_verify',{task_no:taskNo,notification_key:notificationKey})
  let result
  store.beginEffect(id,{name:'verify_matter',args,user_id:job.user_id,job_id:job.id,at:Date.now()})
  try {
    result=assertMatterResult(await call({operation:'matter_tool',name:'verify_matter',arguments:args,
      operation_id:id,binding,matter_scope:'review',matter_job_id:job.id,matter_event_id:job.event_id,
      principal_id:job.user_id},signal),taskNo,id)
    store.finishEffect(id,result)
  } catch(error) {
    if (error instanceof BusinessOperationError && error.effectState==='not_started') store.rejectEffect(id,error.message)
    throw error
  }
  if (result.closure.closed || ['done','dropped'].includes(result.context.task.status)) return {...result,notify_allowed:false}
  if (result.verification.state==='satisfied') throw new Error('业务条件已满足但原任务尚未读回闭环，不能继续催办')
  if (result.verification.state==='unverifiable') throw new Error('业务来源尚未核验，先处理具体证据缺口，不发送笼统催办：'+JSON.stringify(result.verification.unmet_criteria))
  if (result.verification.state==='unplanned') throw new Error('尚未登记原业务目标的核验条件，先读取事项并完善计划，不发送笼统催办')
  return {...result,notify_allowed:true}
}
