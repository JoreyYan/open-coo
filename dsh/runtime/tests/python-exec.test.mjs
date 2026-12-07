/** Session-scoped Python execution, authorized tool bridging, secret isolation, and relaxed tool-result pruning. */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { ToolResultPruner, resolveConfig } from '@deepseek-ai/dsh-compaction-tool-result-pruner'
import { pythonExecEnvironment, runPythonScript } from '../python-exec.mjs'

const PYTHON = process.env.SOAI_TEST_PYTHON ?? 'python'

test('runPythonScript runs code, bridges authorized read/write tools, auto-pages query_all, and isolates secrets', async () => {
  const stateDir = mkdtempSync(join(tmpdir(), 'soai-pyexec-'))
  const called = []
  const config = { stateDir, pythonPath: PYTHON, pythonExecTimeoutMs: 30000, pythonExecMaxToolCalls: 20 }
  try {
    // Secret isolation check on env builder
    const env = pythonExecEnvironment('/tmp/h', '/tmp/w', 'http://127.0.0.1:1', 'tok', {
      PATH: '/usr/bin',
      SUPABASE_SERVICE_ROLE_KEY: 'secret-sb',
      COO_KEY: 'secret-coo',
      DEEPSEEK_API_KEY: 'secret-llm',
      FEISHU_APP_SECRET: 'secret-fs',
      SOAI_INTERNAL_KEY: 'secret-int',
      COO_SOAI_MAILBOX_JSON: '{"pass":"x"}',
    })
    for (const secret of ['SUPABASE_SERVICE_ROLE_KEY', 'COO_KEY', 'DEEPSEEK_API_KEY', 'FEISHU_APP_SECRET', 'SOAI_INTERNAL_KEY', 'COO_SOAI_MAILBOX_JSON']) {
      assert.equal(env[secret], undefined)
    }

    const pages = [
      [{ core_number: '3646', product_code: '26AW00303' }, { core_number: '3573', product_code: '26AW01475' }],
      [{ core_number: '3722', product_code: '26AW01695' }],
    ]
    const result = await runPythonScript({
      config,
      sessionId: 'session-test-1',
      toolNames: ['supabase_query', 'edit_feishu_doc', 'run_python'],
      callTool: async (name, args) => {
        called.push({ name, args })
        if (name === 'supabase_query') {
          const idx = args.offset === 0 ? 0 : 1
          return { table: args.table, total: 3, offset: args.offset, items: pages[idx] ?? [] }
        }
        if (name === 'edit_feishu_doc') {
          return { ok: true, updated: true, title: args.title }
        }
        throw new Error('无权调用：' + name)
      },
      code: `
import json, os, soai

assert 'run_python' not in soai.tools()
assert 'SUPABASE_SERVICE_ROLE_KEY' not in os.environ

rows = soai.query_all('loadtest_runs', select='core_number,product_code', page_size=2)
assert len(rows) == 3

# Also verify authorized write tools can be orchestrated from Python
write_res = soai.call('edit_feishu_doc', title='22kW三站汇总', count=len(rows))
assert write_res['updated'] is True

# Verify workspace persistence
out = soai.workspace / 'summary.json'
out.write_text(json.dumps({'matched': len(rows), 'pairs': rows}, ensure_ascii=False), encoding='utf-8')

# Verify recursive run_python call is blocked
try:
    soai.call('run_python', code='print(1)')
    raise AssertionError('should have failed')
except soai.ToolError as e:
    assert '递归' in str(e)

print(json.dumps({'count': len(rows), 'write_ok': write_res['ok']}))
`,
    })

    assert.equal(result.ok, true, result.stderr)
    assert.equal(result.exit_code, 0)
    assert.deepEqual(JSON.parse(result.stdout.trim()), { count: 3, write_ok: true })
    assert.equal(result.tool_calls, 3)
    assert.deepEqual(called.map(c => c.name), ['supabase_query', 'supabase_query', 'edit_feishu_doc'])
    assert.ok(result.workspace_files.some(f => f.name === 'summary.json' && f.bytes > 0))
  } finally {
    rmSync(stateDir, { recursive: true, force: true })
  }
})

test('runPythonScript enforces tool call limits and execution timeout', async () => {
  const stateDir = mkdtempSync(join(tmpdir(), 'soai-pyexec-lim-'))
  try {
    const capRes = await runPythonScript({
      config: { stateDir, pythonPath: PYTHON, pythonExecTimeoutMs: 15000, pythonExecMaxToolCalls: 2 },
      sessionId: 'session-cap',
      toolNames: ['ping'],
      callTool: async () => ({ pong: true }),
      code: `
import soai
soai.call('ping')
soai.call('ping')
try:
    soai.call('ping')
    print('UNEXPECTED')
except soai.ToolError as e:
    print('CAPPED:', e)
`,
    })
    assert.equal(capRes.ok, true, capRes.stderr)
    assert.match(capRes.stdout, /CAPPED:.*最多调用 2 次/)

    const toRes = await runPythonScript({
      config: { stateDir, pythonPath: PYTHON, pythonExecTimeoutMs: 1000, pythonExecMaxToolCalls: 5 },
      sessionId: 'session-timeout',
      toolNames: [],
      callTool: async () => ({}),
      timeoutSec: 1,
      code: 'import time; time.sleep(5)',
    })
    assert.equal(toRes.ok, false)
    assert.equal(toRes.timed_out, true)
    assert.match(toRes.stderr, /超时/)
  } finally {
    rmSync(stateDir, { recursive: true, force: true })
  }
})

test('tool-result pruner with relaxed 160k budget retains 100k payloads and prunes 200k payloads', () => {
  const cfg = resolveConfig({
    thresholdChars: 160000,
    headChars: 120000,
    tailChars: 32000,
  })
  const pruner = Object.create(ToolResultPruner.prototype)
  pruner.config = cfg
  assert.equal(pruner.pruneContent([{ type: 'text', text: 'a'.repeat(100000) }]), null)
  const pruned = pruner.pruneContent([{ type: 'text', text: 'H'.repeat(130000) + 'T'.repeat(70000) }])
  assert.ok(Array.isArray(pruned))
  assert.ok(pruned[0].text.length <= 160000)
  assert.ok(pruned[0].text.includes('[... tool result middle pruned ...]'))
  assert.ok(pruned[0].text.startsWith('H'.repeat(100)))
  assert.ok(pruned[0].text.endsWith('T'.repeat(100)))
})
