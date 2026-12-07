/** Completion and failure belong to the latest attempt of the exact durable input. */
import test from 'node:test'
import assert from 'node:assert/strict'
import { workTurn,incompleteResponse } from '../work-output.mjs'

test('provider overflow survives the job wrapper; another turn cannot supply success',()=>{
  const rows=[{type:'turn/start',data:{turn:1}},{type:'user/message',data:{id:'request'}},
    {type:'turn/end',data:{turn:1,reason:{kind:'error',error:{code:'CONTEXT_WINDOW_EXCEEDED',message:'upstream diagnostic'}}}},
    {type:'turn/start',data:{turn:2}},{type:'user/message',data:{id:'other'}},
    {type:'assistant/message',data:{turn:2,message:{content:[{type:'text',text:'Other response'}]}}},
    {type:'turn/end',data:{turn:2,reason:{kind:'completed'}}}]
  assert.equal(workTurn(rows,'request').text,null)
  assert.equal(incompleteResponse(rows,'request').message,'dsh request failed: CONTEXT_WINDOW_EXCEEDED')
  rows.push({type:'turn/start',data:{turn:3}},{type:'user/message',data:{id:'request'}},
    {type:'assistant/message',data:{turn:3,message:{content:[{type:'text',text:'Recovered'}]}}},
    {type:'turn/end',data:{turn:3,reason:{kind:'completed'}}})
  assert.equal(workTurn(rows,'request').text,'Recovered')
  assert.equal(workTurn(rows,'missing'),null)
})

test('an aborted turn keeps its stable category and says which limit stopped it',()=>{
  const rows=reason=>[{type:'turn/start',data:{turn:1}},{type:'user/message',data:{id:'request'}},{type:'turn/end',data:{turn:1,reason}}]
  assert.equal(incompleteResponse(rows({kind:'aborted',reason:{kind:'hook',reason:'SOAI COO review time limit'}}),'request').message,
    'dsh work aborted: hook (SOAI COO review time limit)')
  assert.equal(incompleteResponse(rows({kind:'aborted',reason:{kind:'user'}}),'request').message,'dsh work aborted: user')
})
