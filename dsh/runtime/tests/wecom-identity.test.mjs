/** WeCom senders receive only explicitly bound, fresh ERP identities; names and mailbox creator IDs grant none. */
import test from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,rmSync,writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {createWecomIdentityResolver} from '../wecom-identity.mjs'

function fixture(t,bindings=[]) {
  const dir=mkdtempSync(join(tmpdir(),'wecom-identity-'))
  const config={sandbox:false,stateDir:dir,identitiesPath:join(dir,'identities.json'),identityMaxAgeMs:180000,wecomAccountOwner:'owner'}
  const people=[
    {id:'owner',email:'owner@example.invalid',name:'负责人',roles:['admin'],feishuOpenId:'ou_owner'},
    {id:'quality',email:'quality@example.invalid',name:'品质同事',roles:['quality'],feishuOpenId:'ou_quality'},
    {id:'other',email:'other@example.invalid',name:'另一位同事',roles:[],feishuOpenId:'ou_other'},
  ].map(person=>({...person,active:true,tokens:{browser:person.id+'-browser-'.repeat(4),erp:person.id+'-erp-'.repeat(5)}}))
  const save=(users=people,updated_at=Date.now())=>writeFileSync(config.identitiesPath,JSON.stringify({updated_at,users}))
  save()
  const previous=new Map(['COO_MAIL_ACCOUNTS_JSON','SOAI_WECOM_USER_BINDINGS_JSON','COO_MAIL_STATE_DIR','SOAI_DSH_STATE'].map(name=>[name,process.env[name]]))
  process.env.COO_MAIL_STATE_DIR=dir
  process.env.SOAI_DSH_STATE=dir
  process.env.COO_MAIL_ACCOUNTS_JSON=JSON.stringify({owner:{provider:'wecom_cli',creator_id:'wo_cli_creator',
    address:'owner@example.invalid',bot_id:'aib_fixture',bot_secret:'fixture-only-secret',allow_send:true}})
  process.env.SOAI_WECOM_USER_BINDINGS_JSON=JSON.stringify(bindings)
  t.after(()=>{
    for (const [name,value] of previous) if(value===undefined)delete process.env[name];else process.env[name]=value
    rmSync(dir,{recursive:true,force:true})
  })
  return {config,people,save}
}

test('unknown senders and a CLI creator are not implicitly the account owner',async t=>{
  const {config}=fixture(t)
  delete process.env.SOAI_WECOM_USER_BINDINGS_JSON
  const resolve=createWecomIdentityResolver(config)
  for(const sender of ['wo_cli_creator','owner','owner@example.invalid','负责人','external-person','wo_external']) {
    assert.equal(await resolve(sender),null,sender)
  }
})

test('each verified sender maps to their own current enterprise permissions',async t=>{
  const {config}=fixture(t,[{wecom_user_id:'ws_owner',user_id:'owner'},{wecom_user_id:'ws_quality',user_id:'quality'}])
  const resolve=createWecomIdentityResolver(config)
  assert.equal((await resolve('ws_owner')).id,'owner')
  const colleague=await resolve('ws_quality')
  assert.equal(colleague.id,'quality')
  assert.deepEqual(colleague.roles,['quality'])
  assert.equal(colleague.feishuOpenId,'ou_quality')
  assert.equal(await resolve('ws_other'),null)
  assert.equal(await resolve('WS_QUALITY'),null,'opaque IDs are case-sensitive')
})

test('an account stored only on the server volume authorizes the same explicit identity bindings',async t=>{
  const {config}=fixture(t,[{wecom_user_id:'ws_quality',user_id:'quality'}])
  writeFileSync(join(config.stateDir,'mail-accounts.json'),process.env.COO_MAIL_ACCOUNTS_JSON,{mode:0o600})
  delete process.env.COO_MAIL_ACCOUNTS_JSON
  const resolve=createWecomIdentityResolver(config)
  assert.equal((await resolve('ws_quality')).id,'quality')
  assert.equal(await resolve('wo_cli_creator'),null,'a volume account creator is still not an identity binding')
})

test('mail state fallback and explicit account overrides use the shared account loader',async t=>{
  const {config}=fixture(t,[{wecom_user_id:'ws_quality',user_id:'quality'}])
  const account=JSON.parse(process.env.COO_MAIL_ACCOUNTS_JSON).owner
  writeFileSync(join(config.stateDir,'mail-accounts.json'),JSON.stringify({owner:{...account,provider:'imap'}}),{mode:0o600})
  delete process.env.COO_MAIL_STATE_DIR
  assert.equal((await createWecomIdentityResolver(config)('ws_quality')).id,'quality')
  process.env.COO_MAIL_ACCOUNTS_JSON='{}'
  assert.throws(()=>createWecomIdentityResolver(config),/WeCom|mailbox|account|configuration/i)
})

test('permissions and revocation are re-read after the resolver has been created',async t=>{
  const {config,people,save}=fixture(t,[{wecom_user_id:'ws_quality',user_id:'quality'}])
  const resolve=createWecomIdentityResolver(config)
  assert.deepEqual((await resolve('ws_quality')).roles,['quality'])
  people[1].roles=[];save()
  assert.deepEqual((await resolve('ws_quality')).roles,[])
  people[1].active=false;save()
  assert.equal(await resolve('ws_quality'),null)
})

test('a removed or unavailable mapped enterprise user never falls back to the mailbox owner',async t=>{
  const {config,people,save}=fixture(t,[{wecom_user_id:'ws_unknown',user_id:'missing'},
    {wecom_user_id:'ws_quality',user_id:'quality'}])
  const resolve=createWecomIdentityResolver(config)
  assert.equal(await resolve('ws_unknown'),null)
  save(people.filter(person=>person.id!=='quality'))
  assert.equal(await resolve('ws_quality'),null)
})

test('revoking the selected mailbox owner also suspends chat access',async t=>{
  const {config,people,save}=fixture(t,[{wecom_user_id:'ws_quality',user_id:'quality'}])
  const resolve=createWecomIdentityResolver(config)
  people[0].active=false;save()
  assert.equal(await resolve('ws_quality'),null)
})

test('a mapped person without an enterprise email cannot use the ERP business path',async t=>{
  const {config,people,save}=fixture(t,[{wecom_user_id:'ws_quality',user_id:'quality'}])
  const resolve=createWecomIdentityResolver(config)
  people[1].email='';save()
  assert.equal(await resolve('ws_quality'),null)
  people[1].email='quality@example.invalid';save()
  assert.equal((await resolve('ws_quality')).id,'quality')
})

test('stale or malformed directory data fails closed without leaking its contents',async t=>{
  const {config,people,save}=fixture(t,[{wecom_user_id:'ws_quality',user_id:'quality'}])
  const resolve=createWecomIdentityResolver(config)
  save(people,Date.now()-config.identityMaxAgeMs-1000)
  await assert.rejects(resolve('ws_quality'),/identity verification is unavailable/)
  writeFileSync(config.identitiesPath,'not-json fixture-sensitive-content')
  await assert.rejects(resolve('ws_quality'),error=>error.message.includes('access is suspended')
    && !error.message.includes('fixture-sensitive-content'))
})

test('bindings accept only their two verified ID fields and bounded opaque IDs',t=>{
  const {config}=fixture(t)
  const invalid=[{},null,'quality',[{}],[{wecom_user_id:'ws_quality',user_id:'quality',roles:['admin']}],
    [{wecom_user_id:'',user_id:'quality'}],[{wecom_user_id:'ws quality',user_id:'quality'}],
    [{wecom_user_id:'ws_quality',user_id:'quality\n'}],[{wecom_user_id:'x'.repeat(257),user_id:'quality'}]]
  for(const value of invalid) {
    process.env.SOAI_WECOM_USER_BINDINGS_JSON=JSON.stringify(value)
    assert.throws(()=>createWecomIdentityResolver(config),/must contain only verified/)
  }
})

test('duplicate sender IDs or enterprise user IDs reject startup instead of overwriting a binding',t=>{
  const {config}=fixture(t)
  for(const value of [
    [{wecom_user_id:'ws_one',user_id:'owner'},{wecom_user_id:'ws_one',user_id:'quality'}],
    [{wecom_user_id:'ws_one',user_id:'quality'},{wecom_user_id:'ws_two',user_id:'quality'}],
  ]) {
    process.env.SOAI_WECOM_USER_BINDINGS_JSON=JSON.stringify(value)
    assert.throws(()=>createWecomIdentityResolver(config),/duplicate/)
  }
})

test('invalid mailbox selection and malformed JSON report no raw configuration data',t=>{
  const {config}=fixture(t)
  for(const value of [undefined,'','missing','owner\n']) {
    assert.throws(()=>createWecomIdentityResolver({...config,wecomAccountOwner:value}),/wecomAccountOwner|mailbox account owner/)
  }
  for(const value of ['[]','null','{}',JSON.stringify({owner:{provider:'imap',creator_id:'wo_cli_creator'}}),
    JSON.stringify({owner:{provider:'wecom_cli',creator_id:''}})]) {
    process.env.COO_MAIL_ACCOUNTS_JSON=value
    assert.throws(()=>createWecomIdentityResolver(config),/WeCom|mailbox|account|configuration/i)
  }
  process.env.COO_MAIL_ACCOUNTS_JSON='not-json fixture-sensitive-secret'
  assert.throws(()=>createWecomIdentityResolver(config),error=>/JSON|configuration/i.test(error.message)
    && !error.message.includes('fixture-sensitive-secret'))
})

test('malformed binding JSON is rejected without displaying the configured IDs',t=>{
  const {config}=fixture(t)
  process.env.SOAI_WECOM_USER_BINDINGS_JSON='not-json fixture-private-id'
  assert.throws(()=>createWecomIdentityResolver(config),error=>error.message.includes('invalid JSON')
    && !error.message.includes('fixture-private-id'))
})

test('malformed sender input cannot select a person or carry model-supplied roles',async t=>{
  const {config}=fixture(t,[{wecom_user_id:'ws_quality',user_id:'quality'}])
  const resolve=createWecomIdentityResolver(config)
  for(const sender of [null,undefined,{},[],{userid:'ws_quality',roles:['admin']},'',
    'ws_quality\n',' ws_quality','ws_quality ',true,'x'.repeat(257)]) assert.equal(await resolve(sender),null)
})
