/** A matching authoritative identity lookup settles pending applications; unrelated reads never do. */
import test from 'node:test'
import assert from 'node:assert/strict'
import { subitemReadArgs, subitemReceipt } from '../subitem-applications.mjs'
import { verifiers, settleable } from '../effect-reconcile.mjs'

const args={product_code:'ZZ-TEST',name:'线束V2',category:'线材',specification:'单体380±5，装配距壳35±1cm',apply_type:'量产',
  source_quote:'请按原图提交',source_message_id:'om_1',task_no:'T-20261112-004'}
const value={success:true,verified:true,found:true,state:'confirmed',request_key:'a'.repeat(64),
  application:{id:'fixture',status:'待审',zb_code:null},lookup:subitemReadArgs(args).lookup}

test('a lookup keeps material identity but never caller-controlled actor or source parameters',()=>{
  const {lookup}=subitemReadArgs({...args,applicant:'forged',session_id:'forged'})
  assert.equal(lookup.specification,args.specification)
  assert.equal(lookup.maker,'')
  assert.equal(lookup.ul_cert_no,'')
  assert.equal('source_message_id' in lookup,false)
  assert.equal('applicant' in lookup,false)
  assert.equal('session_id' in lookup,false)
})

test('pending application is confirmed without claiming approval or a generated ZB',()=>{
  assert.equal(subitemReceipt(value,args).application.status,'待审')
  assert.equal(subitemReceipt(value,args).application.zb_code,null)
  assert.equal(subitemReceipt({...value,verified:false},args),null)
  assert.equal(subitemReceipt({...value,lookup:{...value.lookup,specification:'旧45cm'}},args),null)
  assert.equal(subitemReceipt({...value,application:{status:'待审'}},args),null)
})

test('uncertain writes settle only through the complete original specification lookup',()=>{
  const verifier=verifiers.submit_subitem_application
  assert.deepEqual(verifier.read(args),{name:'get_subitem_application',arguments:subitemReadArgs(args)})
  assert.equal(verifier.settle(value,args).done.application.id,'fixture')
  const absent={success:true,verified:true,found:false,state:'absent',lookup:subitemReadArgs(args).lookup}
  assert.match(verifier.settle(absent,args).absent,/查不到/)
  assert.equal(verifier.settle({...absent,lookup:undefined},args),null)
  const pending={request_json:JSON.stringify({name:'submit_subitem_application',args,at:1000})}
  assert.equal(settleable(pending,{state:'running'},1e9,600000),null)
  assert.equal(settleable(pending,{state:'done'},700000,600000).name,'submit_subitem_application')
})

test('an explicit product record remains part of the read and receipt verification',()=>{
  const selected={...args,product_id:'product-original'}
  const selectedValue={...value,requested_product_id:'product-original',lookup:subitemReadArgs(selected).lookup}
  assert.equal(selectedValue.lookup.product_id,'product-original')
  assert.equal(verifiers.submit_subitem_application.read(selected).arguments.lookup.product_id,'product-original')
  assert.equal(subitemReceipt(selectedValue,selected).requested_product_id,'product-original')
  assert.equal(subitemReceipt({...selectedValue,requested_product_id:'product-ti'},selected),null)
  assert.equal(subitemReceipt({...selectedValue,lookup:value.lookup},selected),null)
  assert.equal(subitemReceipt({...selectedValue,lookup:{...selectedValue.lookup,product_id:'product-ti'}},selected),null)
})

test('a verified application lacking a requested original file cannot settle as a completed upload',()=>{
  const withFile={...args,source_files:[{source_message_id:'om_pdf',file_name:'图纸.pdf',doc_type:'图纸'}]}
  assert.equal(subitemReceipt(value,withFile),null)
  const file={kind:'soai_subitem_attachment',title:'图纸.pdf',source_message_id:'om_pdf',doc_type:'图纸',
    file_url:'https://example.invalid/original.pdf',sha256:'b'.repeat(64)}
  assert.equal(subitemReceipt({...value,attachments_verified:true,attachments_complete:true,
    application:{...value.application,files:[file]}},withFile).application.status,'待审')
  assert.equal(subitemReceipt({...value,attachments_verified:true,attachments_complete:true,
    application:{...value.application,files:[{...file,source_message_id:'om_other'}]}},withFile),null)
})
