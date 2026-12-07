/** Compaction thresholds per model route: early for the Gemini chat routes, roomy for the DeepSeek work lanes. */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import BasicCompactionEngine from '@deepseek-ai/dsh-compaction-basic'
import { compactionConfig } from '../compaction-policy.mjs'

const production={sandbox:false,geminiEnabled:true,provider:'gemini-official',model:'gemini-4-neon',
  backgroundProvider:'deepseek-official',backgroundModel:'deepseek-v4-pro'}
const WINDOW=1048576

test('mail, review and background work keep the roomy threshold while the Gemini chat routes compact early',()=>{
  const config=compactionConfig(production,{})
  assert.deepEqual(config,{thresholdRatio:0.11,retainRatio:0.03,
    modelPolicies:[{provider:'deepseek-official',model:'deepseek-v4-pro',thresholdRatio:0.5,retainRatio:0.2}]})
  // The mail that hit its time limit on 12-01 compacted at about 115K tokens; its route now waits until about 524K.
  assert.equal(Math.floor(WINDOW*config.thresholdRatio),115343)
  assert.equal(Math.floor(WINDOW*config.modelPolicies[0].thresholdRatio),524288)
  // The plugin's own schema accepts the shape, and each policy keeps less than it triggers at.
  assert.doesNotThrow(()=>BasicCompactionEngine.Config(config))
  for (const policy of [config,...config.modelPolicies]) assert.ok(policy.retainRatio<policy.thresholdRatio)
})

test('deployments without a separate DeepSeek lane are unchanged',()=>{
  // DeepSeek only: one route, the earlier defaults.
  assert.deepEqual(compactionConfig({sandbox:false,provider:'deepseek-official',model:'deepseek-v4-pro',
    backgroundProvider:'deepseek-official',backgroundModel:'deepseek-v4-pro'},{}),{thresholdRatio:0.5,retainRatio:0.2})
  // The acceptance sandbox never compacts early, with or without the Gemini flag.
  assert.deepEqual(compactionConfig({sandbox:true},{}),{thresholdRatio:0.5,retainRatio:0.2})
  assert.deepEqual(compactionConfig({sandbox:true,geminiEnabled:true},{}),{thresholdRatio:0.5,retainRatio:0.2})
  // Background work moved onto the chat model shares its policy; a duplicate entry would stop the plugin loading.
  assert.deepEqual(compactionConfig({...production,backgroundProvider:'gemini-official',backgroundModel:'gemini-4-neon'},{}),
    {thresholdRatio:0.11,retainRatio:0.03})
})

test('each threshold can be tuned from the environment without touching the other',()=>{
  assert.deepEqual(compactionConfig(production,{SOAI_COMPACT_THRESHOLD_RATIO:'0.2',SOAI_COMPACT_RETAIN_RATIO:'0.05'}),
    {thresholdRatio:0.2,retainRatio:0.05,
      modelPolicies:[{provider:'deepseek-official',model:'deepseek-v4-pro',thresholdRatio:0.5,retainRatio:0.2}]})
  assert.deepEqual(compactionConfig(production,{SOAI_BACKGROUND_COMPACT_THRESHOLD_RATIO:'0.35',SOAI_BACKGROUND_COMPACT_RETAIN_RATIO:'0.1'}).modelPolicies,
    [{provider:'deepseek-official',model:'deepseek-v4-pro',thresholdRatio:0.35,retainRatio:0.1}])
})
