import test from 'node:test'
import assert from 'node:assert/strict'
import { mailPrivate } from '../mail-access.mjs'

test('mail access follows the owner: private chats, ERP sessions and their own group messages, never automatic work',()=>{
  const job={source:'feishu',event_id:'om_request',context_json:JSON.stringify({chat_type:'p2p'})}
  const group={...job,context_json:JSON.stringify({chat_type:'group',chat_id:'oc_group',message_id:'om_request'})}
  assert.equal(mailPrivate({sandbox:false},job),true)
  assert.equal(mailPrivate({sandbox:false},{...job,source:'wecom'}),true)
  assert.equal(mailPrivate({sandbox:false},{...group,source:'wecom'}),true)
  assert.equal(mailPrivate({sandbox:false},{...group,source:'wecom',item_id:'automatic-item'}),false)
  assert.equal(mailPrivate({sandbox:false},{...job,source:'erp',context_json:null}),true)
  assert.equal(mailPrivate({sandbox:false},group),true,'asked in a group, answered in that group')
  for (const candidate of [
    {...job,source:'system'}, {...job,source:'browser'}, {...job,context_json:null},
    {...job,context_json:JSON.stringify({chat_type:'topic_group'})}, {...job,item_id:'automatic-item'},
    {...group,source:'system'}, {...group,item_id:'automatic-item'},
    ...['erp-task:T-1:2','task-private-reply:Q-1:T-1','task-reply:om_colleague:T-1'].map(event_id=>({...job,event_id})),
    ...['erp-task:T-1:2','task-reply:om_colleague:T-1','followup:om_request:1','routine:mail-review','coo-review:08',
      'mail-review-next:boss','meeting:m-1','topic:t-1'].map(event_id=>({...group,event_id})),
  ]) assert.equal(mailPrivate({sandbox:false},candidate),false,JSON.stringify(candidate))
  assert.equal(mailPrivate({sandbox:true},job),false)
  assert.equal(mailPrivate({sandbox:true},group),false)
})
