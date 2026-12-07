const assert = require('node:assert/strict')
const { test } = require('node:test')
const { countingSampleVerdict, inspectionItemState, inspectionMissingItems, mergeImportedCheckItems, prepareCheckSamples } = require('../src/lib/iqc-evidence.ts')

const plan = { 'II|计量': { n: 9 }, 'II|计数': { n: 12 } }
const variable = { category: '电气', item: '耐压', judge: '计量', upper: 5, pass: null, samples: [] }

test('identifies every missing item with its own index and sample quantity', () => {
  const checks = [
    { ...variable, pin: '绕组对绕组' },
    { ...variable, pin: '绕组对外壳' },
    { ...variable, item: '绝缘电阻', judge: '计数' },
    { ...variable, item: 'PD' },
    { ...variable, item: '单匝截面积', upper: null },
    { item: '外观', category: '外观', tol_type: '目视', pass: null },
    { item: '外观', category: '外观', tol_type: '目视', pass: null },
  ]
  const gaps = inspectionMissingItems(checks, plan)
  assert.equal(gaps.length, 7)
  assert.deepEqual(gaps.map(x => x.required), [9, 9, 12, 9, 9, 0, 0])
  assert.deepEqual(gaps.map(x => x.index), [0, 1, 2, 3, 4, 5, 6])
  assert.notEqual(gaps[0].pin, gaps[1].pin)
  assert.equal(gaps[4].needs_limits, true)
  assert.equal(gaps[5].needs_verdict, true)
})

test('partial, blank and invalid samples report different actionable gaps', () => {
  const [gap] = inspectionMissingItems([{ ...variable, pass: true, samples: ['0', '1', '', 'broken', false] }], plan)
  assert.equal(gap.valid, 2)
  assert.equal(gap.missing, 7)
  assert.equal(gap.blank, 1)
  assert.equal(gap.invalid, 2)
  assert.equal(inspectionItemState({ ...variable, pass: true, samples: ['1'] }, plan), '待补实测')
})

test('PASS, FAIL and explicit non-applicable decisions do not appear as missing', () => {
  const samples = Array(9).fill('0')
  assert.deepEqual(inspectionMissingItems([
    { ...variable, samples, pass: true },
    { ...variable, samples, pass: false },
    { ...variable, evidence_status: 'not_applicable' },
  ], plan), [])
})

test('supplier evidence and a missing plan never imply completed measurements', () => {
  const [supplier] = inspectionMissingItems([{ ...variable, evidence_status: 'supplier_report' }], plan)
  assert.equal(supplier.state, '供应商记录')
  assert.equal(supplier.needs_verdict, true)
  const [noPlan] = inspectionMissingItems([variable])
  assert.equal(noPlan.required, null)
  assert.equal(noPlan.missing, null)
})

test('import preparation preserves measurements and creates editable missing sample slots', () => {
  const full = { ...variable, samples: Array(36).fill('1.25'), pass: true }
  const original = JSON.stringify(full)
  const [kept, blank] = prepareCheckSamples([full, variable], plan)
  assert.equal(JSON.stringify(full), original)
  assert.deepEqual(kept.samples, full.samples)
  assert.equal(blank.samples.length, 9)
  assert.equal(blank.pass, null)
  assert.equal(inspectionMissingItems([blank], plan)[0].missing, 9)
})

test('counting accepts explicit PASS/FAIL and legacy OK/NG, with no extra numeric values', () => {
  const item = { ...variable, judge: '计数', pass: null, samples: Array(12).fill('PASS') }
  assert.equal(inspectionItemState(item, plan), 'PASS')
  assert.equal(inspectionItemState({ ...item, pass: true, samples: [...Array(11).fill('PASS'), 'FAIL'] }, plan), 'FAIL')
  assert.equal(inspectionItemState({ ...item, samples: Array(12).fill('OK') }, plan), 'PASS')
  assert.equal(inspectionItemState({ ...item, samples: [...Array(11).fill('PASS'), ''] }, plan), '待补实测')
  assert.equal(countingSampleVerdict(0), null)
  assert.equal(countingSampleVerdict(false), null)
  assert.equal(countingSampleVerdict('NG'), 'FAIL')
})

test('importing PD or electrical measurements preserves unsaved decisions in other items', () => {
  const manual = { ...variable, item: '绝缘', pin: '7-8', judge: '计数', samples: ['PASS', 'FAIL'] }
  const pendingPD = { ...variable, item: 'PD', pin: '2-6', samples: [] }
  const current = [manual, pendingPD]
  const incoming = [{ ...manual, samples: [] }, { ...pendingPD, samples: ['PASS'] }]
  const merged = mergeImportedCheckItems(current, incoming, [1])
  assert.deepEqual(merged[0].samples, ['PASS', 'FAIL'])
  assert.deepEqual(merged[1].samples, ['PASS'])
  assert.throws(() => mergeImportedCheckItems(current, [{ ...manual, pin: 'wrong' }, incoming[1]], [0]), /不一致/)
})

test('PD report-linked samples stay identical to the imported evidence when below the sampling quantity', () => {
  const linked = { ...variable, judge: '计数', samples: ['PASS'],
    source_manifest: { path: 'owned.json', sha256: 'digest', records: 1 } }
  const [prepared] = prepareCheckSamples([linked], plan)
  assert.deepEqual(prepared.samples, ['PASS'])
  assert.equal(inspectionMissingItems([prepared], plan)[0].missing, 11)
})
