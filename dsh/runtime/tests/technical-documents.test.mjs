/** Reconciliation requires the exact original file, product/subitem, type and revision. */
import test from 'node:test'
import assert from 'node:assert/strict'
import { technicalReceipt,technicalReadArgs } from '../technical-documents.mjs'

test('a content-verified technical document cannot confirm another file or owner',()=>{
  const args={product_code:'ZZ-FIXTURE',zb_code:'ZB-000069',file_name:'SOP.xlsx',source_message_id:'om_source',doc_type:'SOP',rev:'B'}
  const receipt={...args,state:'confirmed',verified:true,sha256:'fixture-digest',document:{id:'document'}}
  assert.equal(technicalReceipt({verification:receipt},args),receipt)
  for (const change of [{product_code:'ZZ-OTHER'},{zb_code:'ZB-OTHER'},{file_name:'other.xlsx'},
    {source_message_id:'om_other'},{doc_type:'其他'},{rev:'C'}]) assert.equal(technicalReceipt({verification:receipt},{...args,...change}),null)
  assert.equal(technicalReceipt({verification:{...receipt,verified:false}},args),null)
  assert.deepEqual(technicalReadArgs({...args,note:'真实变更',report_date:'2026-10-15'}),args)
})
