import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { Store } from '../store.mjs'
import { scheduleWithoutLookup, latestDrafts, claimsMailbox, draftIssues, draftSteer, withDrafts } from '../mail-drafts.mjs'

const body='各位好：\n\n一、原因分析\n层间 PP 胶含量不足，压合后形成微通道。\n\n二、交付计划\n22kW 现有库存 215、在途 3999，新结构板交期待大版测试结果确认（待确认）。\n\n顺颂商祺'
const draft={to:['buyer@example.invalid'],cc:[],subject:'22kW PCB 耐压不良原因分析',body,draft_id:'d1',state:'draft'}

test('a draft that mentions schedules needs an ERP planning lookup in the same job first',()=>{
  assert.equal(scheduleWithoutLookup('draft_mail',{subject:'改善方案',body:'交期待大版测试确认'},new Set()),true)
  assert.equal(scheduleWithoutLookup('draft_mail',{subject:'对策导入安排',body:'见下'},undefined),true)
  assert.equal(scheduleWithoutLookup('draft_mail_reply',{body:'新版下周导入'},new Set(['read_mail'])),true)
  for (const lookup of ['get_planning_summary','get_delivery_board','erp_get','supabase_query','feishu_records']) {
    assert.equal(scheduleWithoutLookup('draft_mail',{subject:'交期',body:'x'},new Set([lookup])),false)
  }
  assert.equal(scheduleWithoutLookup('draft_mail',{subject:'规格书',body:'附件为两款原始规格书。'},new Set()),false)
  assert.equal(scheduleWithoutLookup('send_mail',{body:'交期'},new Set()),false)
})

test('a revised draft replaces the earlier one; a different email is kept',()=>{
  const revised={...draft,body:'改过的正文内容在这里',draft_id:'d2'}
  const other={...draft,subject:'另一封',draft_id:'d3'}
  assert.deepEqual(latestDrafts([draft,revised,other]).map(d=>d.draft_id),['d2','d3'])
})

test('saying the draft is in the mailbox drafts folder is caught, negations are not',()=>{
  assert.equal(claimsMailbox('附：草稿已保存在你的邮箱草稿箱。'),true)
  assert.equal(claimsMailbox('已放入草稿箱，请查看'),true)
  assert.equal(claimsMailbox('草稿只保存在 SOAI，你的邮箱草稿箱里看不到'),false)
  assert.equal(claimsMailbox('草稿没有存进邮箱草稿箱'),false)
  assert.equal(claimsMailbox('草稿只保存在SOAI，不在本人邮箱的草稿箱，邮箱里看不到'),false)
  assert.equal(claimsMailbox('邮件草稿已写好'),false)
})

test('a summary-only reply misses the draft; a pasted body counts despite formatting',()=>{
  const summary='junyu，邮件草稿已写好 ✅\n**主题**：22kW PCB 耐压不良原因分析\n**内容**：①原因分析②交付计划\n附：草稿已保存在你的邮箱草稿箱。'
  const issues=draftIssues([draft],summary)
  assert.equal(issues.missing.length,1);assert.equal(issues.claim,true)
  assert.match(draftSteer(issues),/贴出草稿全文/);assert.match(draftSteer(issues),/不能说草稿已存进邮箱草稿箱/)
  const pasted='草稿全文如下：\n> **各位好：**\n> 一、原因分析\n> 层间 PP 胶含量不足，压合后形成微通道。\n> 二、交付计划\n> 22kW 现有库存 215、在途 3999，新结构板交期待大版测试结果确认（待确认）。\n> 顺颂商祺'
  assert.deepEqual(draftIssues([draft],pasted),{missing:[],claim:false})
  // A tool result echoed as JSON still shows the body.
  assert.deepEqual(draftIssues([draft],JSON.stringify(draft)),{missing:[],claim:false})
})

test('the completed reply gets the full draft appended only when it is still missing',()=>{
  const fixed=withDrafts('草稿已写好，附：草稿已保存在你的邮箱草稿箱。',[draft])
  assert.match(fixed,/草稿全文（只保存在 SOAI，你的邮箱草稿箱里看不到/)
  assert.match(fixed,/收件人：buyer@example\.invalid\n主题：22kW PCB 耐压不良原因分析\n\n各位好：/)
  assert.ok(fixed.includes(body))
  const complete='草稿如下：\n'+body
  assert.equal(withDrafts(complete,[draft]),complete)
  assert.match(withDrafts(complete+'\n已保存在你的邮箱草稿箱',[draft]),/注：草稿只保存在 SOAI/)
  assert.equal(withDrafts('无草稿的回复',[]),'无草稿的回复')
})

test('finished draft writes are read back per job from durable effect receipts',()=>{
  const store=new Store(join(mkdtempSync(join(tmpdir(),'soai-drafts-')),'soai.sqlite'))
  store.beginEffect('op1',{name:'draft_mail',args:{},user_id:'boss',job_id:'job-a'});store.finishEffect('op1',draft)
  store.beginEffect('op2',{name:'draft_mail',args:{},user_id:'boss',job_id:'job-b'});store.finishEffect('op2',{...draft,draft_id:'other'})
  store.beginEffect('op3',{name:'draft_mail_reply',args:{},user_id:'boss',job_id:'job-a'})
  store.beginEffect('op4',{name:'add_task',args:{},user_id:'boss',job_id:'job-a'});store.finishEffect('op4',{ok:true})
  assert.deepEqual(store.doneEffects('job-a',['draft_mail','draft_mail_reply']).map(d=>d.draft_id),['d1'])
  store.finishEffect('op3',{...draft,draft_id:'reply'})
  assert.deepEqual(store.doneEffects('job-a',['draft_mail','draft_mail_reply']).map(d=>d.draft_id),['d1','reply'])
  store.db.close()
})
