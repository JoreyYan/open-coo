/** ERP mutation preparation and execution share only matching, authoritative durable receipts. */
export const ERP_WRITE_TOOLS=new Set(['erp_write_catalog','erp_prepare_write','erp_execute_write','erp_get_write_receipt'])
export const ERP_WRITE_READ_TOOLS=new Set(['erp_write_catalog','erp_get_write_receipt'])

/** A preparation receipt proves that the plan was saved, not that a business row changed. */
export function erpPreparationReceipt(value,operationId) {
  return value?.success===true && value.verified===true && value.state==='prepared'
    && ['confirmed','not_started'].includes(value.effect_state) && /^[a-f0-9-]{36}$/i.test(value.prepared_id??'')
    && /^[a-f0-9]{64}$/.test(value.fingerprint??'') && value.operation_id===operationId
    ?{...value,business_written:false}:null
}

/** Confirm only a matching execution with a real successful business response, never a transport-only acknowledgement. */
export function erpExecutionReceipt(value,args) {
  const data=value?.result?.data
  return value?.success===true && value.verified===true && value.state==='confirmed' && value.submitted===true
    && value.effect_state==='confirmed' && value.prepared_id===args.prepared_id && value.fingerprint===args.fingerprint
    && Number.isInteger(value.result?.http_status) && value.result.http_status>=200 && value.result.http_status<300
    && !(data && typeof data==='object' && (data.error || data.success===false || data.ok===false))
    ?{...value,can_report_success:true}:null
}

/** Only a verified live internal instruction may authorize an approval, payment or manual signoff. */
export function erpHumanInstruction(job) {
  return ['erp','feishu','wecom','browser'].includes(job?.source) && !job.item_id
    && !/^(erp-task:|task-private-reply:|task-reply:|followup:|routine:|coo-review:)/.test(job.event_id??'')
}

function davidWork(config,job,isServiceMail,isReview) {
  const context=job?.context_json?JSON.parse(job.context_json):{}
  const delegated=context.erp_write_grant==='david-v1' && context.erp_write_principal==='david'
    && /^T-\d{8}-\d+$/.test(context.task_no??'') && context.erp_write_task_no===context.task_no
    && /^(erp-task:|task-private-reply:|task-reply:)/.test(job?.event_id??'')
  return Boolean(config.davidAutonomy && (isServiceMail || isReview || delegated))
}

/** David's server write grant applies to his owned autonomous work, not to arbitrary employee requests. */
export function erpDavidJob(config,job,isServiceMail,isReview) {
  return Boolean(config.erpWrite && davidWork(config,job,isServiceMail,isReview))
}

/** The one material-identity GET can use the same owned work grant without enabling ERP mutations. */
export function erpMaterialReadJob(config,job,isServiceMail,isReview,name,args) {
  return name==='erp_get' && args.path==='/api/erp/materials/lookup'
    && davidWork(config,job,isServiceMail,isReview)
}
