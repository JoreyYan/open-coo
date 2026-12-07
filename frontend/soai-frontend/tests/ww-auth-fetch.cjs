const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const assert = require('node:assert/strict')
const ts = require('typescript')
const source = fs.readFileSync(path.join(__dirname, '../src/lib/ww-auth-fetch.ts'), 'utf8')
const code = ts.transpileModule(source, {compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2020}}).outputText
async function scenario(status, refreshed, retryStatus = 200, networkFailure = false) {
  let token='old', refreshes=0; const calls=[]
  const context={exports:{},Headers,localStorage:{getItem:()=>JSON.stringify({access_token:token})},
    fetch:async(url,init)=>{calls.push({url,token:init.headers.get('Authorization'),body:init.body});
      if(networkFailure)throw new Error('network failure')
      return {status:calls.length===1?status:retryStatus}}}
  vm.runInNewContext(code,context)
  let response, error
  try {response=await context.exports.wwAuthFetch('/fixture',{method:'POST',body:'unchanged'},async()=>{refreshes++;token='new';return refreshed})}
  catch(e){error=e}
  return {calls,refreshes,response,error}
}
;(async()=>{
  let r=await scenario(401,true)
  assert.equal(r.refreshes,1);assert.equal(r.calls.length,2)
  assert.equal(r.calls[1].token,'Bearer new');assert.equal(r.calls[1].body,'unchanged')
  r=await scenario(401,false);assert.equal(r.calls.length,1);assert.equal(r.response.status,401)
  r=await scenario(401,true,401);assert.equal(r.calls.length,2);assert.equal(r.refreshes,1)
  for(const status of [200,400,403,409,500,503]){
    r=await scenario(status,true);assert.equal(r.calls.length,1);assert.equal(r.refreshes,0)
  }
  r=await scenario(0,true,200,true);assert.ok(r.error);assert.equal(r.calls.length,1);assert.equal(r.refreshes,0)
  console.log('Auth retry checks passed: renewed token, failed renewal, bounded retry, no replay on network/server/business errors.')
})().catch(e=>{console.error(e);process.exitCode=1})
