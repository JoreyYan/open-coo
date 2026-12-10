/** One-shot Python IPC reuses business operations without launching the COO app. */
import { spawn } from 'node:child_process'
import { createHash } from 'node:crypto'
import { fileURLToPath } from 'node:url'
import { StringDecoder } from 'node:string_decoder'

/** A worker reports not_started only when it made no business mutation request. */
export class BusinessOperationError extends Error {
  constructor(message,effectState,details) {super(message);this.effectState=effectState;this.details=details}
}

/** Mail credentials are forwarded only to their owning mailbox operation; ERP workers receive neither account. */
export function businessEnvironment(config,request,source=process.env) {
  const env = {}
  for (const key of ['PATH','SystemRoot','SYSTEMROOT','TEMP','TMP','PATHEXT','HOME','USERPROFILE']) {
    if (source[key] !== undefined) env[key] = source[key]
  }
  Object.assign(env, { ERP_BASE: config.erpUrl, COO_KEY: 'soai-sandbox',
    PYTHONIOENCODING: 'utf-8', COO_SCHED: '0', COO_INGEST: '0',
    COO_ATTACHMENT_CACHE_DIR: config.stateDir + '/attachment-cache' })
  env.COO_MAIL_STATE_DIR=config.stateDir
  env.COO_DELIVERY_BOARD_STATE_DIR=config.stateDir+'/delivery-board'
  if (['matter_tool','matter_verify','matter_context','matter_receipt','matter_recover','task_snapshot','erp_evolver','infra_mcp'].includes(request.operation)) {
    env.SOAI_DSH_STATE=config.stateDir
    env.SOAI_DSH_IDENTITIES=config.identitiesPath
  }
  if (config.sandbox) env.COO_FEISHU_BASE=config.erpUrl+'/open-apis'
  if (config.sandbox) Object.assign(env,{SUPABASE_URL:config.erpUrl,SUPABASE_SERVICE_ROLE_KEY:'soai-sandbox'})
  if (!config.sandbox) {
    for (const key of ['COO_KEY','ERP_TOKEN','SUPABASE_URL','SUPABASE_SERVICE_ROLE_KEY','DEEPSEEK_API_KEY','DEEPSEEK_KEY','DEEPSEEK_BASE','SOAI_ERP_SERVICE_EMAIL',
      'GEMINI_API_KEY','SOAI_GEMINI_MODEL','SOAI_GEMINI_FAST_MODEL','COO_WEB_GEMINI_MODEL','CLAUDE_API_KEY',
      'KINGDEE_BASE_URL','KINGDEE_CLIENT_ID','KINGDEE_CLIENT_SECRET','KINGDEE_IDENTITY','KINGDEE_USERNAME','KINGDEE_ACCOUNT_ID',
      'FEISHU_APP_ID','FEISHU_APP_SECRET','HARNESS_CHAT_ID','HARNESS_OWNERS','QUALITY_OWNER','QUALITY_NG_OWNER','WAREHOUSE_OWNER','COO_RESTRICT_GROUPS']) {
      if (source[key]!==undefined) env[key]=source[key]
    }
    const personalMail=request.operation==='mail' || request.operation==='routine' && request.action==='mail-review'
    for (const [key,value] of Object.entries(source)) if (key.startsWith('COO_') && key!=='COO_SOAI_MAILBOX_JSON'
      && (!key.startsWith('COO_MAIL_') || personalMail || ['COO_MAIL_MAX_BYTES'].includes(key))) env[key]=value
    if ((['business_mail','business_mail_scan','business_mail_work'].includes(request.operation)
      || request.operation==='erp_write' && request.erp_write_principal==='david' && request.erp_write_source_kind==='email'
      || request.operation==='matter_tool' && request.matter_scope==='business-mail')
      && source.COO_SOAI_MAILBOX_JSON!==undefined) {
      env.COO_SOAI_MAILBOX_JSON=source.COO_SOAI_MAILBOX_JSON
    }
    if (['erp_evolver','infra_mcp'].includes(request.operation)) {
      for (const key of ['SOAI_GITHUB_TOKEN','GITHUB_TOKEN','SOAI_GITHUB_REPO','SOAI_UPGRADE_CHAT_ID','SOAI_UPGRADE_PROBE_DELAY_SEC','SOAI_ERP_AUTO_MERGE_SEC',
        'SOAI_RAILWAY_TOKEN','SOAI_RAILWAY_PROJECT_ID','SOAI_RAILWAY_ENV_ID',
        'SOAI_SUPABASE_PAT','SOAI_SUPABASE_PROJECT_REF',
        'SOAI_VERCEL_TOKEN','SOAI_VERCEL_PROJECT_ID','SOAI_VERCEL_TEAM_ID']) {
        if (source[key]!==undefined) env[key]=source[key]
      }
    }
    env.SOAI_DAVID_AUTONOMY=config.davidAutonomy?'on':'off'
    env.COO_SCHED='0';env.COO_INGEST='0'
    if (request.operation==='routine') {
      if (request.action==='group-progress' && config.davidAutonomy && source.AI_ACCESS_TOKEN)
        env.AI_ACCESS_TOKEN=source.AI_ACCESS_TOKEN
      env.SOAI_INTERNAL_KEY=source.SOAI_INTERNAL_KEY
      env.SOAI_RUNTIME_BASE=`http://127.0.0.1:${config.port}`
      env.SOAI_TRANSPORT_BASE=new URL(config.feishuSendUrl).origin
      env.SOAI_DSH_STATE=config.stateDir
      env.SOAI_DSH_IDENTITIES=config.identitiesPath
    }
  }
  env.SOAI_ERP_WRITE=config.erpWrite?'on':'off'
  env.SOAI_MATTER_WORK=config.matterWork?'on':'off'
  for (const key of ['SOAI_MATTER_POLL_SECONDS','SOAI_MATTER_POLL_BATCH']) {
    if (source[key]!==undefined) env[key]=source[key]
  }
  env.SOAI_ERP_SERVICE_EMAIL=config.erpWriteDavidEmail??'david.zhang@example.com'
  env.COO_MAIL_STATE_DIR=config.stateDir
  return env
}

/** Keep company credentials and local .env files outside the sandbox child. */
export async function businessCall(config, request, signal) {
  const env=businessEnvironment(config,request)
  const child = spawn(config.pythonPath, [fileURLToPath(new URL('../worker.py',import.meta.url))],
    { env, cwd: config.stateDir, windowsHide: true, stdio: ['pipe','pipe','pipe'] })
  let output = '', diagnostic = '',bytes=0,oversized=false
  const decoder=new StringDecoder('utf8')
  child.stdout.on('data', data => {
    bytes+=data.length
    if (bytes>config.maxIpcBytes) {oversized=true;child.kill();return}
    output+=decoder.write(data)
  })
  child.stderr.on('data', data => { diagnostic = (diagnostic + data).slice(-4096) })
  const abort = () => child.kill()
  signal?.addEventListener('abort', abort, { once: true })
  if (signal?.aborted) child.kill()
  try {
    await new Promise((resolve,reject) => {
      child.once('error', reject)
      child.once('close', code => code === 0 ? resolve() : reject(new Error('Business worker failed: '+diagnostic)))
      child.stdin.on('error', () => {})
      child.stdin.end(JSON.stringify(request))
    })
    if (oversized) throw new Error('Business result exceeds the IPC byte limit')
    output+=decoder.end()
    signal?.throwIfAborted()
    const response = JSON.parse(output)
    if (!response.ok) throw new BusinessOperationError(response.error,response.effect_state,response.details)
    if (response.value?.error || response.value?.success === false) {
      throw new Error(response.value.error || 'ERP operation failed')
    }
    return response.value
  } finally { signal?.removeEventListener('abort', abort) }
}

/** Stable sandbox operation ids let the ERP reconcile writes across process death. */
export function operationId(sessionId, jobId, name, args) {
  if (name==='ensure_quality_issue') return createHash('sha256').update(JSON.stringify([name,args.source_message_id])).digest('hex')
  if (name==='attach_quality_image') return createHash('sha256').update(JSON.stringify([name,args.issue_no,args.message_id,args.resource_key])).digest('hex')
  const stable = name === 'add_task' ? sessionId : jobId
  return createHash('sha256').update(JSON.stringify([stable,name,args])).digest('hex')
}
