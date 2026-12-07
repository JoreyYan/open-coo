/** Uncertain image writes settle only on content and location readback, never an attachment link. */
import test from 'node:test'
import assert from 'node:assert/strict'
import { docImageReceipt,docImageReadArgs } from '../doc-images.mjs'
import { verifiers } from '../effect-reconcile.mjs'
import { businessCall, BusinessOperationError } from '../business.mjs'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve, sep } from 'node:path'

const args={url:'https://company.feishu.cn/docx/DOC',section:'四、现象与证据',
  images:[{url:'https://storage.example/a.jpg'},{url:'https://storage.example/b.jpg'}],summary:'嵌入原图'}
const receipt={verified:true,url:args.url,section:args.section,images:args.images.map((image,index)=>({
  source_url:image.url,block_id:`block${index}`,file_token:`media${index}`,sha256:'a'.repeat(64),verified:true}))}

test('a readback must match all sources in order and the exact document and section',()=>{
  assert.equal(docImageReceipt(receipt,args),receipt)
  for (const change of [{verified:false},{url:'https://company.feishu.cn/docx/OTHER'},
    {section:'五、原因分析'},{images:receipt.images.slice(0,1)},{images:[...receipt.images].reverse()},
    {images:receipt.images.map(image=>({...image,file_token:''}))},
    {images:receipt.images.map(image=>({...image,sha256:'different'}))},
    {images:receipt.images.map(image=>({...image,verified:false}))}]) {
    assert.equal(docImageReceipt({...receipt,...change},args),null)
  }
})

test('reconciliation reads only and never releases a partial or missing result for blind retry',()=>{
  const verifier=verifiers.insert_feishu_doc_images
  assert.deepEqual(verifier.read(args),{name:'get_feishu_doc_images',arguments:docImageReadArgs(args)})
  assert.equal('summary' in docImageReadArgs(args),false)
  assert.equal(verifier.settle(receipt,args).done,receipt)
  for (const value of [undefined,{verified:false,state:'pending'},{verified:false,state:'absent'},
    {verified:false,images:receipt.images.slice(0,1)}]) assert.equal(verifier.settle(value,args),null)
})

test('the native Python worker exposes both image tools and rejects an external source before mutation',async()=>{
  const stateDir=mkdtempSync(join(tmpdir(),'soai-doc-images-'))
  const config={stateDir,sandbox:true,erpUrl:'http://127.0.0.1:1',
    pythonPath:process.env.SOAI_PYTHON??'python',maxIpcBytes:4*1024*1024}
  try {
    const catalog=await businessCall(config,{operation:'catalog'})
    for (const name of ['insert_feishu_doc_images','get_feishu_doc_images']) {
      assert.ok(catalog.some(tool=>tool.name===name))
    }
    await assert.rejects(businessCall(config,{operation:'execute',operation_id:'fixture-images',
      binding:{email:'quality@example.invalid',name:'Quality',roles:['quality'],surface:'erp',allow_send:false},
      name:'insert_feishu_doc_images',arguments:args}),error=>
      error instanceof BusinessOperationError && error.effectState==='not_started')
  } finally {
    assert.ok(resolve(stateDir).startsWith(resolve(tmpdir())+sep))
    rmSync(stateDir,{recursive:true,force:true})
  }
})
