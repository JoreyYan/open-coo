/** Execute the IQC migration and transaction checks on local PostgreSQL (PGlite), without production access. */
import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import {pathToFileURL} from 'node:url';
import {readFile,writeFile} from 'node:fs/promises';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';

if (!process.argv[2]) throw new Error('Pass a temporary npm prefix containing @electric-sql/pglite');
const require=createRequire(resolve(process.argv[2],'package.json'));
const {PGlite}=await import(pathToFileURL(require.resolve('@electric-sql/pglite')).href);
const db=new PGlite(),passed=[];
const check=(name,value)=>{assert(value,name);passed.push(name)};
const reject=async(name,operation,code)=>{await assert.rejects(operation,error=>error.code===code);passed.push(name)};
const id='10000000-0000-4000-8000-000000000001';
const fields=['status','checks','standard_version','sampling','spec_refs','qty','material_code','result','inspector',
  'completed_at','accepted_qty','rejected_qty','photos','files','issue_no','note'];
const expected=row=>Object.fromEntries(fields.map(key=>[key,row[key]]));
const current=async()=> (await db.query('select to_jsonb(i) as row from public.iqc_inspection i where id=$1',[id])).rows[0].row;
const update=(before,patch,rowId=id)=>db.query('select * from public.iqc_update_if_unchanged($1,$2::jsonb,$3::jsonb)',
  [rowId,JSON.stringify(before),JSON.stringify(patch)]);

try {
  await db.exec(`create role anon; create role authenticated; create role service_role bypassrls;
    create table public.iqc_inspection (
      id uuid primary key, asn_id uuid, iqc_no text, material text, supplier_name text,
      status text, checks jsonb, standard_version text, sampling jsonb, spec_refs text[], qty numeric,
      material_code text, result text, inspector text, completed_at timestamptz, accepted_qty numeric,
      rejected_qty numeric, photos jsonb, files jsonb, issue_no text, note text,
      receiving_context jsonb, created_at timestamptz default now(), future_field text
    );
    alter table public.iqc_inspection enable row level security;
    grant select, update on public.iqc_inspection to service_role;`);
  const sql=await readFile(new URL('../sql/iqc_update_atomic.sql',import.meta.url),'utf8');
  await db.exec(sql);await db.exec(sql);
  passed.push('migration installs and repeats on PostgreSQL');
  const original={id,iqc_no:'IQC-TEST-001',material:'fixture component',supplier_name:'fixture supplier',
    status:'待检',checks:[{item:'电感',samples:['12','13'],pass:false}],standard_version:'1.3',
    sampling:{'II|计量':{n:2,k:1.64}},spec_refs:['SOAI-QS-TEST §1','SOAI-QS-TEST §2'],qty:72,
    material_code:'ZB-TEST',result:null,inspector:null,completed_at:null,accepted_qty:0,rejected_qty:0,
    photos:[{title:'fixture',url:'https://example.invalid/image'}],files:[],issue_no:null,note:'原始意见',
    receiving_context:{warehouse:'preserved'},future_field:'never discard'};
  await db.query('insert into public.iqc_inspection select * from jsonb_populate_record(null::public.iqc_inspection,$1::jsonb)',[JSON.stringify(original)]);
  await db.exec('set role service_role');
  let before=await current();
  const first=await update(expected(before),{note:'updated',files:[{kind:'iqc_standard_revision',sha256:'a'.repeat(64)}]});
  check('service role updates exactly one locked matching row',first.rows.length===1 && first.rows[0].note==='updated');
  let after=await current();
  check('unmentioned evidence and columns survive a partial update',JSON.stringify(after.checks)===JSON.stringify(before.checks)
    && after.receiving_context.warehouse==='preserved' && after.future_field==='never discard'
    && after.iqc_no===before.iqc_no && after.supplier_name===before.supplier_name);
  check('a stale request returns no rows and makes no changes',(await update(expected(before),{note:'stale overwrite'})).rows.length===0
    && (await current()).note==='updated');
  check('a missing record returns no rows',(await update(expected(after),{note:'absent'},'10000000-0000-4000-8000-000000000002')).rows.length===0);

  for (const field of fields) {
    const mismatch={...expected(after),[field]:after[field]===null?'changed':null};
    check('a changed expected '+field+' prevents all writes',(await update(mismatch,{note:'must not apply'})).rows.length===0);
  }
  check('JSON array ordering is exact',(await update({...expected(after),spec_refs:[...after.spec_refs].reverse()},{note:'array reordered'})).rows.length===0);
  const typed=await update(expected(after),{completed_at:'2026-11-13T11:30:00+00:00',accepted_qty:0,rejected_qty:0,
    spec_refs:['SOAI-QS-TEST §3'],note:null});
  check('native timestamps numeric zero text arrays and explicit null round-trip',typed.rows.length===1
    && typed.rows[0].accepted_qty==='0' && typed.rows[0].note===null && typed.rows[0].spec_refs[0]==='SOAI-QS-TEST §3');
  after=await current();
  check('full native JSON expected values match a saved timestamp',(await update(expected(after),{note:'after timestamp'})).rows.length===1);
  after=await current();
  check('minimum required expected fields remain supported',(await update({status:after.status,checks:after.checks},{note:'minimal'})).rows.length===1);

  const malformed=[null,[],{},'invalid',0,{status:'待检'},{checks:[]}];
  for (let index=0;index<malformed.length;index++) {
    await reject('malformed expected '+index+' is rejected',()=>update(malformed[index],{note:'invalid'}),'22023');
  }
  after=await current();
  for (const patch of [null,[],{},'invalid',0,{id},{'':'invalid'},{unexpected:'invalid'}]) {
    await reject('empty or unsupported patch '+JSON.stringify(patch)+' is rejected',()=>update(expected(after),patch),'22023');
  }
  await reject('unsupported expected keys are rejected',()=>update({...expected(after),id},{note:'invalid'}),'22023');
  await reject('null row id is rejected',()=>update(expected(after),{note:'invalid'},null),'22023');
  await reject('invalid numeric changes roll back before any write',()=>update(expected(after),{qty:'invalid',note:'must not persist'}),'22P02');
  check('a failed typed patch preserves the entire row',JSON.stringify(await current())===JSON.stringify(after));

  const largeChecks=Array.from({length:20},(_,index)=>({item:'实测项目 '+index,category:'电气',
    samples:Array.from({length:1200},(_,sample)=>String(sample/10)),pass:true}));
  const largePatch={checks:largeChecks,files:[{kind:'iqc_standard_revision',sha256:'b'.repeat(64),path:'iqc/fixture/history.json'}]};
  check('a body larger than 28 KB updates without a filter URL',Buffer.byteLength(JSON.stringify(largePatch))>28000
    && (await update(expected(after),largePatch)).rows.length===1);
  after=await current();
  check('large native expected JSON can guard a second update',(await update(expected(after),{note:'large guarded'})).rows.length===1);
  const earlier=expected(after);
  check('an earlier writer snapshot cannot overwrite the newer evidence',(await update(earlier,{checks:[]})).rows.length===0);

  before=await current();
  await db.exec('begin');
  await update(expected(before),{note:'rolled back'});
  await db.exec('rollback');
  check('caller transaction rollback restores the original row',JSON.stringify(await current())===JSON.stringify(before));
  await db.exec('reset role');
  const config=(await db.query("select prosecdef,proconfig from pg_proc where oid='public.iqc_update_if_unchanged(uuid,jsonb,jsonb)'::regprocedure")).rows[0];
  check('the function uses invoker permissions and a fixed search path',config.prosecdef===false && config.proconfig.includes('search_path=public, pg_temp'));
  for (const role of ['anon','authenticated']) {
    await db.exec('set role '+role);
    await reject(role+' cannot execute the RPC',()=>update(expected(before),{note:'forbidden'}),'42501');
    await db.exec('reset role');
  }
  await db.exec('revoke update on public.iqc_inspection from service_role; set role service_role');
  await reject('invoker execution cannot bypass missing table update privilege',()=>update(expected(before),{note:'forbidden'}),'42501');
  await db.exec('reset role');

  const report={production_database_accessed:false,checks:passed.length,passed,sql_sha256:createHash('sha256').update(sql).digest('hex')};
  if (process.argv[3]) await writeFile(resolve(process.argv[3]),JSON.stringify(report,null,2)+'\n');
  console.log(JSON.stringify(report));
} catch(error) {
  console.error(JSON.stringify({passed,error:error.message,code:error.code,where:error.where}));
  process.exitCode=1;
} finally {await db.close()}
