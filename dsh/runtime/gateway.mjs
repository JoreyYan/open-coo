/** Authenticated local browser/ERP intake and verified Feishu event intake. */
import { createServer } from 'node:http'
import { authenticate, identities, equalSecret, validate } from './config.mjs'
import { readFileSync } from 'node:fs'
import { StringDecoder } from 'node:string_decoder'

const messageCheck=validate({type:'object',additionalProperties:false,required:['event_id','text'],
  properties:{event_id:{type:'string',minLength:1},text:{type:'string',minLength:1}}})

async function body(request,limit) {
  let value=''
  const decoder=new StringDecoder('utf8')
  for await (const chunk of request) {
    value+=decoder.write(chunk)
    if (Buffer.byteLength(value)>limit) throw new Error('Request too large')
  }
  value+=decoder.end()
  return JSON.parse(value)
}

export async function startGateway(config,store,operations) {
  const server=createServer(async(request,response)=>{
    const send=(status,value)=>{
      response.writeHead(status,{'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store'})
      response.end(JSON.stringify(value))
    }
    try {
      const url=new URL(request.url,'http://127.0.0.1')
      const assets={
        '/assets/marked.js':new URL('../node_modules/marked/lib/marked.umd.js',import.meta.url),
        '/assets/purify.js':new URL('../node_modules/dompurify/dist/purify.min.js',import.meta.url),
      }
      if (request.method==='GET' && assets[url.pathname]) {
        response.writeHead(200,{'Content-Type':'text/javascript; charset=utf-8'})
        response.end(readFileSync(assets[url.pathname]));return
      }
      if (url.pathname==='/' && request.method==='GET') {
        response.writeHead(200,{'Content-Type':'text/html; charset=utf-8',
          'Cache-Control':'no-store','Content-Security-Policy':"default-src 'self'; style-src 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'"})
        response.end(readFileSync(new URL('./index.html',import.meta.url)))
        return
      }
      if (url.pathname==='/health') return send(200,{ok:true,sandbox:true,model_mode:config.modelMode})
      if (url.pathname==='/feishu/event' && request.method==='POST') {
        const event=await body(request,config.maxRequestBytes)
        if (!equalSecret(event.header?.token ?? event.token,config.feishuVerificationToken)) return send(403,{error:'Invalid event verification'})
        if (event.type==='url_verification') return send(200,{challenge:event.challenge})
        if (event.header?.event_type!=='im.message.receive_v1') return send(200,{ignored:true})
        const sender=event.event?.sender?.sender_id?.open_id
        const user=identities(config).find(u=>u.active && u.feishuOpenId===sender)
        if (!user || event.event?.message?.chat_type!=='p2p') return send(403,{error:'Only verified private chats are supported'})
        const text=JSON.parse(event.event.message.content).text
        const input={event_id:event.header.event_id,text}
        if (!messageCheck(input)) return send(400,{error:'Invalid message'})
        return send(202,store.accept(user.id,'feishu',input.event_id,input.text))
      }
      const source=request.headers['x-soai-entrance']
      if (!['browser','erp'].includes(source)) return send(401,{error:'Entrance required'})
      const user=authenticate(config,source,(request.headers.authorization ?? '').replace(/^Bearer /,''))
      if (url.pathname==='/api/sandbox/restart' && request.method==='POST' && user.roles.includes('admin')) {
        send(202,{ok:true});setTimeout(operations.restart,50);return
      }
      if (url.pathname==='/api/sandbox/verify' && request.method==='POST' && user.roles.includes('admin')) {
        const result=await fetch(config.erpUrl+'/sandbox/verify',{method:'POST',signal:AbortSignal.timeout(config.turnTimeoutMs)})
        return send(result.status,await result.json())
      }
      if (url.pathname==='/api/messages' && request.method==='POST') {
        const input=await body(request,config.maxRequestBytes)
        if (!messageCheck(input)) return send(400,{error:'Invalid message'})
        return send(202,store.accept(user.id,source,input.event_id,input.text))
      }
      if (url.pathname==='/api/state' && request.method==='GET') {
        return send(200,{session:store.session(user.id),jobs:store.jobs(user.id),
          items:store.items().filter(item=>operations.canRead(item,user)),drafts:store.drafts(user.id),
          deliveries:store.deliveries(user.id),events:await operations.events(user)})
      }
      const cancel=/^\/api\/jobs\/([^/]+)\/cancel$/.exec(url.pathname)
      if (cancel && request.method==='POST') {
        const job=store.cancel(cancel[1],user.id)
        operations.cancel(job)
        return send(200,job)
      }
      const ack=/^\/api\/deliveries\/([^/]+)\/ack$/.exec(url.pathname)
      if (ack && request.method==='POST') { store.acknowledge(ack[1],user.id);return send(200,{ok:true}) }
      return send(404,{error:'Not found'})
    } catch(error) { send(error.message==='Authentication failed'?401:400,{error:error.message}) }
  })
  await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(config.port,config.host,resolve)})
  return {url:`http://127.0.0.1:${server.address().port}`,
    close:()=>new Promise((resolve,reject)=>server.close(error=>error?reject(error):resolve()))}
}
