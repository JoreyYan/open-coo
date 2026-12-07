/** WeCom's authenticated callback channel, with durable intake and acknowledged outbound receipts. */
import {createHash} from 'node:crypto'
import {selectedWecomAccount} from './wecom-account.mjs'

const hash=value=>createHash('sha256').update(value).digest('hex')
const identifier=value=>typeof value==='string' && value.length>0 && value.length<=512 && !/[\s\u0000-\u001f\u007f]/u.test(value)
const silentLogger={debug(){},info(){},warn(){},error(){}}
const INITIAL='收到，正在核对身份并处理。'
const UNBOUND='你的企业微信身份尚未绑定到公司账号，请联系管理员绑定后再交办。'
const UNSUPPORTED='当前企业微信入口仅支持文字交办，暂不能读取图片、文件、语音或视频。请把需要处理的事项用文字说明。'
const OVERSIZED='处理结果超过企业微信单条消息长度限制，完整结果已保留，尚未在此发送。请要求拆分结果或联系管理员处理。'
const unsupportedTypes=['image','file','mixed','voice','video']

function inbound(frame,account,maxBytes,type='text') {
  const body=frame?.body
  if (frame?.cmd!=='aibot_msg_callback' || body?.msgtype!==type || body.aibotid!==account.bot_id
    || !identifier(frame.headers?.req_id) || !identifier(body.msgid) || !identifier(body.from?.userid)
    || !['single','group'].includes(body.chattype)) throw new Error('invalid_callback')
  if (type==='text' && (typeof body.text?.content!=='string' || !body.text.content.trim()
    || Buffer.byteLength(body.text.content)>maxBytes)) throw new Error('invalid_callback')
  if (body.chattype==='group'?!identifier(body.chatid):body.chatid!==undefined && !identifier(body.chatid)) {
    throw new Error('invalid_callback_chat')
  }
  const message={bot_id:account.bot_id,message_id:body.msgid,wecom_user_id:body.from.userid,
    chat_type:body.chattype==='group'?'group':'p2p',chat_id:body.chattype==='group'?body.chatid:body.from.userid,
    text:type==='text'?body.text.content:'[unsupported:'+type+']'}
  const eventId='wecom:'+hash(account.bot_id+'\0'+body.msgid)
  const fingerprint=hash(JSON.stringify([message,type,type==='text'?null:body[type]]))
  return {...message,event_id:eventId,fingerprint,req_id:frame.headers.req_id,
    stream_id:'soai_'+hash(eventId).slice(0,40),received_at:Date.now()}
}

function contextOf(row) {
  return {wecom_bot_id:row.bot_id,wecom_user_id:row.wecom_user_id,chat_id:row.chat_id,chat_type:row.chat_type,
    message_id:row.message_id,req_id:row.req_id,stream_id:row.stream_id,received_at:row.received_at}
}

/** Start only the explicitly configured bot; fake clients exercise the same persistence and acknowledgement paths. */
export async function startWecomChat({config,store,resolveUser,onQueued,clientFactory}) {
  if (!config.wecomChat) return {deliver:async()=> 'held',close:async()=>{},status:()=>({enabled:false,authenticated:false,kicked:false})}
  const account=selectedWecomAccount(config)
  if (config.sandbox!==false || !Number.isSafeInteger(config.wecomStreamMaxAgeMs)
    || config.wecomStreamMaxAgeMs<1 || config.wecomStreamMaxAgeMs>600000
    || !Number.isSafeInteger(config.retryMs) || config.retryMs<1
    || !Number.isSafeInteger(config.maxRequestBytes) || config.maxRequestBytes<1) throw new Error('Invalid WeCom production configuration')
  const db=store.db
  db.exec(`CREATE TABLE IF NOT EXISTS wecom_chat_inbound (
    event_id TEXT PRIMARY KEY,bot_id TEXT NOT NULL,message_id TEXT NOT NULL,fingerprint TEXT NOT NULL,
    wecom_user_id TEXT NOT NULL,chat_id TEXT NOT NULL,chat_type TEXT NOT NULL,text TEXT NOT NULL,
    req_id TEXT NOT NULL,stream_id TEXT NOT NULL,received_at INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'received',user_id TEXT,job_id TEXT,next_attempt_at INTEGER NOT NULL DEFAULT 0,
    UNIQUE(bot_id,message_id));
    CREATE TABLE IF NOT EXISTS wecom_chat_send (
      bot_id TEXT NOT NULL,delivery_key TEXT NOT NULL,event_id TEXT NOT NULL,fingerprint TEXT NOT NULL,
      destination TEXT NOT NULL,mode TEXT NOT NULL,state TEXT NOT NULL,receipt_json TEXT,
      created_at INTEGER NOT NULL,updated_at INTEGER NOT NULL,PRIMARY KEY(bot_id,delivery_key));`)
  const previous=JSON.parse(store.state('wecom:status')??'null')
  let closed=false,authenticated=false,kicked=previous?.bot_id===account.bot_id && previous.kicked===true
  let connection=kicked?'kicked':'connecting',lastError=null,errorCode=null,errorType=null,client,timer,processing=false
  db.prepare("UPDATE wecom_chat_inbound SET next_attempt_at=0 WHERE bot_id=? AND state='received'").run(account.bot_id)
  const live=new Set(),working=new Set(),tasks=new Set()
  let stopWaiting
  const stopped=new Promise(resolve=>{stopWaiting=resolve})
  const get=id=>db.prepare('SELECT * FROM wecom_chat_inbound WHERE event_id=? AND bot_id=?').get(id,account.bot_id)
  function status() {
    return {enabled:true,bot_id:account.bot_id,authenticated,kicked,connection,last_error:lastError,error_code:errorCode,error_type:errorType,
      queued:db.prepare("SELECT count(*) n FROM wecom_chat_inbound WHERE bot_id=? AND state='queued'").get(account.bot_id).n,
      unbound:db.prepare("SELECT count(*) n FROM wecom_chat_inbound WHERE bot_id=? AND state='unbound'").get(account.bot_id).n,
      unknown_deliveries:db.prepare("SELECT count(*) n FROM wecom_chat_send WHERE bot_id=? AND state IN ('sending','unknown')").get(account.bot_id).n,
      updated_at:Date.now()}
  }
  function publish() {store.state('wecom:status',JSON.stringify(status()))}
  function track(promise) {
    tasks.add(promise)
    promise.finally(()=>tasks.delete(promise)).catch(()=>{})
    return promise
  }
  function ready() {return !closed && !kicked && authenticated && client?.isConnected===true}
  function modeFor(row) {
    return live.has(row.event_id) && Date.now()-row.received_at<config.wecomStreamMaxAgeMs?'stream':'message'
  }
  async function send(key,row,text,{initial=false}={}) {
    const fingerprint=hash(JSON.stringify([row.event_id,row.chat_id,row.chat_type,text,initial]))
    const previous=db.prepare('SELECT * FROM wecom_chat_send WHERE bot_id=? AND delivery_key=?').get(account.bot_id,key)
    if (previous) {
      if (previous.fingerprint!==fingerprint) {lastError='delivery_content_changed';publish();return 'held'}
      return previous.state==='done'?'sent':'unknown'
    }
    if (!ready() || typeof text!=='string' || !text.trim() || Buffer.byteLength(text)>20480) return 'held'
    const mode=initial?'stream':modeFor(row),now=Date.now()
    db.prepare(`INSERT INTO wecom_chat_send
      (bot_id,delivery_key,event_id,fingerprint,destination,mode,state,created_at,updated_at)
      VALUES(?,?,?,?,?,?,'sending',?,?)`).run(account.bot_id,key,row.event_id,fingerprint,row.chat_id,mode,now,now)
    publish()
    try {
      const sending=mode==='stream'
        ?client.replyStream({headers:{req_id:row.req_id}},row.stream_id,text,!initial)
        :client.sendMessage(row.chat_id,{chat_type:row.chat_type==='group'?2:1,msgtype:'markdown',markdown:{content:text}})
      const ack=await Promise.race([sending,stopped])
      if (ack?.errcode!==0 || !identifier(ack.headers?.req_id) || mode==='stream' && ack.headers.req_id!==row.req_id) {
        throw new Error('unconfirmed_delivery')
      }
      db.prepare("UPDATE wecom_chat_send SET state='done',receipt_json=?,updated_at=? WHERE bot_id=? AND delivery_key=?")
        .run(JSON.stringify({errcode:0,req_id:ack.headers.req_id}),Date.now(),account.bot_id,key)
      publish()
      return 'sent'
    } catch {
      db.prepare("UPDATE wecom_chat_send SET state='unknown',updated_at=? WHERE bot_id=? AND delivery_key=?")
        .run(Date.now(),account.bot_id,key)
      lastError='delivery_unconfirmed';publish()
      return 'unknown'
    }
  }

  async function resolve(row) {
    if (working.has(row.event_id) || closed || kicked) return
    working.add(row.event_id)
    try {
      db.prepare('UPDATE wecom_chat_inbound SET next_attempt_at=? WHERE event_id=?').run(Date.now()+config.retryMs,row.event_id)
      const user=await Promise.race([resolveUser(row.wecom_user_id),stopped])
      if (closed || kicked) return
      if (!user || user.active!==true || !identifier(user.id) || user.id.startsWith('system:')) {
        db.prepare("UPDATE wecom_chat_inbound SET state='unbound' WHERE event_id=? AND state='received'").run(row.event_id)
        await send('unbound:'+row.event_id,row,UNBOUND)
        publish();return
      }
      const job=store.transaction(()=>{
        const current=get(row.event_id)
        if (current.state!=='received') return null
        const accepted=store.acceptWithinTransaction(user.id,'wecom',row.event_id,row.text,row.received_at,null,contextOf(row))
        db.prepare("UPDATE wecom_chat_inbound SET state='queued',user_id=?,job_id=? WHERE event_id=?")
          .run(user.id,accepted.id,row.event_id)
        return accepted
      })
      publish()
      if (job) await Promise.race([onQueued(job),stopped])
    } catch {
      lastError='identity_or_queue_unavailable';publish()
    } finally {working.delete(row.event_id)}
  }

  async function receive(frame,type='text') {
    if (!ready()) return
    let message
    try {message=inbound(frame,account,config.maxRequestBytes,type)}
    catch {lastError='invalid_callback';publish();return}
    const previous=get(message.event_id)
    if (previous) {
      if (previous.fingerprint!==message.fingerprint) {lastError='event_content_changed';publish();return}
      if (previous.state==='received' && type==='text') await resolve(previous)
      return
    }
    db.prepare(`INSERT INTO wecom_chat_inbound
      (event_id,bot_id,message_id,fingerprint,wecom_user_id,chat_id,chat_type,text,req_id,stream_id,received_at,state)
      VALUES(?,?,?,?,?,?,?,?,?,?,?,?)`).run(message.event_id,message.bot_id,message.message_id,message.fingerprint,
        message.wecom_user_id,message.chat_id,message.chat_type,message.text,message.req_id,message.stream_id,message.received_at,
        type==='text'?'received':'unsupported')
    live.add(message.event_id)
    if (type!=='text') {await send('unsupported:'+message.event_id,message,UNSUPPORTED);return}
    // Intake is durable before the acknowledgement; identity resolution can proceed independently.
    track(send('initial:'+message.event_id,message,INITIAL,{initial:true}))
    await resolve(get(message.event_id))
  }

  async function recover() {
    if (processing || closed || kicked) return
    processing=true
    try {
      const rows=db.prepare("SELECT * FROM wecom_chat_inbound WHERE bot_id=? AND state='received' AND next_attempt_at<=? ORDER BY received_at LIMIT 50")
        .all(account.bot_id,Date.now())
      await Promise.all(rows.map(row=>resolve(row)))
      if (ready()) for (const row of db.prepare("SELECT * FROM wecom_chat_inbound WHERE bot_id=? AND state='unbound'").all(account.bot_id)) {
        await send('unbound:'+row.event_id,row,UNBOUND)
      }
      if (ready()) for (const row of db.prepare("SELECT * FROM wecom_chat_inbound WHERE bot_id=? AND state='unsupported'").all(account.bot_id)) {
        await send('unsupported:'+row.event_id,row,UNSUPPORTED)
      }
    } finally {processing=false}
  }

  async function deliver(row,job,user) {
    if (!identifier(row?.id) || !identifier(job?.id) || !identifier(user?.id)) return 'held'
    const saved=db.prepare('SELECT * FROM deliveries WHERE id=?').get(row?.id)
    const actual=store.job(job?.id)
    if (!saved || saved.source!=='wecom' || saved.user_id!==user?.id || saved.text!==row.text || saved.job_id!==row.job_id
      || !actual || actual.source!=='wecom' || actual.user_id!==user?.id || user.active!==true
      || actual.context_json!==job.context_json || ![actual.id,'failed:'+actual.id].includes(saved.job_id)) return 'held'
    let context
    try {context=JSON.parse(actual.context_json)} catch {return 'held'}
    const eventId='wecom:'+hash(account.bot_id+'\0'+context?.message_id)
    const source=get(eventId)
    if (!source || source.state!=='queued' || source.user_id!==user.id
      || Object.entries(contextOf(source)).some(([key,value])=>context[key]!==value)) return 'held'
    let current
    try {current=await Promise.race([resolveUser(source.wecom_user_id),stopped])} catch {return 'held'}
    if (current?.id!==user.id || current.active!==true || closed || kicked) return 'held'
    if (Buffer.byteLength(saved.text)>20480) {
      lastError='unsupported_result_too_large';publish()
      const notice=await send('oversized:'+saved.id,source,OVERSIZED)
      return notice==='unknown'?'unknown':'held'
    }
    return send('delivery:'+saved.id,source,saved.text)
  }

  async function close() {
    if (closed) return
    closed=true;authenticated=false;connection=kicked?'kicked':'closed';live.clear();clearInterval(timer);stopWaiting(null)
    client?.disconnect()
    await Promise.allSettled([...tasks])
    client?.removeAllListeners()
    publish()
  }
  publish()
  if (!kicked) {
    const factory=clientFactory??(async options=>new (await import('@wecom/aibot-node-sdk')).WSClient(options))
    client=await factory({botId:account.bot_id,secret:account.bot_secret,logger:silentLogger})
    client.on('authenticated',()=>{
      if (closed || kicked) {client.disconnect();return}
      authenticated=true;connection='authenticated';lastError=null;errorCode=null;errorType=null;publish()
      track(recover()).catch(()=>{lastError='intake_recovery_failed';publish()})
    })
    client.on('connected',()=>{if (!closed && !kicked) {connection='connected';publish()}})
    client.on('disconnected',()=>{authenticated=false;live.clear();if (!closed && !kicked) connection='disconnected';publish()})
    client.on('reconnecting',()=>{if (!closed && !kicked) {connection='reconnecting';publish()}})
    client.on('error',error=>{
      lastError='connection_error'
      const numeric=error?.errcode??error?.code
      errorCode=(typeof numeric==='number' || typeof numeric==='string' && /^-?\d{1,10}$/u.test(numeric))
        && Number.isSafeInteger(Number(numeric))?Number(numeric):null
      errorType=['WS_AUTH_FAILURE_EXHAUSTED','WS_RECONNECT_EXHAUSTED'].includes(error?.code)?error.code:null
      publish()
    })
    client.on('event.disconnected_event',()=>{
      kicked=true;authenticated=false;connection='kicked';live.clear();clearInterval(timer);stopWaiting(null);publish();client.disconnect()
    })
    client.on('message.text',frame=>{track(receive(frame)).catch(()=>{lastError='intake_failed';publish()})})
    for (const type of unsupportedTypes) client.on('message.'+type,frame=>{
      track(receive(frame,type)).catch(()=>{lastError='intake_failed';publish()})
    })
    timer=setInterval(()=>track(recover()).catch(()=>{lastError='intake_recovery_failed';publish()}),config.retryMs)
    timer.unref()
    client.connect()
  }
  return {deliver:(...args)=>track(deliver(...args)),close,status}
}
