#!/usr/bin/env node
/**
 * 演示后端:不连数据库、不连飞书、不调大模型,只用 fixtures/ 里的假数据回答前端。
 *
 *   node demo/server.mjs            # 默认 http://127.0.0.1:6001
 *   DEMO_PORT=7001 node demo/server.mjs
 *
 * 然后另开一个终端:
 *   cd frontend/soai-frontend && npm install
 *   NEXT_PUBLIC_API_URL=http://127.0.0.1:6001 npm run dev
 *   打开 http://localhost:3000 直接进(演示配置 DEMO_MODE=1,前端自动用演示账号登录)。
 *
 * 规则:
 *   - fixtures/*.json 里的键是 "METHOD /path"(不含 query),值是原样返回的 JSON。
 *   - 键以 "/*" 结尾表示前缀匹配,最长的优先。
 *   - 没有假数据的 GET 返回一个空的成功结果,页面能打开、只是空表;写操作一律"演示模式不保存"。
 *   - 助手对话(/api/erp/assistant/chat/stream)按 chat_scripts.json 里的关键词挑一段剧本,
 *     用和真后端一样的 SSE 帧(event: tool / delta / done)流式吐出来。
 *
 * 只用 Node 自带模块(需要 Node 18+),不用装任何依赖。
 */
import http from 'node:http'
import { readFileSync, readdirSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const FIX_DIR = join(HERE, 'fixtures')

// 假数据是按 2026-12-09 写的。别的日子打开时,把所有 YYYY-MM-DD 整体平移,
// 这样"逾期""沉默 7 天"之类按当天算的标记看起来和写的时候一样。DEMO_SHIFT=0 关掉。
const BASE_DAY = Date.UTC(2026, 11, 9)
const today = new Date()
const SHIFT_DAYS = process.env.DEMO_SHIFT === '0' ? 0
  : Math.round((Date.UTC(today.getFullYear(), today.getMonth(), today.getDate()) - BASE_DAY) / 86400000)

function shiftDates(text) {
  if (!SHIFT_DAYS) return text
  return text.replace(/\b(20\d\d)-(\d\d)-(\d\d)(?=[T\s"'.,;:)\]}]|$)/g, (m, y, mo, d) => {
    const t = new Date(Date.UTC(+y, +mo - 1, +d) + SHIFT_DAYS * 86400000)
    if (Number.isNaN(t.getTime())) return m
    return t.toISOString().slice(0, 10)
  })
}

function loadFixtures() {
  const exact = new Map()
  const prefix = []
  for (const f of readdirSync(FIX_DIR).filter((n) => n.endsWith('.json')).sort()) {
    const obj = JSON.parse(shiftDates(readFileSync(join(FIX_DIR, f), 'utf-8')))
    for (const [k, v] of Object.entries(obj)) {
      const [method, path] = k.split(' ')
      if (!method || !path) continue
      if (path.endsWith('/*')) prefix.push({ method, base: path.slice(0, -1), body: v })
      else exact.set(`${method} ${path.replace(/\/+$/, '')}`, v)
    }
  }
  prefix.sort((a, b) => b.base.length - a.base.length)
  return { exact, prefix }
}

const FIX = loadFixtures()
const SCRIPTS = JSON.parse(readFileSync(join(HERE, 'chat_scripts.json'), 'utf-8'))

// 运行中新建的会话(只在内存里,重启就没了)
const liveSessions = []

// 演示登录令牌:JWT 的样子(前端要读 exp 判断要不要刷新),签名是假的。现做,不存进假数据文件。
const b64url = (o) => Buffer.from(JSON.stringify(o)).toString('base64url')
export const DEMO_TOKEN = `${b64url({ alg: 'none', typ: 'JWT' })}.${b64url({ sub: 'demo-user', exp: 4102444800 })}.demo`

function withToken(body) {
  return JSON.parse(JSON.stringify(body).replaceAll('__DEMO_TOKEN__', DEMO_TOKEN))
}

function lookup(method, path) {
  const p = path.replace(/\/+$/, '')
  if (FIX.exact.has(`${method} ${p}`)) return FIX.exact.get(`${method} ${p}`)
  for (const e of FIX.prefix) if (e.method === method && p.startsWith(e.base)) return e.body
  return undefined
}

const EMPTY_GET = {
  success: true, demo: true,
  data: [], items: [], rows: [], records: [], list: [], results: [],
  count: 0, total: 0,
}
const WRITE_OK = { success: true, demo: true, message: '演示模式:不会保存任何改动' }

function cors(req, res) {
  const origin = req.headers.origin
  res.setHeader('Access-Control-Allow-Origin', origin || '*')
  res.setHeader('Vary', 'Origin')
  res.setHeader('Access-Control-Allow-Credentials', 'true')
  res.setHeader('Access-Control-Allow-Methods', 'GET,POST,PUT,PATCH,DELETE,OPTIONS')
  res.setHeader('Access-Control-Allow-Headers', req.headers['access-control-request-headers'] || '*')
}

function sendJson(res, status, body) {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' })
  res.end(JSON.stringify(body))
}

function readBody(req) {
  // 部署在 Vercel 上时,平台可能已经把请求体解析好放在 req.body 里(流已经读完了)
  if (req.body !== undefined && req.body !== null) {
    if (typeof req.body === 'object' && !Buffer.isBuffer(req.body)) return Promise.resolve(req.body)
    try { return Promise.resolve(JSON.parse(String(req.body)) || {}) } catch { return Promise.resolve({}) }
  }
  return new Promise((resolve) => {
    let raw = ''
    req.on('data', (c) => (raw += c))
    req.on('end', () => {
      try { resolve(raw ? JSON.parse(raw) : {}) } catch { resolve({}) }
    })
  })
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

function pickScript(text) {
  const q = String(text || '')
  for (const s of SCRIPTS.scripts) {
    if (s.keywords.some((k) => q.includes(k))) return s
  }
  return SCRIPTS.fallback
}

async function streamChat(req, res, body) {
  const script = pickScript(body.text)
  res.writeHead(200, {
    'Content-Type': 'text/event-stream; charset=utf-8',
    'Cache-Control': 'no-cache',
    Connection: 'keep-alive',
  })
  const frame = (event, data) => res.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`)
  let closed = false
  req.on('close', () => (closed = true))
  await sleep(400)
  for (const name of script.tools || []) {
    if (closed) return
    frame('tool', { name })
    await sleep(550)
  }
  // 按字切块,模拟模型逐字吐出
  const chars = Array.from(script.answer)
  for (let i = 0; i < chars.length && !closed; i += 6) {
    frame('delta', { text: chars.slice(i, i + 6).join('') })
    await sleep(28)
  }
  if (!closed) {
    frame('done', {})
    res.end()
  }
}

export async function handle(req, res) {
  cors(req, res)
  if (req.method === 'OPTIONS') { res.writeHead(204); res.end(); return }
  // 有的页面把已经是完整地址的 URL 又拼了一次前缀(/http://127.0.0.1:6001/api/...),这里剥掉。
  const url = new URL(req.url.replace(/^\/https?:\/\/[^/]+/, ''), 'http://demo.local')
  const path = url.pathname
  const method = req.method

  // 飞书视角的演示页:大飞在团队聊天里的一天
  if (method === 'GET' && (path === '/feishu' || path === '/feishu.html')) {
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' })
    res.end(readFileSync(join(HERE, 'feishu.html')))
    return
  }

  if (path === '/' || path === '/api/health') {
    return sendJson(res, 200, { success: true, status: 'ok', demo: true })
  }

  // 登录:演示站前端会自动调这里(DEMO_MODE),谁都放行,返回假数据里的那个用户
  if (method === 'POST' && (path === '/api/auth/signin' || path === '/api/auth/refresh' || path === '/api/auth/signup')) {
    const body = lookup('POST', '/api/auth/signin')
    if (body) return sendJson(res, 200, withToken(body))
  }

  // 助手:新建会话、流式对话
  if (method === 'POST' && path === '/api/erp/assistant/sessions') {
    const b = await readBody(req)
    const s = {
      id: `live-${liveSessions.length + 1}`,
      session_id: b.session_id || `live-${Date.now()}`,
      title: b.title || '新对话',
      updated_at: new Date().toISOString(),
    }
    liveSessions.unshift(s)
    return sendJson(res, 200, { success: true, session: s })
  }
  if (method === 'GET' && path === '/api/erp/assistant/sessions') {
    const base = lookup('GET', path) || { success: true, sessions: [] }
    return sendJson(res, 200, { ...base, sessions: [...liveSessions, ...(base.sessions || [])] })
  }
  if (method === 'POST' && path === '/api/erp/assistant/chat/stream') {
    return streamChat(req, res, await readBody(req))
  }

  const hit = lookup(method, path)
  if (hit !== undefined) return sendJson(res, 200, hit)
  if (method === 'GET') return sendJson(res, 200, EMPTY_GET)
  return sendJson(res, 200, WRITE_OK)
}

const isMain = process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]
if (isMain) {
  const port = Number(process.env.DEMO_PORT || 6001)
  http.createServer((req, res) => {
    handle(req, res).catch((e) => {
      console.error(e)
      if (!res.headersSent) sendJson(res, 500, { success: false, error: String(e) })
    })
  }).listen(port, '127.0.0.1', () => {
    const n = FIX.exact.size + FIX.prefix.length
    console.log(`演示后端已启动: http://127.0.0.1:${port}  (${n} 条假数据接口)`)
  })
}
