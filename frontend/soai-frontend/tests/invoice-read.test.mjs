import test from 'node:test'
import assert from 'node:assert/strict'
import { InvoiceReadChannel, readInvoiceRows } from '../src/lib/invoice-read.ts'

const json = (value, status = 200) => new Response(JSON.stringify(value), {status, headers:{'content-type':'application/json'}})
const fresh = () => new AbortController().signal

test('a transient GET retries once and keeps the original read request', async () => {
  const calls=[]
  const rows=await readInvoiceRows('/orders','orders',fresh(),async(path,init)=>{
    calls.push({path,method:init.method,cache:init.cache})
    return calls.length===1?json({error:'connection interrupted'},500):json({success:true,orders:[{id:'order'}]})
  })
  assert.deepEqual(rows,[{id:'order'}])
  assert.deepEqual(calls,[{path:'/orders',method:'GET',cache:'no-store'},{path:'/orders',method:'GET',cache:'no-store'}])
})

test('an orders failure cannot discard successful customer and batch responses', async () => {
  const states={},counts={}
  const fetcher=async path=>{
    counts[path]=(counts[path]||0)+1
    return path==='/orders'?json({error:'database unavailable'},500):json({success:true,[path.slice(1)]:[{id:path}]})
  }
  await Promise.all(['orders','customers','batches','sellers'].map(key=>new InvoiceReadChannel(fetcher)
    .load('/'+key,key,state=>{states[key]=state})))
  assert.equal(states.orders.status,'error')
  assert.match(states.orders.error,/HTTP 500.*database unavailable/)
  assert.equal(counts['/orders'],2)
  for(const key of ['customers','batches','sellers']) {
    assert.equal(states[key].status,'ready')
    assert.deepEqual(states[key].rows,[{id:'/'+key}])
    assert.equal(counts['/'+key],1)
  }
})

test('authentication failures, invalid JSON and non-array success responses never masquerade as empty rows', async () => {
  for(const [make,expected] of [
    [()=>json({error:'expired'},401),/登录已失效.*401/],
    [()=>json({error:'forbidden'},403),/没有读取权限.*403/],
    [()=>new Response('<html>bad gateway</html>',{status:200}),/格式错误/],
    [()=>json({success:true,orders:{}}),/orders 不是列表/],
    [()=>json({success:false,error:'source incomplete'}),/source incomplete/],
  ]) {
    let calls=0
    await assert.rejects(readInvoiceRows('/orders','orders',fresh(),async()=>{calls++;return make()}),expected)
    assert.equal(calls,1)
  }
  assert.deepEqual(await readInvoiceRows('/orders','orders',fresh(),async()=>json({success:true,orders:[]})),[])
})

test('network rejection has the same bounded retry and becomes an explicit error state', async () => {
  let calls=0,state
  await new InvoiceReadChannel(async()=>{calls++;throw new TypeError('fetch failed')})
    .load('/orders','orders',next=>{state=next})
  assert.equal(calls,2)
  assert.equal(state.status,'error')
  assert.match(state.error,/网络连接失败/)
})

test('switching customers clears the prior candidates even when the new customer request fails', async () => {
  let state
  const history=[]
  const channel=new InvoiceReadChannel(async path=>path==='/customer-a'
    ?json({success:true,items:[{id:'customer-a-out'}]}):json({error:'unavailable'},503))
  await channel.load('/customer-a','items',next=>{state=next})
  assert.equal(state.rows[0].id,'customer-a-out')
  await channel.load('/customer-b','items',next=>{state=next;history.push(next)})
  assert.equal(state.status,'error')
  assert.ok(history.every(next=>next.rows.length===0))
})

test('a late previous customer response cannot overwrite the latest failed request', async () => {
  let resolveOld,state
  const oldResponse=new Promise(resolve=>{resolveOld=resolve})
  const channel=new InvoiceReadChannel(async path=>path==='/old'?oldResponse:json({error:'unavailable'},500))
  const old=channel.load('/old','items',next=>{state=next})
  await channel.load('/new','items',next=>{state=next})
  assert.equal(state.status,'error')
  resolveOld(json({success:true,items:[{id:'wrong-customer'}]}))
  await old
  assert.equal(state.status,'error')
  assert.deepEqual(state.rows,[])
})
