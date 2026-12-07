/** Strict sandbox configuration and fresh identity checks for every operation. */
import { readFileSync } from 'node:fs'
import { isAbsolute } from 'node:path'
import { timingSafeEqual } from 'node:crypto'
import { DirectoryStaleError } from './directory-outage.mjs'
import Ajv from 'ajv'

const ajv = new Ajv({ allErrors: true })
const userSchema = { type:'object', additionalProperties:false,
  required:['id','email','name','roles','tokens','feishuOpenId','active'], properties:{
    id:{type:'string',minLength:1}, email:{type:'string',pattern:'^(?:|\\S+@\\S+\\.\\S+)$'},
    emails:{type:'array',items:{type:'string',pattern:'^\\S+@\\S+\\.\\S+$'},uniqueItems:true},
    name:{type:'string',minLength:1}, roles:{type:'array',items:{type:'string'}},
    tokens:{type:'object',additionalProperties:false,required:['browser','erp'],properties:{
      browser:{type:'string',minLength:16}, erp:{type:'string',minLength:16}}},
    feishuOpenId:{type:'string',minLength:1}, active:{type:'boolean'} } }
const validateUsers = ajv.compile({type:'array',minItems:1,items:userSchema})
const properties = {
  sandbox:{const:true},host:{const:'127.0.0.1'},port:{type:'integer',minimum:0,maximum:65535},
  stateDir:{type:'string'},identitiesPath:{type:'string'},pythonPath:{type:'string'},
  erpUrl:{type:'string'},llmUrl:{type:'string'},feishuSendUrl:{type:'string'},
  feishuVerificationToken:{type:'string',minLength:16},model:{type:'string',minLength:1},
  modelMode:{enum:['replay','live']},
}
for (const key of ['pollMs','leaseMs','retryMs','maxAttempts','followupMs','turnTimeoutMs','maxIpcBytes','maxRequestBytes']) {
  properties[key] = {type:'integer',minimum:1}
}
properties.taskSyncMs={type:'integer',minimum:1}
// Optional model tuning. Tool-free text steps use fastModel without thinking;
// 393216 (384K) is DeepSeek's documented output ceiling.
properties.fastModel={type:'string',minLength:1}
properties.reasoningEffort={enum:['off','low','high','max']}
properties.maxOutputTokens={type:'integer',minimum:1,maximum:393216}
// First-batch switches; omitted means off, so sandboxes keep their existing behaviour.
properties.completionGate={type:'boolean'}
properties.gateMaxSteps={type:'integer',minimum:1,maximum:5}
properties.taskMaxRounds={type:'integer',minimum:1,maximum:1000}
properties.llmRetries={type:'integer',minimum:0,maximum:10}
properties.modelQuotaCheckMs={type:'integer',minimum:1000}
properties.repeatReminder={type:'boolean'}
properties.timeContext={type:'boolean'}
// COO review lane: hourly review in its own lane, meetings, and the digest recipient (name, id or email).
properties.cooReview={type:'boolean'}
// Observe: the review judges as usual but its outward actions are only recorded. Its own effort and time limit
// keep an hourly review from running into the general turn limit.
properties.cooReviewObserve={type:'boolean'}
properties.cooReviewReasoningEffort={enum:['off','low','high','max']}
properties.cooReviewTurnTimeoutMs={type:'integer',minimum:1}
properties.cooMeetings={type:'boolean'}
properties.cooReviewHours={type:'array',minItems:1,maxItems:24,uniqueItems:true,items:{type:'integer',minimum:0,maximum:23}}
properties.cooDigestTo={type:'string',minLength:1}
// Quiet hours (China time) for proactive messages, e.g. 21:00-08:30; replies to live messages are not held.
properties.quietHours={type:'string',pattern:'^([01]\\d|2[0-3]):[0-5]\\d-([01]\\d|2[0-3]):[0-5]\\d$'}
// Unconfirmed write receipts: how often they are checked (default 5 min) and how old one must be (default 10 min).
properties.effectReconcileMs={type:'integer',minimum:1}
properties.effectGraceMs={type:'integer',minimum:1}
properties.businessMail={type:'boolean'}
properties.businessMailPollMs={type:'integer',minimum:1000}
properties.businessMailBatchSize={type:'integer',minimum:1,maximum:100}
properties.businessMailReasoningEffort={enum:['off','low','high','max']}
properties.businessMailTurnTimeoutMs={type:'integer',minimum:1}
properties.taskSyncCacheMs={type:'integer',minimum:0,maximum:300000}
// Concurrent work lanes: a person's live messages, dedicated mailbox work, and background continuations.
properties.chatConcurrency={type:'integer',minimum:1,maximum:8}
properties.mailConcurrency={type:'integer',minimum:1,maximum:4}
properties.backgroundConcurrency={type:'integer',minimum:1,maximum:4}
properties.davidAutonomy={type:'boolean'}
properties.responsibilities={type:'object',required:['quality','warehouse'],additionalProperties:false,
  properties:{quality:{type:'string',minLength:1},warehouse:{type:'string',minLength:1}}}
properties.erpWrite={type:'boolean'}
properties.matterWork={type:'boolean'}
properties.closureReviewBatch={type:'integer',minimum:1,maximum:20}
properties.erpWriteDavidEmail={type:'string',pattern:'^\\S+@\\S+\\.\\S+$'}
properties.wecomChat={type:'boolean'}
properties.wecomAccountOwner={type:'string'}
properties.wecomStreamMaxAgeMs={type:'integer',minimum:1000,maximum:540000}
// Tool-result pruner budgets and session-scoped Python execution with authorized tool bridge.
properties.toolPruneThresholdChars={type:'integer',minimum:1024,maximum:2000000}
properties.toolPruneHeadChars={type:'integer',minimum:0,maximum:1900000}
properties.toolPruneTailChars={type:'integer',minimum:0,maximum:1900000}
properties.pythonExec={type:'boolean'}
properties.pythonExecTimeoutMs={type:'integer',minimum:1000,maximum:300000}
properties.pythonExecMaxToolCalls={type:'integer',minimum:1,maximum:500}
properties.subagents={type:'boolean'}
properties.subagentTimeoutMs={type:'integer',minimum:1000,maximum:300000}
properties.subagentModel={type:'string',minLength:1}
properties.subagentArgonModel={type:'string',minLength:1}
properties.subagentParallelism={type:'integer',minimum:1,maximum:20}
// Primary LLM provider and optional Gemini -> DeepSeek automatic quota fallback.
properties.provider={type:'string',minLength:1}
properties.geminiEnabled={type:'boolean'}
properties.fallbackProvider={type:'string',minLength:1}
properties.fallbackModel={type:'string',minLength:1}
properties.fallbackFastModel={type:'string',minLength:1}
properties.geminiCooldownMs={type:'integer',minimum:1000,maximum:86400000}
properties.dualTrack={type:'boolean'}
properties.backgroundProvider={type:'string',minLength:1}
properties.backgroundModel={type:'string',minLength:1}
properties.backgroundReasoningEffort={enum:['off','low','high','max']}
properties.opsStream={type:'boolean'}
properties.opsStreamPollMs={type:'integer',minimum:2000,maximum:3600000}
properties.erpEvolver={type:'boolean'}
properties.mainChatId={type:'string'}
const optional=new Set(['taskSyncMs','fastModel','reasoningEffort','maxOutputTokens',
  'completionGate','gateMaxSteps','taskMaxRounds','llmRetries','modelQuotaCheckMs','repeatReminder','timeContext',
  'cooReview','cooReviewObserve','cooReviewReasoningEffort','cooReviewTurnTimeoutMs','cooMeetings','cooReviewHours','cooDigestTo','quietHours','effectReconcileMs','effectGraceMs','closureReviewBatch',
  'businessMail','businessMailPollMs','businessMailBatchSize','businessMailReasoningEffort','businessMailTurnTimeoutMs','taskSyncCacheMs','chatConcurrency','mailConcurrency','backgroundConcurrency','davidAutonomy','responsibilities','erpWrite','erpWriteDavidEmail','matterWork',
  'wecomChat','wecomAccountOwner','wecomStreamMaxAgeMs',
  'toolPruneThresholdChars','toolPruneHeadChars','toolPruneTailChars',
  'pythonExec','pythonExecTimeoutMs','pythonExecMaxToolCalls','subagents','subagentTimeoutMs','subagentModel','subagentArgonModel','subagentParallelism',
  'provider','geminiEnabled','fallbackProvider','fallbackModel','fallbackFastModel','geminiCooldownMs','dualTrack',
  'backgroundProvider','backgroundModel','backgroundReasoningEffort',
  'opsStream','opsStreamPollMs','erpEvolver','mainChatId'])
const validateConfig = ajv.compile({type:'object',additionalProperties:false,required:Object.keys(properties).filter(k=>!optional.has(k)),properties})

export function assertLocalUrl(value) {
  const url = new URL(value)
  if (url.protocol !== 'http:' || url.hostname !== '127.0.0.1' || url.username || url.password) {
    throw new Error('Sandbox URLs must use http://127.0.0.1')
  }
  return url
}

function validateToolPruneBudgets(config) {
  const threshold = config.toolPruneThresholdChars ?? 160000
  const head = config.toolPruneHeadChars ?? 120000
  const tail = config.toolPruneTailChars ?? 32000
  if (head + 37 + tail > threshold) {
    throw new Error('Invalid toolPrune budgets: head + marker + tail must not exceed threshold')
  }
}

export function readConfig(path) {
  const config = JSON.parse(readFileSync(path,'utf8'))
  if (!validateConfig(config)) throw new Error('Invalid sandbox config: '+ajv.errorsText(validateConfig.errors))
  validateToolPruneBudgets(config)
  for (const key of ['stateDir','identitiesPath','pythonPath']) {
    if (!isAbsolute(config[key])) throw new Error(key+' must be an absolute path')
  }
  for (const key of ['erpUrl','llmUrl','feishuSendUrl']) assertLocalUrl(config[key])
  if (config.leaseMs < 3*config.pollMs) throw new Error('leaseMs must cover at least three polls')
  identities(config)
  return config
}

export function identities(config) {
  const directory = JSON.parse(readFileSync(config.identitiesPath,'utf8'))
  if (!config.sandbox && (!Number.isFinite(directory.updated_at) || Date.now()-directory.updated_at>config.identityMaxAgeMs)) {
    throw new DirectoryStaleError()
  }
  const users = config.sandbox ? directory : directory.users
  if (!validateUsers(users)) throw new Error('Invalid identity directory')
  for (const key of ['id','email','feishuOpenId']) {
    const values=users.map(u=>u[key]).filter(Boolean)
    if (new Set(values).size !== values.length) throw new Error('Duplicate identity '+key)
  }
  const tokens=users.flatMap(u=>Object.values(u.tokens))
  if (new Set(tokens).size !== tokens.length) throw new Error('Tokens must be unique across users and entrances')
  return users
}

export function identity(config, userId) {
  const user=identities(config).find(u=>u.id===userId && u.active)
  if (!user) throw new Error('Identity is unavailable or revoked')
  return user
}

export function equalSecret(left,right) {
  const a=Buffer.from(left ?? ''),b=Buffer.from(right ?? '')
  return a.length===b.length && timingSafeEqual(a,b)
}

export function authenticate(config, source, token) {
  const user=identities(config).find(u=>u.active && equalSecret(u.tokens[source],token))
  if (!user) throw new Error('Authentication failed')
  return user
}

export const validate = schema => ajv.compile(schema)

/** Production keeps the runtime private and accepts only the authenticated COO transport. */
export function readProductionConfig(path) {
  const config=JSON.parse(readFileSync(path,'utf8'))
  if (config.sandbox!==false || config.host!=='127.0.0.1' || config.modelMode!=='live') throw new Error('Invalid production mode')
  const normalized={...config,sandbox:true,erpUrl:'http://127.0.0.1',llmUrl:'http://127.0.0.1'}
  delete normalized.identityMaxAgeMs
  if (!validateConfig(normalized)) throw new Error('Invalid production configuration')
  validateToolPruneBudgets(config)
  if (!Number.isSafeInteger(config.identityMaxAgeMs) || config.identityMaxAgeMs<1000) throw new Error('Invalid directory lifetime')
  for (const key of ['stateDir','identitiesPath','pythonPath']) if (!isAbsolute(config[key])) throw new Error(key+' must be absolute')
  for (const key of ['erpUrl','llmUrl']) {
    const url=new URL(config[key])
    if (url.protocol!=='https:' || url.username || url.password) throw new Error(key+' requires HTTPS')
  }
  assertLocalUrl(config.feishuSendUrl)
  if (config.leaseMs<3*config.pollMs) throw new Error('Invalid lease duration')
  for (const key of ['SOAI_INTERNAL_KEY','DEEPSEEK_API_KEY','COO_KEY']) if (!process.env[key]) throw new Error(key+' is required')
  identities(config)
  return config
}
