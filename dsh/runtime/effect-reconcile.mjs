/** Settle write receipts left unconfirmed. A business read that proves the write landed finishes the receipt;
 * a read that proves it did not land releases it, so one lost reply never pauses every other write for good.
 * Only writes with a reliable read are settled here; personal mail and the delivery board are left to people. */
import { technicalReceipt, technicalReadArgs } from './technical-documents.mjs'
import { subitemReceipt, subitemReadArgs } from './subitem-applications.mjs'
import { businessMailReceipt } from './business-mail.mjs'
import { erpPreparationReceipt, erpExecutionReceipt } from './erp-write.mjs'
import { docImageReceipt, docImageReadArgs } from './doc-images.mjs'
import { isDeepStrictEqual } from 'node:util'

export const MATTER_WRITES=new Set(['save_matter_plan','link_matter_source','record_matter_summary','verify_matter'])
const taskWrites=new Set([...MATTER_WRITES,'report_task_progress','update_task_assignment','set_task'])

/** Uncertain task writes hold their own conflicting work; progress appends do not depend on a plan receipt. */
export function pendingEffectBlocks(receipt,{name,args,operationId,businessMail,isBusinessMail}) {
  const original=receipt.request_json?JSON.parse(receipt.request_json):null
  if (MATTER_WRITES.has(name) && receipt.id===operationId && original?.name===name) return false
  if (taskWrites.has(original?.name) && /^T-\d{8}-\d+$/.test(original.args?.task_no)) {
    if (original.name==='record_matter_summary') return name==='record_matter_summary' && original.args.task_no===args.task_no
    if (original.name==='report_task_progress') return name==='report_task_progress' && original.args.task_no===args.task_no
    if (MATTER_WRITES.has(original.name) && name==='report_task_progress') return false
    return taskWrites.has(name) && original.args.task_no===args.task_no
  }
  return businessMail.has(original?.name)===isBusinessMail
}

/** The worker recovers the original actor from its immutable local job and checks the stored request. */
export function matterPlanReceipt(value,args,operationId) {
  return matterWriteReceipt(value,args,operationId,'save_matter_plan')
}

/** Recovered source and verification results retain the original tool, actor and complete arguments. */
export function matterWriteReceipt(value,args,operationId,name) {
  if (!MATTER_WRITES.has(name) || value?.name!==name || value.operation_id!==operationId || value.task_no!==args.task_no
    || !isDeepStrictEqual(value.arguments,args) || typeof value.actor_email!=='string' || !value.actor_email.trim()) return null
  if (value.effect_state==='confirmed' && value.result && typeof value.result==='object') return {done:value.result}
  if (value.effect_state==='not_started' && typeof value.reason==='string' && value.reason.trim()) return {absent:value.reason}
  return null
}

function attached(issue,filename,what) {
  if (!issue?.issue_no || !Array.isArray(issue.files)) return null
  const files=issue.files.filter(f=>f.title===filename && f.file_url)
  return files.length?{done:{ok:true,already:true,verified:true,issue_no:issue.issue_no,file:filename,files}}
    :{absent:`议题 ${issue.issue_no} 上没有这份${what}`}
}

export const verifiers={
  save_matter_plan:{
    read:args=>({name:'save_matter_plan',arguments:args}),
    settle:matterPlanReceipt,
    what:'保存事项核验计划',
    silent:true},
  link_matter_source:{read:args=>({name:'link_matter_source',arguments:args}),
    settle:(value,args,id)=>matterWriteReceipt(value,args,id,'link_matter_source'),what:'关联事项原始来源',silent:true},
  record_matter_summary:{read:args=>({name:'record_matter_summary',arguments:args}),
    settle:(value,args,id)=>matterWriteReceipt(value,args,id,'record_matter_summary'),what:'登记跨来源事项汇总',silent:true},
  verify_matter:{read:args=>({name:'verify_matter',arguments:args}),
    settle:(value,args,id)=>matterWriteReceipt(value,args,id,'verify_matter'),what:'核验原事项',silent:true},
  erp_prepare_write:{
    read:(_args,operationId)=>({name:'erp_get_write_receipt',arguments:{operation_id:operationId}}),
    settle:(value,_args,operationId)=>{
      const receipt=erpPreparationReceipt(value,operationId)
      if (receipt) return {done:receipt}
      return value?.success===true && value.verified===true && value.found===false && value.state==='absent'
        && value.effect_state==='not_started' && value.operation_id===operationId
        ?{absent:'ERP已核实没有保存本次准备计划'}:null
    },
    what:'准备ERP写操作'},
  erp_execute_write:{
    read:args=>({name:'erp_get_write_receipt',arguments:{prepared_id:args.prepared_id}}),
    settle:(value,args)=>{
      const receipt=erpExecutionReceipt(value,args)
      if (receipt) return {done:receipt}
      if (value?.prepared_id===args.prepared_id && value.fingerprint===args.fingerprint) {
        if (value.state==='rejected' && value.effect_state==='not_started') {
          return {absent:value.error??'ERP已核实校验拒绝，未修改业务'}
        }
        const status=value.result?.http_status
        if (value.submitted===false && value.business_success===false
          && typeof status==='number' && status>=400 && status<500 && status!==408 && status!==429) {
          return {absent:value.result?.data?.error??value.error??`ERP返回HTTP ${status}校验失败，未修改业务`}
        }
      }
      return null
    },
    what:'执行ERP写操作'},
  insert_feishu_doc_images:{
    read:args=>({name:'get_feishu_doc_images',arguments:docImageReadArgs(args)}),
    settle:(value,args)=>{const receipt=docImageReceipt(value,args);return receipt?{done:receipt}:null},
    what:'嵌入飞书文档原图'},
  send_soai_mail:{
    read:args=>({name:'get_soai_mail_delivery',arguments:{draft_id:args.draft_id}}),
    settle:(value,args)=>{const receipt=businessMailReceipt(value,args);return receipt?{done:receipt}:null},
    what:'发送专用业务邮箱邮件'},
  submit_subitem_application:{
    read:args=>({name:'get_subitem_application',arguments:subitemReadArgs(args)}),
    settle:(value,args)=>{
      const verified=subitemReceipt(value,args)
      if (verified) return {done:verified}
      const expected=subitemReadArgs(args).lookup
      return value?.success===true && value.verified===true && value.found===false && value.state==='absent'
        && value.lookup && Object.keys(expected).every(key=>value.lookup[key]===expected[key])
        ?{absent:'ERP按完整物料规格查不到这份子件申请'}:null
    },
    what:'提交子件承认申请'},
  ensure_quality_issue:{
    read:args=>({name:'get_quality_issue_source',arguments:{source_message_id:args.source_message_id}}),
    // get_quality_issue_source refuses a failed or capped ERP list, so found=false is a real absence.
    settle:value=>value?.found && value?.verified?{done:{success:true,verified:true,reused:true,issue:value.issue}}
      :value?.found===false?{absent:'ERP 按来源消息查不到这个品质议题'}:null,
    what:'开品质议题'},
  attach_file_to_issue:{
    read:args=>({name:'get_quality_issue',arguments:{issue_no:args.issue_no}}),
    settle:(value,args)=>attached(value,args.file_name,'附件'),
    what:'给品质议题挂附件'},
  attach_quality_image:{
    read:args=>({name:'get_quality_issue',arguments:{issue_no:args.issue_no}}),
    settle:(value,args)=>attached(value,args.message_id+'-'+args.resource_key+'.jpg','原图'),
    what:'给品质议题挂原图'},
  revise_quality_issue:{
    read:args=>({name:'get_quality_issue',arguments:{issue_no:args.issue_no}}),
    settle:(value,args)=>{
      if (!value?.issue_no) return null
      if (value.description===args.description && value.files?.some(f=>f.source_message_id===args.source_message_id)) {
        return {done:{success:true,verified:true,issue:value,document_sync:{verified:false,reason:'描述已核实，文档同步回执待核对'},
          notification_sync:{verified:false}}}
      }
      return value.description!==args.description?{absent:`议题 ${value.issue_no} 的描述还不是这次要改的内容`}:null
    },
    what:'修订品质议题描述'},
  attach_file_to_technical_documents:{
    read:args=>({name:'get_technical_documents',arguments:technicalReadArgs(args)}),
    settle:(value,args)=>{
      if (!value) return null
      const verified=technicalReceipt(value,args)
      // verification is null only when the read compared the source file and found no matching effective document.
      return verified?{done:verified}:'verification' in value && value.verification===null?{absent:'ERP 里没有和原文件一致的这份技术资料'}:null
    },
    what:'归档技术资料'},
}

/** A receipt is checked only after its job stopped and a grace period passed, so an in-flight write is never judged. */
export function settleable(pending,job,now,graceMs) {
  if (!pending.request_json) return null
  const request=JSON.parse(pending.request_json)
  if (!verifiers[request.name] || job?.state==='running') return null
  const at=request.at??job?.run_at??0
  return now-at>=graceMs?request:null
}

/** Administrator diagnostics omit tool arguments, body text, credentials and stored result values. */
export function receiptDiagnostics(store,now=Date.now()) {
  return store.unresolvedEffects().map(pending=>{
    const request=pending.request_json?JSON.parse(pending.request_json):{},job=request.job_id?store.job(request.job_id):null
    return {operation_id:pending.id,tool:request.name??null,task_no:request.args?.task_no??null,
      job_id:request.job_id??null,job_state:job?.state??null,age_ms:Math.max(0,now-(request.at??job?.run_at??now)),
      automatic_recovery:Boolean(verifiers[request.name]),task_scoped:taskWrites.has(request.name)&&/^T-\d{8}-\d+$/.test(request.args?.task_no)}
  })
}
