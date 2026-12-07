/** Strict classifier responses cannot become business tool calls or choose another principal. */
import test from 'node:test'
import assert from 'node:assert/strict'
import { checkContinuation,continuationDecision } from '../group-continuation.mjs'

test('routing requires bounded group evidence and one boolean decision',()=>{
  const input={event_id:'event',chat_id:'oc_group',message_id:'om_answer',speaker:'ou_member',text:'①',
    anchor:{message_id:'om_question',text:'选哪个？'},recent:[]}
  assert.equal(checkContinuation(input),true)
  assert.equal(checkContinuation({...input,private_memory:'not allowed'}),false)
  assert.equal(checkContinuation({...input,text:'x'.repeat(6001)}),false)
  assert.deepEqual(continuationDecision('{"addressed":true}'),{addressed:true})
  for (const value of ['true','null','{"addressed":"yes"}','{"addressed":true,"tool":"attach_file_to_issue"}','```json\n{"addressed":true}\n```']) {
    assert.throws(()=>continuationDecision(value))
  }
})
