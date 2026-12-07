import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

if (!process.argv[2]) throw new Error('Pass a temporary npm prefix containing @electric-sql/pglite');
const require = createRequire(resolve(process.argv[2], 'package.json'));
const { PGlite } = await import(pathToFileURL(require.resolve('@electric-sql/pglite')).href);
import { readFile, writeFile } from 'node:fs/promises';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';

const root = fileURLToPath(new URL('../', import.meta.url));
const db = new PGlite();
const passed = [];
const check = (label, value) => { assert(value, label); passed.push(label); };
const reject = async (label, fn, code) => {
  await assert.rejects(fn, error => !code || error.code === code);
  passed.push(label);
};
try {
  await db.exec(`create role anon; create role authenticated; create role service_role bypassrls;
    create schema storage;
    create table storage.buckets(id text primary key,name text,public boolean);`);
  await db.exec(await readFile(root + 'sql/erp_local.sql', 'utf8'));
  await db.exec(await readFile(root + 'database/create_purchase_mirror.sql', 'utf8'));
  await db.exec(await readFile(root + 'sql/md_master.sql', 'utf8'));
  await db.exec(await readFile(root + 'sql/md_write.sql', 'utf8'));
  await db.exec(`create table supplier_profile(
    feishu_record_id text primary key,name text,code text,category text,payment_method text,
    contact text,phone text,email text,monthly_days integer,synced_at timestamptz default now());
    create table supplier_contact(id uuid primary key default gen_random_uuid(),
    supplier_record_id text not null,name text not null,phone text,email text,role text,
    is_default boolean default false,created_at timestamptz default now());`);
  const migrations = {};
  for (const name of ['erp_record_atomic.sql', 'purchase_history.sql', 'md_native_atomic.sql']) {
    const sql = await readFile(root + 'sql/' + name, 'utf8');
    migrations[name] = createHash('sha256').update(sql).digest('hex');
    await db.exec(sql);
  }
  passed.push('all migrations execute on an empty PostgreSQL database with existing schema');
  await db.query(`insert into erp_table(table_id,name,local,fields) values ('testT','test',true,'[]')`);
  const row = (id, fields, version = 100) => ({ table_id: 'testT', record_id: id,
    expected_version: null, row: { fields, created_time: 100, last_modified_time: version,
      created_by: {}, last_modified_by: {}, pos: 1, deleted_at: null } });
  const batch = (id, changes) => db.query('select erp_apply_record_batch($1,$2) result', [id, JSON.stringify(changes)]);
  const probe = await batch('10000000-0000-4000-8000-000000000001', []);
  check('empty probe does not create an operation', probe.rows[0].result.applied === 0 &&
    (await db.query('select count(*) n from erp_record_operation')).rows[0].n === 0);
  const first = [row('recA', { links: ['recB'], a: 'original' }), row('recB', { links: ['recA'] })];
  const created = await batch('10000000-0000-4000-8000-000000000002', first);
  check('paired create commits two rows', created.rows[0].result.applied === 2);
  const replayed = await batch('10000000-0000-4000-8000-000000000002', first);
  check('exact retry reuses the original result', JSON.stringify(replayed.rows) === JSON.stringify(created.rows));
  await reject('operation ID cannot be reused for another payload', () =>
    batch('10000000-0000-4000-8000-000000000002', [row('recC', {})]), '22023');
  const update = (id, expected, fields) => ({...row(id, fields, 101), expected_version: expected});
  await reject('one conflict aborts an entire batch', () => batch('10000000-0000-4000-8000-000000000003',
    [update('recA',100,{ a: 'changed' }), update('recB',999,{})]), '40001');
  check('failed batch leaves both rows and journal unchanged',
    (await db.query("select fields->>'a' a from erp_record where record_id='recA'")).rows[0].a === 'original' &&
    (await db.query("select count(*) n from erp_record_operation where operation_id='10000000-0000-4000-8000-000000000003'")).rows[0].n === 0);
  await batch('10000000-0000-4000-8000-000000000004', [update('recA',100,{ links: [] }), update('recB',100,{ links: [] })]);
  check('paired update commits matching versions',
    (await db.query('select count(*) n from erp_record where last_modified_time=101')).rows[0].n === 2);
  await reject('anonymous callers cannot execute the commit', async () => {
    await db.exec('set role anon');
    try { await batch('10000000-0000-4000-8000-000000000005', []); }
    finally { await db.exec('reset role'); }
  }, '42501');

  const oldRaw = { '订单号': 'PO-TEST', '单价': '10' };
  const patch = { '单价': '12' };
  const newRaw = {...oldRaw,...patch};
  const po = '20000000-0000-4000-8000-000000000001';
  const itemId = '20000000-0000-4000-8000-000000000002';
  await db.query('insert into purchase_order(id,feishu_record_id,order_no,raw,received_total) values($1,$2,$3,$4,17)',
    [po,'recHistory01','PO-TEST',JSON.stringify(oldRaw)]);
  await db.query('insert into purchase_order_item(id,po_id,line_no,qty,unit_price,amount) values($1,$2,1,2,10,20)',[itemId,po]);
  const header = { order_no: 'PO-TEST', cancelled: false };
  const items = [{ line_no: 1, qty: 2, unit_price: 12, amount: 24 }];
  const revise = (operation, expected, raw, inputPatch, revisedItems = items) => db.query(
    'select apply_purchase_history_change($1,$2,$3,$4,$5,$6,$7,$8,$9) result',
    [operation,'recHistory01',JSON.stringify(expected),JSON.stringify(inputPatch),JSON.stringify(raw),
      JSON.stringify(header),JSON.stringify(revisedItems),'test-actor','local-sql-rehearsal']);
  await reject('legacy changes require the migrated active-record index', () =>
    revise('20000000-0000-4000-8000-000000000006',oldRaw,newRaw,patch));
  await db.query(`insert into erp_record(table_id,record_id,fields,created_time,last_modified_time)
    values ('<PURCHASE_TABLE_ID>','recHistory01','{}',100,100)`);
  await revise('20000000-0000-4000-8000-000000000003',oldRaw,newRaw,patch);
  const saved = (await db.query('select id,unit_price,amount from purchase_order_item where po_id=$1',[po])).rows[0];
  check('purchase revision preserves item identity and changes its price', saved.id === itemId && saved.unit_price === '12' && saved.amount === '24');
  check('receipt total survives revision and an audit is stored',
    (await db.query('select received_total from purchase_order where id=$1',[po])).rows[0].received_total === '17' &&
    (await db.query('select count(*) n from purchase_order_change')).rows[0].n === 1);
  const historyReplay = await revise('20000000-0000-4000-8000-000000000003',oldRaw,newRaw,patch);
  check('purchase retry is idempotent', historyReplay.rows[0].result.reused === true);
  await reject('stale purchase versions cannot overwrite a newer revision', () =>
    revise('20000000-0000-4000-8000-000000000004',oldRaw,{...oldRaw,'单价':'14'},{'单价':'14'}));
  const brokenPatch = {'单价':'13'};
  await reject('invalid detail data rolls back parent and audit together', () =>
    revise('20000000-0000-4000-8000-000000000005',newRaw,{...newRaw,...brokenPatch},brokenPatch,[{line_no:1,qty:2,unit_price:'invalid'}]));
  check('failed purchase revision has no partial parent or audit write',
    (await db.query('select raw from purchase_order where id=$1',[po])).rows[0].raw['单价'] === '12' &&
    (await db.query('select count(*) n from purchase_order_change')).rows[0].n === 1);

  const master = (id, name, record, action, expected, values, note = null) => db.query(
    'select md_apply_change($1,$2,$3,$4,$5,$6,$7,$8,$9,$10) result',
    [id,name,record,action,expected,JSON.stringify(values),JSON.stringify(values),'test-actor','local-sql-rehearsal',note]);
  const customerCreated = await master('30000000-0000-4000-8000-000000000001','客户列表','recMTestCustomer','create',null,
    {code:'CUS-999',short_name:'MIGRATION TEST CUSTOMER'});
  const customerVersion = customerCreated.rows[0].result.row.updated_at;
  check('native master create and audit commit together',
    customerCreated.rows[0].result.id === 'recMTestCustomer' &&
    (await db.query("select count(*) n from md_change_log where record_id='recMTestCustomer'")).rows[0].n === 1);
  const customerReplay = await master('30000000-0000-4000-8000-000000000001','客户列表','recMTestCustomer','create',null,
    {code:'CUS-999',short_name:'MIGRATION TEST CUSTOMER'});
  check('native master exact retry reuses its receipt',customerReplay.rows[0].result.reused === true);
  await reject('native master stale version is rejected', () =>
    master('30000000-0000-4000-8000-000000000002','客户列表','recMTestCustomer','update','2000-01-01T00:00:00Z',{short_name:'STALE'}),'40001');
  await master('30000000-0000-4000-8000-000000000003','客户列表','recMTestCustomer','update',customerVersion,{short_name:'MIGRATION TEST RENAMED'});
  check('native master versions increase after update',
    (await db.query("select updated_at > $1::timestamptz yes from md_customer where id='recMTestCustomer'",[customerVersion])).rows[0].yes);
  const afterUpdate = (await db.query("select to_jsonb(c) row from md_customer c where id='recMTestCustomer'")).rows[0].row;
  const noop = await master('30000000-0000-4000-8000-000000000030','客户列表','recMTestCustomer','update',
    afterUpdate.updated_at,{short_name:'MIGRATION TEST RENAMED'});
  await master('30000000-0000-4000-8000-000000000031','客户列表','recMTestCustomer','update',
    noop.rows[0].result.row.updated_at,{short_name:'AFTER NOOP'});
  await master('30000000-0000-4000-8000-000000000030','客户列表','recMTestCustomer','update',
    afterUpdate.updated_at,{short_name:'MIGRATION TEST RENAMED'});
  check('retrying a completed no-op cannot overwrite a later master edit',
    (await db.query("select short_name from md_customer where id='recMTestCustomer'")).rows[0].short_name === 'AFTER NOOP');
  await reject('native master cannot write an unregistered table', () =>
    master('30000000-0000-4000-8000-000000000032','other_table','recOther','create',null,{}),'22023');
  await db.exec(`create function reject_test_audit() returns trigger language plpgsql as $$
    begin if new.note='MIGRATION FAIL AUDIT' then raise exception 'forced audit failure'; end if; return new; end $$;
    create trigger reject_test_audit before insert on md_change_log for each row execute function reject_test_audit();`);
  await reject('master audit failure aborts the business row', () =>
    master('30000000-0000-4000-8000-000000000004','客户列表','recMFailedCustomer','create',null,
      {code:'CUS-998',short_name:'MIGRATION FAILURE'},'MIGRATION FAIL AUDIT'));
  check('failed master creation leaves no partial record or receipt',
    (await db.query("select count(*) n from md_customer where id='recMFailedCustomer'")).rows[0].n === 0 &&
    (await db.query("select count(*) n from md_change_log where operation_id='30000000-0000-4000-8000-000000000004'")).rows[0].n === 0);
  const masterCases = [
    ['客户收货地址','recMAddress',{customer_id:'recMTestCustomer',alias:'MIGRATION ADDRESS',is_default:false}],
    ['出货主体','recMSeller',{short_name:'MIGRATION SELLER'}],
    ['供应商建档','recMSupplier',{name:'MIGRATION SUPPLIER',supply_tags:[],contact:'MIGRATION CONTACT',email:'probe@example.invalid'}],
    ['产品型号','recMProduct',{name:'MIGRATION PRODUCT',serial_no:999,form:'变压器',winding:'PCB磁件',part_no:'ZZ-TEST0999A',customer_ids:[],component_tags:[]}],
    ['子件建档','recMSubitem',{name:'MIGRATION SUBITEM',zb_code:'ZB-999999',maker_ids:[],product_ids:[],product_tags:[]}],
  ];
  for (let i=0;i<masterCases.length;i++) {
    const [name,record,values] = masterCases[i];
    const result = await master(`30000000-0000-4000-8000-00000000001${i}`,name,record,'create',null,values);
    check(`${name} commits through the fixed table registry`,result.rows[0].result.id===record);
  }
  check('supplier profile and initial contact are part of the native commit',
    (await db.query("select count(*) n from supplier_profile where feishu_record_id='recMSupplier'")).rows[0].n === 1 &&
    (await db.query("select count(*) n from supplier_contact where supplier_record_id='recMSupplier'")).rows[0].n === 1);
  const signatures = ['public.erp_apply_record_batch(uuid,jsonb)',
    'public.apply_purchase_history_change(uuid,text,jsonb,jsonb,jsonb,jsonb,jsonb,text,text)',
    'public.md_apply_change(uuid,text,text,text,timestamptz,jsonb,jsonb,text,text,text)'];
  for (const signature of signatures) {
    const privilege = (await db.query(`select has_function_privilege('service_role',$1,'execute') service,
      has_function_privilege('anon',$1,'execute') anonymous,
      has_function_privilege('authenticated',$1,'execute') signed_in`,[signature])).rows[0];
    check(`${signature} is restricted to the backend role`,privilege.service && !privilege.anonymous && !privilege.signed_in);
  }
  const report = { engine: (await db.query('select version() v')).rows[0].v, production_database_accessed: false,
    migrations, passed, checks: passed.length };
  if (process.argv[3]) await writeFile(resolve(process.argv[3]),JSON.stringify(report,null,2));
  console.log(JSON.stringify({ checks: passed.length, migrations, production_database_accessed: false }));
} catch (error) {
  console.error(JSON.stringify({ checks_passed: passed, error: error.message,
    code: error.code, where: error.where, internal_query: error.internalQuery }));
  process.exitCode = 1;
} finally {
  await db.close();
}
