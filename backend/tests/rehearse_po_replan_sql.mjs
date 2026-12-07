import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { readFile, writeFile } from 'node:fs/promises';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';

if (!process.argv[2]) throw new Error('Pass a temporary npm prefix containing @electric-sql/pglite');
const require = createRequire(resolve(process.argv[2], 'package.json'));
const { PGlite } = await import(pathToFileURL(require.resolve('@electric-sql/pglite')).href);
const db = new PGlite();
const passed = [];
const check = (name, value) => { assert(value, name); passed.push(name); };
const reject = async (name, operation, code) => {
  await assert.rejects(operation, error => !code || error.code === code);
  passed.push(name);
};
const plan = {
  id: '10000000-0000-4000-8000-000000000001', source_label: 'Supplier source',
  source_sha256: 'a'.repeat(64), source_date: '2026-11-10', supplier_rid: 'recSupplier', supplier_name: 'Supplier',
  covered_orders: [{ po_record_id: 'recPO', po_no: '00000001-PO', subitem_record_id: 'recMaterial',
    zb: 'ZB-000199', baseline_received: 1120 }],
  lines: [{ id: '14', source_row: 14, subitem_record_id: 'recMaterial', zb: 'ZB-000199', unit: 'pcs',
    source_qty: 2000, qty: 2000, baseline_consumed_qty: 1120, reported_shipped_qty: 1428,
    reported_unshipped_qty: 572, kingdee_order_nos: ['CGDD-261030-000008'], scheduled: [] }],
};
const commit = (operation, expected, body = plan) => db.query(
  'select replace_po_replan($1,$2,$3,$4,$5) result',
  [body.id, expected, operation, JSON.stringify(body), 'verified-buyer']);
try {
  await db.exec('create role anon;create role authenticated;create role service_role bypassrls;');
  const sql = await readFile(new URL('../sql/po_replan.sql', import.meta.url), 'utf8');
  await db.exec(sql);
  await db.exec(sql);
  passed.push('migration installs and repeats on PostgreSQL');
  const first = await commit('20000000-0000-4000-8000-000000000001', null);
  check('first version preserves independent source and known receipt evidence',
    first.rows[0].result.version === 1 && first.rows[0].result.lines[0].qty === 2000 &&
    first.rows[0].result.lines[0].baseline_consumed_qty === 1120);
  check('exact retry returns existing receipt',
    (await commit('20000000-0000-4000-8000-000000000001', null)).rows[0].result.reused === true);
  await reject('operation identity cannot be reused for another payload', () =>
    commit('20000000-0000-4000-8000-000000000001', null, { ...plan, source_label: 'different' }), '40001');
  await reject('initial creation cannot overwrite an active version', () =>
    commit('20000000-0000-4000-8000-000000000002', null), '40001');
  const changed = structuredClone(plan);
  changed.lines[0].our_reply = 'Confirmed internal follow-up';
  await commit('20000000-0000-4000-8000-000000000003', 1, changed);
  check('replacement keeps old source payload and exactly one active version',
    (await db.query('select count(*) n from po_replan')).rows[0].n === 2 &&
    (await db.query('select count(*) n from po_replan where active')).rows[0].n === 1 &&
    (await db.query('select lines from po_replan where version=1')).rows[0].lines[0].our_reply === undefined);
  await reject('stale expected version cannot edit the plan', () =>
    commit('20000000-0000-4000-8000-000000000004', 1), '40001');
  await reject('another active plan cannot cover the same original material row', () =>
    commit('20000000-0000-4000-8000-000000000005', null,
      { ...plan, id: '10000000-0000-4000-8000-000000000002' }), '40001');
  const invalid = structuredClone(plan);
  invalid.lines[0].scheduled = [{ qty: 2001, due_ms: null, precision: 'undated' }];
  await reject('overallocated schedule is rejected before retiring the active version', () =>
    commit('20000000-0000-4000-8000-000000000006', 2, invalid), '22023');
  check('rejected replacement leaves the active version unchanged',
    (await db.query('select version from po_replan where active')).rows[0].version === 2);
  const replay = (await commit('20000000-0000-4000-8000-000000000001', null)).rows[0].result;
  check('retry of a retired receipt never reactivates it', replay.version === 1 && replay.active === false &&
    (await db.query('select version from po_replan where active')).rows[0].version === 2);
  await reject('frontend authenticated role cannot execute backend commit', async () => {
    await db.exec('set role authenticated');
    try { await commit('20000000-0000-4000-8000-000000000007', 2); }
    finally { await db.exec('reset role'); }
  }, '42501');
  const report = { production_database_accessed: false, checks: passed.length, passed,
    sql_sha256: createHash('sha256').update(sql).digest('hex') };
  if (process.argv[3]) await writeFile(resolve(process.argv[3]), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report));
} catch (error) {
  console.error(JSON.stringify({ passed, error: error.message, code: error.code, where: error.where }));
  process.exitCode = 1;
} finally { await db.close(); }
