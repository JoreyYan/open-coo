/** SOAI's own tool library: what may be saved, how versions and retirement work, what a saved script can reach, and gap records. */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { Store } from '../store.mjs'
import { SavedTools } from '../saved-tools.mjs'
import { runPythonScript } from '../python-exec.mjs'
import { businessMailAllowed } from '../business-mail.mjs'
import { observeLive } from '../coo-review.mjs'

const PYTHON = process.env.SOAI_TEST_PYTHON ?? 'python'
const READ = new Set(['supabase_query', 'erp_get', 'get_inventory'])
const author = { id: 'u-lead', name: '赵明远', roles: ['admin'] }
const colleague = { id: 'u-qa', name: '冯岩', roles: ['quality'] }

function library(t) {
  const dir = mkdtempSync(join(tmpdir(), 'soai-saved-tools-'))
  const store = new Store(join(dir, 'state.sqlite'))
  t.after(() => { store.close(); rmSync(dir, { recursive: true, force: true }) })
  return { dir, store, tools: new SavedTools(store) }
}

const sample = (changes = {}) => ({
  name: 'x_open_po_by_supplier',
  description: '按供应商汇总未到货采购单的数量，输入供应商名，输出每个料号的在途数',
  parameters: { supplier: '供应商名称' },
  uses: ['supabase_query'],
  code: 'import json, soai\nrows = soai.call("supabase_query", table="erp_po", filters={"supplier": ARGS["supplier"]})["items"]\nprint(json.dumps({"count": len(rows)}))\n',
  example_args: { supplier: '卓胜' },
  ...changes,
})

test('a definition is refused before anything runs when it could write, reach the network, or is not a real tool', t => {
  const { tools } = library(t)
  assert.equal(tools.check(sample(), READ).name, 'x_open_po_by_supplier')
  assert.throws(() => tools.check(sample({ name: 'open_po' }), READ), /x_ 开头/)
  assert.throws(() => tools.check(sample({ name: 'x_Bad-Name' }), READ), /x_ 开头/)
  assert.throws(() => tools.check(sample({ description: '查单' }), READ), /说明太短/)
  // Writes stay with the session, where each one is checked and leaves a receipt.
  assert.throws(() => tools.check(sample({ uses: ['supabase_query', 'erp_execute_write'] }), READ), /只能调用只读工具.*erp_execute_write/)
  assert.throws(() => tools.check(sample({ uses: ['run_python'] }), READ), /只能调用只读工具/)
  assert.throws(() => tools.check(sample({ uses: ['run_saved_tool'] }), READ), /只能调用只读工具/)
  for (const code of ['import requests\nprint(1)', 'from urllib import request\nprint(1)', '  import subprocess\nprint(1)', 'import socket', 'import json, requests\nprint(1)']) {
    assert.throws(() => tools.check(sample({ code }), READ), /不能自己联网或起进程/)
  }
  assert.throws(() => tools.check(sample({ code: 'import os\nprint(os.environ)' }), READ), /系统命令或读取服务环境变量/)
  assert.throws(() => tools.check(sample({ code: 'import os\nos.system("ls")' }), READ), /系统命令/)
  assert.throws(() => tools.check(sample({ code: 'print(eval("1+1"))' }), READ), /动态执行/)
  assert.throws(() => tools.check(sample({ code: '   ' }), READ), /不能为空/)
  assert.throws(() => tools.check(sample({ code: 'print(1)\n' + '#'.repeat(33000) }), READ), /脚本过长/)
  assert.throws(() => tools.check(sample({ parameters: { 'Bad Key': 'x' } }), READ), /参数名/)
  // Ordinary analysis code is not caught by the refusals.
  assert.ok(tools.check(sample({ code: 'import json, re, statistics, os.path, soai\npattern = re.compile(r"ZB\\d+")\nprint(json.dumps({"ok": os.path.basename("a/b")}))' }), READ))
})

test('saving again makes a new version, the list shows the one in use, and only the author or an admin retires it', t => {
  const { tools } = library(t)
  const first = tools.save(tools.check(sample(), READ), colleague, 'job-1', 1000)
  assert.deepEqual(first, { name: 'x_open_po_by_supplier', version: 1, is_new: true })
  const second = tools.save(tools.check(sample({ description: '按供应商汇总未到货采购单，输出每个料号的在途数和最早交期' }), READ), author, 'job-2', 2000)
  assert.deepEqual(second, { name: 'x_open_po_by_supplier', version: 2, is_new: false })
  const current = tools.get('x_open_po_by_supplier')
  assert.equal(current.version, 2)
  assert.match(current.description, /最早交期/)
  assert.match(current.code, /soai\.call/)
  assert.deepEqual(current.example_args, { supplier: '卓胜' })
  assert.equal(tools.list().length, 1)
  assert.equal(tools.list('在途 供应商').length, 1)
  assert.equal(tools.list('库存').length, 0)
  assert.equal(tools.list()[0].code, undefined, 'the list does not carry every script')

  tools.recordRun(current, { id: 'job-3' }, colleague, { ok: true, duration_ms: 40 }, 3000)
  tools.recordRun(current, { id: 'job-4' }, colleague, { ok: false, duration_ms: 12, stderr: 'Traceback\nKeyError: supplier' }, 4000)
  const seen = tools.list()[0]
  assert.equal(seen.runs, 2)
  assert.equal(seen.failures, 1)
  assert.match(seen.last_error, /KeyError: supplier/)

  assert.throws(() => tools.retire('x_open_po_by_supplier', '不准', { id: 'u-other', roles: ['purchase'] }), /最初建这个工具的人或管理员/)
  assert.throws(() => tools.retire('x_missing', '不准', author), /没有这个自建工具/)
  assert.deepEqual(tools.retire('x_open_po_by_supplier', '口径不对', colleague), { name: 'x_open_po_by_supplier', retired: true })
  assert.equal(tools.get('x_open_po_by_supplier'), null)
  assert.equal(tools.list().length, 0)
  // A retired name can be rebuilt; history keeps counting up.
  assert.equal(tools.save(tools.check(sample(), READ), author, 'job-5', 5000).version, 3)
})

test('a saved script receives ARGS and reaches only the tools it declared', async t => {
  const { dir, tools } = library(t)
  const code = [
    'import json, soai',
    'rows = soai.call("supabase_query", table="erp_po", filters={"supplier": ARGS["supplier"]})["items"]',
    'try:',
    '    soai.call("get_sales_invoices")',
    '    leaked = True',
    'except soai.ToolError as error:',
    '    leaked = str(error)',
    'print(json.dumps({"supplier": ARGS["supplier"], "count": len(rows), "tools": soai.tools(), "undeclared": leaked}, ensure_ascii=False))',
  ].join('\n')
  const tool = tools.check(sample({ code }), READ)
  const called = []
  const result = await runPythonScript({
    config: { stateDir: dir, pythonPath: PYTHON, pythonExecTimeoutMs: 30000, pythonExecMaxToolCalls: 20 },
    sessionId: 'session-saved-1',
    code: tools.wrap(tool.code, { supplier: '卓胜"\'\n电子' }),
    toolNames: tool.uses,
    callTool: async (name, args) => {
      if (!tool.uses.includes(name)) throw new Error('这个自建工具没有声明使用 ' + name)
      called.push({ name, args })
      return { items: [{ po: 'PO-1' }, { po: 'PO-2' }] }
    },
  })
  assert.equal(result.ok, true, result.stderr)
  const out = JSON.parse(result.stdout)
  assert.equal(out.supplier, '卓胜"\'\n电子', 'arguments survive quotes and newlines')
  assert.equal(out.count, 2)
  assert.deepEqual(out.tools, ['supabase_query'])
  assert.match(out.undeclared, /没有声明使用 get_sales_invoices/)
  assert.deepEqual(called, [{ name: 'supabase_query', args: { table: 'erp_po', filters: { supplier: '卓胜"\'\n电子' } } }])
})

test('the same gap reported again is counted, not duplicated, and a resolved one reopens', t => {
  const { tools } = library(t)
  const gap = { title: '读不到飞书群置顶的是哪份文档', kind: 'needs_interface', detail: '郑子墨让改本群置顶表格，接口只返回一条置顶系统消息，拿不到文档链接', evidence: 'pins 接口返回空' }
  const first = tools.reportGap(gap, { id: 'job-1' }, colleague, 1000)
  assert.deepEqual(first, { id: first.id, is_new: true, hits: 1 })
  const again = tools.reportGap({ ...gap, title: ' 读不到飞书群置顶的是哪份文档。' }, { id: 'job-2' }, author, 2000)
  assert.deepEqual(again, { id: first.id, is_new: false, hits: 2, reopened: false })
  assert.equal(tools.gaps().length, 1)
  assert.equal(tools.gaps()[0].hits, 2)
  assert.equal(tools.gaps()[0].user_name, '冯岩', 'the first person who hit it stays on record')

  assert.throws(() => tools.reportGap({ ...gap, kind: 'wish' }, null, author), /kind 须是/)
  assert.throws(() => tools.reportGap({ ...gap, title: '缺' }, null, author), /缺口标题/)
  assert.throws(() => tools.reportGap({ ...gap, detail: '不行' }, null, author), /detail 要写/)

  assert.deepEqual(tools.resolveGap(first.id, 'PR #250 上线 list_group_tables', 3000), { id: first.id, state: 'resolved' })
  assert.equal(tools.gaps().length, 0)
  assert.equal(tools.gaps('resolved')[0].resolution, 'PR #250 上线 list_group_tables')
  assert.throws(() => tools.resolveGap(first.id, '重复', 3500), /没有这条未解决的缺口/)
  assert.equal(tools.reportGap(gap, { id: 'job-3' }, colleague, 4000).reopened, true)
  assert.equal(tools.gaps()[0].state, 'open')
  assert.equal(tools.gaps('all').length, 1)
})

test('mail work and the hourly review can reuse saved tools and report gaps, but cannot save or retire one', () => {
  const mail = businessMailAllowed(true, true, true)
  for (const name of ['list_saved_tools', 'run_saved_tool', 'report_capability_gap']) assert.ok(mail.has(name), name)
  for (const name of ['save_tool', 'retire_saved_tool', 'resolve_capability_gap']) assert.equal(mail.has(name), false, name)
  // Without the standing mandate, outside mail stays on its mailbox and read-only facts.
  assert.equal(businessMailAllowed(false).has('run_saved_tool'), false)
  // Observe mode still lets the review look things up and note a gap; it records nothing else.
  for (const name of ['list_saved_tools', 'run_saved_tool', 'report_capability_gap', 'list_capability_gaps']) {
    assert.equal(observeLive(name, {}, new Set()), true, name)
  }
  assert.equal(observeLive('save_tool', {}, new Set()), false)
})
