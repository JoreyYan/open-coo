import test from 'node:test'
import assert from 'node:assert/strict'
import { mergeImportedCheckItems } from '../src/lib/iqc-evidence.ts'
import { standardChangeLabel, standardSyncSummary } from '../src/lib/iqc-standard-version.ts'

test('same printed version still explains changed standard content', () => {
  assert.match(standardChangeLabel({current:'1.3',latest:'1.3',changed:true}), /版本号未变，标准内容已更新/)
  assert.equal(standardChangeLabel({current:'1.2',latest:'1.3',changed:true}), '现行标准 v1.3')
})

test('sync receipts distinguish archived snapshots from preserved historical inspections', () => {
  const text = standardSyncSummary({refreshed:2,archived:2,preserved:7,unchanged:3,conflicts:1,
    items:[{id:'row',iqc_no:'IQC-TEST',action:'conflicts',error:'检验单已变化'}]})
  assert.match(text, /待检单已更新2张/)
  assert.match(text, /已归档旧快照2份/)
  assert.match(text, /保留历史检验单7张/)
  assert.match(text, /并发冲突1张/)
  assert.match(text, /IQC-TEST：检验单已变化/)
})

test('a changed unselected item cannot leave a removed criterion on the page after import', () => {
  const old = [{item:'电感',pin:'2-3',samples:['unsaved']},{item:'单匝截面积',samples:['']}]
  const incoming = [{item:'电感',pin:'2-3',samples:['62']},{item:'外观',samples:[]}]
  assert.throws(() => mergeImportedCheckItems(old,incoming,[0]), /与当前页面不一致/)
  assert.equal(old[0].samples[0], 'unsaved')
  assert.equal(old[1].item, '单匝截面积')
})

test('changed limits prevent measurement merging even when names and row counts match', () => {
  const old = [{item:'电感',lower:60,upper:70,samples:['unsaved']}]
  const incoming = [{item:'电感',lower:63,upper:67,samples:['65']}]
  assert.throws(() => mergeImportedCheckItems(old,incoming,[0]), /与当前页面不一致/)
  assert.deepEqual(old[0].samples, ['unsaved'])
})

test('same-standard import replaces only selected measurements and preserves other unsaved inputs', () => {
  const old = [{item:'电感',pin:'2-3',samples:['old']},{item:'外观',samples:['unsaved']}]
  const incoming = [{item:'电感',pin:'2-3',samples:['65']},{item:'外观',samples:['saved']}]
  const result = mergeImportedCheckItems(old,incoming,[0])
  assert.deepEqual(result[0].samples, ['65'])
  assert.equal(result[1],old[1])
  assert.deepEqual(old[0].samples,['old'])
})
