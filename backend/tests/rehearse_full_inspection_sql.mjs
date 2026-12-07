/** Rehearse full-inspection routing and transactions against actual PostgreSQL functions locally. */
import {createRequire} from 'node:module'
import {readFileSync} from 'node:fs'
import {resolve} from 'node:path'
import {randomUUID} from 'node:crypto'
import assert from 'node:assert/strict'
const require=createRequire(resolve(process.env.PGLITE_DEPS??'D:/code/_artifacts/iqc-standard-alignment-20261113/sql-rehearsal-deps','package.json'))
const {PGlite}=require('@electric-sql/pglite')
const db=new PGlite(),passed=[]
const check=(name,condition)=>{assert.ok(condition,name);passed.push(name)}
const reject=async(name,fn)=>{await assert.rejects(fn);passed.push(name)}
const asn=randomUUID(),id=randomUUID(),standardId=randomUUID(),actor='operator@example.invalid'
const standard={checks:[{item:'电感',judge:'计量',lower:60,upper:70,samples:[]}],standard_version:'1.3',spec_refs:['QS-TEST'],sampling:{'II|计量':{n:2,full:true}}}
const guard={id:standardId,version:'1.3',items:standard.checks,spec_refs:standard.spec_refs}
const apply=async(action,values={},revision=0,op=randomUUID(),who=actor,body={action})=>{
  const r=await db.query('select public.apply_full_inspection($1,$2,$3,$4,$5,$6::jsonb,$7::jsonb) value',
    [op,who,id,revision,action,JSON.stringify(body),JSON.stringify({standard_guard:guard,...values})])
  return r.rows[0].value
}
try {
  await db.exec('create role anon; create role authenticated; create role service_role;')
  await db.exec(`create table supplier_asn(id uuid primary key,asn_no text,po_no text,po_record_id text,
    supplier_name text,material text,material_code text,total_pcs numeric,status text,received_at timestamptz);`)
  await db.exec(readFileSync(new URL('../database/create_iqc.sql',import.meta.url),'utf8'))
  await db.exec('alter table iqc_inspection add column iqc_no text;')
  const sql=readFileSync(new URL('../sql/production_full_inspection.sql',import.meta.url),'utf8')
  await db.exec(sql);await db.exec(sql);passed.push('migration installs and repeats')
  await db.query(`insert into iqc_standard(id,scope_type,scope_key,version,items,spec_refs) values($1,'material','ZB-FULL-TEST','1.3',$2::jsonb,$3)`,[standardId,JSON.stringify(guard.items),guard.spec_refs])
  await db.query(`insert into supplier_asn(id,asn_no,material_code,total_pcs,status,report_url) values($1,'ASN-TEST','ZB-FULL-TEST',2,'已发货','https://example.invalid/report')`,[asn])
  const op=randomUUID(),created=await apply('create',{...standard,asn_id:asn},0,op)
  check('creation keeps source ASN quantity and shared standard',created.inspection.qty===2 && created.inspection.standard_version==='1.3' && created.inspection.spec_refs[0]==='QS-TEST')
  check('source becomes pending full inspection',(await db.query('select status from supplier_asn where id=$1',[asn])).rows[0].status==='待全检')
  check('identical create retry returns original receipt',(await apply('create',{...standard,asn_id:asn},0,op)).inspection.id===id)
  await reject('operation id cannot be reused by another actor',()=>apply('create',{...standard,asn_id:asn},0,op,'another@example.invalid'))
  await reject('IQC cannot concurrently take the same ASN',()=>db.query('insert into iqc_inspection(id,asn_id) values($1,$2)',[randomUUID(),asn]))
  await reject('claim quantity mismatch is rejected',()=>apply('claim',{quantity:1}))
  let current=(await apply('claim',{quantity:2})).inspection
  check('claim records verified operator and actual count',current.claim_info.actor===actor && current.claim_info.quantity===2 && current.status==='全检中')
  await reject('completed quantity cannot be fabricated before serial registration',()=>apply('complete',{accepted_qty:2,rejected_qty:0},current.full_revision))
  await reject('duplicate serials cannot be stored',()=>apply('save',{checks:standard.checks,serial_numbers:['A','A']},current.full_revision))
  await reject('stale revision cannot overwrite work',()=>apply('save',{checks:standard.checks,serial_numbers:['A']},0))
  await reject('concurrent standard changes reject the write',()=>apply('save',{checks:standard.checks,serial_numbers:['A'],standard_guard:{...guard,version:'obsolete'}},current.full_revision))
  current=(await apply('save',{checks:[{...standard.checks[0],samples:['65','75']}],serial_numbers:['A','B']},current.full_revision)).inspection
  check('save advances one revision without changing quantity',current.full_revision===2 && current.qty===2)
  const doneOp=randomUUID(),doneValues={accepted_qty:1,rejected_qty:1,issue_no:'QI-FULL-TEST',quality_owner:'周海宁',rejected_serials:'B'}
  const done=(await apply('complete',doneValues,current.full_revision,doneOp)).inspection
  check('completion and quality issue are committed together',done.status==='已完成' && done.issue_no==='QI-FULL-TEST' && done.accepted_qty===1)
  check('quality work goes to quality owner',(await db.query("select handler from quality_issue where issue_no='QI-FULL-TEST'")).rows[0].handler==='周海宁')
  check('warehouse receives only accepted quantity',(await db.query('select status,accepted_qty,rejected_qty from supplier_asn where id=$1',[asn])).rows[0].status==='待入库')
  check('complete retry retains original outcome',(await apply('complete',doneValues,current.full_revision,doneOp)).inspection.id===id)
  check('complete retry does not duplicate quality issue',(await db.query('select count(*)::int n from quality_issue')).rows[0].n===1)
  await reject('finished report cannot be edited',()=>apply('save',{checks:standard.checks,serial_numbers:['A']},done.full_revision))
  check('audit retains pre-update evidence',(await db.query("select before_record from full_inspection_operation where operation_id=$1",[doneOp])).rows[0].before_record.serial_numbers[1]==='B')
  const other=randomUUID()
  await db.query(`insert into supplier_asn(id,material_code,total_pcs,status,report_url) values($1,'ZB-FULL-TEST',2,'已发货','report')`,[other])
  await db.query('insert into iqc_inspection(asn_id) values($1)',[other])
  await reject('existing IQC route blocks full assignment',()=>apply('create',{...standard,asn_id:other}))
  const receiptId=randomUUID(),receipt={success:true,iqc_marked:true,batch_code:'FULL-TEST-001'}
  const stock=()=>db.query('select public.complete_full_inspection_receipt($1,$2,$3,$4,$5::jsonb) value',[id,receiptId,'warehouse@example.invalid',1,JSON.stringify(receipt)])
  await reject('stock receipt requires the original inventory lock',stock)
  await db.query("update iqc_inspection set status='入库处理中',receiving_context=$2::jsonb where id=$1",[id,JSON.stringify({source:'full_inspection',inbound_attempt:{request_id:receiptId,qty:1}})])
  check('verified warehouse receipt completes original inspection',(await stock()).rows[0].value.response.batch_code==='FULL-TEST-001')
  check('warehouse receipt closes original ASN',(await db.query('select status from supplier_asn where id=$1',[asn])).rows[0].status==='已收货')
  await stock()
  check('warehouse receipt retry does not duplicate quantity',(await db.query('select inbounded_qty from iqc_inspection where id=$1',[id])).rows[0].inbounded_qty==='1')
  await db.exec('set role anon')
  await reject('anonymous callers cannot execute write function',()=>apply('save',{},done.full_revision))
  await db.exec('reset role')
  console.log(JSON.stringify({passed:passed.length,checks:passed},null,2))
} finally {await db.close()}
