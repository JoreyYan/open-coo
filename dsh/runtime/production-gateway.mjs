/** Private transport behind the existing authenticated ERP and Feishu gateway. */
import { createServer } from 'node:http'
import {receiptDiagnostics} from './effect-reconcile.mjs'
import { equalSecret, identity, validate } from './config.mjs'
import { routineActions } from './routines.mjs'
import { checkContinuation } from './group-continuation.mjs'
import { isBusinessMailJob } from './business-mail.mjs'
import { isReviewUser } from './store.mjs'

const check=validate({type:'object',additionalProperties:false,required:['event_id','text'],
  properties:{event_id:{type:'string',minLength:1,maxLength:200},text:{type:'string',minLength:1,maxLength:24000},
    context:{type:'object',additionalProperties:false,properties:{chat_id:{type:'string',minLength:1,maxLength:200},
      chat_type:{enum:['p2p','group']},message_id:{type:'string',pattern:'^om_[A-Za-z0-9_-]+$',maxLength:200},
      parent_id:{type:'string',pattern:'^om_[A-Za-z0-9_-]+$',maxLength:200},
      task_no:{type:'string',pattern:'^T-\\d{8}-\\d+$'},
      origin_session_id:{type:'string',pattern:'^[0-9a-fA-F-]{36}$'}}}}})
const checkRoutine=validate({type:'object',additionalProperties:false,required:['action','event_id'],properties:{
  action:{enum:routineActions},event_id:{type:'string',minLength:1,maxLength:200},
  options:{type:'object',additionalProperties:false,properties:{dry:{type:'boolean'},judge:{type:'boolean'},
    force:{type:'boolean'},chat_id:{type:'string',maxLength:200},chat_name:{type:'string',maxLength:200}}}}})

async function body(req,limit) {
  const chunks=[];let bytes=0
  for await (const chunk of req) {bytes+=chunk.length;if(bytes>limit) throw new Error('Message too large');chunks.push(chunk)}
  return JSON.parse(Buffer.concat(chunks).toString('utf8'))
}

export async function startProductionGateway(config,store,operations) {
  const server=createServer(async(req,res)=>{
    const send=(status,value)=>{res.writeHead(status,{'Content-Type':'application/json','Cache-Control':'no-store'});res.end(JSON.stringify(value))}
    try {
      if (!equalSecret(req.headers['x-soai-internal-key'],process.env.SOAI_INTERNAL_KEY)) return send(403,{error:'Forbidden'})
      const url=new URL(req.url,'http://127.0.0.1')
      if (url.pathname==='/health') return send(200,{ok:true,runtime:'dsh',sandbox:false})
      if (url.pathname==='/ops/panel' && req.method==='GET') return send(200,operations.opsPanel?.()??{ok:true})
      const communicationJob=/^\/communication-jobs\/([^/]+)$/.exec(url.pathname)
      if (communicationJob && req.method==='GET') {
        if (!config.davidAutonomy) return send(403,{error:'David standing communication grant is disabled'})
        const job=store.job(communicationJob[1])
        if (!job || job.state!=='running' || job.lease_until<=Date.now()) return send(403,{error:'No active leased work'})
        const review=job.source==='system' && isReviewUser(job.user_id)
          && job.user_id==='system:coo-review:'+job.event_id.slice('coo-review:'.length)
          && /^coo-review:(?:\d{4}-\d\d-\d\d \d\d:00|(?:ops|risk|erp|self):[A-Za-z0-9._:-]{1,120})$/.test(job.event_id)
        if (!isBusinessMailJob(job) && !review) identity(config,job.user_id)
        return send(200,job)
      }
      if (req.method==='POST' && url.pathname==='/ops-poke') {
        const input=await body(req,config.maxRequestBytes)
        operations.opsPoke?.(input)
        return send(202,{ok:true})
      }
      if (url.pathname==='/waiting-groups' && req.method==='GET') return send(200,{groups:operations.waitingGroups?.()??[]})
      if (req.method==='POST' && url.pathname==='/routines') {
        const input=await body(req,config.maxRequestBytes)
        if (!checkRoutine(input)) return send(400,{error:'Invalid routine'})
        const job=store.accept('system:coo','system',input.event_id,JSON.stringify({action:input.action,options:input.options??{}}))
        operations.onQueued?.()
        return send(202,job)
      }
      const routineJob=/^\/routine-jobs\/([^/]+)$/.exec(url.pathname)
      if (routineJob && req.method==='GET') {
        const job=store.job(routineJob[1])
        return job?.source==='system'?send(200,job):send(404,{error:'Not found'})
      }
      if (req.method==='POST' && url.pathname==='/routine-completion') {
        const input=await body(req,config.maxRequestBytes)
        if (typeof input.job_id!=='string' || typeof input.prompt!=='string' || !input.prompt.trim()
          || !Number.isInteger(input.max_tokens) || input.max_tokens<1 || input.max_tokens>8192) return send(400,{error:'Invalid model request'})
        return send(200,{success:true,text:await operations.routineCompletion(input)})
      }
      const user=identity(config,req.headers['x-soai-user-id'])
      const source=req.headers['x-soai-source']
      if (!['erp','feishu'].includes(source)) return send(400,{error:'Invalid entrance'})
      if (req.method==='GET' && url.pathname==='/board/items') {
        if (source!=='erp' || !user.roles.includes('admin')) return send(403,{error:'Forbidden'})
        return send(200,{items:store.items()})
      }
      if (req.method==='GET' && url.pathname==='/receipts') {
        if (source!=='erp' || !user.roles.includes('admin')) return send(403,{error:'Forbidden'})
        return send(200,{success:true,pending:receiptDiagnostics(store)})
      }
      if (req.method==='POST' && url.pathname==='/group-continuation') {
        const input=await body(req,config.maxRequestBytes)
        if (source!=='feishu' || !checkContinuation(input) || input.speaker!==user.feishuOpenId) return send(400,{error:'Invalid group continuation'})
        return send(200,await operations.groupContinuation(input,user))
      }
      if (req.method==='POST' && url.pathname==='/group-risk-triage') {
        const input=await body(req,config.maxRequestBytes)
        if (source!=='feishu' || typeof input.chat_id!=='string' || typeof input.message_id!=='string' || typeof input.text!=='string') {
          return send(400,{error:'Invalid group risk triage'})
        }
        return send(200,await operations.groupRiskTriage(input,user))
      }
      if (req.method==='POST' && url.pathname==='/erp-upgrade-revise') {
        const input=await body(req,config.maxRequestBytes)
        if (source!=='feishu' || typeof input.upgrade_id!=='string' || typeof input.feedback!=='string') {
          return send(400,{error:'Invalid ERP upgrade revise'})
        }
        const job=operations.erpUpgradeRevise(input,user)
        operations.onQueued?.()
        return send(202,{ok:true,job_id:job.id})
      }
      if (req.method==='POST' && ['/task-reply-context','/task-replies'].includes(url.pathname)) {
        const input=await body(req,config.maxRequestBytes)
        if (source!=='feishu' || typeof input.chat_id!=='string' || !/^oc_[A-Za-z0-9_-]+$/.test(input.chat_id)) {
          return send(400,{error:'Invalid task reply origin'})
        }
        if (url.pathname==='/task-reply-context') return send(200,{questions:operations.taskQuestions(user,input.chat_id)})
        if (!['event_id','message_id','question_id','text'].every(k=>typeof input[k]==='string'&&input[k].length>0&&input[k].length<=24000)
          || !/^om_[A-Za-z0-9_-]+$/.test(input.message_id) || !/^om_[A-Za-z0-9_-]+$/.test(input.question_id)) {
          return send(400,{error:'Invalid task reply evidence'})
        }
          if (input.progress_quote!==undefined && input.progress_quote!==null &&
              (typeof input.progress_quote!=='string' || !input.progress_quote.trim() || input.progress_quote.length>2000 || !input.text.includes(input.progress_quote))) {
            return send(400,{error:'Invalid task progress quote'})
          }
        const replyRes=operations.taskReply(user,input)
        operations.onQueued?.()
        return send(202,replyRes)
      }
      if (req.method==='POST' && url.pathname==='/messages') {
        const input=await body(req,config.maxRequestBytes)
        if (!check(input)) return send(400,{error:'Invalid message'})
        if (input.context?.chat_type==='group' && (source!=='feishu' || !input.context.chat_id || !input.context.message_id)) {
          return send(400,{error:'Group messages require their verified Feishu origin'})
        }
        if (source==='feishu' && config.dualTrack && operations.triageMessage) {
          const prev=store.existingJob(user.id,source,input.event_id)
          if (prev) {
            const prevCtx=prev.context_json?JSON.parse(prev.context_json):{}
            return send(202,{...prev,track:prevCtx.track??'deep',plan_title:prevCtx.plan_title??''})
          }
          const route=await operations.triageMessage(input,user)
          const enriched={...(input.context??{}),track:route.track,is_task_progress:Boolean(route.is_task_progress),
            ...(route.plan_title?{plan_title:route.plan_title}:{})}
          if (route.track==='fast') {
            const baseFastKey=`fast:${user.id}:${input.context?.chat_id??'p2p'}`
            const baseFastSession=store.session(baseFastKey)
            enriched.session_scope=store.isSessionRunning(baseFastSession.id)?`fast-overflow:${user.id}:${input.event_id}`:baseFastKey
          } else {
            const primarySession=store.session(user.id)
            if (store.isSessionRunning(primarySession.id)) {
              enriched.session_scope=`deep-overflow:${user.id}:${input.event_id}`
            }
          }
          const job=store.accept(user.id,source,input.event_id,input.text,Date.now(),null,enriched)
          operations.onQueued?.()
          return send(202,{...job,track:route.track,plan_title:route.plan_title??''})
        }
        const job=store.accept(user.id,source,input.event_id,input.text,Date.now(),null,input.context??null)
        operations.onQueued?.()
        return send(202,job)
      }
      if (req.method==='GET' && url.pathname==='/state') return send(200,{
        has_history:store.jobs(user.id).length>0,
        session:store.session(user.id),items:store.items().filter(i=>operations.canRead(i,user)),
        drafts:store.drafts(user.id),deliveries:store.deliveries(user.id),
        task_work:operations.taskWorkState?.(user)??[],
      })
      const match=/^\/jobs\/([^/]+)$/.exec(url.pathname)
      if (match && req.method==='GET') {
        const job=store.job(match[1])
        return !job || job.user_id!==user.id?send(404,{error:'Not found'}):send(200,job)
      }
      const ack=/^\/deliveries\/([^/]+)\/ack$/.exec(url.pathname)
      if (ack && req.method==='POST') {store.acknowledge(ack[1],user.id);return send(200,{ok:true})}
      return send(404,{error:'Not found'})
    } catch(error) {send(400,{error:error.message})}
  })
  await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(config.port,config.host,resolve)})
  return {url:`http://127.0.0.1:${server.address().port}`,
    close:()=>new Promise((resolve,reject)=>server.close(e=>e?reject(e):resolve()))}
}
