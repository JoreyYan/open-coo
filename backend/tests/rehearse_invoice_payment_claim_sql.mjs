/** Exercise the actual PostgreSQL migration entirely in local PGlite. */
import {createRequire} from 'node:module'
import {readFileSync} from 'node:fs'
import {resolve} from 'node:path'
import {randomUUID} from 'node:crypto'
import assert from 'node:assert/strict'
const require = createRequire(resolve(process.env.PGLITE_DEPS, 'package.json'))
const {PGlite} = require('@electric-sql/pglite')
const db = new PGlite(), checks = []
const check = (name, ok) => {assert.ok(ok, name); checks.push(name)}
const reject = async (name, fn) => {await assert.rejects(fn); checks.push(name)}
const rpc = async (name, data) => (await db.query(`select public.${name}($1::jsonb) value`, [JSON.stringify(data)])).rows[0].value
const source = 'source-test', main = 'master-test', detail = 'detail-test'
const versions = [{table_id: main, record_id: source, version: 1}, {table_id: detail, record_id: 'line-test', version: 1}]
const body = () => ({id: randomUUID(), source_id: source, source_invoice_no: 'ORIGINAL-TEST', master_table: main,
  detail_table: detail, created_by: 'operator@example.invalid', reason: 'Payment reissue test', issue_date: '2026-11-18',
  original_amount: '119520.00', amount: '86160.00', adjustment: '-33360.00',
  snapshot: {versions, customer: 'Test customer'}, lines: [{qty: '330', unit_price: '160', amount: '52800'}, {qty: '417', unit_price: '80', amount: '33360'}]})
const receipt = claim => ({claim_id: claim.id, row: {id: randomUUID(), amount: 1000, received_date: '2026-11-18',
  settle_kind: '部分', reason: 'Test partial', confirmed_by: 'finance@example.invalid', method: '电汇', note: ''}})
try {
  await db.exec('create role anon; create role authenticated; create role service_role;')
  await db.exec('create table erp_record(table_id text,record_id text,fields jsonb,last_modified_time bigint,deleted_at timestamptz,primary key(table_id,record_id));')
  await db.exec(readFileSync(new URL('../sql/ar_receipt.sql', import.meta.url), 'utf8'))
  const sql = readFileSync(new URL('../sql/invoice_payment_claim.sql', import.meta.url), 'utf8')
  await db.exec(sql); await db.exec(sql); checks.push('migration installs and repeats')
  await db.query('insert into erp_record values($1,$2,$3::jsonb,1,null)', [main, source, JSON.stringify({'INVOICE号': 'ORIGINAL-TEST'})])
  await db.query('insert into erp_record values($1,$2,$3::jsonb,1,null)', [detail, 'line-test', JSON.stringify({'关联出货单': [source], '数量': 747, '单价_RMB': 160})])
  const original = JSON.stringify((await db.query('select * from erp_record order by table_id')).rows)
  const request = body(), first = await rpc('issue_invoice_payment_claim', request)
  check('new document has distinct claim numbering and adjustment', first.claim_no.startsWith('INV-C-20261118-') && first.amount === 86160 && first.adjustment === -33360)
  check('identical issue retry returns same document', (await rpc('issue_invoice_payment_claim', request)).id === first.id)
  await reject('same operation cannot overwrite different content', () => rpc('issue_invoice_payment_claim', {...request, reason: 'different'}))
  await reject('active claim freezes original master', () => db.query("update erp_record set fields=fields||'{\"备注\":\"changed\"}'::jsonb where record_id=$1", [source]))
  await reject('active claim freezes original quantity', () => db.query("update erp_record set fields=fields||'{\"数量\":1}'::jsonb where record_id='line-test'"))
  await reject('active claim prevents another shipment line', () => db.query('insert into erp_record values($1,$2,$3::jsonb,1,null)', [detail, 'extra-line', JSON.stringify({'关联出货单': [source]})]))
  await reject('source deletion is blocked', () => db.query('delete from erp_record where record_id=$1', [source]))
  const second = await rpc('issue_invoice_payment_claim', body())
  check('reissue supersedes only previous active version', (await db.query('select status from invoice_payment_claim where id=$1', [first.id])).rows[0].status === 'superseded')
  check('one receivable claim remains active', (await db.query("select count(*)::int n from invoice_payment_claim where status='active'")).rows[0].n === 1)
  await reject('old version cannot receive payments', () => rpc('receive_invoice_payment_claim', receipt(first)))
  await rpc('cancel_invoice_payment_claim', {id: second.id, by: 'operator@example.invalid', reason: 'Cancel test'})
  check('cancellation restores original basis without reviving history', (await db.query("select count(*)::int n from invoice_payment_claim where status='active'")).rows[0].n === 0)
  await reject('stale source version cannot issue', () => rpc('issue_invoice_payment_claim', {...body(), snapshot: {versions: versions.map(v => ({...v, version: 0}))}}))
  const claim = await rpc('issue_invoice_payment_claim', body()), payment = receipt(claim)
  const paid = await rpc('receive_invoice_payment_claim', payment)
  check('payment uses original ledger key and current adjusted due', paid.invoice_no === 'ORIGINAL-TEST' && paid.due_amount === 86160)
  check('payment retry is idempotent', (await rpc('receive_invoice_payment_claim', payment)).id === paid.id)
  await reject('same receipt id cannot change amount', () => rpc('receive_invoice_payment_claim', {...payment, row: {...payment.row, amount: 2000}}))
  await reject('claim cannot be cancelled after receipt', () => rpc('cancel_invoice_payment_claim', {id: claim.id, by: 'operator@example.invalid', reason: 'reject'}))
  await reject('paid source cannot be reissued', () => rpc('issue_invoice_payment_claim', body()))
  await reject('overpayment is blocked', () => rpc('receive_invoice_payment_claim', {...receipt(claim), row: {...receipt(claim).row, amount: 86160}}))
  await reject('legacy full-payment request cannot use old amount', () => db.query("insert into ar_receipt(invoice_no,amount,received_date,settle_kind,confirmed_by) values('ORIGINAL-TEST',119520,'2026-11-18','全额','test')"))
  await reject('obsolete claim aliases cannot receive payments', () => db.query("insert into ar_receipt(invoice_no,amount,received_date,settle_kind,confirmed_by) values($1,10,'2026-11-18','部分','test')", [first.claim_no]))
  check('original source rows are byte-for-byte unchanged', JSON.stringify((await db.query('select * from erp_record order by table_id')).rows) === original)
  check('no duplicate ledger receipt', (await db.query('select count(*)::int n from ar_receipt')).rows[0].n === 1)
  await db.exec('set role anon')
  await reject('anonymous write RPC is denied', () => rpc('issue_invoice_payment_claim', body()))
  await reject('anonymous document read is denied', () => db.query('select * from invoice_payment_claim'))
  await db.exec('reset role')
  console.log(JSON.stringify({passed: checks.length, checks}, null, 2))
} finally {await db.close()}
