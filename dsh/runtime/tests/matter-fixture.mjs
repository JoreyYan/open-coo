/** Local HTTP fixture backed by the actual matter PostgreSQL migration, without company data. */
import {createRequire} from 'node:module'
import {readFileSync} from 'node:fs'
import {resolve} from 'node:path'
import {fileURLToPath} from 'node:url'
import {createServer} from 'node:http'
import {randomUUID} from 'node:crypto'

const require=createRequire(resolve(process.env.PGLITE_DEPS??'D:/code/_artifacts/iqc-standard-alignment-20261113/sql-rehearsal-deps','package.json'))
const {PGlite}=require('@electric-sql/pglite')
const sqlRoot=fileURLToPath(new URL('../../../backend/sql/',import.meta.url))
const identifier=value=>{
  if (!/^[a-z_][a-z_0-9]*$/.test(value)) throw new Error('Invalid fixture SQL identifier')
  return '"'+value+'"'
}
const column=value=>{
  if (value==='source->>channel') return 'source->>\'channel\''
  return identifier(value)
}
const encoded=value=>value!==null&&typeof value==='object'?JSON.stringify(value):value

/** Serve actual RPC transactions and mutable business GET evidence for native worker tests. */
export async function matterFixture({tasks=[],plan,businessValue={status:'published'},fallbackBase}={}) {
  if (fallbackBase && !/^http:\/\/127\.0\.0\.1:\d+$/.test(fallbackBase)) throw new Error('Fixture fallback must stay on loopback')
  const db=new PGlite(),state={businessValue,calls:[]}
  const rpc=async(name,args)=>{
    if (!['coo_matter_context','coo_matter_summaries','coo_matter_save_plan','coo_matter_append_event','coo_matter_verify','coo_matter_upsert_party','coo_matter_operation_receipt'].includes(name)) throw new Error('Unsupported fixture RPC')
    const entries=Object.entries(args)
    const result=await db.query(`select public.${identifier(name)}(${entries.map(([key],i)=>`${identifier(key)} => $${i+1}`).join(',')}) as value`,entries.map(([,value])=>encoded(value)))
    return result.rows[0].value
  }
  try {
    await db.exec('create role anon; create role authenticated; create role service_role;')
    await db.exec(readFileSync(resolve(sqlRoot,'harness_task.sql'),'utf8'))
    await db.exec(readFileSync(resolve(sqlRoot,'coo_open_item.sql'),'utf8'))
    await db.exec(readFileSync(resolve(sqlRoot,'coo_people_matters.sql'),'utf8'))
    for (const task of tasks) {
      const entries=Object.entries(task)
      await db.query(`insert into harness_task(${entries.map(([key])=>identifier(key)).join(',')}) values(${entries.map((_,i)=>'$'+(i+1)).join(',')})`,entries.map(([,v])=>encoded(v)))
    }
    const actor={principal_id:'fixture:setup',name:'Fixture setup'}
    if (plan) for (const task of tasks) {
      const value=typeof plan==='function'?plan(task):plan
      if (!value) continue
      for (const id of new Set((value.roles??[]).map(row=>row.party_id))) {
        await rpc('coo_matter_upsert_party',{p_party:{id,kind:'employee',external_key:'fixture:'+id,display_name:'Fixture employee',source:{system:'directory',record_id:id,verified_at:new Date().toISOString()}},p_identities:[],p_actor:actor,p_operation_id:randomUUID()})
      }
      const context=await rpc('coo_matter_context',{p_task_no:task.task_no})
      await rpc('coo_matter_save_plan',{p_task_no:task.task_no,p_plan:value,p_expected_revision:context.matter.revision,p_expected_task_fingerprint:context.task_fingerprint,p_actor:actor,p_operation_id:randomUUID()})
    }
  } catch(error) { await db.close(); throw error }

  async function rows(table,params) {
    const found=await db.query('select to_regclass($1) as name',['public.'+table])
    if (!found.rows[0].name) return []
    const filters=[],values=[]
    for (const [key,filter] of params) {
      if (['select','order','limit','offset'].includes(key)) continue
      if (filter.startsWith('eq.')) { values.push(filter.slice(3));filters.push(`${column(key)}=$${values.length}`) }
      else if (filter.startsWith('in.(')&&filter.endsWith(')')) {
        const members=filter.slice(4,-1).split(',').map(v=>v.replace(/^"|"$/g,''))
        const placeholders=members.map(v=>{values.push(v);return '$'+values.length})
        filters.push(`${column(key)} in (${placeholders.join(',')})`)
      } else throw new Error('Unsupported fixture filter')
    }
    const columns=params.get('select')||'*'
    const selection=columns==='*'?'*':columns.split(',').map(identifier).join(',')
    let query=`select ${selection} from public.${identifier(table)}${filters.length?' where '+filters.join(' and '):''}`
    const order=params.get('order')
    if (order) query+=' order by '+order.split(',').map(field=>{
      const [key,direction='asc']=field.split('.')
      if (!['asc','desc'].includes(direction)) throw new Error('Unsupported fixture order')
      return identifier(key)+' '+direction
    }).join(',')
    for (const key of ['limit','offset']) if (params.has(key)) {
      const value=Number(params.get(key))
      if (!Number.isSafeInteger(value)||value<0) throw new Error('Invalid fixture pagination')
      values.push(value);query+=` ${key} $${values.length}`
    }
    return (await db.query(query,values)).rows
  }

  const server=createServer(async(req,res)=>{
    const url=new URL(req.url,'http://127.0.0.1')
    const send=(status,value)=>{res.writeHead(status,{'Content-Type':'application/json','Cache-Control':'no-store'});res.end(JSON.stringify(value))}
    try {
      const chunks=[]
      for await(const chunk of req) chunks.push(chunk)
      const raw=Buffer.concat(chunks)
      const args=raw.length?JSON.parse(raw.toString('utf8')):null
      state.calls.push({method:req.method,path:url.pathname,query:Object.fromEntries(url.searchParams),args})
      const name=url.pathname.match(/^\/rest\/v1\/rpc\/(coo_matter_[a-z_]+)$/)?.[1]
      if (name&&req.method==='POST') return send(200,await rpc(name,args))
      const table=url.pathname.match(/^\/rest\/v1\/([a-z_][a-z_0-9]*)$/)?.[1]
      if (table&&req.method==='GET') return send(200,await rows(table,url.searchParams))
      if (url.pathname==='/api/erp/harness/tasks'&&req.method==='GET') {
        const params=new URLSearchParams({select:'*',order:'created_at.asc'})
        if (url.searchParams.has('status')&&url.searchParams.get('status')!=='all') params.set('status','eq.'+url.searchParams.get('status'))
        return send(200,{success:true,items:await rows('harness_task',params)})
      }
      if (url.pathname==='/api/erp/_catalog'&&req.method==='GET') return send(200,{success:true,routes:[{path:'/api/erp/test-matter-object',methods:['GET'],doc:'Fixture business record'}]})
      if (['/api/erp/test-matter-object','/api/erp/deploy/param'].includes(url.pathname)&&req.method==='GET') return send(200,state.businessValue)
      if (fallbackBase) {
        const headers={...req.headers};delete headers.host
        const upstream=await fetch(fallbackBase+req.url,{method:req.method,headers,...(raw.length?{body:raw}:{})})
        res.writeHead(upstream.status,Object.fromEntries(upstream.headers));res.end(Buffer.from(await upstream.arrayBuffer()));return
      }
      send(404,{success:false,error:'Unimplemented fixture route'})
    } catch(error) { send(400,{code:error.code||'FIXTURE',message:error.message}) }
  })
  await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(0,'127.0.0.1',resolve)})
  const base=`http://127.0.0.1:${server.address().port}`
  return {base,db,state,rpc,close:async()=>{server.closeAllConnections();await new Promise(resolve=>server.close(resolve));await db.close()}}
}
