import {test} from 'node:test'
import assert from 'node:assert/strict'
import {MeetingDocuments} from '../meeting-documents.mjs'

const url = 'https://example.feishu.cn/wiki/AB123'
const job = {id:'meeting', source:'feishu', event_id:'share'}
const read = {kind:'docx', success:true, complete:true, text:'卓胜铜螺母抽检无不良。\n恒通培训安排待定。'}

test('uses separate passages from a complete read only within its originating job', () => {
  const docs = new MeetingDocuments()
  docs.remember(job, url+'?from=share', read)
  assert.deepEqual(docs.passage(job,url+'#here','抽检无不良'), {uri:url, text:'卓胜铜螺母抽检无不良。'})
  assert.equal(docs.passage(job,url,'安排待定').text,'恒通培训安排待定。')
  assert.equal(docs.passage({...job,id:'other'},url,'安排待定'),null)
  assert.equal(docs.passage(job,url+'X','安排待定'),null)
  docs.forget(job)
  assert.equal(docs.passage(job,url,'抽检无不良'),null)
})

test('partial, unsuccessful, unrelated and non-document reads do not establish evidence', () => {
  for (const [request, result] of [
    [job,{...read,complete:false}], [job,{...read,success:false}], [job,{...read,kind:'sheet'}],
    [{...job,source:'system'},read], [{...job,event_id:'erp-task:synthetic'},read], [{...job,item_id:'follow-up'},read],
  ]) {
    const docs = new MeetingDocuments()
    docs.remember(request,url,result)
    assert.equal(docs.passage(request,url,'抽检无不良'),null)
  }
})

test('duplicate and ambiguous lines require a more specific source', () => {
  const docs = new MeetingDocuments()
  docs.remember(job,url,{...read,text:'培训完成\n培训完成\n调试完成'})
  assert.equal(docs.passage(job,url,'培训完成'),null)
  assert.equal(docs.passage(job,url,'完成'),null)
  assert.equal(docs.passage(job,url,'调试完成').text,'调试完成')
})

test('long documents expose contiguous recoverable pages and searchable middle passages',()=>{
  const docs=new MeetingDocuments(),text='甲'.repeat(2400)+'唯一时间戳'+'乙'.repeat(3800)
  let page=docs.remember(job,url,{...read,text,content:text}),result=page.text
  assert.equal(page.complete,false)
  assert.equal(page.content,undefined)
  while(page.next_offset!==null) {page=docs.page(job,url,page.next_offset);result+=page.text}
  assert.equal(result,text)
  assert.equal(docs.page(job,url,0,'唯一时间戳').offset,2400)
  assert.equal(docs.page(job,url,0,'不存在').found,false)
  assert.throws(()=>docs.page(job,url,text.length+1))
  assert.throws(()=>docs.page({...job,id:'another'},url))
})
