/** Model tuning values are optional, but invalid ones must stop startup. */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync,rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { readConfig } from '../config.mjs'
import { setupSandbox } from '../sandbox-setup.mjs'

test('model tuning is optional and rejects unsupported values',()=>{
  const temp=mkdtempSync(join(tmpdir(),'soai-config-'))
  try {
    const base='http://127.0.0.1:1'
    assert.equal(readConfig(setupSandbox(temp,base).path).reasoningEffort,undefined)
    assert.deepEqual(readConfig(setupSandbox(temp,base,{responsibilities:{quality:'品质主管',warehouse:'仓库主管'}}).path).responsibilities,
      {quality:'品质主管',warehouse:'仓库主管'})
    for(const responsibilities of [{quality:''},{quality:'品质主管',warehouse:''},{quality:42,warehouse:'仓库主管'}]) {
      assert.throws(()=>readConfig(setupSandbox(temp,base,{responsibilities}).path),/Invalid sandbox config/)
    }
    const tuned=readConfig(setupSandbox(temp,base,{fastModel:'deepseek-flash',reasoningEffort:'max',maxOutputTokens:393216}).path)
    assert.equal(tuned.maxOutputTokens,393216)
    const batch=readConfig(setupSandbox(temp,base,{completionGate:true,gateMaxSteps:2,taskMaxRounds:20,
      llmRetries:3,repeatReminder:true,timeContext:true}).path)
    assert.equal(batch.taskMaxRounds,20)
    assert.equal(readConfig(setupSandbox(temp,base,{modelQuotaCheckMs:900000}).path).modelQuotaCheckMs,900000)
    assert.equal(readConfig(setupSandbox(temp,base,{matterWork:true,taskSyncMs:60000}).path).matterWork,true)
    assert.throws(()=>readConfig(setupSandbox(temp,base,{matterWork:'on'}).path),/Invalid sandbox config/)
    const review=readConfig(setupSandbox(temp,base,{cooReview:true,cooMeetings:false,cooReviewHours:[8,12,23],cooDigestTo:'赵明远'}).path)
    assert.deepEqual(review.cooReviewHours,[8,12,23])
    const observing=readConfig(setupSandbox(temp,base,{cooReview:true,cooReviewObserve:true,cooReviewReasoningEffort:'high',cooReviewTurnTimeoutMs:900000}).path)
    assert.deepEqual([observing.cooReviewObserve,observing.cooReviewReasoningEffort,observing.cooReviewTurnTimeoutMs],[true,'high',900000])
    for (const bad of [{cooReviewObserve:'observe'},{cooReviewReasoningEffort:'medium'},{cooReviewTurnTimeoutMs:0}]) {
      assert.throws(()=>readConfig(setupSandbox(temp,base,bad).path),undefined,JSON.stringify(bad))
    }
    for (const bad of [{cooReview:'on'},{cooMeetings:1},{cooReviewHours:[]},{cooReviewHours:[24]},{cooReviewHours:[8,8]},{cooDigestTo:''},
      {closureReviewBatch:0},{closureReviewBatch:21},{closureReviewBatch:'3'}]) {
      assert.throws(()=>readConfig(setupSandbox(temp,base,bad).path),/Invalid sandbox config/)
    }
    assert.equal(readConfig(setupSandbox(temp,base,{quietHours:'21:00-08:30'}).path).quietHours,'21:00-08:30')
    const pyAndPrune=readConfig(setupSandbox(temp,base,{
      toolPruneThresholdChars:160000,toolPruneHeadChars:120000,toolPruneTailChars:32000,
      pythonExec:true,pythonExecTimeoutMs:120000,pythonExecMaxToolCalls:80,
      businessMailReasoningEffort:'high',businessMailTurnTimeoutMs:900000,taskSyncCacheMs:30000,
      chatConcurrency:2,mailConcurrency:1,backgroundConcurrency:1,subagents:true,subagentTimeoutMs:90000,
    }).path)
    assert.equal(pyAndPrune.toolPruneThresholdChars,160000)
    assert.equal(pyAndPrune.pythonExec,true)
    assert.equal(pyAndPrune.businessMailReasoningEffort,'high')
    assert.equal(pyAndPrune.businessMailTurnTimeoutMs,900000)
    assert.equal(pyAndPrune.taskSyncCacheMs,30000)
    assert.equal(pyAndPrune.chatConcurrency,2)
    assert.equal(pyAndPrune.mailConcurrency,1)
    assert.equal(pyAndPrune.backgroundConcurrency,1)
    assert.equal(pyAndPrune.subagents,true)
    assert.equal(pyAndPrune.subagentTimeoutMs,90000)
    assert.throws(()=>readConfig(setupSandbox(temp,base,{toolPruneThresholdChars:10000,toolPruneHeadChars:8000,toolPruneTailChars:3000}).path),/toolPrune budgets/)
    for (const bad of [{quietHours:'21-8'},{quietHours:'24:00-08:00'},{reasoningEffort:'extreme'},{maxOutputTokens:393217},{maxOutputTokens:0},{fastModel:''},
      {completionGate:'on'},{gateMaxSteps:0},{gateMaxSteps:6},{taskMaxRounds:0},{llmRetries:-1},{llmRetries:11},
      {modelQuotaCheckMs:0},{modelQuotaCheckMs:'900000'},{repeatReminder:1},{timeContext:'yes'},
      {businessMailReasoningEffort:'turbo'},{businessMailTurnTimeoutMs:0},{taskSyncCacheMs:-1},
      {chatConcurrency:0},{chatConcurrency:9},{mailConcurrency:0},{backgroundConcurrency:5},
      {subagents:'on'},{subagentTimeoutMs:500},
      {pythonExec:'on'},{pythonExecTimeoutMs:500},{pythonExecMaxToolCalls:0},{toolPruneThresholdChars:500}]) {
      assert.throws(()=>readConfig(setupSandbox(temp,base,bad).path),/Invalid sandbox config/)
    }
  } finally {rmSync(temp,{recursive:true,force:true})}
})
