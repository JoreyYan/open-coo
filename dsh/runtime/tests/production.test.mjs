/** Verify the public demo surface is absent from the private production transport. */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync,writeFileSync,rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { Store } from '../store.mjs'
import { startProductionGateway } from '../production-gateway.mjs'

test('production transport authenticates identities, unifies entrances, and isolates jobs',async()=>{
  const dir=mkdtempSync(join(tmpdir(),'soai-production-'))
  const users=['a','b'].map(id=>({id,email:id+'@example.invalid',name:id,roles:[],active:true,
    feishuOpenId:'ou-'+id,tokens:{browser:id.repeat(32),erp:id.repeat(33)}}))
  users[0].roles=['admin']
  const identitiesPath=join(dir,'identities.json')
  writeFileSync(identitiesPath,JSON.stringify({updated_at:Date.now(),users}))
  process.env.SOAI_INTERNAL_KEY='private-process-secret'
  const store=new Store(join(dir,'state.sqlite'))
  const gateway=await startProductionGateway({sandbox:false,identitiesPath,identityMaxAgeMs:10000,
    host:'127.0.0.1',port:0,maxRequestBytes:4096},store,{canRead:()=>false,groupContinuation:async()=>({addressed:true})})
  try {
    const headers={'X-SOAI-Internal-Key':process.env.SOAI_INTERNAL_KEY,'X-SOAI-User-Id':'a',
      'X-SOAI-Source':'erp','Content-Type':'application/json'}
    assert.equal((await fetch(gateway.url+'/health')).status,403)
    assert.equal((await fetch(gateway.url+'/board/items')).status,403)
    const boardJobs=store.db.prepare('SELECT count(*) AS n FROM jobs').get().n
    assert.deepEqual(await (await fetch(gateway.url+'/board/items',{headers})).json(),{items:[]})
    assert.equal((await fetch(gateway.url+'/board/items',{headers:{...headers,'X-SOAI-User-Id':'b'}})).status,403)
    assert.equal((await fetch(gateway.url+'/board/items',{headers:{...headers,'X-SOAI-Source':'feishu'}})).status,403)
    assert.equal(store.db.prepare('SELECT count(*) AS n FROM jobs').get().n,boardJobs)
    store.beginEffect('diagnostic-only',{name:'verify_matter',args:{task_no:'T-20261117-001',quote:'private-body'},at:Date.now()})
    const diagnostics=await (await fetch(gateway.url+'/receipts',{headers})).json()
    assert.equal(diagnostics.success,true)
    assert.equal(diagnostics.pending[0].task_scoped,true)
    assert.equal(JSON.stringify(diagnostics).includes('private-body'),false)
    assert.equal((await fetch(gateway.url+'/receipts',{headers:{...headers,'X-SOAI-User-Id':'b'}})).status,403)
    assert.equal((await fetch(gateway.url+'/receipts',{headers:{...headers,'X-SOAI-Source':'feishu'}})).status,403)
    assert.equal(store.db.prepare('SELECT count(*) AS n FROM jobs').get().n,boardJobs)
    store.finishEffect('diagnostic-only',{read_only:true})
    assert.equal((await fetch(gateway.url+'/',{headers})).status,404)
    assert.equal((await fetch(gateway.url+'/api/sandbox/verify',{headers,method:'POST'})).status,404)
    const accepted=await fetch(gateway.url+'/messages',{headers,method:'POST',body:JSON.stringify({event_id:'one',text:'hello'})})
    const job=await accepted.json()
    assert.equal(accepted.status,202)
    const second=await (await fetch(gateway.url+'/messages',{headers:{...headers,'X-SOAI-Source':'feishu'},
      method:'POST',body:JSON.stringify({event_id:'two',text:'progress'})})).json()
    assert.equal(job.session_id,second.session_id)
    const groupContext={chat_id:'oc_group',chat_type:'group',message_id:'om_request',parent_id:'om_file'}
    const group=await (await fetch(gateway.url+'/messages',{headers:{...headers,'X-SOAI-Source':'feishu'},
      method:'POST',body:JSON.stringify({event_id:'group-one',text:'挂到议题',context:groupContext})})).json()
    assert.equal(group.session_id,job.session_id)
    assert.deepEqual(JSON.parse(group.context_json),groupContext)
    assert.equal((await fetch(gateway.url+'/messages',{headers,method:'POST',
      body:JSON.stringify({event_id:'bad-group',text:'spoof',context:groupContext})})).status,400)
    assert.equal((await fetch(gateway.url+'/messages',{headers:{...headers,'X-SOAI-Source':'feishu'},method:'POST',
      body:JSON.stringify({event_id:'missing-origin',text:'missing',context:{chat_type:'group',chat_id:'oc_group'}})})).status,400)
    assert.equal((await fetch(gateway.url+'/jobs/'+job.id,{headers:{...headers,'X-SOAI-User-Id':'b'}})).status,404)
    assert.equal((await fetch(gateway.url+'/messages',{headers,method:'POST',
      body:JSON.stringify({event_id:'spoof',text:'hello',roles:['admin']})})).status,400)
    const evidence={event_id:'natural',chat_id:'oc_group',message_id:'om_natural',speaker:'ou-a',text:'①',
      anchor:{message_id:'om_question',text:'请选择议题号'},recent:[]}
    const classify=(input,source='feishu')=>fetch(gateway.url+'/group-continuation',{
      headers:{...headers,'X-SOAI-Source':source},method:'POST',body:JSON.stringify(input)})
    assert.equal((await classify(evidence)).status,200)
    assert.equal((await classify(evidence,'erp')).status,400)
    assert.equal((await classify({...evidence,speaker:'ou-b'})).status,400)
    assert.equal(store.unresolvedEffects().length,0)
    store.beginEffect('ambiguous')
    assert.equal(store.unresolvedEffects().length,1)
  } finally {await gateway.close();store.close();rmSync(dir,{recursive:true,force:true})}
})
