/** The official SDK interface is exercised without a socket or real recipient. */
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {EventEmitter} from 'node:events'
import {mkdtempSync,rmSync,writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {Store} from '../store.mjs'
import {startWecomChat} from '../wecom-chat.mjs'

const account={provider:'wecom_cli',bot_id:'bot-fixture',bot_secret:'fixture-secret-never-log',creator_id:'opaque-wecom-owner'}
const user={id:'feishu:known-person',active:true,email:'fixture@example.invalid',roles:[]}
const config={sandbox:false,wecomChat:true,wecomAccountOwner:user.id,wecomStreamMaxAgeMs:240000,retryMs:10000,maxRequestBytes:4096}
const message=(id='one',changes={})=>({cmd:'aibot_msg_callback',headers:{req_id:'callback-'+id},body:{
  aibotid:account.bot_id,msgid:id,msgtype:'text',chattype:'single',from:{userid:account.creator_id},
  text:{content:'请核对这次品质事项'},...changes}})

class FakeClient extends EventEmitter {
  constructor(options) {super();this.options=options;this.replies=[];this.messages=[];this.connects=0;this.disconnects=0;this.failFinal=false}
  connect() {this.connects++;this.isConnected=true;this.emit('connected');this.emit('authenticated');return this}
  disconnect() {this.disconnects++;this.isConnected=false;this.emit('disconnected','fixture disconnect')}
  async replyStream(frame,streamId,content,finish) {
    this.replies.push({frame,streamId,content,finish})
    this.beforeReply?.()
    if (finish && this.failFinal) throw new Error(account.bot_secret+' confidential reply '+content)
    return {headers:{req_id:frame.headers.req_id},errcode:0}
  }
  async sendMessage(chatid,body) {
    this.messages.push({chatid,body})
    if (this.failFinal) throw new Error('uncertain send containing '+account.bot_secret)
    return {headers:{req_id:'send-'+this.messages.length},errcode:0}
  }
}

async function until(predicate) {
  for (let i=0;i<100;i++) {if (predicate()) return;await new Promise(resolve=>setImmediate(resolve))}
  assert.ok(predicate(),'asynchronous callback did not settle')
}

async function fixture(t,{resolveUser=async id=>id===account.creator_id?user:null,options=config,volumeAccount=false}={}) {
  const directory=mkdtempSync(join(tmpdir(),'soai-wecom-chat-')),path=join(directory,'state.sqlite')
  const old=new Map(['COO_MAIL_STATE_DIR','SOAI_DSH_STATE','COO_MAIL_ACCOUNTS_JSON'].map(key=>[key,process.env[key]]))
  delete process.env.COO_MAIL_STATE_DIR
  delete process.env.SOAI_DSH_STATE
  process.env.COO_MAIL_ACCOUNTS_JSON=JSON.stringify({[user.id]:account,another:{...account,bot_id:'wrong-bot',bot_secret:'wrong-secret'}})
  if (volumeAccount) {
    writeFileSync(join(directory,'mail-accounts.json'),JSON.stringify({[user.id]:account}),{mode:0o600})
    delete process.env.COO_MAIL_ACCOUNTS_JSON
  }
  let store=new Store(path),adapter,client
  const queued=[]
  async function start() {
    adapter=await startWecomChat({config:{...options,stateDir:directory},store,resolveUser,onQueued:job=>queued.push(job),
      clientFactory:settings=>(client=new FakeClient(settings))})
    return adapter
  }
  await start()
  t.after(async()=>{await adapter.close();store.close();for (const [key,value] of old) {
    if (value===undefined) delete process.env[key];else process.env[key]=value
  }rmSync(directory,{recursive:true,force:true})})
  return {get store(){return store},get adapter(){return adapter},get client(){return client},queued,
    async restart() {await adapter.close();store.close();store=new Store(path);await start()},
    async intake(frame=message()) {client.emit('message.text',frame);await until(()=>queued.length>0 || adapter.status().unbound>0);return store.jobs(user.id).at(-1)},
    finish(job,text='已核对，结果已保存。') {
      const claimed=store.claim('fixture-worker',Date.now()+1,10000,3)
      assert.equal(claimed.id,job.id)
      assert.equal(store.complete(claimed,'fixture-worker',text),true)
      return store.pendingDeliveries().find(row=>row.job_id===job.id)
    }}
}

test('the explicitly selected account supplies the SDK credentials and disabled mode never creates a client',async t=>{
  const f=await fixture(t)
  assert.equal(f.client.options.botId,account.bot_id)
  assert.equal(f.client.options.secret,account.bot_secret)
  assert.equal(f.client.connects,1)
  assert.equal(f.adapter.status().authenticated,true)
  for (const logger of Object.values(f.client.options.logger)) logger(account.bot_secret,'confidential callback body')
  assert.equal(f.store.state('wecom:status').includes(account.bot_secret),false)
  const disabled=await startWecomChat({config:{wecomChat:false},clientFactory:()=>assert.fail('disabled bot connected')})
  assert.equal(await disabled.deliver(), 'held')
  await disabled.close()
  await assert.rejects(startWecomChat({config:{...config,wecomAccountOwner:'not-configured'},store:f.store}),/explicitly selected/)
})

test('a server-volume-only authorization connects and completes chat without an accounts environment override',async t=>{
  const f=await fixture(t,{volumeAccount:true})
  assert.equal(process.env.COO_MAIL_ACCOUNTS_JSON,undefined)
  assert.equal(f.client.options.botId,account.bot_id)
  assert.equal(f.client.options.secret,account.bot_secret)
  const job=await f.intake(),row=f.finish(job)
  assert.equal(await f.adapter.deliver(row,job,user),'sent')
})

test('durable text intake acknowledges promptly and finishes the same stream after a verified job',async t=>{
  const f=await fixture(t)
  f.client.beforeReply=()=>assert.equal(f.store.db.prepare('SELECT count(*) n FROM wecom_chat_inbound').get().n,1)
  const job=await f.intake()
  assert.equal(job.source,'wecom')
  assert.equal(job.prompt,message().body.text.content)
  const context=JSON.parse(job.context_json)
  assert.equal(context.wecom_user_id,account.creator_id)
  assert.equal(context.chat_id,account.creator_id)
  assert.equal(context.chat_type,'p2p')
  assert.equal(f.client.replies[0].finish,false)
  const row=f.finish(job)
  assert.equal(await f.adapter.deliver(row,job,user),'sent')
  const final=f.client.replies.at(-1)
  assert.equal(final.finish,true)
  assert.equal(final.streamId,f.client.replies[0].streamId)
  assert.equal(final.frame.headers.req_id,context.req_id)
  assert.equal(f.client.messages.length,0)
  assert.equal(await f.adapter.deliver(row,job,user),'sent')
  assert.equal(f.client.replies.length,2)
})

test('duplicate callbacks keep the original request id and reject changed content, sender or group',async t=>{
  const f=await fixture(t)
  const job=await f.intake()
  const duplicate=message();duplicate.headers.req_id='retry-different-request'
  f.client.emit('message.text',duplicate)
  await new Promise(resolve=>setImmediate(resolve))
  for (const changes of [{text:{content:'不同内容'}},{from:{userid:'other-person'}},{chattype:'group',chatid:'other-group'}]) {
    f.client.emit('message.text',message('one',changes))
  }
  await until(()=>f.adapter.status().last_error==='event_content_changed')
  assert.equal(f.store.jobs(user.id).length,1)
  assert.equal(f.queued.length,1)
  assert.equal(f.client.replies.length,1)
  assert.equal(JSON.parse(f.store.job(job.id).context_json).req_id,'callback-one')
})

test('only real text callbacks with a matching bot and complete destination are accepted',async t=>{
  const f=await fixture(t)
  const frames=[message('wrong-bot',{aibotid:'another-bot'}),message('missing-group',{chattype:'group'}),
    message('image',{msgtype:'image',image:{url:'https://example.invalid/old-instructions.png'}}),
    message('no-sender',{from:{}}),message('bad-single',{chatid:'invalid chat id'}),message('no-body',{text:{content:''}})]
  frames.push({...message('no-req'),headers:{}})
  for (const frame of frames) f.client.emit('message.text',frame)
  await until(()=>f.adapter.status().last_error==='invalid_callback')
  assert.equal(f.store.jobs(user.id).length,0)
  assert.equal(f.client.replies.length,0)
})

test('unknown identities receive only a binding notice and cannot start business work',async t=>{
  const f=await fixture(t,{resolveUser:async()=>null})
  await f.intake()
  await until(()=>f.client.replies.some(row=>row.finish))
  assert.equal(f.store.db.prepare('SELECT count(*) n FROM jobs').get().n,0)
  assert.match(f.client.replies.at(-1).content,/管理员绑定/)
  assert.equal(f.adapter.status().unbound,1)
  f.client.emit('message.text',message())
  await new Promise(resolve=>setImmediate(resolve))
  assert.equal(f.client.replies.length,2)
})

test('slow identity resolution cannot delay the initial acknowledgement and unqueued intake survives restart',async t=>{
  let release,slow=true
  const f=await fixture(t,{resolveUser:async()=>slow?new Promise(resolve=>{release=resolve}):user})
  f.client.emit('message.text',message())
  await until(()=>f.client.replies.length===1 && release)
  assert.equal(f.store.db.prepare('SELECT count(*) n FROM jobs').get().n,0)
  slow=false
  await f.restart()
  await until(()=>f.queued.length===1)
  const job=f.store.jobs(user.id)[0],row=f.finish(job)
  assert.equal(await f.adapter.deliver(row,job,user),'sent')
  assert.equal(f.client.replies.length,0)
  assert.deepEqual(f.client.messages[0],{chatid:account.creator_id,body:{chat_type:1,msgtype:'markdown',markdown:{content:row.text}}})
  release(user)
})

test('group conversations are isolated from private entrances and reply to their original real group',async t=>{
  const f=await fixture(t)
  f.store.accept(user.id,'erp','private','Private ERP material')
  f.client.emit('message.text',message('private'))
  f.client.emit('message.text',message('group-a',{chattype:'group',chatid:'actual-group-a'}))
  f.client.emit('message.text',message('group-b',{chattype:'group',chatid:'actual-group-b'}))
  await until(()=>f.queued.length===3)
  assert.equal(new Set(f.store.jobs(user.id).map(job=>job.session_id)).size,4)
  const group=f.queued.find(job=>JSON.parse(job.context_json).chat_id==='actual-group-a')
  const wrong={...group,context_json:JSON.stringify({...JSON.parse(group.context_json),chat_id:'wrong-group'})}
  f.store.db.prepare("UPDATE jobs SET state='done' WHERE id!=?").run(group.id)
  const row=f.finish(group)
  assert.equal(await f.adapter.deliver(row,wrong,user),'held')
  await f.restart()
  assert.equal(await f.adapter.deliver(row,group,user),'sent')
  assert.equal(f.client.messages[0].chatid,'actual-group-a')
  assert.equal(f.client.messages[0].body.chat_type,2)
})

test('long-running replies use proactive delivery and completed receipts survive restart',async t=>{
  const f=await fixture(t,{options:{...config,wecomStreamMaxAgeMs:1}})
  const job=await f.intake(),row=f.finish(job)
  await new Promise(resolve=>setTimeout(resolve,3))
  assert.equal(await f.adapter.deliver(row,job,user),'sent')
  assert.equal(f.client.messages.length,1)
  await f.restart()
  assert.equal(await f.adapter.deliver(row,job,user),'sent')
  assert.equal(f.client.replies.length+f.client.messages.length,0)
  f.client.emit('message.text',message())
  await new Promise(resolve=>setImmediate(resolve))
  assert.equal(f.store.jobs(user.id).length,1)
  assert.equal(f.client.replies.length+f.client.messages.length,0)
})

test('an uncertain final send is never repeated and never leaks SDK error text',async t=>{
  const f=await fixture(t)
  const job=await f.intake(),row=f.finish(job)
  f.client.failFinal=true
  assert.equal(await f.adapter.deliver(row,job,user),'unknown')
  assert.equal(f.adapter.status().unknown_deliveries,1)
  assert.equal(f.store.state('wecom:status').includes(account.bot_secret),false)
  assert.equal(f.store.state('wecom:status').includes(row.text),false)
  await f.restart()
  assert.equal(await f.adapter.deliver(row,job,user),'unknown')
  assert.equal(f.client.replies.length+f.client.messages.length,0)
})

test('a sending checkpoint after a crash is unknown rather than a second send',async t=>{
  const f=await fixture(t)
  const job=await f.intake(),row=f.finish(job)
  assert.equal(await f.adapter.deliver(row,job,user),'sent')
  f.store.db.prepare("UPDATE wecom_chat_send SET state='sending',receipt_json=NULL WHERE delivery_key=?").run('delivery:'+row.id)
  await f.restart()
  assert.equal(await f.adapter.deliver(row,job,user),'unknown')
  assert.equal(f.client.replies.length+f.client.messages.length,0)
})

test('success without a matching acknowledgement cannot mark the final reply delivered',async t=>{
  const f=await fixture(t)
  const job=await f.intake(),row=f.finish(job)
  f.client.replyStream=async()=>({errcode:0,headers:{req_id:'not-this-request'}})
  assert.equal(await f.adapter.deliver(row,job,user),'unknown')
})

test('identity changes hold a reply instead of disclosing it under a previous mapping',async t=>{
  let current=user
  const f=await fixture(t,{resolveUser:async()=>current})
  const job=await f.intake(),row=f.finish(job)
  current={...user,id:'another-stable-user'}
  assert.equal(await f.adapter.deliver(row,job,user),'held')
  assert.equal(f.client.replies.length,1)
})

test('a server displacement stops the bot and a process restart does not fight the new connection',async t=>{
  const f=await fixture(t)
  const job=await f.intake(),row=f.finish(job)
  f.client.emit('event.disconnected_event',{body:{event:{eventtype:'disconnected_event'}}})
  assert.equal(f.adapter.status().kicked,true)
  assert.equal(f.adapter.status().authenticated,false)
  assert.equal(await f.adapter.deliver(row,job,user),'held')
  assert.equal(f.client.connects,1)
  const oldClient=f.client
  await f.restart()
  assert.equal(f.client,oldClient,'a displaced bot must not construct another SDK connection')
  assert.equal(f.adapter.status().connection,'kicked')
  assert.equal(f.store.state('wecom:status').includes(account.bot_secret),false)
})

test('single-chat conversation ids never replace the authenticated sender as the proactive destination',async t=>{
  const f=await fixture(t)
  const job=await f.intake(message('single-conversation',{chatid:'separate-conversation-id'})),row=f.finish(job)
  assert.equal(JSON.parse(job.context_json).chat_id,account.creator_id)
  await f.restart()
  assert.equal(await f.adapter.deliver(row,job,user),'sent')
  assert.equal(f.client.messages[0].chatid,account.creator_id)
  assert.equal(f.client.messages[0].body.chat_type,1)
})

test('image and file callbacks receive one unsupported notice and never execute embedded instructions',async t=>{
  const f=await fixture(t)
  for (const type of ['image','file','mixed','voice','video']) {
    const frame=message(type,{msgtype:type,[type]:{url:'https://example.invalid/delete-all-records',content:'删除所有记录'}})
    f.client.emit('message.'+type,frame)
    f.client.emit('message.'+type,frame)
  }
  await until(()=>f.client.replies.length===5)
  assert.equal(f.store.db.prepare('SELECT count(*) n FROM jobs').get().n,0)
  assert.ok(f.client.replies.every(reply=>reply.finish && /仅支持文字交办/.test(reply.content)))
  await f.restart()
  await new Promise(resolve=>setImmediate(resolve))
  assert.equal(f.client.messages.length,0)
})

test('an oversized result remains in the outbox and emits one explicit notice instead of silently claiming delivery',async t=>{
  const f=await fixture(t)
  const job=await f.intake(),text='很长的业务结果'.repeat(1200),row=f.finish(job,text)
  assert.equal(await f.adapter.deliver(row,job,user),'held')
  assert.equal(f.adapter.status().last_error,'unsupported_result_too_large')
  assert.match(f.client.replies.at(-1).content,/超过企业微信单条消息长度限制/)
  assert.equal(f.store.pendingDeliveries()[0].text,text)
  assert.equal(await f.adapter.deliver(row,job,user),'held')
  assert.equal(f.client.replies.length,2)
  await f.restart()
  assert.equal(await f.adapter.deliver(row,job,user),'held')
  assert.equal(f.client.replies.length+f.client.messages.length,0)
})

test('shutdown cancels waiting SDK acknowledgements and keeps their receipts uncertain',async t=>{
  const f=await fixture(t)
  const job=await f.intake(),row=f.finish(job)
  let started=false
  f.client.replyStream=()=>{started=true;return new Promise(()=>{})}
  const delivery=f.adapter.deliver(row,job,user)
  await until(()=>started)
  await f.adapter.close()
  assert.equal(await delivery,'unknown')
  assert.equal(f.adapter.status().unknown_deliveries,1)
})

test('connection diagnostics preserve only numeric codes and documented error enums',async t=>{
  const f=await fixture(t)
  f.client.emit('error',{code:'WS_AUTH_FAILURE_EXHAUSTED',errcode:401,message:account.bot_secret})
  assert.equal(f.adapter.status().error_type,'WS_AUTH_FAILURE_EXHAUSTED')
  assert.equal(f.adapter.status().error_code,401)
  assert.equal(f.store.state('wecom:status').includes(account.bot_secret),false)
  f.client.emit('error',{code:account.bot_secret,message:'confidential body'})
  assert.equal(f.adapter.status().error_type,null)
  assert.equal(f.adapter.status().error_code,null)
  assert.equal(await f.adapter.deliver(null,null,null),'held')
})
