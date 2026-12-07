const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path'),assert=require('node:assert/strict')
const ts=require('typescript'),exportsObject={}
const source=fs.readFileSync(path.join(__dirname,'../src/lib/batch-number.ts'),'utf8')
vm.runInNewContext(ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText,{exports:exportsObject,Date})
const {batchNumberError:inbound,outboundBatchNumberError:outbound}=exportsObject
assert.equal(outbound('20260209-012','20260209-012'),null)
assert.equal(outbound('ERP-20260101-001','ERP-20260101-001'),null)
assert(outbound('20260209-013','20260209-012'))
assert(outbound('20260209-012',undefined))
assert(inbound('20260209-012'))
assert.equal(inbound('26092101'),null)
assert(inbound('26092100'));assert(inbound('26022901'))
console.log('Historical batch fallback and strict new-inbound format checks passed.')
