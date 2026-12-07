/** File-backed mail authorizations and explicit overrides must resolve identically for the chat transport. */
import test from 'node:test'
import assert from 'node:assert/strict'
import {mkdtempSync,mkdirSync,writeFileSync,chmodSync,rmSync} from 'node:fs'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {selectedWecomAccount} from '../wecom-account.mjs'

const account={provider:'wecom_cli',bot_id:'bot-volume',creator_id:'creator-volume',bot_secret:'test-secret-never-log'}
function fixture(t) {
  const directory=mkdtempSync(join(tmpdir(),'wecom-account-'))
  const previous=new Map(['COO_MAIL_STATE_DIR','SOAI_DSH_STATE','COO_MAIL_ACCOUNTS_JSON'].map(key=>[key,process.env[key]]))
  for (const key of previous.keys()) delete process.env[key]
  t.after(()=>{
    for (const [key,value] of previous) if(value===undefined)delete process.env[key];else process.env[key]=value
    rmSync(directory,{recursive:true,force:true})
  })
  const config={stateDir:directory,wecomAccountOwner:'verified-owner'}
  function write(value={['verified-owner']:account},dir=directory) {
    mkdirSync(dir,{recursive:true})
    const path=join(dir,'mail-accounts.json')
    writeFileSync(path,typeof value==='string'?value:JSON.stringify(value),{mode:0o600})
    return path
  }
  return {directory,config,write}
}

test('the configured state directory loads an existing volume authorization without environment accounts',t=>{
  const f=fixture(t);f.write()
  assert.deepEqual(selectedWecomAccount(f.config),account)
})

test('mail state then harness state take priority over the runtime state directory',t=>{
  const f=fixture(t);f.write()
  const harness=join(f.directory,'harness'),mail=join(f.directory,'mail')
  f.write({'verified-owner':{...account,bot_id:'bot-harness'}},harness)
  f.write({'verified-owner':{...account,bot_id:'bot-mail'}},mail)
  process.env.SOAI_DSH_STATE=harness
  assert.equal(selectedWecomAccount(f.config).bot_id,'bot-harness')
  process.env.COO_MAIL_STATE_DIR=mail
  assert.equal(selectedWecomAccount(f.config).bot_id,'bot-mail')
  process.env.COO_MAIL_STATE_DIR=''
  assert.equal(selectedWecomAccount(f.config).bot_id,'bot-harness')
})

test('environment accounts override a whole owner entry and leave other volume accounts available',t=>{
  const f=fixture(t);f.write({'verified-owner':account,other:account})
  const override={...account,bot_id:'bot-override',creator_id:'override-creator',bot_secret:'override-secret'}
  process.env.COO_MAIL_ACCOUNTS_JSON=JSON.stringify({'verified-owner':override})
  assert.deepEqual(selectedWecomAccount(f.config),override)
  assert.deepEqual(selectedWecomAccount({...f.config,wecomAccountOwner:'other'}),account)
  process.env.COO_MAIL_ACCOUNTS_JSON=JSON.stringify({'verified-owner':{bot_id:'partial-override'}})
  assert.throws(()=>selectedWecomAccount(f.config),/incomplete/)
})

test('a missing volume file permits explicit environment authorization but never selects an arbitrary owner',t=>{
  const f=fixture(t)
  process.env.COO_MAIL_ACCOUNTS_JSON=JSON.stringify({'verified-owner':account})
  assert.deepEqual(selectedWecomAccount(f.config),account)
  assert.throws(()=>selectedWecomAccount({...f.config,wecomAccountOwner:'absent'}),/explicitly selected/)
})

test('file and environment JSON errors reveal neither secrets nor their raw contents',t=>{
  const f=fixture(t)
  const safe=operation=>assert.throws(operation,error=>/WeCom.*configuration/.test(error.message) && !error.message.includes(account.bot_secret))
  for (const invalid of ['{'+account.bot_secret,[],null,42]) {
    f.write(invalid)
    safe(()=>selectedWecomAccount(f.config))
  }
  f.write()
  for (const invalid of ['{'+account.bot_secret,'[]','null','42']) {
    process.env.COO_MAIL_ACCOUNTS_JSON=invalid
    safe(()=>selectedWecomAccount(f.config))
  }
})

test('unsafe POSIX file permissions reject authorization even when the environment would override it',t=>{
  const f=fixture(t),path=f.write()
  chmodSync(path,0o644)
  process.env.COO_MAIL_ACCOUNTS_JSON=JSON.stringify({'verified-owner':account})
  const descriptor=Object.getOwnPropertyDescriptor(process,'platform')
  Object.defineProperty(process,'platform',{...descriptor,value:'linux'})
  try {
    assert.throws(()=>selectedWecomAccount(f.config),error=>/only by its service owner/.test(error.message) && !error.message.includes(account.bot_secret))
  } finally {Object.defineProperty(process,'platform',descriptor)}
})

test('invalid providers and incomplete selected credentials fail without exposing their values',t=>{
  const f=fixture(t)
  for (const value of [[],null,{...account,provider:'imap'},{...account,bot_id:''},
    {...account,creator_id:'bad id'},{...account,bot_secret:'secret\nvalue'}]) {
    f.write({'verified-owner':value})
    assert.throws(()=>selectedWecomAccount(f.config),error=>/Selected WeCom account/.test(error.message) && !error.message.includes(account.bot_secret))
  }
})
