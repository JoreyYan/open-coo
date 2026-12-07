/** Session-scoped Python execution with an authenticated bridge back to the caller's authorized SOAI tools. */
import { createServer } from 'node:http'
import { spawn } from 'node:child_process'
import { createHash, randomBytes, timingSafeEqual } from 'node:crypto'
import { mkdirSync, mkdtempSync, readdirSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { delimiter, join } from 'node:path'
import { StringDecoder } from 'node:string_decoder'

export const PYTHON_EXEC_DEFAULTS = Object.freeze({
  timeoutMs: 120000,
  maxToolCalls: 80,
  maxOutputChars: 120000,
})

const SAFE_ENV_KEYS = ['PATH', 'SystemRoot', 'SYSTEMROOT', 'TEMP', 'TMP', 'PATHEXT', 'HOME', 'USERPROFILE', 'LANG', 'LC_ALL']

const SOAI_HELPER_PY = `"""Authorized bridge to SOAI tools for the current user/session."""
import json
import os
from pathlib import Path
import urllib.error
import urllib.request

_URL = os.environ['SOAI_TOOL_BRIDGE_URL'].rstrip('/')
_TOKEN = os.environ['SOAI_TOOL_BRIDGE_TOKEN']
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

workspace = Path(os.environ['SOAI_WORKSPACE'])


class ToolError(RuntimeError):
    """Raised when a bridged SOAI tool rejects arguments, permissions, or execution."""


def _request(method, path, payload=None, timeout=300):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False, default=str).encode('utf-8')
    headers = {'Authorization': 'Bearer ' + _TOKEN}
    if data is not None:
        headers['Content-Type'] = 'application/json; charset=utf-8'
    req = urllib.request.Request(_URL + path, data=data, headers=headers, method=method)
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            body = resp.read().decode('utf-8', errors='replace')
    except urllib.error.HTTPError as exc:
        body = exc.read().decode('utf-8', errors='replace')
        try:
            err = json.loads(body).get('error') or body
        except Exception:
            err = body or str(exc)
        raise ToolError(err) from None
    except Exception as exc:
        raise ToolError(f'工具桥接调用失败: {exc}') from None
    parsed = json.loads(body)
    if not parsed.get('ok'):
        raise ToolError(parsed.get('error') or '工具调用失败')
    return parsed


def tools():
    """List tool names callable from Python in this session."""
    return _request('GET', '/tools')['tools']


def call(name, args=None, **kwargs):
    """Call an authorized SOAI tool (read or write) under the current caller's real permissions."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError('tool name must be a non-empty string')
    payload = dict(args) if isinstance(args, dict) else {}
    payload.update(kwargs)
    return _request('POST', '/call', {'name': name.strip(), 'arguments': payload})['value']


def query_all(table, select='*', filters=None, order=None, page_size=200, max_rows=20000):
    """Auto-paginate supabase_query cleanly inside Python without manual paging."""
    limit = max(1, min(int(page_size), 200))
    cap = max(1, int(max_rows))
    rows = []
    offset = 0
    while len(rows) < cap:
        args = {'table': table, 'select': select, 'limit': min(limit, cap - len(rows)), 'offset': offset}
        if filters:
            args['filters'] = filters
        if order:
            args['order'] = order
        page = call('supabase_query', args)
        items = page.get('items') or []
        if not items:
            break
        rows.extend(items)
        total = page.get('total')
        if len(items) < args['limit'] or (isinstance(total, int) and offset + len(items) >= total):
            break
        offset += len(items)
    return rows
`

function equalToken(left, right) {
  const a = Buffer.from(left ?? '')
  const b = Buffer.from(right ?? '')
  return a.length === b.length && timingSafeEqual(a, b)
}

function safeSessionDir(stateDir, sessionId) {
  const hash = createHash('sha256').update(String(sessionId ?? 'default')).digest('hex').slice(0, 24)
  const slug = String(sessionId ?? 'session').replace(/[^A-Za-z0-9_-]/g, '').slice(0, 24) || 'session'
  const dir = join(stateDir, 'python-workspaces', `${slug}-${hash}`)
  mkdirSync(dir, { recursive: true })
  return dir
}

/** Build a clean child environment without exposing raw ERP, Supabase, LLM, or Feishu credentials. */
export function pythonExecEnvironment(helperDir, workspace, bridgeUrl, bridgeToken, source = process.env) {
  const env = {}
  for (const key of SAFE_ENV_KEYS) {
    if (source[key] !== undefined) env[key] = source[key]
  }
  env.PYTHONIOENCODING = 'utf-8'
  env.PYTHONUTF8 = '1'
  env.PYTHONDONTWRITEBYTECODE = '1'
  env.SOAI_TOOL_BRIDGE_URL = bridgeUrl
  env.SOAI_TOOL_BRIDGE_TOKEN = bridgeToken
  env.SOAI_WORKSPACE = workspace
  env.PYTHONPATH = source.PYTHONPATH ? `${helperDir}${delimiter}${source.PYTHONPATH}` : helperDir
  return env
}

function listWorkspaceFiles(workspace) {
  try {
    return readdirSync(workspace).sort().slice(0, 50).map(name => {
      try {
        const info = statSync(join(workspace, name))
        return { name, bytes: info.size, is_dir: info.isDirectory() }
      } catch {
        return { name, bytes: null, is_dir: false }
      }
    })
  } catch {
    return []
  }
}

async function readJsonBody(req, maxBytes = 4 * 1024 * 1024) {
  const chunks = []
  let size = 0
  for await (const chunk of req) {
    size += chunk.length
    if (size > maxBytes) throw new Error('工具调用请求体过大')
    chunks.push(chunk)
  }
  return JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}')
}

/** Execute Python code in a session workspace with authenticated access to the caller's authorized tools. */
export async function runPythonScript({
  config,
  sessionId,
  code,
  timeoutSec,
  callTool,
  toolNames = [],
  signal,
}) {
  const maxTimeoutMs = config.pythonExecTimeoutMs ?? PYTHON_EXEC_DEFAULTS.timeoutMs
  const requestedMs = Number.isFinite(timeoutSec) ? Math.round(timeoutSec * 1000) : Math.min(60000, maxTimeoutMs)
  const timeoutMs = Math.max(1000, Math.min(requestedMs, maxTimeoutMs))
  const maxToolCalls = config.pythonExecMaxToolCalls ?? PYTHON_EXEC_DEFAULTS.maxToolCalls
  const maxOutputChars = PYTHON_EXEC_DEFAULTS.maxOutputChars

  const workspace = safeSessionDir(config.stateDir, sessionId)
  const helperDir = mkdtempSync(join(tmpdir(), 'soai-py-'))
  const scriptPath = join(helperDir, 'run_script.py')
  writeFileSync(join(helperDir, 'soai.py'), SOAI_HELPER_PY, 'utf8')
  writeFileSync(scriptPath, code, 'utf8')

  const token = randomBytes(32).toString('hex')
  const exposedTools = [...new Set(toolNames)].filter(name => name !== 'run_python').sort()
  const toolSummary = []
  let toolCalls = 0

  const server = createServer(async (req, res) => {
    const send = (status, body) => {
      const encoded = Buffer.from(JSON.stringify(body), 'utf8')
      res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': encoded.length })
      res.end(encoded)
    }
    try {
      const auth = req.headers.authorization ?? ''
      if (!auth.startsWith('Bearer ') || !equalToken(auth.slice(7), token)) {
        return send(401, { ok: false, error: 'Unauthorized tool bridge request' })
      }
      if (req.method === 'GET' && req.url === '/tools') {
        return send(200, { ok: true, tools: exposedTools })
      }
      if (req.method === 'POST' && req.url === '/call') {
        const body = await readJsonBody(req)
        const name = typeof body?.name === 'string' ? body.name.trim() : ''
        const args = body?.arguments && typeof body.arguments === 'object' && !Array.isArray(body.arguments)
          ? body.arguments : {}
        if (!name || name === 'run_python') {
          return send(400, { ok: false, error: '不允许递归调用 run_python 或空工具名' })
        }
        if (toolCalls >= maxToolCalls) {
          return send(429, { ok: false, error: `单次 Python 执行最多调用 ${maxToolCalls} 次业务工具` })
        }
        toolCalls += 1
        const started = Date.now()
        try {
          const value = await callTool(name, args)
          if (toolSummary.length < 100) toolSummary.push({ name, ok: true, ms: Date.now() - started })
          return send(200, { ok: true, value })
        } catch (error) {
          const message = error?.message ?? String(error)
          if (toolSummary.length < 100) toolSummary.push({ name, ok: false, ms: Date.now() - started, error: message.slice(0, 200) })
          return send(400, { ok: false, error: message })
        }
      }
      return send(404, { ok: false, error: 'Not found' })
    } catch (error) {
      return send(500, { ok: false, error: error?.message ?? 'Bridge error' })
    }
  })

  const startedAt = Date.now()
  try {
    await new Promise((resolve, reject) => {
      server.once('error', reject)
      server.listen(0, '127.0.0.1', resolve)
    })
    const address = server.address()
    const bridgeUrl = `http://127.0.0.1:${address.port}`
    const env = pythonExecEnvironment(helperDir, workspace, bridgeUrl, token)

    const child = spawn(config.pythonPath, ['-X', 'utf8', scriptPath], {
      env,
      cwd: workspace,
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
    })

    let stdout = ''
    let stderr = ''
    let stdoutTruncated = false
    let stderrTruncated = false
    const outDec = new StringDecoder('utf8')
    const errDec = new StringDecoder('utf8')

    child.stdout.on('data', chunk => {
      const text = outDec.write(chunk)
      if (stdout.length < maxOutputChars) {
        const remain = maxOutputChars - stdout.length
        stdout += text.slice(0, remain)
        if (text.length > remain) stdoutTruncated = true
      } else {
        stdoutTruncated = true
      }
    })
    child.stderr.on('data', chunk => {
      const text = errDec.write(chunk)
      if (stderr.length < maxOutputChars) {
        const remain = maxOutputChars - stderr.length
        stderr += text.slice(0, remain)
        if (text.length > remain) stderrTruncated = true
      } else {
        stderrTruncated = true
      }
    })

    let timedOut = false
    const timer = setTimeout(() => {
      timedOut = true
      child.kill()
    }, timeoutMs)
    const onAbort = () => child.kill()
    signal?.addEventListener('abort', onAbort, { once: true })
    if (signal?.aborted) child.kill()

    let exitCode = null
    try {
      exitCode = await new Promise((resolve, reject) => {
        child.once('error', reject)
        child.once('close', code => resolve(code))
      })
    } finally {
      clearTimeout(timer)
      signal?.removeEventListener('abort', onAbort)
    }

    const outTail = outDec.end()
    if (outTail && stdout.length < maxOutputChars) stdout += outTail.slice(0, maxOutputChars - stdout.length)
    const errTail = errDec.end()
    if (errTail && stderr.length < maxOutputChars) stderr += errTail.slice(0, maxOutputChars - stderr.length)

    signal?.throwIfAborted()
    if (timedOut) {
      stderr = (stderr ? stderr + '\n' : '') + `Python 执行超时（>${Math.round(timeoutMs / 1000)}s），已终止`
    }

    return {
      ok: !timedOut && exitCode === 0,
      exit_code: timedOut ? -1 : exitCode,
      timed_out: timedOut,
      stdout,
      stderr,
      stdout_truncated: stdoutTruncated,
      stderr_truncated: stderrTruncated,
      duration_ms: Date.now() - startedAt,
      tool_calls: toolCalls,
      tool_call_summary: toolSummary,
      workspace_files: listWorkspaceFiles(workspace),
    }
  } finally {
    await new Promise(resolve => server.close(() => resolve()))
    try {
      rmSync(helperDir, { recursive: true, force: true })
    } catch { /* best-effort cleanup */ }
  }
}
