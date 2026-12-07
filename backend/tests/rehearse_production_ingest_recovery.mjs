/** Exercise production ingestion SQL on an isolated PostgreSQL instance. */
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {createRequire} from 'node:module'
import {resolve} from 'node:path'

const require = createRequire(resolve(process.env.PGLITE_DEPS, 'package.json'))
const {PGlite} = require('@electric-sql/pglite')
const db = new PGlite()
const run = '00000000-0000-4000-8000-000000000001'
const measurementCols = ['meter_input_v','meter_input_a','meter_input_w','meter_output_v','meter_output_a','meter_output_w',
    'vbus_v','ibus_a','vbat_v','ibat_a','input_w','output_w','efficiency','ntc2_r_kohm','ntc2_temp_c','ntc1_raw']
const migration = readFileSync(new URL('../sql/production_ingest_recovery.sql', import.meta.url), 'utf8')
const batch = async (name, args) => (await db.query('select '+name+'('+args.map((_,i) => '$'+(i+1)).join(',')+') as n', args)).rows[0].n
const samples = rows => batch('loadtest_write_samples', [run,JSON.stringify(rows)])
const source = rows => batch('sync_feishu_test_batch', [JSON.stringify(rows)])
const snapshot = async () => (await db.query('select sample_count,ntc_fault_count from loadtest_runs')).rows[0]
const page = async (after, size) => (await db.query('select * from production_label_page($1,$2,$3)', ['P',after,size])).rows
try {
    await db.exec(`create role anon; create role authenticated; create role service_role;
        create table loadtest_runs(id uuid primary key,sample_count int,ntc_fault_count int);
        create table loadtest_samples(run_id uuid references loadtest_runs(id),seq int not null,ts timestamptz not null,
            cycle int,stage text,elapsed_s numeric,${measurementCols.map(x=>x+' numeric').join(',')},ntc2_fault text,unique(run_id,seq));
        create table test_records(feishu_record_id text unique,feishu_table_id text,timestamp timestamptz,
            product_code text,serial_code text,record_number text,core_number text,company text,line text,station text,
            overall text,items jsonb,deployment_id text,identifier text generated always as(coalesce(serial_code,record_number,core_number)) stored,
            is_valid boolean default true);
        create view qualified_products as select distinct on(identifier) identifier, product_code,serial_code,record_number,items
            from test_records where is_valid and overall='PASS' order by identifier,timestamp desc;
        create view warning_products as with stats as (select identifier,max(timestamp) latest,
            max(timestamp) filter(where overall='PASS') pass from test_records where is_valid group by identifier)
            select s.identifier,l.product_code,l.serial_code,l.record_number,p.items last_pass_items from stats s
            join test_records l on l.identifier=s.identifier and l.timestamp=s.latest
            join test_records p on p.identifier=s.identifier and p.timestamp=s.pass where s.latest>s.pass;
    `)
    await db.exec(migration)
    await db.exec(migration)
    await db.query('insert into loadtest_runs values($1,90,20)', [run])
    const at = '2026-01-01T00:00:00Z'
    const a = {seq:0,ts:at,ntc2_fault:'open'}, b = {seq:3,ts:at}
    assert.equal(await samples([a,b]),2)
    assert.equal(await samples([a,b]),2)
    assert.deepEqual(await snapshot(), {sample_count:2,ntc_fault_count:1})
    assert.equal(await samples([{...a,ntc2_fault:null}]),2)
    assert.deepEqual(await snapshot(), {sample_count:2,ntc_fault_count:0})
    await assert.rejects(samples([{seq:4,ts:at},{seq:5}]))
    assert.equal((await db.query('select seq from loadtest_samples order by seq')).rows.length,2)
    await assert.rejects(batch('loadtest_write_samples',['00000000-0000-4000-8000-000000000002',JSON.stringify([a])]))

    const rec = (id,s,p,overall,day) => ({feishu_record_id:id,serial_code:s,product_code:p,overall,
        timestamp:'2026-01-0'+day+'T00:00:00Z',items:{test:day},record_number:id})
    const rows = [rec('a1','a','P','PASS',1),rec('a2','a','P','FAIL',2),rec('b1','b','P','FAIL',1),
        rec('c1','c','other','PASS',1),rec('c2','c','P','FAIL',2),rec('d1','d','P','FAIL',1),rec('d2','d','other','PASS',2)]
    assert.equal(await source(rows), rows.length)
    await db.exec("update test_records set deployment_id='station' where feishu_record_id='a1'")
    assert.equal(await source(rows),0)
    const [first,second] = await page(null,2)
    assert.deepEqual(first.outcomes.map(x=>[x.priority,x.items.test,x.record_number]),[[1,1,'a1'],[2,1,'a2']])
    assert.deepEqual(second.outcomes.map(x=>x.priority),[3])
    const [cross,empty] = await page(second.identifier,2)
    assert.deepEqual(cross.outcomes.map(x=>[x.priority,x.items.test]),[[2,1]])
    assert.deepEqual(empty.outcomes,[])
    assert.deepEqual(await page(empty.identifier,2),[])
    assert.equal(await source([{...rows[0],items:{test:42}}]),1)
    assert.equal((await page(null,1))[0].outcomes[0].items.test,42)
    assert.equal((await db.query("select deployment_id from test_records where feishu_record_id='a1'")).rows[0].deployment_id,'station')
    for (const name of ['loadtest_write_samples(uuid,jsonb)','sync_feishu_test_batch(jsonb)','production_label_page(text,text,integer)']) {
        const access = await db.query("select has_function_privilege('anon',$1,'execute') a, has_function_privilege('authenticated',$1,'execute') b, has_function_privilege('service_role',$1,'execute') c",[name])
        assert.deepEqual(access.rows[0],{a:false,b:false,c:true})
    }
    console.log('Passed migration replay, sample retries, corrections, gaps, rollback, historical sync, label precedence, paging and grants.')
} finally {
    await db.close()
}
