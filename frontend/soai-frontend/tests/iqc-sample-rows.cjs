const assert = require('node:assert/strict')
const { test } = require('node:test')
const { iqcSampleRows } = require('../src/lib/iqc-sample-rows.ts')

test('opposite electrical and PD sample order joins by serial rather than row position', () => {
  const rows = iqcSampleRows([{ samples: ['65', '66'], sample_serials: ['B', 'A'] }, { samples: ['FAIL', 'PASS'], sample_serials: ['A', 'B'] }])
  assert.deepEqual(rows.map(r => [r.serial, r.indices]), [['B', [0, 1]], ['A', [1, 0]]])
})
test('unlabelled manual and historical measurements stay separate from identified products', () => {
  const rows = iqcSampleRows([{ samples: ['65'], sample_serials: ['A'] }, { samples: ['PASS'] }])
  assert.deepEqual(rows.map(r => [r.serial, r.indices]), [['A', [0, -1]], ['', [-1, 0]]])
})
test('historical repeated serials remain visible instead of hiding a later sample', () => {
  const rows = iqcSampleRows([{ samples: ['65', '75'], sample_serials: ['A', 'A'] }])
  assert.deepEqual(rows.map(r => r.indices), [[0], [1]])
})
